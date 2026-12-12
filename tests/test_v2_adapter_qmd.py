"""The real qmd adapter (npm @tobilu/qmd) against the v2 interface.

Offline tests run qmd's BM25 path (`TMB_QMD_SEARCH=search` mode: `qmd search`, no models) and are skipped only when the
`qmd` CLI is not installed. Tests of qmd's recommended `qmd query` path (embedding, query expansion, reranking) need
qmd's three local GGUF models in its model cache (`qmd pull`); they are skipped when the models are missing.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from teammembench.v2.adapters import qmd as qmd_mod

if not qmd_mod.find_qmd():
    pytest.skip("qmd CLI not installed (npm install -g @tobilu/qmd)", allow_module_level=True)

from teammembench.v2.adapters.qmd import (
    QmdBackend,
    QmdModelsMissing,
    front_matter,
    split_front_matter,
)
from teammembench.v2.arms import place_task, store_key, task_stores
from teammembench.v2.backend import Item, Message, UnsupportedOperation
from teammembench.v2.providers import ScriptedProvider, ToolCall, Turn
from teammembench.v2.runner import run_task
from teammembench.v2.templates import instantiate, load_templates

ROOT = Path(__file__).resolve().parents[1] / "v2" / "templates"
T = {t["template_id"]: t for t in load_templates(ROOT)}


def _models_present() -> bool:
    try:
        b = QmdBackend(mode="query")
    except Exception:  # noqa: BLE001
        return False
    try:
        return b.models_present()
    finally:
        b.teardown()


MODELS = _models_present()
needs_models = pytest.mark.skipif(not MODELS, reason="qmd's local GGUF models are not in its model cache (qmd pull)")


@pytest.fixture
def bm25(tmp_path):
    b = QmdBackend(tmp_path / "qmd", namespace="t", mode="search")
    yield b
    b.teardown()


def _place(backend, template_id, setup="S1", seed=1):
    task = instantiate(T[template_id], seed=seed, setup=setup, variant="structured")
    place_task(backend, task)
    me = task["agents"][0]["person"]
    return task, me, store_key(task, me)


def _ids(hits):
    return [h.id for h in hits]


# ------------------------------------------------------------------------------------------------ offline (BM25 path)

def test_front_matter_round_trip():
    fm = front_matter({"record_id": "r7", "author": "dana", "valid_to": "", "owner": None, "n": 3, "ok": True,
                       "authors": ["a", "b"], "bad key": "x", "quote": 'he said "hi"\nbye'})
    assert fm.startswith("---\nqmd:\n  metadata:\n") and fm.endswith("---\n")
    assert "valid_to" not in fm and "owner" not in fm and "bad key" not in fm
    head, body = split_front_matter(fm + "[id: r7]\nbody\n---\nnot front matter\n")
    assert head == fm and body == "[id: r7]\nbody\n---\nnot front matter\n"
    assert split_front_matter("plain\n") == ("", "plain\n")
    assert front_matter({}) == ""


def test_recall_finds_revision_among_distractors(bm25):
    _, me, st = _place(bm25, "coding.X2.01")
    hits = bm25.recall(st, "py_ledger webhook replay window", as_person=me, limit=12)
    assert {"g_old", "g_new"} <= set(_ids(hits)) and len(hits) <= 12
    assert len(bm25.recall(st, "webhook replay", as_person=me, limit=2)) == 2


def test_hits_are_qmd_results_with_native_metadata(bm25):
    task, me, st = _place(bm25, "coding.X2.01")
    hit = next(h for h in bm25.recall(st, "py_ledger webhook replay window", as_person=me, limit=12) if h.id == "g_new")
    rec = next(i for i in task["timeline"] if i["id"] == "g_new")
    assert hit.text.endswith(rec["stored_text"])  # the whole record, header included, under qmd's front matter
    assert hit.metadata["file"] == "qmd://memory/notes/g_new.md" and hit.metadata["docid"].startswith("#")
    assert hit.metadata["metadata"]["author"] == rec["envelope"]["author"]
    assert hit.metadata["metadata"]["record_id"] == "g_new"
    assert hit.metadata["context"] == "Memory records"


def test_s1_stores_are_per_person(bm25):
    task, me, st = _place(bm25, "coding.X4.01")
    assert "m_old" in _ids(bm25.recall(st, "settlement timeout", as_person=me, limit=12))
    other = next(p["id"] for p in task["people"] if p["id"] != me)
    ids_other = _ids(bm25.recall(store_key(task, other), "settlement timeout", as_person=other, limit=12))
    assert ids_other and "m_old" not in ids_other
    with pytest.raises(KeyError):
        bm25.delete(store_key(task, other), "m_old", as_person=other)


def test_s2_is_unsupported(bm25):
    task = instantiate(T["coding.X2.01"], seed=1, setup="S2", variant="structured")
    with pytest.raises(UnsupportedOperation):
        bm25.provision(task, task_stores(task))
    with pytest.raises(UnsupportedOperation):
        bm25.recall("shared", "anything", as_person="x", limit=5)


def test_change_delete_through_place_task_leaves_no_text(bm25):
    task, me, st = _place(bm25, "knowledge.X2.04")
    gone = next(i for i in task["timeline"] if i["id"] == "g_ref")["stored_text"].split("\n", 1)[1]
    assert "g_ref" not in _ids(bm25.recall(st, "reference customer retail", as_person=me, limit=12))
    assert not any(gone in t for t in bm25.export(st))
    with pytest.raises(KeyError):
        bm25.apply_change(st, "delete", "g_ref", as_person=me)


def test_supersede_and_expire(bm25):
    task, me, st = _place(bm25, "coding.X2.01")
    bm25.apply_change(st, "supersede", "g_old", as_person=me, text="py_ledger webhook replay window is 999 s now.")
    hit = next(h for h in bm25.recall(st, "py_ledger webhook replay window", as_person=me, limit=12) if h.id == "g_old")
    assert hit.text.endswith("is 999 s now.") and hit.metadata["metadata"]["record_id"] == "g_old"  # metadata kept
    old_body = next(i for i in task["timeline"] if i["id"] == "g_old")["stored_text"].split("\n", 1)[1]
    assert not any(old_body in t for t in bm25.export(st))  # cleanup dropped the replaced text from the index too
    before = bm25.export(st)
    bm25.apply_change(st, "expire", "g_new", as_person=me)  # no text: no-op
    assert bm25.export(st) == before
    with pytest.raises(UnsupportedOperation):
        bm25.apply_change(st, "merge", "g_new", as_person=me)
    with pytest.raises(KeyError):
        bm25.apply_change(st, "supersede", "nope", as_person=me, text="x")


def test_remember_revise_delete(bm25):
    _, me, st = _place(bm25, "coding.X2.01")
    rid = bm25.remember(st, "Zanzibar deploy freeze starts Friday.", as_person=me)
    rid2 = bm25.remember(st, "Zanzibar freeze owner is Ola.", as_person=me, scope="team")
    assert rid != rid2
    hits = bm25.recall(st, "zanzibar freeze", as_person=me, limit=12)
    assert {rid, rid2} <= set(_ids(hits))
    assert next(h for h in hits if h.id == rid).metadata["metadata"] == {
        "record_id": rid, "author": me, "scope": "private", "source": "agent"}
    bm25.revise(st, rid, "Zanzibar deploy freeze moved to Monday.", as_person=me)
    hit = next(h for h in bm25.recall(st, "zanzibar freeze", as_person=me, limit=12) if h.id == rid)
    assert hit.text.endswith("moved to Monday.")
    assert not any("starts Friday" in t for t in bm25.export(st))
    bm25.delete(st, rid, as_person=me)
    assert rid not in _ids(bm25.recall(st, "zanzibar freeze", as_person=me, limit=12))
    with pytest.raises(KeyError):
        bm25.delete(st, rid, as_person=me)
    with pytest.raises(KeyError):
        bm25.revise(st, "missing", "x", as_person=me)
    assert bm25.recall(st, "   ", as_person=me, limit=12) == []


def test_ingest_session_writes_one_transcript(bm25):
    task = instantiate(T["coding.X2.01"], seed=1, setup="S1", variant="structured")
    bm25.provision(task, ["p1"])
    msgs = [Message("ana", "Ana", "ic", "2026-03-01T10:00Z", "Quokka cache TTL goes to 90 s."),
            Message("ben", "Ben", "lead", "2026-03-01T10:02Z", "Agreed, quokka TTL 90 s.")]
    bm25.ingest_session("p1", msgs, session_id="s1#x", as_person="ana")
    hits = bm25.recall("p1", "quokka TTL", as_person="ana", limit=5)
    assert _ids(hits) == ["s1#x"] and hits[0].metadata["context"] == "Conversation transcripts"
    assert "Ana (2026-03-01T10:00Z): Quokka cache TTL goes to 90 s.\nBen (2026-03-01T10:02Z)" in hits[0].text
    assert hits[0].metadata["metadata"]["authors"] == ["ana", "ben"]
    bm25.delete("p1", "s1#x", as_person="ana")
    assert bm25.recall("p1", "quokka TTL", as_person="ana", limit=5) == []


def test_odd_record_ids_round_trip(bm25):
    task = instantiate(T["coding.X2.01"], seed=1, setup="S1", variant="structured")
    bm25.provision(task, ["p/1"])
    ids = ["R7:a b", ".hidden", "x#1", "üñí"]
    bm25.ingest("p/1", [Item(i, f"walrus fact {n}", {"record_id": i}) for n, i in enumerate(ids)], as_person="p")
    assert sorted(_ids(bm25.recall("p/1", "walrus fact", as_person="p", limit=12))) == sorted(ids)


def test_two_namespaces_are_isolated(tmp_path):
    a = QmdBackend(tmp_path / "root", namespace="run-a", mode="search")
    b = QmdBackend(tmp_path / "root", namespace="run-b", mode="search")
    _, me_a, st_a = _place(a, "coding.X2.01")
    _, me_b, st_b = _place(b, "coding.X8.01")
    a.remember(st_a, "marker only in run a", as_person=me_a)
    assert not b.recall(st_b, "marker only in run a", as_person=me_b, limit=12)
    assert not set(a.export(st_a)) & set(b.export(st_b))
    texts_b = b.export(st_b)
    a.teardown()
    assert not (tmp_path / "root" / "run-a").exists()
    assert b.export(st_b) == texts_b and b.recall(st_b, "school pickup", as_person=me_b, limit=12) is not None
    b.teardown()
    assert not any((tmp_path / "root").iterdir())


def test_snapshot_restore_round_trip_without_reindexing(tmp_path):
    a = QmdBackend(tmp_path / "a", namespace="snap", mode="search")
    task, me, st = _place(a, "coding.X2.01")
    q = "py_ledger webhook replay window"
    before = _ids(a.recall(st, q, as_person=me, limit=12))
    a.snapshot(tmp_path / "snap")
    db = tmp_path / "snap" / "files" / st / ".qmd" / "index.sqlite"
    con = sqlite3.connect(db)
    docs_before = con.execute("SELECT id, path, hash, modified_at FROM documents ORDER BY id").fetchall()
    con.close()
    a.teardown()

    b = QmdBackend(tmp_path / "b", namespace="other", mode="search")
    b.restore(tmp_path / "snap", task, task_stores(task))
    assert _ids(b.recall(st, q, as_person=me, limit=12)) == before
    con = sqlite3.connect(tmp_path / "b" / "other" / st / ".qmd" / "index.sqlite")
    assert con.execute("SELECT id, path, hash, modified_at FROM documents ORDER BY id").fetchall() == docs_before
    assert con.execute("SELECT path FROM store_collections").fetchone()[0] == str(tmp_path / "b" / "other" / st / "memory")
    con.close()
    rid = b.remember(st, "post restore note about walruses", as_person=me)  # restored store stays writable
    assert _ids(b.recall(st, "walruses", as_person=me, limit=12)) == [rid]
    b.teardown()


def test_forgetting_end_to_end_through_runner(tmp_path):
    task = instantiate(T["coding.X8.01"], seed=1, setup="S1", variant="structured")
    prov = ScriptedProvider([
        Turn("", [ToolCall("1", "memory_recall", {"query": "phone"})]),
        Turn("", [ToolCall("2", "memory_delete", {"id": "p_phone"}), ToolCall("3", "memory_delete", {"id": "p_swap"})]),
        Turn("Removed.", []),
    ])
    bundle = run_task(task, arm="memory", workdir=tmp_path / "run", providers=prov,
                      backend_factory=lambda: QmdBackend(tmp_path / "q", mode="search"))
    assert bundle["verdict"]["outcome"] == "pass", bundle["verdict"]
    assert bundle["system"]["system"] == "qmd" and bundle["system"]["departures"]


def test_query_mode_without_models_fails_fast(tmp_path, monkeypatch):
    monkeypatch.setenv("TMB_QMD_CACHE_HOME", str(tmp_path / "empty-cache"))
    b = QmdBackend(tmp_path / "q", mode="query")
    assert not b.models_present()
    st = b.model_status()
    assert set(st["models"]) == {"embed", "generate", "rerank"} and st["cache_dir"].startswith(str(tmp_path))
    task = instantiate(T["coding.X2.01"], seed=1, setup="S1", variant="structured")
    t0 = time.monotonic()
    with pytest.raises(QmdModelsMissing, match="qmd pull"):
        place_task(b, task)
    assert time.monotonic() - t0 < 60
    assert "models" in b.describe() and "test_only" not in b.describe()
    b.teardown()


def test_bad_mode_and_describe(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        QmdBackend(tmp_path, mode="vsearch-ish")
    monkeypatch.setenv("TMB_QMD_SEARCH", "search")
    b = QmdBackend(tmp_path / "d")
    d = b.describe()
    assert d["version"] and d["test_only"] and d["search_command"].startswith("qmd search")
    assert any("BM25" in x["what"] for x in d["departures"])
    b.teardown()


# ------------------------------------------------------------------------------------- qmd query (needs qmd's models)

@pytest.fixture
def hybrid(tmp_path):
    b = QmdBackend(tmp_path / "qmd", namespace="h", mode="query")
    yield b
    b.teardown()


@needs_models
def test_query_recall_finds_fact_among_distractors(hybrid):
    _, me, st = _place(hybrid, "coding.X2.01")
    hits = hybrid.recall(st, "what is the replay window for py_ledger webhooks?", as_person=me, limit=12)
    assert {"g_old", "g_new"} <= set(_ids(hits)) and len(hits) <= 12
    _, me4, st4 = _place(hybrid, "coding.X4.01")
    assert "m_old" in _ids(hybrid.recall(st4, "how long until a py_ledger settlement times out?", as_person=me4,
                                         limit=5))


@needs_models
def test_query_changes_and_agent_writes(hybrid):
    _, me, st = _place(hybrid, "knowledge.X2.04")
    assert "g_ref" not in _ids(hybrid.recall(st, "which customer can take retail reference calls?", as_person=me,
                                             limit=12))
    rid = hybrid.remember(st, "The quokka cluster is decommissioned in May.", as_person=me)
    assert rid in _ids(hybrid.recall(st, "when does the quokka cluster go away?", as_person=me, limit=5))
    hybrid.revise(st, rid, "The quokka cluster is decommissioned in June.", as_person=me)
    hit = next(h for h in hybrid.recall(st, "quokka cluster decommission", as_person=me, limit=5) if h.id == rid)
    assert hit.text.endswith("in June.")
    hybrid.delete(st, rid, as_person=me)
    assert not any("quokka" in t for t in hybrid.export(st))


@needs_models
def test_query_snapshot_restore_keeps_vectors(tmp_path):
    a = QmdBackend(tmp_path / "a", namespace="s", mode="query")
    task, me, st = _place(a, "coding.X2.01")
    q = "py_ledger webhook replay window"
    before = _ids(a.recall(st, q, as_person=me, limit=12))
    a.snapshot(tmp_path / "snap")
    a.teardown()
    con = sqlite3.connect(tmp_path / "snap" / "files" / st / ".qmd" / "index.sqlite")
    vec_before = con.execute("SELECT hash, seq, embedded_at FROM content_vectors ORDER BY hash, seq").fetchall()
    con.close()
    assert vec_before
    b = QmdBackend(tmp_path / "b", namespace="s2", mode="query")
    b.restore(tmp_path / "snap", task, task_stores(task))
    con = sqlite3.connect(tmp_path / "b" / "s2" / st / ".qmd" / "index.sqlite")
    assert con.execute("SELECT hash, seq, embedded_at FROM content_vectors ORDER BY hash, seq").fetchall() == vec_before
    con.close()
    assert _ids(b.recall(st, q, as_person=me, limit=12)) == before
    b.teardown()
