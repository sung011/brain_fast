"""
흉부 X-ray 소견 탐지 서비스.

소견마다 박스 탐지 모델 패키지가 하나씩 있다(예: 폐음영, 흉막삼출).
모든 패키지를 차례로 돌려 박스를 모으고, 소견별 점수는 그 소견 박스의 최고 신뢰도로 한다.

패키지 폴더:
    best.pt                 가중치 (Ultralytics YOLO)
    inference_config.json   class_names, image_size, confidence_threshold,
                            nms_iou_threshold, max_detections,
                            minimum_area_ratio(선택: 이미지 면적 대비 이보다 작은 박스는 버린다)
소견 이름은 모델 파일 안의 이름이 아니라 inference_config.json 의 class_names 를 쓴다.
(흉막삼출 모델은 파일 안에 'item' 으로 저장되어 있다.)
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import config
from .constants import CLASSES, finding_code

NOT_CONFIGURED = (
    "흉부 X-ray 모델이 아직 준비되지 않았습니다. "
    ".env 에 THORAX_PACKAGES 와 THORAX_HF_REPO(또는 개발용 THORAX_LOCAL_DIR)를 넣으세요."
)


class ThoraxModelNotReady(RuntimeError):
    """흉부 모델 패키지 위치가 설정되지 않았다."""


@dataclass
class Detection:
    """
    박스 하나. box 는 원본 이미지 픽셀 좌표 (x1, y1, x2, y2).
    모양(segmentation) 모델이면 polygon 에 병변 윤곽 점 [(x, y), ...] 이 들어 있다(원본 픽셀 좌표). 박스 모델은 None.
    """

    finding: str
    confidence: float
    box: tuple[float, float, float, float]
    polygon: list | None = None


class FindingModel:
    """패키지 하나(= 소견 하나 이상)를 감싼 탐지 모델."""

    def __init__(self, name: str, settings: dict, predictor) -> None:
        self.name = name
        self.predictor = predictor
        names = settings.get("class_names") or {}
        # 모델 출력 번호 → 소견 코드
        self.findings = {int(k): finding_code(v) for k, v in names.items()}
        self.image_size = int(settings.get("image_size") or settings.get("input_image_size") or 640)
        self.confidence = float(settings.get("confidence_threshold", 0.25))
        # 화면에 띄우는 기준값. 심흉비 판정 때문에 confidence 를 낮춰도 이 값은 그대로 둔다(1순위 고르기에 씀)
        self.threshold = self.confidence
        self.nms_iou = float(settings.get("nms_iou_threshold", 0.7))
        self.max_det = int(settings.get("max_detections", 100))
        # 학습 노트북의 후처리 규칙과 같은 이름. 없으면 0 (거르지 않음)
        self.min_area_ratio = float(settings.get("minimum_area_ratio") or 0.0)
        # inference_config.json 의 task 가 "segment" 이면 모양 모델(병변 윤곽까지 낸다)
        self.segment = str(settings.get("task") or "").lower() == "segment"

    def detect(self, img_uint8: np.ndarray) -> list[Detection]:
        result = self.predictor.predict(
            img_uint8,
            imgsz=self.image_size,
            conf=self.confidence,
            iou=self.nms_iou,
            max_det=self.max_det,
            verbose=False,
        )[0]
        out: list[Detection] = []
        boxes = result.boxes
        if boxes is None or len(boxes) == 0:
            return out
        image_area = float(img_uint8.shape[0] * img_uint8.shape[1]) or 1.0
        masks = getattr(result, "masks", None) if self.segment else None
        polygons = list(masks.xy) if masks is not None else [None] * len(boxes)
        for xyxy, conf, cls, poly in zip(
            boxes.xyxy.cpu().tolist(), boxes.conf.cpu().tolist(), boxes.cls.cpu().tolist(), polygons
        ):
            code = self.findings.get(int(cls))
            if code is None:
                continue
            x1, y1, x2, y2 = xyxy
            if (x2 - x1) * (y2 - y1) / image_area < self.min_area_ratio:
                continue
            points = [(float(x), float(y)) for x, y in poly] if poly is not None and len(poly) >= 3 else None
            out.append(Detection(code, float(conf), tuple(float(v) for v in xyxy), points))
        return out


class CardiacRatioModel:
    """
    심장·폐 윤곽 모델(심흉비 보조). 소견을 직접 내지 않고 심비대 판정을 돕는다.

    inference_config.json 의 role 이 "cardiomegaly_ratio" 인 패키지다.
    심흉비(CTR) = 심장 폭 ÷ (오른폐 바깥 끝 ~ 왼폐 바깥 끝).
    심비대 점수 = (심비대 박스 모델 점수의 기준 백분위 + 심흉비의 기준 백분위) / 2.
    기준 분포와 기준값은 VinDr 검증 사진으로 정해 cardiomegaly_rule 에 들어 있다(시험 사진으로 정하지 않음).
    """

    def __init__(self, name: str, settings: dict, predictor) -> None:
        self.name = name
        self.predictor = predictor
        self.image_size = int(settings.get("image_size") or settings.get("input_image_size") or 512)
        self.confidence = float(settings.get("confidence_threshold", 0.25))
        names = {int(k): str(v) for k, v in (settings.get("class_names") or {}).items()}
        self.part = {v: k for k, v in names.items()}  # heart / left_lung / right_lung → 출력 번호
        rule = settings.get("cardiomegaly_rule") or {}
        self.threshold = float(rule.get("threshold", 0.5))
        self.ctr_fill = float(rule.get("ctr_fill", 0.5))
        self.detector_min_confidence = float(rule.get("detector_min_confidence", 0.001))
        self.min_thorax_ratio = float(rule.get("min_thorax_width_ratio", 0.4))
        self.ref_det = np.sort(np.asarray(rule.get("reference_detector_scores") or [0.0], dtype=float))
        self.ref_ctr = np.sort(np.asarray(rule.get("reference_ctr") or [0.5], dtype=float))

    def measure(self, img_uint8: np.ndarray) -> tuple[float | None, list | None]:
        """(심흉비, 심장 윤곽 점 목록). 못 재면 (None, 윤곽 또는 None)."""
        result = self.predictor.predict(img_uint8, imgsz=self.image_size, conf=self.confidence, verbose=False)[0]
        boxes, masks = result.boxes, getattr(result, "masks", None)
        if boxes is None or masks is None or len(boxes) == 0:
            return None, None
        best: dict[int, tuple[float, list]] = {}
        for conf, cls, poly in zip(boxes.conf.cpu().tolist(), boxes.cls.cpu().tolist(), masks.xy):
            c = int(cls)
            if len(poly) >= 3 and (c not in best or conf > best[c][0]):
                best[c] = (float(conf), [(float(x), float(y)) for x, y in poly])
        heart = best.get(self.part.get("heart", 0), (0.0, None))[1]
        left = best.get(self.part.get("left_lung", 1), (0.0, None))[1]
        right = best.get(self.part.get("right_lung", 2), (0.0, None))[1]
        if not (heart and left and right):
            return None, heart
        hx = [x for x, _ in heart]
        lx = [x for x, _ in left + right]
        thorax = max(lx) - min(lx)
        if thorax <= self.min_thorax_ratio * img_uint8.shape[1]:
            return None, heart
        return (max(hx) - min(hx)) / thorax, heart

    def lung_confidence(self, img_uint8: np.ndarray) -> float:
        """폐(왼쪽·오른쪽 중 큰 쪽)를 찾은 신뢰도 0~1. 흉부 X-ray 가 아닌 사진을 거를 때 쓴다."""
        result = self.predictor.predict(img_uint8, imgsz=self.image_size, conf=min(self.confidence, 0.05), verbose=False)[0]
        boxes = result.boxes
        if boxes is None or len(boxes) == 0:
            return 0.0
        lungs = {self.part.get("left_lung", 1), self.part.get("right_lung", 2)}
        return max((float(c) for c, k in zip(boxes.conf.cpu().tolist(), boxes.cls.cpu().tolist()) if int(k) in lungs),
                   default=0.0)

    def score(self, detector_score: float, ctr: float | None) -> float:
        """두 점수를 기준 분포의 백분위로 바꿔 평균낸다(0~1)."""
        ctr = self.ctr_fill if ctr is None else ctr
        p_det = np.searchsorted(self.ref_det, detector_score, side="right") / len(self.ref_det)
        p_ctr = np.searchsorted(self.ref_ctr, ctr, side="right") / len(self.ref_ctr)
        return float((p_det + p_ctr) / 2)


def _load_yolo(weights: Path):
    try:
        from ultralytics import YOLO
    except ImportError as exc:
        raise RuntimeError("흉부 모델 실행에 ultralytics 가 필요합니다. pip install ultralytics") from exc
    return YOLO(str(weights))


class ThoraxDetector:
    """흉부 소견 탐지 모델 묶음."""

    task = "thorax"

    def __init__(self) -> None:
        self.models: list[FindingModel] = []
        self.ratio_model: CardiacRatioModel | None = None
        self.ready = False
        self.error: str | None = None

    @property
    def device(self) -> str:
        try:
            import torch

            return "cuda" if torch.cuda.is_available() else "cpu"
        except ImportError:
            return "cpu"

    @property
    def classes(self) -> list[str]:
        """불러온 소견 코드. CLASSES 순서를 따르고, 목록에 없는 소견은 뒤에 붙인다."""
        found: list[str] = []
        for model in self.models:
            for code in model.findings.values():
                if code not in found:
                    found.append(code)
        ordered = [c for c in CLASSES if c in found]
        return ordered + [c for c in found if c not in ordered]

    def _package_dir(self, name: str) -> Path:
        if config.LOCAL_DIR:
            base = Path(config.LOCAL_DIR) / name
            # zip 을 풀면 같은 이름 폴더가 한 번 더 생기는 경우를 받아 준다
            return base / name if (base / name / "inference_config.json").is_file() else base
        from huggingface_hub import snapshot_download

        root = snapshot_download(
            repo_id=config.HF_REPO,
            allow_patterns=[f"{name}/best.pt", f"{name}/inference_config.json"],
            token=config.HF_TOKEN or None,
        )
        return Path(root) / name

    def load(self) -> None:
        if self.ready:
            return
        if not config.model_configured():
            self.error = NOT_CONFIGURED
            raise ThoraxModelNotReady(NOT_CONFIGURED)
        try:
            models = []
            ratio_model = None
            for name in config.PACKAGES:
                folder = self._package_dir(name)
                settings = json.loads((folder / "inference_config.json").read_text(encoding="utf-8"))
                weights = folder / (settings.get("weights") or settings.get("checkpoint_filename") or "best.pt")
                if settings.get("role") == "cardiomegaly_ratio":
                    ratio_model = CardiacRatioModel(name, settings, _load_yolo(weights))
                else:
                    models.append(FindingModel(name, settings, _load_yolo(weights)))
            self.use_models(models, ratio_model=ratio_model)
        except Exception as exc:
            self.ready = False
            self.error = str(exc)
            raise

    def use_models(self, models: list[FindingModel], ratio_model: CardiacRatioModel | None = None) -> None:
        """불러온 모델을 끼운다. 테스트에서는 가짜 predictor 로 만든 FindingModel 을 넣는다."""
        if not models:
            raise ValueError("흉부 모델 패키지가 하나도 없습니다.")
        self.models = list(models)
        self.ratio_model = ratio_model
        if ratio_model is not None:
            # 심흉비와 합치려면 심비대 박스 모델의 낮은 점수도 받아야 한다(판정은 합친 점수로 한다)
            for model in self.models:
                if "cardiomegaly" in model.findings.values():
                    model.confidence = min(model.confidence, ratio_model.detector_min_confidence)
        self.ready = True
        self.error = None

    def looks_like_chest(self, img_uint8: np.ndarray, *, min_lung: float) -> bool | None:
        """
        흉부 X-ray 로 보이면 True, 아니면 False. 심장·폐 윤곽 모델이 없으면 판단하지 않고 None.
        폐를 하나라도 min_lung 이상으로 찾으면 흉부로 본다(화면 공유는 사진 일부만 올 수 있어서).
        """
        if self.ratio_model is None:
            return None
        return self.ratio_model.lung_confidence(img_uint8) >= min_lung

    def detect(self, img_uint8: np.ndarray) -> list[Detection]:
        if not self.ready:
            raise RuntimeError(self.error or "흉부 모델이 로드되지 않았습니다.")
        detections: list[Detection] = []
        for model in self.models:
            detections.extend(model.detect(img_uint8))
        if self.ratio_model is not None:
            detections = self._judge_cardiomegaly(img_uint8, detections)
        return detections

    def _judge_cardiomegaly(self, img_uint8: np.ndarray, detections: list[Detection]) -> list[Detection]:
        """심비대 박스는 빼고, 심흉비와 합친 점수가 기준값 이상일 때만 심장 윤곽으로 하나 넣는다."""
        cardio = [d for d in detections if d.finding == "cardiomegaly"]
        others = [d for d in detections if d.finding != "cardiomegaly"]
        top = max(cardio, key=lambda d: d.confidence, default=None)
        ctr, heart = self.ratio_model.measure(img_uint8)
        score = self.ratio_model.score(top.confidence if top else 0.0, ctr)
        if score < self.ratio_model.threshold:
            return others
        if heart:
            xs = [x for x, _ in heart]
            ys = [y for _, y in heart]
            others.append(Detection("cardiomegaly", score, (min(xs), min(ys), max(xs), max(ys)), heart))
        elif top is not None:
            others.append(Detection("cardiomegaly", score, top.box))
        return others

    def thresholds(self) -> np.ndarray:
        """classes 순서의 소견별 기준값. 심흉비 모델이 있으면 심비대는 합친 점수의 기준값."""
        classes = self.classes
        out = np.ones(len(classes), dtype=np.float32)
        for model in self.models:
            for code in model.findings.values():
                if code in classes:
                    out[classes.index(code)] = model.threshold
        if self.ratio_model is not None and "cardiomegaly" in classes:
            out[classes.index("cardiomegaly")] = self.ratio_model.threshold
        return out

    def ranking(self, probs: np.ndarray) -> list[int]:
        """
        1순위부터 소견 번호(classes 순서) 목록. 점수를 그대로 비교하지 않고 "기준값의 몇 배인가"로 비교한다.
        소견마다 점수 눈금이 달라서다(예: 폐음영 기준 0.05, 심비대 합친 점수 기준 0.70).
        흉부 문제 401장에서 1순위가 정답 소견과 맞는 비율이 49% → 53% 로 올랐다(2026-11-16, 아무 소견도 안 켜진 사진은 틀린 것으로 셈).
        """
        probs = np.asarray(probs, dtype=np.float32)
        strength = probs / np.maximum(self.thresholds(), 1e-6)
        return sorted(range(len(probs)), key=lambda i: (float(strength[i]), float(probs[i])), reverse=True)

    def paint_order(self, probs: np.ndarray, *, more_ratio: float, limit: int) -> list[int]:
        """
        화면 공유 분석에서 칠할 소견 번호(강한 순).
        1순위는 기준값 이상이면 칠하고, 2순위부터는 기준값의 more_ratio 배 이상일 때만, 최대 limit 개.
        기준값을 막 넘은 소견까지 다 칠하면 한 사진에 여러 소견이 겹쳐 떠서 헛표시를 믿게 된다.
        """
        probs = np.asarray(probs, dtype=np.float32)
        strength = probs / np.maximum(self.thresholds(), 1e-6)
        lit = [i for i in self.ranking(probs) if probs[i] > 0 and strength[i] >= 1.0]
        return (lit[:1] + [i for i in lit[1:] if strength[i] >= more_ratio])[:limit]

    def scores(self, detections: list[Detection]) -> np.ndarray:
        """classes 순서의 소견별 점수(그 소견 박스의 최고 신뢰도, 없으면 0)."""
        classes = self.classes
        out = np.zeros(len(classes), dtype=np.float32)
        for det in detections:
            if det.finding in classes:
                i = classes.index(det.finding)
                out[i] = max(out[i], det.confidence)
        return out


# 싱글톤 — thorax 라우터와 ROI 채점에서 공유
detector_service = ThoraxDetector()
