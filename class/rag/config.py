"""
의학용어 검색(class/rag) 설정.

색인 폴더·Hugging Face 데이터셋 저장소·임베딩 모델 이름만 읽는다. DB 설정은 루트 config.py 에 둔다.
값은 환경 변수 → 프로젝트 .env → 기본값 순서로, 호출할 때마다 읽는다.

  RAG_FAISS_DIR        FAISS 색인 폴더. 비어 있으면 assets/data/faiss_02 (없으면 HF 에서 내려받음)
  RAG_HF_REPO          색인을 받을 Hugging Face 데이터셋 저장소 (기본 kimsungil/medterm-faiss)
  RAG_HF_SUBFOLDER     데이터셋 저장소 안 하위 폴더 (기본 faiss_02)
  RAG_HF_REVISION      (선택) 검토한 커밋 해시
  RAG_HF_TOKEN         (선택) RAG 전용 읽기 토큰. 비어 있으면 공용 HF_TOKEN 을 쓴다
  RAG_EMBED_MODEL      색인을 만들 때 쓴 Ollama 임베딩 모델 이름
  RAG_OLLAMA_BASE_URL  (선택) Ollama 주소. 비어 있으면 라이브러리 기본 주소를 쓴다
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
ENV_PATH = BASE_DIR / ".env"
DEFAULT_FAISS_DIR = BASE_DIR / "assets" / "data" / "faiss_02"
DEFAULT_HF_REPO = "kimsungil/medterm-faiss"
DEFAULT_HF_SUBFOLDER = "faiss_02"
DEFAULT_EMBED_MODEL = "qwen3-embedding:8b"


def _read_dotenv(key: str) -> str:
    try:
        text = ENV_PATH.read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        if name.strip() == key:
            return value.strip().strip("\"'")
    return ""


def get_setting(key: str, default: str = "") -> str:
    value = (os.environ.get(key) or "").strip()
    return value or _read_dotenv(key) or default


def has_custom_faiss_dir() -> bool:
    """RAG_FAISS_DIR 를 직접 지정했는지 본다. 지정한 폴더에 파일이 없으면 HF 로 대신하지 않는다."""
    return bool(get_setting("RAG_FAISS_DIR"))


def faiss_dir() -> Path:
    raw = get_setting("RAG_FAISS_DIR")
    if not raw:
        return DEFAULT_FAISS_DIR
    path = Path(raw)
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


def hf_repo() -> str:
    """색인을 받을 Hugging Face 데이터셋 저장소. 환경 변수로 빈 값을 주면 비활성으로 본다."""
    if "RAG_HF_REPO" in os.environ:
        return (os.environ.get("RAG_HF_REPO") or "").strip()
    return _read_dotenv("RAG_HF_REPO") or DEFAULT_HF_REPO


def hf_subfolder() -> str:
    return (get_setting("RAG_HF_SUBFOLDER", DEFAULT_HF_SUBFOLDER) or "").strip("/")


def hf_revision() -> str | None:
    return get_setting("RAG_HF_REVISION") or None


def hf_token() -> str | None:
    """RAG 전용 토큰(RAG_HF_TOKEN)이 있으면 먼저 쓰고, 없으면 공용 HF_TOKEN 을 쓴다."""
    for key in ("RAG_HF_TOKEN", "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        value = get_setting(key)
        if value:
            return value
    return None


def embed_model() -> str:
    return get_setting("RAG_EMBED_MODEL", DEFAULT_EMBED_MODEL) or DEFAULT_EMBED_MODEL


def ollama_base_url() -> str:
    return get_setting("RAG_OLLAMA_BASE_URL")
