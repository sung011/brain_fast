"""
로컬 색인 또는 Hugging Face 데이터셋에서 용어 글을 읽는다.

노트북의 plain_answer 와 같이 질문 검색은 index.pkl 의 용어 글만 본다.
로컬 폴더(assets/data/faiss_02)를 지워도 Hugging Face(RAG_HF_REPO)에서 자동으로 내려받는다.
1GB가 넘는 벡터 파일과 Ollama 임베딩은 벡터 검색(vector_hits)에서만 연다.
이 서버가 관리하는 색인·HF 캐시만 읽고, 요청으로 받은 파일은 열지 않는다.
"""
import pickle
from collections import defaultdict
from pathlib import Path
from threading import RLock

from . import config
from .entries import entry_from_parts


class RagIndexError(Exception):
    """색인 파일을 열지 못했다. 질문 해석 오류가 아니다."""


_chunks: dict | None = None
_records: list | None = None
_vec_db = None
_lock = RLock()

_DOC_CLASS = "langchain_core.documents.base.Document"
_STORE_CLASS = "langchain_community.docstore.in_memory.InMemoryDocstore"


class _PickledDocument:
    """색인에 들어 있는 문서. 외부 라이브러리 없이 글과 행 번호만 꺼낸다."""

    def __setstate__(self, state):
        inner = state.get("__dict__") if isinstance(state, dict) else None
        if not isinstance(inner, dict):
            inner = {}
        self.page_content = inner.get("page_content") or ""
        self.metadata = inner.get("metadata") or {}


class _PickledDocstore:
    def __setstate__(self, state):
        raw = state.get("_dict") if isinstance(state, dict) else None
        self._dict = raw if isinstance(raw, dict) else {}


class _IndexUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        key = f"{module}.{name}"
        if key == _DOC_CLASS:
            return _PickledDocument
        if key == _STORE_CLASS:
            return _PickledDocstore
        if module == "builtins":
            return super().find_class(module, name)
        raise RagIndexError("RAG 색인에서 문서 목록을 읽지 못했습니다.")


def reset() -> None:
    """불러 둔 색인을 잊는다. 테스트에서 경로를 바꾼 뒤에 쓴다."""
    global _chunks, _records, _vec_db
    _chunks = None
    _records = None
    _vec_db = None


def prepared_records() -> list:
    """색인 용어 글을 한 번만 읽어 둔다. 검색마다 문장을 다시 가르지 않는다."""
    global _records
    if _records is not None:
        return _records
    from .entries import entry_record

    built = []
    for parts in row_chunks().values():
        record = entry_record(list(parts))
        if record:
            built.append(record)
    _records = built
    return _records


def row_chunks() -> dict:
    _ensure_chunks()
    return _chunks or {}


def entry_from_row(row_i):
    parts = row_chunks().get(row_i)
    if not parts:
        return None, None
    return entry_from_parts(parts)


def similarity_search(question: str, fetch_k: int):
    _ensure_vectors()
    return _vec_db.similarity_search_with_relevance_scores(question, k=fetch_k)


def _hf_filename(name: str) -> str:
    sub = config.hf_subfolder()
    return f"{sub}/{name}" if sub else name


def ensure_hf_file(name: str) -> Path:
    """Hugging Face 캐시에 색인 파일이 있으면 바로 쓰고, 없으면 데이터셋 저장소에서 내려받는다."""
    repo = config.hf_repo()
    if not repo:
        raise RagIndexError("RAG 색인이 없습니다. RAG_HF_REPO 설정을 확인하세요.")
    filename = _hf_filename(name)
    revision = config.hf_revision()
    try:
        from huggingface_hub import hf_hub_download, try_to_load_from_cache

        cached = try_to_load_from_cache(
            repo_id=repo,
            filename=filename,
            revision=revision,
            repo_type="dataset",
        )
        if isinstance(cached, str):
            cached_path = Path(cached)
            if cached_path.is_file() and cached_path.stat().st_size > 0:
                return cached_path
        downloaded = hf_hub_download(
            repo_id=repo,
            repo_type="dataset",
            filename=filename,
            revision=revision,
            token=config.hf_token(),
        )
    except Exception:
        raise RagIndexError(
            "RAG 색인을 받지 못했습니다. RAG_HF_REPO 와 토큰 설정을 확인하세요."
        ) from None
    result = Path(downloaded)
    if not result.is_file() or result.stat().st_size <= 0:
        raise RagIndexError("RAG 색인을 받지 못했습니다. RAG_HF_REPO 와 토큰 설정을 확인하세요.")
    return result


