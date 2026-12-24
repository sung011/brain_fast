"""의학용어 검색: 질문 해석, 같은 병명 한 번만, 벡터 조각 걸러 내기. 색인 파일은 열지 않는다."""
import sys
from importlib import import_module
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

query = import_module("class.rag.query")
entries = import_module("class.rag.entries")
retrieve = import_module("class.rag.retrieve")
store = import_module("class.rag.store")


def test_fillers_and_josa_do_not_become_terms():
    assert query.query_terms("두통과 구토가 있고 허리통증이 있어요") == ["두통", "구토", "허리통증"]


def test_single_hangul_stays_only_when_it_is_the_whole_question():
    assert query.query_terms("뇌") == ["뇌"]
    assert query.query_terms("있어요") == []


def test_comma_splits_terms():
    assert query.query_terms("두통, 구토") == ["두통", "구토"]


def test_back_pain_synonym_matches_disease_name_once():
    chunks = {
        1: ["kr: 요통, 허리통증\ndefinition_kr: 허리 쪽이 아픈 상태를 말한다."],
        2: ["kr: 허리통증, 요통\ndefinition_kr: 같은 이름을 순서만 바꾼 항목이다."],
        3: ["kr: 두통\ndefinition_kr: 머리 부위가 아픈 증상이다."],
    }
    terms, glossary, diseases, total = retrieve.find_answers("허리통증이 있어요", chunks=chunks)
    assert terms == ["허리통증"]
    assert total == 1
    assert [item[4] for item in diseases] == ["요통, 허리통증"]
    assert glossary == []


def test_exact_non_disease_goes_to_glossary_once():
    chunks = {
        1: ["kr: 두통\ndefinition_kr: 머리 부위가 아픈 증상이다."],
        2: ["kr: 두통\ndefinition_kr: 같은 이름의 두 번째 행이다."],
    }
    terms, glossary, diseases, _ = retrieve.find_answers("두통", chunks=chunks)
    assert terms == ["두통"]
    assert len(glossary) == 1
    assert glossary[0][4] == "두통"
    assert diseases == []


def test_english_name_matches_ignoring_case():
    chunks = {
        1: ["en: Cardiomegaly\nkr: 심장비대\ndefinition_kr: 심장이 커진 상태이다."],
    }
    _, glossary, diseases, _ = retrieve.find_answers("cardiomegaly", chunks=chunks)
    assert [item[4] for item in glossary + diseases] == ["심장비대"]


def test_simbiddae_finds_indexed_heart_enlargement():
    chunks = {
        1: ["en: cardiomegaly\nkr: 심장비대\ndefinition_kr: 심장이 커진 상태이다."],
    }
    _, glossary, diseases, _ = retrieve.find_answers("심비대", chunks=chunks)
    assert [item[4] for item in glossary + diseases] == ["심장비대"]


def test_entry_keeps_english_name_and_definition():
    chunks = {
        1: [
            "en: headache\n"
            "kr: 두통\n"
            "definition: Pain in the head. It can follow illness.\n"
            "definition_kr: 머리 부위가 아픈 증상이다."
        ],
    }
    row = retrieve.list_entries(chunks)["glossary"][0]
    assert row["name"] == "두통"
    assert row["name_en"] == "headache"
    assert "머리" in row["explanation"]
    assert row["definition_en"] == "Pain in the head. It can follow illness."


def test_short_english_does_not_cut_inside_a_sentence():
    text = (
        "The part of CENTRAL NERVOUS SYSTEM that is contained within the skull (CRANIUM). "
        "Arising from the NEURAL TUBE, the embryonic brain is comprised of three major parts "
        "including PROSENCEPHALON (the forebrain); MESENCEPHALON (the midbrain); "
        "and RHOMBENCEPHALON (the hindbrain). "
        "The developed brain consists of CEREBRUM."
    )
    shortened = entries.short_english(text)
    assert shortened.startswith("The part of")
    assert "(the." not in shortened
    assert shortened.endswith("CEREBRUM.")


def test_list_entries_keeps_terms_and_diseases_without_a_question():
    chunks = {
        1: ["kr: 두통\ndefinition_kr: 머리 부위가 아픈 증상이다."],
        2: ["kr: 폐렴\ndefinition_kr: 폐에 염증이 생긴 병이다."],
        3: ["kr: 폐렴\ndefinition_kr: 같은 이름의 두 번째 행이다."],
    }
    found = retrieve.list_entries(chunks)
    assert found["terms"] == []
    assert [row["name"] for row in found["glossary"]] == ["두통"]
    assert [row["name"] for row in found["diseases"]] == ["폐렴"]


def test_list_entries_limit_picks_that_many(monkeypatch):
    chunks = {
        i: [f"kr: 용어{i}\ndefinition_kr: 이것은 충분히 긴 설명 문장이다."]
        for i in range(5)
    }
    monkeypatch.setattr(retrieve.random, "sample", lambda pool, k: pool[:k])
    found = retrieve.list_entries(chunks, limit=2)
    assert len(found["glossary"]) + len(found["diseases"]) == 2


