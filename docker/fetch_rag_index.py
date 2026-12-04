"""배포 서버에 의학용어 색인이 없으면 Object Storage에서 받는다.

로컬에 index.pkl, index.faiss 가 이미 있으면 받지 않는다.
키 이름만 출력하고 계정 값은 출력하지 않는다.
"""
import sys
from importlib import import_module
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.objectStorageServices import ObjectStorageService

FILES = ("index.pkl", "index.faiss")
PREFIX = "private/rag/faiss_02"


def _remote_size(client, bucket: str, name: str) -> int:
    head = client.head_object(Bucket=bucket, Key=f"{PREFIX}/{name}")
    return int(head["ContentLength"])


def ensure_index(directory: Path, client, bucket: str, names: tuple[str, ...] = FILES) -> list[str]:
    """없는 색인만 받는다. 받은 파일 이름을 돌려준다."""
    directory.mkdir(parents=True, exist_ok=True)
    fetched: list[str] = []
    for name in names:
        dest = directory / name
        size = _remote_size(client, bucket, name)
        if dest.is_file() and dest.stat().st_size == size:
            continue
        part = directory / f"{name}.part"
        client.download_file(bucket, f"{PREFIX}/{name}", str(part))
        if part.stat().st_size != size:
            part.unlink(missing_ok=True)
            raise RuntimeError(f"색인 크기가 다릅니다: {name}")
        part.replace(dest)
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
    directory = import_module("class.rag.config").faiss_dir()
    if all((directory / name).is_file() and (directory / name).stat().st_size > 0 for name in names):
        print("의학용어 색인이 이미 있습니다.")
        return 0
    storage = ObjectStorageService()
    if not storage.enabled:
        print("의학용어 색인 폴더가 없고 Object Storage 설정도 없습니다.")
        return 0
    fetched = ensure_index(directory, storage._s3(), storage.bucket, names)
    if fetched:
        print("의학용어 색인을 받았습니다:", ", ".join(fetched))
    else:
        print("의학용어 색인이 이미 있습니다.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except Exception as exc:
        print(f"의학용어 색인을 받지 못했습니다: {type(exc).__name__}")
        raise SystemExit(1) from exc
