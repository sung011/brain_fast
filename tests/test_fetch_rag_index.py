"""배포 서버·로컬이 없는 의학용어 색인만 Hugging Face 데이터셋에서 받는지 확인한다."""
import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "docker" / "fetch_rag_index.py"
_SPEC = importlib.util.spec_from_file_location("fetch_rag_index", _PATH)
fetch_rag_index = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(fetch_rag_index)


class FakeHF:
    def __init__(self, tmp_path: Path, cached_names: set[str] | None = None):
        self.cache_root = tmp_path / "hf_cache"
        self.cache_root.mkdir(parents=True, exist_ok=True)
        self.cached_names = set(cached_names or ())
        self.downloaded: list[dict] = []

    def cache_lookup(self, *, repo_id, filename, revision=None, repo_type=None):
        assert repo_type == "dataset"
        if filename in self.cached_names:
            target = self.cache_root / filename.replace("/", "_")
            target.write_bytes(b"cached")
            return str(target)
        return None

    def downloader(self, *, repo_id, repo_type, filename, revision=None, token=None):
        self.downloaded.append(
            {
                "repo_id": repo_id,
                "repo_type": repo_type,
                "filename": filename,
                "revision": revision,
                "token": token,
            }
        )
        target = self.cache_root / filename.replace("/", "_")
        target.write_bytes(b"data")
        return str(target)


def test_skips_a_file_that_already_exists_locally(tmp_path):
    local_dir = tmp_path / "local_faiss"
    local_dir.mkdir()
    (local_dir / "index.pkl").write_bytes(b"data")
    hf = FakeHF(tmp_path)

    fetched = fetch_rag_index.ensure_index(
        local_dir,
        "kimsungil/medterm-faiss",
        cache_lookup=hf.cache_lookup,
        downloader=hf.downloader,
    )
    assert fetched == ["index.faiss"]
    assert [item["filename"] for item in hf.downloaded] == ["faiss_02/index.faiss"]
    assert hf.downloaded[0]["repo_type"] == "dataset"


def test_skips_a_file_already_in_hf_cache(tmp_path):
    local_dir = tmp_path / "empty_local"
    hf = FakeHF(tmp_path, cached_names={"faiss_02/index.pkl"})

    fetched = fetch_rag_index.ensure_index(
        local_dir,
        "kimsungil/medterm-faiss",
        ("index.pkl",),
        cache_lookup=hf.cache_lookup,
        downloader=hf.downloader,
    )
    assert fetched == []
    assert hf.downloaded == []


def test_downloads_only_the_named_file(tmp_path):
    local_dir = tmp_path / "empty_local"
    hf = FakeHF(tmp_path)

    fetched = fetch_rag_index.ensure_index(
        local_dir,
        "kimsungil/medterm-faiss",
        ("index.pkl",),
        subfolder="faiss_02",
        revision="abc123",
        token="synthetic-token",
        cache_lookup=hf.cache_lookup,
        downloader=hf.downloader,
    )
    assert fetched == ["index.pkl"]
    assert hf.downloaded == [
        {
            "repo_id": "kimsungil/medterm-faiss",
            "repo_type": "dataset",
            "filename": "faiss_02/index.pkl",
            "revision": "abc123",
            "token": "synthetic-token",
        }
    ]


def test_rejects_an_empty_download(tmp_path):
    local_dir = tmp_path / "empty_local"
    empty_file = tmp_path / "empty.bin"
    empty_file.write_bytes(b"")

    with pytest.raises(RuntimeError, match="index.pkl"):
        fetch_rag_index.ensure_index(
            local_dir,
            "kimsungil/medterm-faiss",
            ("index.pkl",),
            cache_lookup=lambda **kwargs: None,
            downloader=lambda **kwargs: str(empty_file),
        )


def test_main_does_not_leak_secret_on_download_error(tmp_path, monkeypatch, capsys):
    rag_config = fetch_rag_index.import_module("class.rag.config")
    monkeypatch.setattr(rag_config, "DEFAULT_FAISS_DIR", tmp_path / "deleted_dir")
    monkeypatch.delenv("RAG_FAISS_DIR", raising=False)
    monkeypatch.setenv("RAG_HF_REPO", "kimsungil/medterm-faiss")

    secret = "hf_SyntheticSecretTokenValue1234567890"

    def boom(*args, **kwargs):
        raise RuntimeError(f"401 Unauthorized Bearer {secret}")

    monkeypatch.setattr(fetch_rag_index, "ensure_index", boom)
    rc = fetch_rag_index.main(["index.pkl"])
    out = capsys.readouterr().out
    assert rc == 0
    assert secret not in out
    assert "RuntimeError" in out
