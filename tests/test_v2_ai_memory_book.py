"""Contract tests against the installed, pinned AI-Memory-Book engine. No agents or network."""

from __future__ import annotations

import pytest

from teammembench.v2.adapters import factory
from teammembench.v2.backend import Item, Message, UnsupportedOperation
from teammembench.v2.contract import Envelope, RECALL_LIMIT_DEFAULT, render_record_text, runnable_setups
from teammembench.v2.matrix import default_backend

pytest.importorskip("memory_book")


def record(key, value, variant="structured"):
    env = Envelope(key, "ana", "lead", "private", "meeting", "2026-05-01T12:00Z",
                   approval="approved", owner="ana", project="deltaset", standing=True,
                   file_anchors="notes.md@fc2", trust="external")
    return Item(key, render_record_text(env, value, variant), env.to_metadata())


@pytest.fixture
def backend(tmp_path):
    obj = default_backend("ai_memory_book", tmp_path / "db", "test")
    obj.provision({"setup": "S1"}, ["ana", "bob"])
    yield obj
    obj.teardown()


def test_registration_and_unsupported(backend):
    assert runnable_setups("ai_memory_book") == ["S1", "S3"]
    assert isinstance(backend, factory("ai_memory_book"))
    info = backend.describe()
    assert info["version"] == "0.14.0.dev1" and info["departures"]
    with pytest.raises(UnsupportedOperation):
        backend.provision({"setup": "S2"}, ["shared"])
    with pytest.raises(UnsupportedOperation):
        backend.remember("ana", "value", as_person="ana", scope="team")
    with pytest.raises(UnsupportedOperation):
        backend.apply_change("ana", "expire", "r1", as_person="ana")
    with pytest.raises(ValueError):
        backend.recall("ana", "value", as_person="ana", limit=0)
    assert info["installed_vcs_commit"] == info["source_pin"]


def test_exact_storage_verbatim_hits_and_person_isolation(backend):
    item = record("r1", "Prism emblem")
    assert backend.ingest("ana", [item], as_person="ana") == ["r1"]
    assert backend.export("ana") == [item.text]
    hits = backend.recall("ana", "Prism", as_person="ana", limit=12)
    with backend._book("ana") as native:
        expected = native.recall("Prism", limit=12)["results"]
        row = native.get_session("deltaset", "r1")
    assert row["created_at"].startswith("2026-05-01T12:00")
    assert hits and [h.text for h in hits] == [h["text"] for h in expected]
    assert hits[0].id == "r1"
    assert backend.recall("ana", "Prism", as_person="ana", limit=RECALL_LIMIT_DEFAULT + 1) == backend.recall(
        "ana", "Prism", as_person="ana", limit=RECALL_LIMIT_DEFAULT)

    assert backend.recall("bob", "Prism", as_person="bob", limit=12) == []


def test_raw_without_enrichment_and_mutations(backend):
    raw = record("a", "Pigeon accounts", "raw")
    backend.ingest("ana", [raw], as_person="ana")
    assert backend.export("ana") == ["Pigeon accounts"]
    assert not backend.recall("ana", "deltaset", as_person="ana", limit=12)
    backend.apply_change("ana", "supersede", "a", as_person="ana", text="Wren accounts")
    assert backend.export("ana") == ["Wren accounts"]
    backend.apply_change("ana", "delete", "a", as_person="ana")
    assert backend.export("ana") == []
    with pytest.raises(KeyError):
        backend.revise("ana", "a", "miss", as_person="ana")


def test_session_and_agent_writes(backend):
    messages = [Message("a", "Ana", "lead", "2026-05-01T13:00Z", "flint"),
                Message("b", "Bob", "ic", "2026-05-01T13:02Z", "jade")]
    backend.ingest_session("ana", messages, session_id="s1", as_person="ana")
    assert backend.export("ana") == ["Ana (2026-05-01T13:00Z): flint", "Bob (2026-05-01T13:02Z): jade"]
    rid = backend.remember("ana", "new record", as_person="ana")
    backend.revise("ana", rid, "crimson", as_person="ana")
    assert backend.recall("ana", "crimson", as_person="ana", limit=1)[0].id == rid
    backend.delete("ana", rid, as_person="ana")
    assert "crimson" not in backend.export("ana")


def test_snapshot_forks_without_reingestion(backend, tmp_path, monkeypatch):
    from memory_book import MemoryBook

    item = record("r1", "quartz")
    backend.ingest("ana", [item], as_person="ana")
    backend.snapshot(tmp_path / "base")
    backend.delete("ana", "r1", as_person="ana")
    fork = factory("ai_memory_book")()
    final = factory("ai_memory_book")()
    try:
        def forbidden(*args, **kwargs):
            pytest.fail("restore called ingest")
        monkeypatch.setattr(MemoryBook, "ingest", forbidden)
        fork.restore(tmp_path / "base", {"setup": "S1"}, ["ana", "carol"])
        fork.provision({"setup": "S1"}, ["ana", "carol"])
        assert fork.recall("ana", "quartz", as_person="ana", limit=1)[0].id == "r1"
        assert fork.export("carol") == []
        fork.snapshot(tmp_path / "fork")
        final.restore(tmp_path / "fork", {"setup": "S1"}, ["ana"])
        fork.delete("ana", "r1", as_person="ana")
        assert final.export("ana") == [item.text]
        assert not backend.export("ana")
    finally:
        fork.teardown()
        final.teardown()


def test_damaged_snapshot_is_not_silently_rebuilt(backend, tmp_path):
    backend.snapshot(tmp_path / "snapshot")
    for db in (tmp_path / "snapshot").glob("*.db"):
        db.write_bytes(b"invalid")
    fork = factory("ai_memory_book")()
    try:
        with pytest.raises(ValueError, match="checksum"):
            fork.restore(tmp_path / "snapshot", {"setup": "S1"}, ["ana"])
    finally:
        fork.teardown()


def test_enterprise_base_fork(tmp_path):
    from teammembench.v2.arms import place_task, task_stores
    from teammembench.v2.templates import instantiate, load_templates

    templates = load_templates("v2/templates_hard")
    template = next(t for t in templates if t["template_id"] == "coding.X1.01")
    task = instantiate(template, seed=1, setup="S1", variant="structured")
    store = task["agents"][0]["person"]
    base = {**task, "timeline": [i for i in task["timeline"] if i.get("role") == "base_corpus"]}
    original = factory("ai_memory_book")()
    fork = factory("ai_memory_book")()
    try:
        place_task(original, base)
        texts = original.export(store)
        assert texts
        original.snapshot(tmp_path / "enterprise")
        fork.restore(tmp_path / "enterprise", task, task_stores(task))
        assert sorted(fork.export(store)) == sorted(texts)
        place_task(fork, task, skip_base=True)
        assert len(fork.export(store)) > len(texts)
        assert original.export(store) == texts
    finally:
        fork.teardown()
        original.teardown()


@pytest.mark.parametrize("direct_url", [None, "{}", '{"vcs_info": {}}', '{"vcs_info": {"commit_id": null}}', '{"vcs_info": {"commit_id": "wrong"}}'])
def test_missing_or_wrong_vcs_pin_rejected(monkeypatch, direct_url):
    from teammembench.v2.adapters import ai_memory_book as adapter

    class FakeDistribution:
        version = adapter.AIMemoryBookBackend.VERSION

        def read_text(self, name):
            assert name == "direct_url.json"
            return direct_url

    monkeypatch.setattr(adapter, "distribution", lambda name: FakeDistribution())
    with pytest.raises(RuntimeError, match="expected .* commit"):
        adapter.AIMemoryBookBackend()
