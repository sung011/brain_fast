"""흉부 X-ray 소견 탐지(class/thorax)·API·ROI 채점 분기를 검증한다.

대부분은 정해진 박스를 돌려주는 가짜 탐지 모델로 확인한다 (torch·ultralytics 불필요).
THORAX_TEST_LOCAL_DIR 에 실제 모델 패키지 폴더를 주면 실제 모델로도 한 번 돌려 본다.
"""
import io
import json
import os
from importlib import import_module
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

thorax = import_module("class.thorax")
constants = import_module("class.thorax.constants")
thorax_config = import_module("class.thorax.config")

from models.studyModel import StudyModel  # noqa: E402
from routers.thorax import router  # noqa: E402
from services import learningServices, roiGradeServices  # noqa: E402

SIZE = 200


def chest_png(size: int = SIZE) -> bytes:
    """검은 배경 위에 흉곽과 두 폐야를 흉내 낸 흑백 PNG (실제 X-ray 아님)."""
    img = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(img)
    draw.rectangle([12, 12, size - 12, size - 12], fill=170)
    draw.ellipse([25, 25, size // 2 - 5, size - 30], fill=60)
    draw.ellipse([size // 2 + 5, 25, size - 25, size - 30], fill=60)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _Values:
    def __init__(self, values):
        self.values = values

    def cpu(self):
        return self

    def tolist(self):
        return list(self.values)


class _Boxes:
    def __init__(self, rows):
        self.xyxy = _Values([r[0] for r in rows])
        self.conf = _Values([r[1] for r in rows])
        self.cls = _Values([r[2] for r in rows])

    def __len__(self):
        return len(self.conf.values)


class FakePredictor:
    """ultralytics YOLO 대신 정해진 박스를 돌려준다. rows: [(xyxy, conf, cls), ...]"""

    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def predict(self, img, **kwargs):
        self.calls.append(kwargs)
        return [type("Result", (), {"boxes": _Boxes(self.rows)})()]


def fake_models(opacity_rows=None, effusion_rows=None):
    opacity = thorax.FindingModel(
        "opacity", {"class_names": {"0": "airspace_opacity"}, "image_size": 768,
                    "confidence_threshold": 0.05, "nms_iou_threshold": 0.7, "max_detections": 100},
        FakePredictor(opacity_rows or []))
    # 실제 흉막삼출 모델처럼 설정 파일의 이름을 쓰는지 본다 (모델 안 이름은 'item')
    effusion = thorax.FindingModel(
        "effusion", {"class_names": {"0": "Pleural effusion"}, "input_image_size": 1024,
                     "confidence_threshold": 0.06, "nms_iou_threshold": 0.5, "max_detections": 10},
        FakePredictor(effusion_rows or []))
    return [opacity, effusion]


@pytest.fixture
def detector(monkeypatch):
    """폐음영 박스 1개(왼쪽 위), 흉막삼출 박스 1개(오른쪽 아래)를 돌려주는 탐지기."""
    service = thorax.ThoraxDetector()
    service.use_models(fake_models(
        opacity_rows=[((20, 20, 80, 80), 0.42, 0)],
        effusion_rows=[((120, 130, 190, 190), 0.31, 0)],
    ))
    monkeypatch.setattr(thorax, "detector_service", service)
    return service


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/thorax")
    with TestClient(app) as c:
        yield c


def test_labels_support_languages_and_fallback():
    assert constants.class_label("pneumothorax") == "기흉"
    assert constants.class_label("pneumothorax", "en") == "Pneumothorax"
    assert constants.class_label("pneumothorax", "ja") == "기흉"  # 없는 언어는 한국어
    assert constants.class_label("unknown_finding") == "unknown_finding"
    assert all(code in constants.LABELS for code in constants.CLASSES)


@pytest.mark.parametrize("name,code", [("Pleural effusion", "pleural_effusion"),
                                       ("airspace_opacity", "airspace_opacity"),
                                       ("Lung Opacity", "airspace_opacity"),
                                       ("Pneumothorax", "pneumothorax")])
def test_model_names_map_to_finding_codes(name, code):
    assert constants.finding_code(name) == code


def test_png_becomes_three_channel_gray():
    img = thorax.Preprocess.load_image_uint8_from_bytes(chest_png(), "roi.png")
    assert img.shape == (SIZE, SIZE, 3) and img.dtype == np.uint8
    assert (img[..., 0] == img[..., 1]).all() and (img[..., 1] == img[..., 2]).all()


def test_dicom_monochrome1_is_inverted():
    pydicom = pytest.importorskip("pydicom")
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid

    arr = np.tile(np.arange(64, dtype=np.uint16) * 50, (64, 1))
    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.MediaStorageSOPClassUID = generate_uid()
    meta.MediaStorageSOPInstanceUID = generate_uid()
    ds = Dataset()
    ds.file_meta = meta
    ds.Rows, ds.Columns = arr.shape
    ds.SamplesPerPixel = 1
    ds.BitsAllocated, ds.BitsStored, ds.HighBit = 16, 16, 15
    ds.PixelRepresentation = 0
    ds.PixelData = arr.tobytes()

    def dicom_bytes(photometric: str) -> bytes:
        ds.PhotometricInterpretation = photometric
        buf = io.BytesIO()
        try:  # pydicom 3.x
            ds.save_as(buf, enforce_file_format=True)
        except TypeError:  # pydicom 2.x
            ds.save_as(buf, write_like_original=False)
        return buf.getvalue()

    load = thorax.Preprocess.load_image_uint8_from_bytes
    mono2 = load(dicom_bytes("MONOCHROME2"), "x.dcm")[..., 0]
    mono1 = load(dicom_bytes("MONOCHROME1"), "x.dcm")[..., 0]
    assert mono2[0, -1] > mono2[0, 0]  # 오른쪽이 밝다
    assert mono1[0, -1] < mono1[0, 0]  # 반전되어 오른쪽이 어둡다


def test_package_settings_are_passed_to_model(detector):
    detector.detect(np.zeros((SIZE, SIZE, 3), dtype=np.uint8))
    opacity, effusion = detector.models
    assert opacity.predictor.calls[0] == {"imgsz": 768, "conf": 0.05, "iou": 0.7, "max_det": 100, "verbose": False}
    assert effusion.predictor.calls[0]["imgsz"] == 1024  # input_image_size 키도 읽는다
    assert detector.classes == ["airspace_opacity", "pleural_effusion"]


def test_summary_lists_each_box_by_confidence():
    """위양성 박스가 진짜 병변보다 점수가 높아도 두 위치를 모두 알려 준다."""
    img = np.zeros((SIZE, SIZE, 3), dtype=np.uint8)
    dets = [thorax.Detection("pleural_effusion", 0.28, (5, 170, 20, 190)),
            thorax.Detection("pleural_effusion", 0.08, (120, 70, 190, 150))]
    _, per_class = thorax.Localization.locate_abnormality(dets, img)
    summary = thorax.Localization.summarize_targets(per_class, classes=["pleural_effusion"])
    assert summary == "흉막삼출: 하부-환자 우측 0.28, 중부-환자 좌측 0.08"


def test_overlapping_boxes_merge_and_only_top_regions_remain():
    """같은 자리에 겹친 박스는 하나로, 소견마다 점수 높은 2곳만 남는다 (폐음영 외 소견)."""
    img = np.zeros((SIZE, SIZE, 3), dtype=np.uint8)
    dets = [thorax.Detection("pleural_effusion", 0.27, (10, 40, 60, 120)),
            thorax.Detection("pleural_effusion", 0.19, (20, 50, 70, 130)),   # 위와 겹침
            thorax.Detection("pleural_effusion", 0.11, (65, 125, 80, 140)),  # 바로 위 박스와 겹침 → 한 덩어리
            thorax.Detection("pleural_effusion", 0.05, (130, 90, 180, 140)),
            thorax.Detection("pleural_effusion", 0.03, (150, 10, 170, 30))]  # 3번째 영역 → 버림
    mask, per_class = thorax.Localization.locate_abnormality(dets, img)
    assert per_class["pleural_effusion"]["boxes"] == [((10, 40, 80, 140), 0.27), ((130, 90, 180, 140), 0.05)]
    assert not mask[20, 160]                       # 버린 박스는 채점에도 안 쓴다
    assert mask[135, 12]                           # 합친 박스가 감싸는 자리
    summary = thorax.Localization.summarize_targets(per_class, classes=["pleural_effusion"])
    assert summary.count(",") == 1


def test_shape_model_paints_the_outline_not_a_box():
    """모양 모델(기흉)은 윤곽 그대로 칠한다. 감싼 박스보다 작고, 화면에는 네모 대신 윤곽선을 그린다."""
    img = np.zeros((SIZE, SIZE, 3), dtype=np.uint8)
    band = [(20, 20), (60, 20), (40, 120), (25, 120)]       # 폐 가장자리 띠 모양
    dets = [thorax.Detection("pneumothorax", 0.4, (20, 20, 60, 120), band)]
    mask, per_class = thorax.Localization.locate_abnormality(dets, img)
    info = per_class["pneumothorax"]
    assert info["shape"] and info["boxes"][0][1] == 0.4
    x1, y1, x2, y2 = info["boxes"][0][0]
    assert (x1, y1) == (20, 20) and x2 <= 61 and y2 <= 121
    assert mask.sum() < (60 - 20) * (120 - 20)                 # 감싼 박스보다 작다
    assert mask[30, 35] and not mask[115, 55]                  # 띠 안 / 박스 안이지만 띠 밖
    out = thorax.Localization.build_overlay_image(img, per_class)
    assert out.shape == (SIZE, SIZE, 3) and out.any()


def test_segment_package_returns_polygons():
    """inference_config 의 task 가 segment 이면 탐지 결과에 윤곽 점이 같이 온다."""
    class _Masks:
        xy = [np.array([[10, 10], [50, 10], [30, 90]], dtype=np.float32)]

    class _SegPredictor:
        def predict(self, img, **kwargs):
            return [type("Result", (), {"boxes": _Boxes([((10, 10, 50, 90), 0.5, 0)]), "masks": _Masks()})()]

    model = thorax.FindingModel("ptx_seg", {"class_names": {"0": "pneumothorax"}, "image_size": 1024,
                                            "confidence_threshold": 0.15, "task": "segment"}, _SegPredictor())
    dets = model.detect(np.zeros((SIZE, SIZE, 3), dtype=np.uint8))
    assert len(dets) == 1 and dets[0].finding == "pneumothorax"
    assert dets[0].polygon == [(10.0, 10.0), (50.0, 10.0), (30.0, 90.0)]
    box_only = thorax.FindingModel("ptx_box", {"class_names": {"0": "pneumothorax"}}, _SegPredictor())
    assert box_only.detect(np.zeros((SIZE, SIZE, 3), dtype=np.uint8))[0].polygon is None   # task 가 없으면 박스만


def test_cardiomegaly_box_is_grown_to_whole_heart():
    """심비대 박스는 가로 1.3배, 세로 1.8배로 넓히되 위로만 늘린다 (아랫변은 그대로, 사진 밖으로는 안 나간다)."""
    img = np.zeros((SIZE, SIZE, 3), dtype=np.uint8)
    dets = [thorax.Detection("cardiomegaly", 0.6, (60, 100, 140, 140))]
    mask, per_class = thorax.Localization.locate_abnormality(dets, img)
    assert per_class["cardiomegaly"]["boxes"] == [((48, 68, 152, 140), 0.6)]
    edge = [thorax.Detection("cardiomegaly", 0.6, (60, 10, 140, 50))]
    _, per_edge = thorax.Localization.locate_abnormality(edge, img)
    assert per_edge["cardiomegaly"]["boxes"][0][0][1] == 0


class _HeartLungPredictor:
    """심장·왼폐·오른폐 윤곽을 돌려주는 가짜 윤곽 모델. heart_w 로 심장 폭을 바꾼다 (폐 바깥 끝 사이는 160px)."""

    def __init__(self, heart_w):
        h0 = 100 - heart_w / 2
        self.polys = [np.array([[h0, 110], [h0 + heart_w, 110], [h0 + heart_w, 160], [h0, 160]], dtype=np.float32),  # 0 heart
                      np.array([[110, 30], [180, 30], [180, 170], [110, 170]], dtype=np.float32),                     # 1 left_lung
                      np.array([[20, 30], [90, 30], [90, 170], [20, 170]], dtype=np.float32)]                         # 2 right_lung

    def predict(self, img, **kwargs):
        rows = [((float(p[:, 0].min()), float(p[:, 1].min()), float(p[:, 0].max()), float(p[:, 1].max())), 0.9, i)
                for i, p in enumerate(self.polys)]
        return [type("Result", (), {"boxes": _Boxes(rows), "masks": type("M", (), {"xy": self.polys})()})()]


def _ratio_model(heart_w):
    settings = {"role": "cardiomegaly_ratio", "task": "segment", "input_image_size": 512,
                "class_names": {"0": "heart", "1": "left_lung", "2": "right_lung"},
                "cardiomegaly_rule": {"threshold": 0.6, "ctr_fill": 0.5, "detector_min_confidence": 0.001,
                                      "reference_detector_scores": [0.01, 0.05, 0.1, 0.3, 0.6, 0.9],
                                      "reference_ctr": [0.40, 0.44, 0.48, 0.52, 0.56, 0.60]}}
    return thorax.ensemble.CardiacRatioModel("heartlung", settings, _HeartLungPredictor(heart_w))



class _EmptyPredictor:
    """아무것도 못 찾는 가짜 윤곽 모델(흉부가 아닌 사진)."""

    def predict(self, img, **kwargs):
        return [type("Result", (), {"boxes": _Boxes([]), "masks": None})()]


def test_not_chest_image_is_rejected(client, monkeypatch):
    """윤곽 모델이 폐를 못 찾으면 흉부 X-ray 가 아니라고 보고 422 로 거절한다."""
    service = thorax.ThoraxDetector()
    ratio = _ratio_model(96)
    ratio.predictor = _EmptyPredictor()
    service.use_models(fake_models(opacity_rows=[((20, 20, 80, 80), 0.42, 0)]), ratio_model=ratio)
    monkeypatch.setattr(thorax, "detector_service", service)
    response = client.post("/api/v1/thorax/analyze/screen-roi",
                           files={"image": ("roi.png", chest_png(), "image/png")})
    assert response.status_code == 422
    assert response.json()["detail"] == constants.NOT_CHEST_MESSAGE


def test_chest_image_passes_gate(client, monkeypatch):
    service = thorax.ThoraxDetector()
    service.use_models(fake_models(opacity_rows=[((20, 20, 80, 80), 0.42, 0)]), ratio_model=_ratio_model(96))
    monkeypatch.setattr(thorax, "detector_service", service)
    assert service.looks_like_chest(np.zeros((SIZE, SIZE, 3), dtype=np.uint8), min_lung=0.5) is True
    response = client.post("/api/v1/thorax/analyze/screen-roi",
                           files={"image": ("roi.png", chest_png(), "image/png")})
    assert response.status_code == 200


def test_gate_is_skipped_without_outline_model(detector):
    """윤곽 모델이 없으면 거르지 않는다(판단 못 함 = None)."""
    assert detector.looks_like_chest(np.zeros((SIZE, SIZE, 3), dtype=np.uint8), min_lung=0.5) is None

def test_ratio_model_measures_heart_over_chest_width():
    """심흉비 = 심장 폭 ÷ 양폐 바깥 끝 사이 폭. 점수는 두 값의 기준 백분위 평균."""
    model = _ratio_model(96)
    ctr, heart = model.measure(np.zeros((SIZE, SIZE, 3), dtype=np.uint8))
    assert ctr == pytest.approx(96 / 160) and len(heart) == 4
    assert model.score(0.9, 0.60) == 1.0 and model.score(0.0, 0.30) == 0.0
    assert model.score(0.0, None) == pytest.approx((0 + 3 / 6) / 2)       # 못 재면 ctr_fill(0.5)


def test_cardiomegaly_is_judged_with_heart_ratio():
    """윤곽 모델이 있으면 심비대는 박스 점수 + 심흉비로 판정하고, 화면에는 심장 윤곽을 칠한다. 다른 소견은 그대로."""
    cardio = thorax.FindingModel("cardio", {"class_names": {"0": "cardiomegaly"}, "confidence_threshold": 0.35},
                                 FakePredictor([((60, 100, 140, 140), 0.3, 0)]))
    opacity = fake_models(opacity_rows=[((20, 20, 80, 80), 0.42, 0)])[0]
    big = thorax.ThoraxDetector()
    big.use_models([opacity, cardio], ratio_model=_ratio_model(96))         # 심흉비 0.6
    assert cardio.confidence == 0.001                                        # 낮은 박스 점수도 받는다
    img = np.zeros((SIZE, SIZE, 3), dtype=np.uint8)
    dets = big.detect(img)
    heart = [d for d in dets if d.finding == "cardiomegaly"]
    assert len(heart) == 1 and heart[0].polygon is not None                 # 박스 0.3 이지만 심장이 커서 심비대
    assert heart[0].box == (52.0, 110.0, 148.0, 160.0)
    assert any(d.finding == "airspace_opacity" for d in dets)
    _, per_class = thorax.Localization.locate_abnormality(dets, img)
    assert per_class["cardiomegaly"]["shape"]                                # 넓히지 않고 심장 윤곽 그대로
    small = thorax.ThoraxDetector()
    small.use_models([fake_models()[0], thorax.FindingModel(
        "cardio", {"class_names": {"0": "cardiomegaly"}, "confidence_threshold": 0.35},
        FakePredictor([((60, 100, 140, 140), 0.3, 0)]))], ratio_model=_ratio_model(64))   # 심흉비 0.4
    assert not [d for d in small.detect(img) if d.finding == "cardiomegaly"]


def test_opacity_is_painted_where_boxes_overlap_not_wrapped():
    """폐음영은 감싸 합치지 않고 겹쳐 칠한다. 박스가 겹친 가운데만 남아 감싼 박스보다 작다."""
    img = np.zeros((SIZE, SIZE, 3), dtype=np.uint8)
    dets = [thorax.Detection("airspace_opacity", 0.27, (10, 40, 60, 120)),
            thorax.Detection("airspace_opacity", 0.19, (20, 50, 70, 130)),
            thorax.Detection("airspace_opacity", 0.05, (130, 90, 180, 140))]  # 약하고 떨어진 박스: 가장 진한 곳의 절반 미만
    mask, per_class = thorax.Localization.locate_abnormality(dets, img)
    info = per_class["airspace_opacity"]
    assert info["heat"] and len(info["boxes"]) == 1
    (x1, y1, x2, y2), conf = info["boxes"][0]
    assert conf == 0.27
    assert 10 <= x1 and 40 <= y1 and x2 <= 70 and y2 <= 130   # 감싼 박스 (10, 40, 70, 130) 안
    assert mask.sum() < (70 - 10) * (130 - 40)                 # 감싼 박스보다 작다
    assert mask[85, 40]                                        # 두 박스가 겹친 가운데
    assert not mask[128, 12] and not mask[115, 175]            # 감싼 모서리, 약한 박스 자리
    out = thorax.Localization.build_overlay_image(img, per_class)
    assert out.shape == (SIZE, SIZE, 3) and out.any()          # 네모 대신 윤곽선을 그린다


def test_small_boxes_are_dropped_by_minimum_area_ratio():
    """v2.3 설정처럼 minimum_area_ratio 가 있으면 이미지 면적 대비 작은 박스를 버린다."""
    model = thorax.FindingModel(
        "effusion", {"class_names": {"0": "Pleural effusion"}, "confidence_threshold": 0.1,
                     "minimum_area_ratio": 0.003},
        FakePredictor([((0, 0, 10, 10), 0.9, 0),        # 100px / 40000 = 0.0025 → 버림
                       ((0, 0, 20, 20), 0.2, 0)]))      # 400px / 40000 = 0.01 → 남김
    detections = model.detect(np.zeros((SIZE, SIZE, 3), dtype=np.uint8))
    assert [d.confidence for d in detections] == [0.2]


def test_scores_are_best_box_confidence_per_finding():
    service = thorax.ThoraxDetector()
    service.use_models(fake_models(opacity_rows=[((0, 0, 10, 10), 0.2, 0), ((5, 5, 20, 20), 0.6, 0)]))
    detections = service.detect(np.zeros((SIZE, SIZE, 3), dtype=np.uint8))
    assert service.scores(detections).tolist() == pytest.approx([0.6, 0.0])


def test_top_finding_is_the_one_furthest_above_its_threshold():
    """1순위는 점수 그대로가 아니라 기준값의 몇 배인지로 고른다 (소견마다 점수 눈금이 다르다)."""
    service = thorax.ThoraxDetector()
    service.use_models(fake_models())                        # 기준값: 폐음영 0.05, 흉막삼출 0.06
    assert service.thresholds().tolist() == pytest.approx([0.05, 0.06])
    assert service.ranking([0.40, 0.45]) == [0, 1]           # 폐음영 8배 > 흉막삼출 7.5배 (점수는 흉막삼출이 큼)
    assert service.ranking([0.0, 0.10]) == [1, 0]
    cardio = thorax.FindingModel("cardio", {"class_names": {"0": "cardiomegaly"}, "confidence_threshold": 0.35},
                                 FakePredictor([]))
    with_ratio = thorax.ThoraxDetector()
    with_ratio.use_models([fake_models()[0], cardio], ratio_model=_ratio_model(96))   # 심비대 기준 = 합친 점수 0.6
    assert cardio.threshold == 0.35 and cardio.confidence == 0.001                     # 탐지 하한만 낮추고 기준값은 그대로
    assert with_ratio.thresholds().tolist() == pytest.approx([0.05, 0.6])
    assert with_ratio.ranking([0.10, 0.65]) == [0, 1]       # 폐음영 2배 > 심비대 1.08배


def test_without_model_settings_api_answers_503(client, monkeypatch):
    monkeypatch.setattr(thorax_config, "PACKAGES", [])
    monkeypatch.setattr(thorax, "detector_service", thorax.ThoraxDetector())
    response = client.post("/api/v1/thorax/analyze/screen-roi",
                           files={"image": ("roi.png", chest_png(), "image/png")})
    assert response.status_code == 503
    assert "THORAX_PACKAGES" in response.json()["detail"]
    health = client.get("/api/v1/thorax/health").json()
    assert health["models_loaded"] is False
    assert "THORAX_PACKAGES" in health["models_error"]


def test_health_reports_loaded_when_detector_is_ready(client, detector):
    """분석이 점수를 낼 수 있는 상태면 health 의 models_loaded 도 true 다."""
    health = client.get("/api/v1/thorax/health").json()
    assert health["status"] == "ok"
    assert health["models_loaded"] is True


def test_analyze_returns_same_format_as_brain(client, detector):
    response = client.post("/api/v1/thorax/analyze/screen-roi",
                           files={"image": ("roi.png", chest_png(), "image/png")})
    assert response.status_code == 200
    body = response.json()
    cls = body["classification"]
    assert cls["task"] == "thorax"
    assert [f["label"] for f in cls["findings"]] == ["airspace_opacity", "pleural_effusion"]
    assert cls["top_label_ko"] == "폐음영" and cls["confidence"] == pytest.approx(0.42)
    assert body["germinoma"] is None
    assert body["overlay_png_base64"]
    # 화면 왼쪽 위 = 환자 우측 상부, 오른쪽 아래 = 환자 좌측 하부
    assert body["overlay_summary"] == "폐음영(참고): 상부-환자 우측 0.42; 흉막삼출: 하부-환자 좌측 0.31"
    assert body["disclaimer"] == constants.DISCLAIMER


def test_no_boxes_means_no_highlight(client, monkeypatch):
    service = thorax.ThoraxDetector()
    service.use_models(fake_models())
    monkeypatch.setattr(thorax, "detector_service", service)
    body = client.post("/api/v1/thorax/analyze/screen-roi",
                       files={"image": ("roi.png", chest_png(), "image/png")}).json()
    assert body["overlay_summary"] == "강조된 이상 부위 없음"
    assert all(f["score"] == 0 for f in body["classification"]["findings"])


def test_paint_order_keeps_only_clear_findings():
    """1순위는 기준값 이상이면, 2순위부터는 기준값의 more_ratio 배 이상일 때만, 최대 limit 개 칠한다."""
    service = thorax.ThoraxDetector()
    service.use_models(fake_models())                        # 기준값: 폐음영 0.05, 흉막삼출 0.06
    assert service.paint_order([0.40, 0.45], more_ratio=2.0, limit=2) == [0, 1]
    assert service.paint_order([0.40, 0.45], more_ratio=2.0, limit=1) == [0]     # 폐음영 8배 > 흉막삼출 7.5배
    assert service.paint_order([0.06, 0.0], more_ratio=2.0, limit=2) == [0]      # 1순위는 기준값만 넘으면 칠함
    assert service.paint_order([0.40, 0.10], more_ratio=2.0, limit=2) == [0]     # 2순위 1.7배는 약해서 안 칠함
    assert service.paint_order([0.04, 0.0], more_ratio=2.0, limit=2) == []       # 기준값 미만
    assert service.paint_order([0.0, 0.0], more_ratio=2.0, limit=2) == []


def test_weak_finding_is_text_only(client, monkeypatch):
    """기준값을 막 넘은 약한 소견은 그림에 칠하지 않고 weak_findings·요약 글로만 알린다."""
    service = thorax.ThoraxDetector()
    service.use_models(fake_models(
        opacity_rows=[((20, 20, 80, 80), 0.42, 0)],
        effusion_rows=[((120, 130, 190, 190), 0.07, 0)],    # 기준값 0.06 의 1.17배
    ))
    monkeypatch.setattr(thorax, "detector_service", service)
    body = client.post("/api/v1/thorax/analyze/screen-roi",
                       files={"image": ("roi.png", chest_png(), "image/png")}).json()
    assert body["overlay_summary"] == "폐음영(참고): 상부-환자 우측 0.42; 약하게 보임(칠하지 않음): 흉막삼출 0.07"
    assert [(f["label_ko"], f["score"]) for f in body["weak_findings"]] == [("흉막삼출", pytest.approx(0.07))]
    # 점수 목록은 그대로 다 준다(칠하기만 줄인다)
    assert [f["label"] for f in body["classification"]["findings"]] == ["airspace_opacity", "pleural_effusion"]
    assert body["disclaimer"] == constants.DISCLAIMER


def test_paint_at_most_paint_max_findings(client, detector, monkeypatch):
    monkeypatch.setattr(constants, "PAINT_MAX", 1)
    body = client.post("/api/v1/thorax/analyze/screen-roi",
                       files={"image": ("roi.png", chest_png(), "image/png")}).json()
    assert body["overlay_summary"] == "폐음영(참고): 상부-환자 우측 0.42; 약하게 보임(칠하지 않음): 흉막삼출 0.31"
    assert [f["label"] for f in body["weak_findings"]] == ["pleural_effusion"]


def test_top_finding_is_painted_even_if_weak(client, monkeypatch):
    """1순위는 기준값만 넘으면 칠한다(아무것도 안 칠하는 사진이 늘지 않게)."""
    service = thorax.ThoraxDetector()
    service.use_models(fake_models(opacity_rows=[((20, 20, 80, 80), 0.06, 0)]))
    monkeypatch.setattr(thorax, "detector_service", service)
    body = client.post("/api/v1/thorax/analyze/screen-roi",
                       files={"image": ("roi.png", chest_png(), "image/png")}).json()
    assert body["overlay_summary"] == "폐음영(참고): 상부-환자 우측 0.06"
    assert body["weak_findings"] == []


def test_reference_finding_is_outline_only(client, detector):
    """참고 소견(폐음영)은 색을 칠하지 않고 테두리만, 다른 소견은 지금처럼 색칠한다."""
    import base64
    body = client.post("/api/v1/thorax/analyze/screen-roi",
                       files={"image": ("roi.png", chest_png(), "image/png")}).json()
    overlay = np.asarray(Image.open(io.BytesIO(base64.b64decode(body["overlay_png_base64"]))).convert("RGB")).astype(int)
    r, g, b = overlay[50, 50]                     # 폐음영 박스 가운데: 칠하지 않아 회색 그대로
    assert r == g == b
    r, g, b = overlay[160, 155]                   # 흉막삼출 박스 가운데: 파란색으로 칠함
    assert b > r
    assert body["overlay_summary"].startswith("폐음영(참고): ")
    assert "흉막삼출: " in body["overlay_summary"]


def test_too_large_image_is_rejected(client, detector, monkeypatch):
    monkeypatch.setattr(thorax_config, "MAX_UPLOAD_BYTES", 100)
    response = client.post("/api/v1/thorax/analyze/screen-roi",
                           files={"image": ("roi.png", chest_png(), "image/png")})
    assert response.status_code == 413


def grade(**kwargs):
    return roiGradeServices.grade_image_roi(chest_png(), "roi.png", roi_type="box",
                                            st_part="2", st_modal="1", normalized=False, **kwargs)


def box(x, y, w, h):
    return {"roi_type": "box", "x": x, "y": y, "width": w, "height": h}


def test_all_regions_found_with_several_rois_is_correct(detector):
    result = grade(rois=[box(20, 20, 60, 60), box(120, 130, 70, 60)])
    assert result["result"] == "정답"
    assert result["found_count"] == 2 and result["too_wide"] is False


def test_roi_between_two_regions_is_wrong(detector):
    """예전에는 두 부위 중심을 합쳐 가운데가 '가깝다'고 부분정답이 됐다."""
    result = grade(rois=[box(85, 85, 30, 30)])
    assert result["result"] == "오답"
    assert result["found_count"] == 0


def test_one_huge_box_over_everything_is_partial(detector):
    """다 덮어도 그린 영역 대부분이 정상이면 '너무 넓게 그림'으로 부분정답."""
    result = grade(rois=[box(0, 0, 200, 200)])
    assert result["found_count"] == 2
    assert result["too_wide"] is True
    assert result["result"] == "부분정답"


def test_answer_boxes_replace_ai_as_grading_target(detector):
    """데이터셋 정답 박스가 있으면 AI 박스 대신 그걸로 채점한다. AI 결과는 참고로만 남는다."""
    answer = [{"x": 0.0, "y": 0.6, "width": 0.3, "height": 0.3, "finding": "기흉"}]   # 왼쪽 아래, AI 박스와 다른 곳
    on_answer = grade(x=0, y=120, width=60, height=60, answer_boxes=answer)
    assert on_answer["result"] == "정답"
    assert on_answer["target_source"] == "dataset"
    assert on_answer["targets"][0]["findings"] == ["기흉"] and on_answer["targets"][0]["confidence"] is None
    assert on_answer["abnormality_bbox"]["y_px"] == 120
    assert on_answer["overlay_summary"].startswith("AI 참고")
    # AI 가 찾은 부위는 채점엔 안 쓰고 참고로만 돌려준다(0~1 비율 좌표)
    ai = on_answer["ai_targets"]
    assert [t["findings"] for t in ai] == [["폐음영"], ["흉막삼출"]]      # 신뢰도 높은 순
    assert ai[0]["confidence"] == pytest.approx(0.42)
    assert all(0 <= ai[0][k] <= 1 for k in ("x", "y", "width", "height")) and "box" not in ai[0]
    assert "정답 부위의 100%" in on_answer["metrics_text"]      # 같은 자리에 그렸으니 100%
    on_ai_box = grade(x=20, y=20, width=60, height=60, answer_boxes=answer)   # AI 폐음영 자리
    assert on_ai_box["result"] == "오답"


def test_roi_on_co_existing_finding_is_not_counted_as_wrong(detector):
    """같이 있는 소견 자리(AI 폐음영 자리)에 그린 ROI 는 '정답이 아닌 곳'으로 세지 않고, 찾았다고 알려 준다."""
    answer = [{"x": 0.0, "y": 0.6, "width": 0.3, "height": 0.3, "finding": "기흉"}]
    also = {"findings": ["폐음영"], "boxes": []}                      # NIH 문제처럼 박스 없음 → AI 폐음영 영역을 쓴다
    result = grade(rois=[box(0, 120, 60, 60), box(20, 20, 60, 60)], answer_boxes=answer, answer_also=also)
    assert result["result"] == "정답"                                  # 판정은 대표 소견(기흉)만
    assert result["also_findings"] == ["폐음영"] and result["also_targets"][0]["found"] is True
    assert not any("정답이 아닌 곳" in t for t in result["feedback"])
    assert any("폐음영도 있어요" in t for t in result["feedback"])
    plain = grade(rois=[box(0, 120, 60, 60), box(20, 20, 60, 60)], answer_boxes=answer)
    assert any("정답이 아닌 곳" in t for t in plain["feedback"])        # 같이 있는 소견을 모르면 예전처럼


def test_without_answer_boxes_ai_is_the_target(detector):
    result = grade(x=20, y=20, width=60, height=60)
    assert result["target_source"] == "ai"
    assert result["targets"][0]["confidence"] == pytest.approx(0.42)
    assert result["ai_targets"] == []     # AI 가 기준이면 따로 참고로 덧그릴 게 없다
    text = result["metrics_text"]    # 기준이 AI 면 "정답 부위"라고 쓰지 않는다
    assert "AI가 찾은 부위" in text and "정답 부위" not in text
    # 내 박스는 AI 폐음영 자리에 있다(AI 박스가 둘이라 덮은 비율은 100%보다 작다).
    # 폐음영은 겹쳐 칠해 모서리가 둥글어서, 박스 모양 그대로 그려도 100%가 아니라 95% 이상이다
    import re
    assert int(re.search(r"내 영역 중 (\d+)%", text).group(1)) >= 95


def test_metrics_text_only_states_numbers():
    """맞은 정도는 숫자로만 말하고, 비교할 수 없거나 값이 이상하면 문장을 내지 않는다."""
    f = roiGradeServices._metrics_text
    assert f(0.42, 0.3, "dataset", True) == "내 영역이 정답 부위의 42%를 덮었고, 내 영역 중 30%가 정답 부위 안에 있어요."
    assert "AI가 찾은 부위" in f(0.5, 0.5, "ai", True) and "정답 부위" not in f(0.5, 0.5, "ai", True)
    assert f(0.5, 0.5, "ai", False) == ""                 # 안 그렸거나 기준 부위가 없음
    assert f(1.2, 0.5, "ai", True) == "" and f(None, 0.5, "ai", True) == ""


def test_overlapping_findings_count_as_one_region(monkeypatch):
    """같은 자리의 폐음영·흉막삼출은 학습자에게 한 곳이다."""
    service = thorax.ThoraxDetector()
    service.use_models(fake_models(opacity_rows=[((20, 20, 80, 80), 0.4, 0)],
                                   effusion_rows=[((50, 50, 100, 100), 0.3, 0)]))
    monkeypatch.setattr(thorax, "detector_service", service)
    result = grade(x=20, y=20, width=80, height=80)
    assert result["target_count"] == 1
    assert result["targets"][0]["findings"] == ["폐음영", "흉막삼출"]
    assert result["result"] == "정답"


@pytest.mark.parametrize("raw,word", [
    ("not json", "JSON"),
    ("[]", "하나 이상"),
    ('[{"roi_type": "box", "x": 0.1}]', "box"),
    ('[{"roi_type": "star", "x": 0.1}]', "box"),
    (json.dumps([box(0, 0, 0.1, 0.1)] * 11), "최대 10개"),
])
def test_bad_rois_are_rejected(raw, word):
    from schemas.roiGradeSchemas import parse_rois
    with pytest.raises(ValueError, match=word):
        parse_rois(raw)


def test_rois_parse_box_and_circle():
    from schemas.roiGradeSchemas import parse_rois
    assert parse_rois(None) is None and parse_rois("  ") is None
    circle = {"roi_type": "circle", "cx": 0.5, "cy": 0.5, "radius": 0.1}
    rois = parse_rois(json.dumps([box(0.1, 0.2, 0.3, 0.4), circle]))
    assert [r["roi_type"] for r in rois] == ["box", "circle"]


def test_one_of_two_regions_is_partial(detector):
    """의심 부위가 2곳(왼쪽 위 폐음영, 오른쪽 아래 흉막삼출)인데 한 곳만 그리면 부분정답."""
    result = grade(x=20, y=20, width=60, height=60)  # 폐음영 박스와 같은 자리
    assert result["result"] == "부분정답"
    assert (result["found_count"], result["target_count"]) == (1, 2)
    assert [t["found"] for t in result["targets"]] == [True, False]   # 신뢰도 순 (0.42, 0.31)
    assert result["targets"][0]["findings"] == ["폐음영"]
    assert result["classification"]["task"] == "thorax"
    assert result["germinoma"] is None
    assert result["abnormality_bbox"]["x_px"] == 20
    assert result["_review_png"].startswith(b"\x89PNG")


def test_roi_far_from_boxes_is_wrong(detector):
    result = grade(x=150, y=10, width=30, height=30)  # 박스 없는 오른쪽 위
    assert result["result"] == "오답"


def test_roi_when_model_finds_nothing_is_wrong(monkeypatch):
    service = thorax.ThoraxDetector()
    service.use_models(fake_models())
    monkeypatch.setattr(thorax, "detector_service", service)
    result = grade(x=20, y=20, width=60, height=60)
    assert result["has_abnormality"] is False
    assert result["result"] == "오답"


def test_roi_grade_rejects_chest_ct():
    with pytest.raises(ValueError, match="X-ray"):
        roiGradeServices.grade_image_roi(chest_png(), "roi.png", roi_type="box",
                                         x=0, y=0, width=1, height=1, st_part="2", st_modal="2")


def test_roi_grade_other_parts_still_use_brain(monkeypatch):
    try:  # 뇌 CT 패키지는 torch·albumentations 가 있어야 불러올 수 있다
        import_module("class.brain")
    except Exception:
        pytest.skip("뇌 CT 분석 의존성이 없는 환경")

    def brain_called():
        raise RuntimeError("brain path")

    monkeypatch.setattr(roiGradeServices, "load_brain", brain_called)
    for part in (None, "1"):
        with pytest.raises(RuntimeError, match="brain path"):
            roiGradeServices.grade_image_roi(chest_png(), "roi.png", roi_type="box",
                                             x=0, y=0, width=1, height=1, st_part=part)


def test_grade_target_prefers_study_row_then_form():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    StudyModel.__table__.create(engine)
    with Session(engine) as db:
        db.add(StudyModel(idx=1, st_part="2", st_modal="1", st_image="/a.png", st_disease="기흉"))
        db.commit()
        resolve = learningServices.resolve_roi_grade_target
        assert resolve(db, study_idx=1, st_part="brain", st_modal="ct") == ("2", "1")
        assert resolve(db, study_idx=None, st_part="chest", st_modal="xray") == ("2", "1")
        assert resolve(db, study_idx=None) == (None, None)
        # 모르는 값은 None → 예전처럼 뇌 CT 채점
        assert resolve(db, study_idx=None, st_part="other", st_modal="pet") == (None, None)
    engine.dispose()


REAL_DIR = os.environ.get("THORAX_TEST_LOCAL_DIR", "")


@pytest.mark.skipif(not REAL_DIR, reason="THORAX_TEST_LOCAL_DIR 이 없으면 실제 모델 테스트를 건너뛴다")
def test_real_packages_load_and_run(monkeypatch):
    pytest.importorskip("ultralytics")
    # inference_config.json 이 있는 폴더만 패키지로 본다 (zip 을 풀면 한 단계 더 들어갈 수 있다)
    packages = sorted(p.name for p in Path(REAL_DIR).iterdir()
                      if (p / "inference_config.json").is_file() or (p / p.name / "inference_config.json").is_file())
    monkeypatch.setattr(thorax_config, "LOCAL_DIR", REAL_DIR)
    monkeypatch.setattr(thorax_config, "PACKAGES", packages)
    service = thorax.ThoraxDetector()
    service.load()
    assert len(service.models) == len(packages)
    # 설정 파일의 이름을 썼는지 (흉막삼출 모델 안 이름은 'item')
    assert "item" not in service.classes
    img = thorax.Preprocess.load_image_uint8_from_bytes(chest_png(512), "roi.png")
    detections = service.detect(img)
    assert all(d.finding in service.classes for d in detections)
    for model in service.models:
        settings = json.loads((service._package_dir(model.name) / "inference_config.json").read_text(encoding="utf-8"))
        assert model.confidence == pytest.approx(settings["confidence_threshold"])


def test_learning_note_for_chest_answer():
    note = thorax.learning_note("흉막삼출")
    assert note["code"] == "pleural_effusion" and note["name"] == "흉막삼출"
    assert note["kind"] == "finding" and note["appearance"] and note["related"] and note["confirm"] and note["references"]
    assert note["locations"] == []   # 의심 부위를 안 주면 위치는 비어 있다
    # 흉막삼출이 들어간 조합만 나온다
    assert any("심부전" in text for text in note["combinations"])
    assert all("기흉" not in text or "수기흉" in text for text in note["combinations"])
    assert "진단이 아니" in note["disclaimer"]
    assert thorax.learning_note("Pleural effusion")["code"] == "pleural_effusion"


def test_learning_note_next_steps_have_guideline_source():
    # 이렇게 보이면: 지침·용어집으로 확인한 줄만, 줄마다 출처가 있다
    for name in ("흉막삼출", "폐음영", "기흉", "심비대"):
        for step in thorax.learning_note(name)["next_steps"]:
            assert step["sign"] and step["suspect"] and step["next"]
            assert step["evidence"] == "guideline" and step["source"]["url"].startswith("https://")
    assert len(thorax.learning_note("흉막삼출")["next_steps"]) == 3
    assert len(thorax.learning_note("심비대")["next_steps"]) == 2   # AHA/ACC/HFSA 2022 원문 요약부로 확인


def test_confirm_keeps_only_tests_not_in_next_steps():
    """그 밖의 검사(confirm)는 화면에서 다음 단계 아래에 붙는다. 다음 단계에 이미 나온 검사는 되풀이하지 않는다."""
    kept = {"흉막삼출": ("흉부 CT", "심초음파"), "폐음영": ("흉부 CT",), "기흉": ("CT", "긴장성 기흉"), "심비대": ("심전도",)}
    for name, words in kept.items():
        note = thorax.learning_note(name)
        steps = " ".join(step["sign"] + step["suspect"] + step["next"] for step in note["next_steps"])
        assert len(note["confirm"]) == len(words), name
        for line, word in zip(note["confirm"], words):
            assert word in line and word not in steps, (name, line)
        for word in ("BNP", "객담", "추적", "흉수천자로", "흉부 초음파"):   # 다음 단계로 옮겨 간 검사
            assert all(word not in line for line in note["confirm"]), (name, word)


def test_cardiomegaly_reading_points_have_sources_and_do_not_repeat_view_lines():
    """심비대 판독 포인트: 심흉비 기준은 교과서(Clinical Methods 3판, StatPearls), 폐울혈은 AHA 2022 와 교과서로
    원문 위치와 함께 단다. AP/PA 문장(case_lines)과 판독 시 주의점에는 같은 기준을 되풀이하지 않는다."""
    rf = import_module("class.thorax.report_format")
    note = thorax.learning_note("심비대", view="PA")
    assert len(note["appearance"]) == len(note["appearance_sources"]) == 2
    assert "절반" in note["appearance"][0] and "심흉비" in note["appearance"][0]
    labels = [[src["label"].split(" ")[0] for src in line] for line in note["appearance_sources"]]
    assert labels == [["Clinical", "StatPearls"], ["AHA/ACC/HFSA", "Clinical"]]
    assert all(src["where"] and src["citation"] and src["url"].startswith("https://")
               for line in note["appearance_sources"] for src in line)
    assert note["appearance_extra"] == []
    assert rf.VIEW_POINTS["cardiomegaly"]["PA"] in note["case_lines"]
    assert all("절반" not in line for line in note["case_lines"] + note["pitfall_lines"])


def test_learning_note_unknown_or_brain_is_none():
    assert thorax.learning_note(None) is None
    assert thorax.learning_note("폐결절") is None
    from services import learningNoteServices

    assert learningNoteServices.get_learning_note("1", "흉막삼출") is None
    note = learningNoteServices.get_learning_note("2", "기흉")
    assert note["code"] == "pneumothorax" and note["source"] == "static"


def test_learning_note_prefers_rag_and_fills_missing_keys(monkeypatch):
    from services import learningNoteServices

    # 의학용어 사전(RAG)이 연결되면 그쪽이 먼저다. 빠진 키는 빈 값으로 채운다
    monkeypatch.setattr(learningNoteServices, "_from_rag",
                        lambda part, disease, case: {"name": disease, "summary": "RAG 설명"})
    note = learningNoteServices.get_learning_note("1", "경막하출혈")
    assert note["source"] == "rag" and note["summary"] == "RAG 설명"
    assert note["related"] == [] and note["pitfall"] == "" and note["references"] == [] and note["next_steps"] == []
    assert note["kind"] == "disease" and note["appearance"] == [] and note["locations"] == []   # 뇌 문제의 정답은 병명


def test_learning_note_fills_location_from_targets():
    from services import learningNoteServices

    # 채점 응답의 의심 부위(0~1 비율). 화면 왼쪽 아래 = 환자 우측 하부, 같은 자리 두 개는 한 번만
    targets = [{"x": 0.1, "y": 0.7, "width": 0.2, "height": 0.2},
               {"x": 0.12, "y": 0.72, "width": 0.1, "height": 0.1},
               {"x": 0.7, "y": 0.1, "width": 0.2, "height": 0.15}]
    note = learningNoteServices.get_learning_note("2", "흉막삼출", targets)
    assert note["kind"] == "finding" and note["source"] == "static"
    assert note["locations"] == ["하부-환자 우측", "상부-환자 좌측"]


def test_case_summary_describes_this_image_from_targets():
    rf = import_module("class.thorax.report_format")
    one = rf.case_summary("흉막삼출", [{"x": 0.1, "y": 0.7, "width": 0.2, "height": 0.2}])
    assert one == "하부 환자 우측(중간 범위)에 1곳 있다. 한쪽에만 있다."
    both = rf.case_summary("흉막삼출", [{"x": 0.1, "y": 0.7, "width": 0.2, "height": 0.2},
                                    {"x": 0.7, "y": 0.7, "width": 0.1, "height": 0.1}])
    assert "2곳 있다" in both and both.endswith("양쪽에 있다.")
    assert rf.case_summary("기흉", []) == ""
    note = thorax.learning_note("흉막삼출", [{"x": 0.1, "y": 0.7, "width": 0.2, "height": 0.2}])
    assert note["case_lines"] == [one] and note["case_summary"] == one


AI_LIKE = ("—", "→", " · ", "'")


def _screen_lines(note):
    lines = note["appearance"] + note["appearance_extra"] + note["related"] + note["confirm"] + note["pitfall"]
    for step in note["next_steps"]:
        lines += [step["sign"], step["suspect"], step["next"]]
    return lines + [note["summary"]]


def test_screen_text_is_short_and_one_tone():
    """화면 글: 짧은 항목. 해설은 "~다.", 학습자에게 하는 안내(맨 아래 안내)는 "~요.". 화살표·대시·가운뎃점·작은따옴표를 쓰지 않는다."""
    rf = import_module("class.thorax.report_format")
    assert rf.NOTE_DISCLAIMER.endswith("요.")
    extra = [rf.CONFIRM_NOTE] + [line for _, sign, suspect, _ in rf.COMBINATIONS for line in (sign, suspect)]
    extra += [t for views in rf.VIEW_POINTS.values() for t in views.values()]
    extra += [rule[0] for rules in rf.SIDE_POINTS.values() for rule in rules.values()]
    for code, note in rf.NOTES.items():
        assert isinstance(note["pitfall"], list) and note["pitfall"]
        for line in _screen_lines(note) + extra:
            assert len(line) <= 80, line
            assert line.endswith("다."), line
            assert not any(mark in line for mark in AI_LIKE), line
    full = thorax.learning_note("심비대", [{"x": 0.35, "y": 0.45, "width": 0.3, "height": 0.3}],
                                view="AP", target_source="dataset")
    assert full["pitfall_lines"] == rf.NOTES["cardiomegaly"]["pitfall"]
    assert full["pitfall"] == " ".join(full["pitfall_lines"])
    assert len(full["case_lines"]) == 2 and full["case_lines"][0].endswith("가운데에 있다.")


RIGHT_LOW = {"x": 0.1, "y": 0.7, "width": 0.2, "height": 0.2}
LEFT_LOW = {"x": 0.7, "y": 0.7, "width": 0.1, "height": 0.1}


def test_case_points_pick_sentences_for_this_image():
    """B안: 정답 박스의 한쪽/양쪽과 AP/PA 로 문장을 고르고, 해당 줄을 앞으로 올린다."""
    one = thorax.learning_note("흉막삼출", [RIGHT_LOW], target_source="dataset")
    assert any(line.startswith("한쪽에만 있으면 감염이나 악성 종양") for line in one["case_lines"])
    assert one["next_steps"][0]["sign"] == "한쪽에만 있다."

    both = thorax.learning_note("흉막삼출", [RIGHT_LOW, LEFT_LOW], target_source="dataset")
    assert any(line.startswith("양쪽에 있으면 심부전") for line in both["case_lines"])
    assert both["related"][0].startswith("심부전")

    ap = thorax.learning_note("심비대", [], view="AP", target_source="dataset")
    pa = thorax.learning_note("심비대", [], view="PA", target_source="dataset")
    assert ap["case_lines"][0].startswith("AP 사진이라") and pa["case_lines"][0].startswith("PA 사진이라")
    assert ap["case_summary"] != pa["case_summary"]


def test_case_points_skip_side_when_graded_by_ai():
    """AI 박스 채점이면 위치가 틀릴 수 있어 좌우 문장을 쓰지 않는다. 촬영 방향 문장은 쓴다."""
    note = thorax.learning_note("흉막삼출", [RIGHT_LOW, LEFT_LOW], view="AP", target_source="ai")
    assert not any("심부전" in line for line in note["case_lines"])
    assert any(line.startswith("AP 사진이라") for line in note["case_lines"])
    plain = thorax.learning_note("흉막삼출", [RIGHT_LOW])          # 조건이 없으면 위치 줄만
    assert plain["case_summary"] == import_module("class.thorax.report_format").case_summary("흉막삼출", [RIGHT_LOW])
    assert plain["related"] == import_module("class.thorax.report_format").NOTES["pleural_effusion"]["related"]


def test_case_points_do_not_add_new_medical_lines():
    """고른 문장이 가리키는 줄(관련 질환·다음 단계)은 NOTES 에 실제로 있어야 한다."""
    rf = import_module("class.thorax.report_format")
    for code, rules in rf.SIDE_POINTS.items():
        for _, related_first, step_first in rules.values():
            if related_first:
                assert any(line.startswith(related_first) for line in rf.NOTES[code]["related"])
            if step_first:
                assert any(step["sign"] == step_first for step in rf.NOTES[code]["next_steps"])
    for code in rf.VIEW_POINTS:
        pitfall = " ".join(rf.NOTES[code]["pitfall"])
        assert "AP" in pitfall or "누워서" in pitfall     # 촬영 방향 문장과 같은 내용이 '헷갈리기 쉬운 점'에 있다


def test_sources_show_name_citation_and_place():
    """출처는 짧은 이름·서지·주소를 갖고, 동반 소견 카드는 소견·의심 질환으로 나뉜다."""
    rf = import_module("class.thorax.report_format")
    for src in (rf._BTS_PLEURAL, rf._ATS_IDSA_CAP, rf._AHA_HF, rf._FLEISCHNER):
        assert src["label"] and src["citation"] and src["url"].startswith("https://")
    note = thorax.learning_note("흉막삼출")
    items = note["combination_items"]
    assert all(item["sign"] and item["suspect"] for item in items)
    sourced = [item for item in items if item["source"]]
    assert sourced and all(item["source"]["where"] for item in sourced)
    assert any(item["source"] is None for item in items)          # 원문에서 못 찾은 줄은 출처 없음(지침 확인 전)
    assert all(src[0].get("where") for src in note["appearance_sources"])
    # 단독 소견 카드도 모두 원문 위치가 있다
    for name in ("흉막삼출", "폐음영", "기흉", "심비대"):
        assert all(step["source"].get("where") for step in thorax.learning_note(name)["next_steps"]), name


def test_learning_note_service_passes_view_and_source():
    from services import learningNoteServices

    note = learningNoteServices.get_learning_note("2", "심비대", [], view="AP", target_source="dataset")
    assert note["case_lines"][0].startswith("AP 사진이라") and note["pitfall_lines"]


def test_glossary_definition_reads_two_sentences_but_thorax_keeps_own_summary(tmp_path, monkeypatch):
    from services import learningNoteServices

    csv_path = tmp_path / "glossary.csv"
    csv_path.write_text("en,kr,definition,definition_kr\n"
                        "pleural effusion,흉막삼출,x,흉막강 내에 액체가 존재하는 상태. 질병의 징후이다. 세 번째 문장.\n",
                        encoding="utf-8")
    monkeypatch.setattr(learningNoteServices.settings, "glossary_csv_path", str(csv_path))
    learningNoteServices._glossary.cache_clear()
    # 사전 읽기 자체는 그대로 (RAG 등 다른 해설에서 쓴다)
    assert learningNoteServices.glossary_definition("Pleural effusion") == "흉막강 내에 액체가 존재하는 상태. 질병의 징후이다."
    # 흉부 고정 해설은 사전에 같은 용어가 있어도 자체 정의를 쓴다
    note = learningNoteServices.get_learning_note("2", "흉막삼출")
    assert note["summary_source"] == "static"
    assert note["summary"] == import_module("class.thorax.report_format").NOTES["pleural_effusion"]["summary"]
    # RAG 해설이면 사전 정의로 바꾼다
    monkeypatch.setattr(learningNoteServices, "_from_rag",
                        lambda part, disease, case: {"name": disease, "name_en": "Pleural effusion", "summary": "RAG"})
    assert learningNoteServices.get_learning_note("2", "흉막삼출")["summary_source"] == "glossary"
    learningNoteServices._glossary.cache_clear()


def test_roi_feedback_explains_why():
    W = H = 100

    def m(x1, y1, x2, y2):
        a = np.zeros((H, W), dtype=bool)
        a[y1:y2, x1:x2] = True
        return a

    target = [(10, 60, 40, 90)]   # 화면 왼쪽 아래 = 환자 우측 하부
    fb = roiGradeServices.roi_feedback
    assert "반대쪽 폐" in fb([m(65, 60, 95, 90)], target, W, H, chest=True)[0]
    # 크기만 다르면 위치는 맞았다고 먼저 말하고, 크기는 의사마다 다르다고 덧붙인다
    small = fb([m(15, 65, 25, 75)], target, W, H, chest=True)[0]
    assert small.startswith("위치는 맞았어요") and "의사마다" in small
    assert "더 아래쪽" in fb([m(10, 10, 40, 40)], target, W, H, chest=True)[0]
    # 겹쳐도 최종 판정이 오답이면 "거의 맞았어요"가 아니라 기준에 못 미쳤다고 말한다
    near = [m(10, 50, 40, 70)]
    assert fb(near, target, W, H, chest=True)[0].startswith("거의 맞았어요")
    over = fb(near, target, W, H, chest=True, result="오답")[0]
    assert over.startswith("일부 겹쳤지만") and "더 아래쪽" in over and "거의 맞았" not in over
    assert fb([m(10, 60, 40, 90), m(60, 10, 80, 30)], target, W, H, found=[True], chest=True) == [
        "정답이 아닌 곳에 그린 ROI 가 1개 있어요."]
    assert "너무 넓게" in fb([m(0, 0, 100, 100)], target, W, H, found=[True], too_wide=True)[0]
    assert fb([], target, W, H) == ["ROI 를 그리지 않았습니다."]
    assert fb([m(10, 60, 40, 90)], target, W, H, found=[True]) == []
