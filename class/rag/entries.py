"""색인 조각 글을 용어 이름·설명으로 읽고, 병명인지와 짧은 설명을 가른다."""
import re

from .constants import (
    CHEST_PHRASES,
    DISEASE_MARKERS,
    ENTRY_KEYS,
    NOT_DISEASE,
    REGION_NAMES,
)


def parse_entry(text: str) -> dict[str, str]:
    """한 행의 조각 글을 kr, en, definition, definition_kr 칸으로 나눈다."""
    nl = "\n"
    for key in ENTRY_KEYS:
        text = text.replace(" " + key + ":", nl + key + ":")
    fields: dict[str, str] = {}
    current = None
    buf: list[str] = []
    for line in text.split(nl):
        matched = None
        rest = ""
        for key in ENTRY_KEYS:
            prefix = key + ":"
            if line.startswith(prefix):
                matched = key
                rest = line[len(prefix):].strip()
                break
        if matched:
            if current is not None:
                fields[current] = " ".join(buf).strip()
            current = matched
            buf = [rest]
        elif current is not None and line.strip():
            buf.append(line.strip())
    if current is not None:
        fields[current] = " ".join(buf).strip()
    return fields


# 사람 질병이 아닌 생물 분류 문장. 색인에 섞인 동음이의(예: 흉부=Thoracica 따개비)를 거른다.
_OFFTOPIC = (
    "갑각류", "따개비", "유병류", "무병류", "삼엽충",
    "속씨식물", "새의 날개", "새의 가슴", "곤충의 총칭",
    "설치류이다",
    "crustacea", "barnacle", "superorder",
)
# 이 말이 같은 문장에 있으면 기생충·감염처럼 의학 설명으로 보고 남긴다.
_HUMAN = ("사람", "인간", "환자", "인체", "감염", "질환", "질병", "증상", "치료", "병원체", "임상")
# 사전 설명으로 두지 않을 문장. 임상 용어(성교 시 윤활 등)는 여기 넣지 않는다.
_VULGAR = ("손으로 만지", "입으로 빨", "성교할", "급소", "아름다움을 상징", "젖퉁", "젖무덤")


def _sentences(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    parts = re.split(r"(?<=다\.)\s+|(?<=요\.)\s+", text)
    return [part.strip(" ;") for part in parts if part.strip(" ;")]


def _offtopic_sentence(piece: str) -> bool:
    if any(word in piece for word in _VULGAR):
        return True
    folded = piece.lower()
    if any(word in folded for word in _OFFTOPIC) and not any(word in piece for word in _HUMAN):
        return True
    return False


def usable_explanation(text: str) -> str:
    """생물 분류·학습에 맞지 않는 문장을 뺀다. 분류 문장만 남으면 빈 문자열이다."""
    pieces = _sentences(text)
    kept = []
    saw_taxonomy = False
    for piece in pieces:
        if any(word in piece for word in _VULGAR):
            continue
        if _offtopic_sentence(piece):
            saw_taxonomy = True
            continue
        kept.append(piece)
    if saw_taxonomy and not any(any(word in piece for word in _HUMAN) for piece in kept):
        return ""
    return " ".join(kept)


def entry_record(parts: list[str]) -> dict | None:
    """한 행에서 한글·영어 이름과 설명을 꺼낸다. 이름이나 설명이 없으면 None 이다."""
    if not parts:
        return None
    fields = parse_entry("\n".join(parts))
    name_ko = (fields.get("kr") or "").strip()
    name_en = (fields.get("en") or "").strip()
    raw_ko = (fields.get("definition_kr") or "").strip()
    raw_en = (fields.get("definition") or "").strip()
    definition_ko = usable_explanation(raw_ko)
    definition_en = usable_explanation(raw_en)
    # 한글 설명이 있었는데 분류 글이라 빠졌으면 영어 설명을 대신 보여 주지 않는다.
    if raw_ko and not definition_ko:
        return None
    name = name_ko or name_en
    explanation = definition_ko or definition_en
    if not name or not explanation:
        return None
    return {
        "name": name,
        "name_en": name_en or None,
        "explanation": explanation,
        "definition_en": definition_en or None,
    }


def entry_from_parts(parts: list[str]) -> tuple[str | None, str | None]:
    """한 행의 조각들을 이어 검색에 쓰는 이름과 설명을 꺼낸다. 칸이 없으면 None 이다."""
    record = entry_record(parts)
    if not record:
        return None, None
    return record["name"], record["explanation"]


def name_aliases(name: str) -> list[str]:
    return [part.strip() for part in name.replace(";", ",").split(",") if part.strip()]


def is_disease(name: str) -> bool:
    """이름 별칭 중 하나라도 병명 표식이 있으면 병으로 친다. 부위 이름·검사·시술 이름은 빼 둔다."""
    for alias in name_aliases(name):
        if alias in REGION_NAMES:
            continue
        if any(word in alias for word in NOT_DISEASE):
            continue
        if alias.endswith("학") or "술" in alias:
            continue
        if any(marker in alias for marker in DISEASE_MARKERS):
            return True
        if len(alias) > 1 and alias.endswith(("증", "염", "암", "병", "종")):
            return True
        if len(alias) > 1 and alias.endswith("흉") and "개" not in alias:
            return True
        if (
            len(alias) > 2
            and alias.endswith("가슴")
            and not any(word in alias for word in ("근", "신경", "동맥", "막", "문", "봉", "띠", "빗장", "쇄골", "큰"))
        ):
            return True
    return False


def mention_text(explanation: str) -> str:
    """설명에서 흉부 촬영 이름을 빼, 그 말만으로 검색어가 맞은 것처럼 세지 않게 한다."""
    text = explanation
    for phrase in CHEST_PHRASES:
        text = text.replace(phrase, " ")
    return text


def hangul_count(text: str) -> int:
    return sum("가" <= ch <= "힣" for ch in text)


def short_explanation(text: str) -> str:
    """영문 괄호를 빼고, 한글 문장 둘까지만 남긴다."""

    def drop_foreign(match: re.Match[str]) -> str:
        inside = match.group(1)
        letters = sum(ch.isascii() and ch.isalpha() for ch in inside)
        hangul = sum("가" <= ch <= "힣" for ch in inside)
        if letters > hangul:
            return " "
        return match.group(0)

    text = re.sub(r"\(([^)]*)\)", drop_foreign, text)
    text = re.sub(r"\s+", " ", text).strip()
    pieces = re.split(r"(?<=다\.)\s+", text)
    kept: list[str] = []
    for piece in pieces:
        piece = piece.strip(" ;")
        if hangul_count(piece) < 6:
            continue
        kept.append(piece)
        if len(kept) == 2:
            break
    if not kept:
        return text
    return " ".join(kept)


def short_english(text: str) -> str:
    """영어 설명을 문장 단위로 남긴다. 문장 중간에서 자르지 않는다."""
    text = re.sub(r"\s+", " ", text).strip()
    pieces = [piece.strip(" ;") for piece in re.split(r"(?<=\.)\s+", text)]
    pieces = [piece for piece in pieces if piece]
    if not pieces:
        return text
    kept: list[str] = []
    for piece in pieces:
        kept.append(piece)
        if len(kept) == 3:
            break
    return " ".join(kept)
