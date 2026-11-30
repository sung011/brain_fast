"""
흉부 X-ray 소견 상수.

- CLASSES: 소견 코드의 표시 순서. 모델은 소견마다 따로 있고(패키지 하나 = 소견 하나),
  실제로 불러온 소견만 결과에 나온다.
- LABELS: 소견 코드별 표시 이름. 언어 코드(ko, en)별로 둔다. 다국어는 여기에 언어를 추가한다.
- ALIASES: 모델 설정 파일의 이름(예: "Pleural effusion", "airspace_opacity")을 소견 코드로 바꾼다.
- CLASS_COLORS: overlay 색 (0~1 RGB)
"""
import re

CLASSES = [
    "airspace_opacity",
    "pleural_effusion",
    "pneumothorax",
    "cardiomegaly",
    "consolidation",
]

DEFAULT_LANG = "ko"

LABELS = {
    "airspace_opacity": {"ko": "폐음영", "en": "Airspace opacity"},
    "pleural_effusion": {"ko": "흉막삼출", "en": "Pleural effusion"},
    "pneumothorax": {"ko": "기흉", "en": "Pneumothorax"},
    "cardiomegaly": {"ko": "심비대", "en": "Cardiomegaly"},
    "consolidation": {"ko": "폐경화", "en": "Consolidation"},
}

# 정규화한 이름(소문자, 공백·하이픈 → _) → 소견 코드
ALIASES = {
    "lung_opacity": "airspace_opacity",
    "opacity": "airspace_opacity",
    "effusion": "pleural_effusion",
    "ptx": "pneumothorax",
}

CLASS_COLORS = {
    "airspace_opacity": (0.2, 1.0, 0.3),
    "pleural_effusion": (0.1, 0.6, 1.0),
    "pneumothorax": (1.0, 0.75, 0.3),
    "cardiomegaly": (1.0, 0.2, 0.9),
    "consolidation": (1.0, 0.15, 0.15),
    # ROI 채점 결과의 의심 부위(소견 구분 없이 한 색). 학습자 화면 범례(#14b8a6)와 맞춘다
    "answer": (0.08, 0.72, 0.65),
    # 데이터셋 정답이 기준일 때 AI 가 찾은 부위는 참고로만 파란 테두리로 그린다
    "ai_ref": (0.25, 0.45, 1.0),
}

# 화면 공유 분석에서 칠하는 소견 (2026-11-25).
# 기준값을 넘은 소견을 다 칠하면 한 사진에 소견이 여러 개 겹쳐 떠서, 헛표시를 정답처럼 믿기 쉽다.
# 그래서 1순위는 기준값 이상이면 칠하고, 2순위부터는 기준값의 PAINT_MORE_RATIO 배 이상일 때만, 최대 PAINT_MAX 개 칠한다.
# 기준값은 넘었지만 칠하지 않은 소견은 글로만 알린다(weak_findings).
# 숫자는 흉부 문제 539장으로 정했다. ChestX-Det 138장(의사 라벨) 기준:
#   전부 칠하기 → 헛표시 있는 사진 38%, 대표 소견 칠함 80% / 이 규칙 → 15%, 57%. 아무것도 안 칠한 사진은 9% 로 같다.
PAINT_MORE_RATIO = 2.0
PAINT_MAX = 2

# 화면 공유 분석에서 "참고"로만 보여 주는 소견 (2026-11-30).
# 폐음영은 의사 라벨 138장에서 찾는 비율 72%·헛표시 35%이고, 더 쓸 공개 데이터가 없어 개선을 멈췄다.
# 그래서 색을 칠하지 않고 테두리와 "폐음영(참고)" 글자만 그려, 칠한 소견보다 덜 믿게 한다.
REFERENCE_FINDINGS = {"airspace_opacity"}
REFERENCE_MARK = "(참고)"

# 흉부 X-ray 가 아닌 사진 거르기 (2026-11-30). 심장·폐 윤곽 모델이 폐를 하나라도 이 신뢰도 이상으로 찾아야 분석한다.
# 흉부 사진 754장(문제 554·정상 200)은 모두 통과, 흉부가 아닌 사진(뇌 MRI·동물·자동차·음식·만든 그림) 114장 중 3장만 통과.
# 화면 공유는 사진 일부만 잘라 올 수 있어 "폐 하나"로 정했다(흉부 사진 반쪽 99~100%, 아래 절반 94% 통과).
CHEST_GATE_MIN_LUNG = 0.5
NOT_CHEST_MESSAGE = "흉부 X-ray 정면 사진이 아닌 것 같아요. 폐가 보이게 화면을 다시 잡아 주세요."

DISCLAIMERS = {
    "ko": (
        "본 결과는 AI 보조 참고용이며 실제 의료 진단이 아닙니다. "
        "최종 판단은 의사에게 있습니다."
    ),
    "en": (
        "This result is an AI-assisted reference for learning, not a medical diagnosis. "
        "The final judgment rests with a physician."
    ),
}
DISCLAIMER = DISCLAIMERS[DEFAULT_LANG]


def finding_code(name: str) -> str:
    """모델이 쓰는 이름을 소견 코드로 바꾼다. 예: 'Pleural effusion' → 'pleural_effusion'"""
    key = re.sub(r"[\s\-/]+", "_", str(name).strip().lower())
    return ALIASES.get(key, key)


def class_label(code: str, lang: str = DEFAULT_LANG) -> str:
    """소견 코드 → 표시 이름. 그 언어가 없으면 한국어, 그것도 없으면 코드 그대로."""
    names = LABELS.get(code) or {}
    return names.get(lang) or names.get(DEFAULT_LANG) or code


def class_ko(code: str) -> str:
    return class_label(code, "ko")


def disclaimer(lang: str = DEFAULT_LANG) -> str:
    return DISCLAIMERS.get(lang) or DISCLAIMER