def test_plain_answer_lists_terms_and_says_when_no_disease():
    chunks = {
        1: ["kr: 두통\ndefinition_kr: 머리 부위가 아픈 증상이다."],
    }
    text = retrieve.plain_answer("두통이 있어요", chunks=chunks)
    assert text.startswith("검색어: 두통")
    assert "용어:" in text
    assert "관련 병: 자료에 없음" in text


def test_short_explanation_drops_english_parentheses():
    text = entries.short_explanation("머리가 아프다(headache). 쉬면 나아진다.")
    assert "headache" not in text
    assert "머리가 아프다" in text


def test_short_explanation_keeps_a_long_sentence():
    sentence = "여러 속으로 분류되는 약 800종이 기술되어 있으며 유병류와 무병류로 나뉜다."
    assert entries.short_explanation(sentence) == sentence


def test_barnacle_homonym_is_hidden_and_medical_chest_remains():
    chunks = {
        1: [
            "kr: 흉부\nen: Thoracica\n"
            "definition_kr: 해양 갑각류의 상목으로, 유생 상태에서는 자유롭게 헤엄치지만 성체는 영구적으로 고정된다. "
            "여러 속으로 분류되는 약 800종이 기술되어 있으며, 따개비 목으로 구성된다.\n"
            "definition: A superorder of marine CRUSTACEA. There are some 800 described species."
        ],
        2: [
            "kr: 가슴; 흉부\nen: thorax\n"
            "definition_kr: 목과 복부 사이의 체간 상부. 순환기와 호흡기의 주요 장기를 포함한다."
        ],
    }
    found = retrieve.search("흉부", chunks=chunks)
    names = [item["name_en"] for item in found["glossary"]]
    assert "Thoracica" not in names
    assert "thorax" in names
    assert "갑각류" not in " ".join(item["explanation"] for item in found["glossary"])


def test_nonmedical_and_cut_entries_are_hidden():
    hidden = entries.entry_record([
        "kr: 배열\nen: array\n"
        "definition_kr: 컴퓨터 과학에서 배열은 같은 크기의 값을 모아 둔 자료 구조이다."
    ])
    assert hidden is None
    cut = entries.entry_record([
        "kr: 느린분열소체\nen: bradyzoite\n"
        "definition_kr: (biology) 다양한 인수공통 미생물의 고착 형태; 예를 들어,"
    ])
    assert cut is None
    maine = entries.entry_record([
        "kr: 심장\nen: Maine\n"
        "definition_kr: 혈액을 순환시키는 근육 기관이다."
    ])
    assert maine is None
    dermatitis = entries.entry_record([
        "kr: 모충피부염\nen: caterpillar dermatitis\n"
        "definition_kr: 나비목 애벌레 털이 피부에 닿아 생기는 접촉 피부염이다."
    ])
    assert dermatitis is not None
    assert "피부염" in dermatitis["explanation"]


def test_cut_tail_is_removed_when_the_definition_remains():
    record = entries.entry_record([
        "kr: 귀소수용체\nen: homing receptor\n"
        "definition_kr: 림프구 귀환 수용체는 세포 부착 분자이다. 조직으로 돌아가는 과정은 예를 들어"
    ])
    assert record is not None
    assert "세포 부착 분자" in record["explanation"]
    assert not record["explanation"].endswith("예를 들어")


def test_vulgar_sentence_is_dropped_but_anatomy_sentence_stays():
    record = entries.entry_record([
        "kr: 유방; 가슴\nen: breast\n"
        "definition_kr: 포유류의 몸에 있는 젖샘이다. "
        "연인끼리 손으로 만지거나 입으로 빨아주기도 한다. "
        "주로 유선과 지방으로 이루어진다."
    ])
    assert record is not None
    assert "손으로 만지" not in record["explanation"]
    assert "젖샘" in record["explanation"]
    assert "유선" in record["explanation"]


def test_region_name_is_not_a_disease():
    assert entries.is_disease("가슴") is False
    assert entries.is_disease("폐렴") is True


def test_vector_hits_skip_short_hangul_and_duplicate_rows(monkeypatch):
    class Doc:
        def __init__(self, content, row):
            self.page_content = content
            self.metadata = {"row": row}

    def fake_search(question, fetch_k):
        assert fetch_k == 80
        return [
            (Doc("B.", 1), 0.9),
            (Doc("요통이 심한 환자 설명입니다", 2), 0.4),
            (Doc("같은 행의 두번째 조각입니다", 2), 0.7),
            (Doc("머리만 아픈 다른 증상 설명", 3), 0.8),
        ]

    monkeypatch.setattr(store, "similarity_search", fake_search)
    monkeypatch.setattr(
        store,
        "entry_from_row",
        lambda row: {2: ("요통", "허리통증이 있다."), 3: ("두통", "머리가 아프다.")}.get(row, (None, None)),
    )

    hits = retrieve.vector_hits("허리통증이 있어요")
    assert len(hits) == 1
    score, name, explanation = hits[0]
    assert name == "요통"
    assert explanation == "허리통증이 있다."
    assert score == 0.4


