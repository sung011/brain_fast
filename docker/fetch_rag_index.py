"""배포 서버나 로컬에 의학용어 색인이 없으면 Hugging Face 데이터셋에서 미리 받아 둔다.

로컬 색인 폴더나 Hugging Face 캐시에 이미 있으면 다시 받지 않는다.
토큰이나 계정 값은 출력하지 않는다.
"""
import sys
from importlib import import_module
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FILES = ("index.pkl", "index.faiss")


def _hf_filename(subfolder: str, name: str) -> str:
    sub = (subfolder or "").strip("/")
    return f"{sub}/{name}" if sub else name


def ensure_index(
    directory: Path,
    repo_id: str,
    names: tuple[str, ...] = FILES,
    *,
    subfolder: str = "faiss_02",
    revision: str | None = None,
    token: str | None = None,
    cache_lookup=None,
    downloader=None,
) -> list[str]:
    """로컬 폴더와 HF 캐시에 없는 색인만 Hugging Face 데이터셋에서 받는다."""
    if cache_lookup is None:
        from huggingface_hub import try_to_load_from_cache

        cache_lookup = try_to_load_from_cache
    if downloader is None:
        from huggingface_hub import hf_hub_download

        downloader = hf_hub_download

    fetched: list[str] = []
    for name in names:
        local_file = directory / name
        if local_file.is_file() and local_file.stat().st_size > 0:
            continue
        remote_name = _hf_filename(subfolder, name)
        cached = cache_lookup(
            repo_id=repo_id,
            filename=remote_name,
            revision=revision,
            repo_type="dataset",
        )
        if isinstance(cached, str):
            cached_path = Path(cached)
            if cached_path.is_file() and cached_path.stat().st_size > 0:
                continue
        downloaded = Path(
            downloader(
                repo_id=repo_id,
                repo_type="dataset",
                filename=remote_name,
                revision=revision,
                token=token,
            )
        )
        if not downloaded.is_file() or downloaded.stat().st_size <= 0:
            raise RuntimeError(f"색인 파일이 비어 있습니다: {name}")
        fetched.append(name)
    return fetched


def _names(argv: list[str] | None) -> tuple[str, ...]:
    if not argv:
        return FILES
    unknown = [name for name in argv if name not in FILES]
    if unknown:
        raise SystemExit(2)
    return tuple(argv)


def main(argv: list[str] | None = None) -> int:
    names = _names(argv)
    rag_config = import_module("class.rag.config")
    directory = rag_config.faiss_dir()
    if all((directory / name).is_file() and (directory / name).stat().st_size > 0 for name in names):
        print("의학용어 색인이 이미 있습니다.")
        return 0
    if rag_config.has_custom_faiss_dir():
        print("지정한 RAG_FAISS_DIR 폴더에 색인이 없습니다.")
        return 0
    repo_id = rag_config.hf_repo()
    if not repo_id:
        print("의학용어 색인 폴더가 없고 RAG_HF_REPO 설정도 없습니다.")
        return 0
    try:
        fetched = ensure_index(
            directory,
            repo_id,
            names,
            subfolder=rag_config.hf_subfolder(),
            revision=rag_config.hf_revision(),
            token=rag_config.hf_token(),
        )
    except Exception as exc:
        print(f"의학용어 색인을 미리 받지 못했습니다: {type(exc).__name__}")
        return 0
    if fetched:
        print("의학용어 색인을 받았습니다:", ", ".join(fetched))
    else:
        print("의학용어 색인이 이미 있습니다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