def _pkl_path() -> Path:
    path = config.faiss_dir()
    local_pkl = path / "index.pkl"
    if local_pkl.is_file() and local_pkl.stat().st_size > 0:
        return local_pkl
    if config.has_custom_faiss_dir() or not config.hf_repo():
        raise RagIndexError(f"RAG 색인이 없습니다: {path}")
    return ensure_hf_file("index.pkl")


def _vector_dir() -> Path:
    path = config.faiss_dir()
    local_pkl = path / "index.pkl"
    local_faiss = path / "index.faiss"
    if (
        local_pkl.is_file()
        and local_pkl.stat().st_size > 0
        and local_faiss.is_file()
        and local_faiss.stat().st_size > 0
    ):
        return path
    if config.has_custom_faiss_dir() or not config.hf_repo():
        raise RagIndexError(f"RAG 색인이 없습니다: {path}")
    pkl_path = ensure_hf_file("index.pkl")
    faiss_path = ensure_hf_file("index.faiss")
    if pkl_path.parent == faiss_path.parent:
        return faiss_path.parent
    try:
        from huggingface_hub import snapshot_download

        sub = config.hf_subfolder()
        patterns = [_hf_filename("index.pkl"), _hf_filename("index.faiss")]
        root = Path(
            snapshot_download(
                repo_id=config.hf_repo(),
                repo_type="dataset",
                allow_patterns=patterns,
                revision=config.hf_revision(),
                token=config.hf_token(),
            )
        )
    except Exception:
        raise RagIndexError(
            "RAG 색인을 받지 못했습니다. RAG_HF_REPO 와 토큰 설정을 확인하세요."
        ) from None
    return root / sub if sub else root


def _ensure_chunks() -> None:
    global _chunks
    if _chunks is not None:
        return
    with _lock:
        if _chunks is not None:
            return
        pkl_file = _pkl_path()
        try:
            with pkl_file.open("rb") as handle:
                loaded = _IndexUnpickler(handle).load()
        except RagIndexError:
            raise
        except Exception as exc:
            raise RagIndexError("RAG 색인에서 문서 목록을 읽지 못했습니다.") from exc

        docstore = loaded[0] if isinstance(loaded, tuple) and loaded else loaded
        raw = getattr(docstore, "_dict", None)
        if not isinstance(raw, dict):
            raise RagIndexError("RAG 색인에서 문서 목록을 읽지 못했습니다.")

        grouped: dict = defaultdict(list)
        for doc in raw.values():
            meta = getattr(doc, "metadata", None) or {}
            grouped[meta.get("row")].append(getattr(doc, "page_content", "") or "")
        _chunks = dict(grouped)


def _ensure_vectors() -> None:
    global _vec_db
    if _vec_db is not None:
        return
    with _lock:
        if _vec_db is not None:
            return
        path = _vector_dir()
        try:
            from langchain_community.vectorstores import FAISS
            from langchain_ollama import OllamaEmbeddings
        except ImportError as exc:
            raise RagIndexError(
                "벡터 검색 라이브러리가 없습니다. langchain-ollama, langchain-community, faiss-cpu 가 필요합니다."
            ) from exc

        kwargs = {"model": config.embed_model()}
        base_url = config.ollama_base_url()
        if base_url:
            kwargs["base_url"] = base_url
        embeddings = OllamaEmbeddings(**kwargs)
        _vec_db = FAISS.load_local(str(path), embeddings, allow_dangerous_deserialization=True)
        _ensure_chunks()
