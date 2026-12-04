"""배포 서버가 없는 의학용어 색인만 Object Storage에서 받는지 확인한다."""
import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "docker" / "fetch_rag_index.py"
_SPEC = importlib.util.spec_from_file_location("fetch_rag_index", _PATH)
fetch_rag_index = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(fetch_rag_index)


class FakeClient:
    def __init__(self):
        self.downloaded = []

    def head_object(self, Bucket, Key):
        return {"ContentLength": 4}

    def download_file(self, bucket, key, dest):
        self.downloaded.append(key)
        Path(dest).write_bytes(b"data")


def test_skips_a_file_that_already_matches(tmp_path):
    ready = tmp_path / "index.pkl"
    ready.write_bytes(b"data")
    client = FakeClient()
    fetched = fetch_rag_index.ensure_index(tmp_path, client, "bucket")
    assert fetched == ["index.faiss"]
    assert client.downloaded == ["private/rag/faiss_02/index.faiss"]
    assert (tmp_path / "index.faiss").read_bytes() == b"data"


def test_downloads_only_the_named_file(tmp_path):
    client = FakeClient()
    fetched = fetch_rag_index.ensure_index(tmp_path, client, "bucket", ("index.pkl",))
    assert fetched == ["index.pkl"]
    assert client.downloaded == ["private/rag/faiss_02/index.pkl"]
    assert not (tmp_path / "index.faiss").exists()


def test_rejects_a_short_download(tmp_path, monkeypatch):
    client = FakeClient()
    client.download_file = lambda bucket, key, dest: Path(dest).write_bytes(b"no")
    try:
        fetch_rag_index.ensure_index(tmp_path, client, "bucket")
    except RuntimeError as exc:
        assert "index.pkl" in str(exc)
    else:
        raise AssertionError("짧은 파일은 받아 두면 안 됩니다.")
    assert not (tmp_path / "index.pkl").exists()