def test_missing_index_raises(monkeypatch):
    store.reset()
    monkeypatch.setenv("RAG_FAISS_DIR", "/tmp/brain_fast_rag_missing_index")
    with pytest.raises(store.RagIndexError):
        store.row_chunks()
    store.reset()


def test_deleted_local_dir_loads_from_huggingface(tmp_path, monkeypatch):
    """assets/data/faiss_02 폴더가 비어 있어도 Hugging Face 데이터셋에서 받아 검색한다."""
    import pickle
    import huggingface_hub

    rag_config = import_module("class.rag.config")
    store.reset()
    monkeypatch.delenv("RAG_FAISS_DIR", raising=False)
    monkeypatch.setattr(rag_config, "get_setting", lambda key, default="": {
        "RAG_FAISS_DIR": "",
        "RAG_HF_SUBFOLDER": "faiss_02",
        "RAG_HF_REVISION": "",
        "RAG_HF_TOKEN": "synthetic-read-token",
    }.get(key, default))
    monkeypatch.setattr(rag_config, "DEFAULT_FAISS_DIR", tmp_path / "deleted_faiss_02")
    monkeypatch.setenv("RAG_HF_REPO", "kimsungil/medterm-faiss")

    # 실제 langchain 객체 없이 _IndexUnpickler 가 읽을 수 있는 최소 pickle 바이트를 만든다.
    import types

    class FakeDoc:
        pass

    FakeDoc.__module__ = "langchain_core.documents.base"
    FakeDoc.__name__ = "Document"
    FakeDoc.__qualname__ = "Document"

    class FakeStore:
        pass

    FakeStore.__module__ = "langchain_community.docstore.in_memory"
    FakeStore.__name__ = "InMemoryDocstore"
    FakeStore.__qualname__ = "InMemoryDocstore"

    lc_base = types.ModuleType("langchain_core.documents.base")
    lc_base.Document = FakeDoc
    lc_store = types.ModuleType("langchain_community.docstore.in_memory")
    lc_store.InMemoryDocstore = FakeStore
    monkeypatch.setitem(sys.modules, "langchain_core", types.ModuleType("langchain_core"))
    monkeypatch.setitem(sys.modules, "langchain_core.documents", types.ModuleType("langchain_core.documents"))
    monkeypatch.setitem(sys.modules, "langchain_core.documents.base", lc_base)
    monkeypatch.setitem(sys.modules, "langchain_community", types.ModuleType("langchain_community"))
    monkeypatch.setitem(sys.modules, "langchain_community.docstore", types.ModuleType("langchain_community.docstore"))
    monkeypatch.setitem(sys.modules, "langchain_community.docstore.in_memory", lc_store)

    doc = FakeDoc()
    doc.__dict__ = {
        "__dict__": {
            "page_content": "kr: 두통\nen: headache\ndefinition_kr: 머리 부위가 아픈 증상이다.",
            "metadata": {"row": 7},
        }
    }
    docstore = FakeStore()
    docstore.__dict__ = {"_dict": {"doc-1": doc}}

    hf_pkl = tmp_path / "hf_snapshot" / "faiss_02" / "index.pkl"
    hf_pkl.parent.mkdir(parents=True)
    hf_pkl.write_bytes(pickle.dumps((docstore, {0: "doc-1"})))

    calls = []

    def fake_download(*, repo_id, repo_type, filename, revision=None, token=None):
        calls.append((repo_id, repo_type, filename, revision, token))
        return str(hf_pkl)

    monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache", lambda **kwargs: None)
    monkeypatch.setattr(huggingface_hub, "hf_hub_download", fake_download)

    try:
        found = retrieve.search("두통")
        assert [row["name"] for row in found["glossary"]] == ["두통"]
        assert calls == [
            ("kimsungil/medterm-faiss", "dataset", "faiss_02/index.pkl", None, "synthetic-read-token")
        ]
    finally:
        store.reset()


def test_hf_download_error_never_exposes_token(tmp_path, monkeypatch):
    import huggingface_hub

    rag_config = import_module("class.rag.config")
    store.reset()
    monkeypatch.delenv("RAG_FAISS_DIR", raising=False)
    monkeypatch.setattr(rag_config, "has_custom_faiss_dir", lambda: False)
    monkeypatch.setattr(rag_config, "DEFAULT_FAISS_DIR", tmp_path / "deleted_faiss_02")
    monkeypatch.setenv("RAG_HF_REPO", "kimsungil/medterm-faiss")

    secret = "hf_SyntheticSecretTokenValue9876543210"
    monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache", lambda **kwargs: None)

    def fail(**kwargs):
        raise RuntimeError(f"Bearer {secret} rejected")

    monkeypatch.setattr(huggingface_hub, "hf_hub_download", fail)
    try:
        with pytest.raises(store.RagIndexError) as exc_info:
            store.row_chunks()
        assert secret not in str(exc_info.value)
    finally:
        store.reset()
