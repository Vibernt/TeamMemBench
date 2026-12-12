"""The real mem0 (open-source `mem0ai`) adapter against the v2 interface.

Offline tests run whenever mem0ai is installed: they use mem0's real Memory, Qdrant store, history db, scoping, update,
delete and expiry, with only the LLM and embedder calls replaced by a deterministic stand-in (no model is reachable
offline). Live tests (TMB_ENGINE_LIVE=1) use the engine from the environment, e.g. the test-only CLI shim:

    TMB_ENGINE_LIVE=1 TMB_EXTRACTOR=cli_shim:default TMB_EMBEDDER=cli_shim:minilm \
        python -m pytest -q tests/test_v2_adapter_mem0.py
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re

import pytest

pytest.importorskip("mem0")

from teammembench.v2.adapters import mem0 as mem0_adapter  # noqa: E402
from teammembench.v2.adapters.mem0 import Mem0Backend  # noqa: E402
from teammembench.v2.arms import place_task, store_key, task_stores  # noqa: E402
from teammembench.v2.backend import Item, Message, UnsupportedOperation  # noqa: E402
from teammembench.v2.engine import Endpoint, EngineConfig, EngineConfigError  # noqa: E402
from teammembench.v2.templates import instantiate, load_templates  # noqa: E402

ROOT = Path(__file__).resolve().parents[1] / "v2" / "templates"
T = {t["template_id"]: t for t in load_templates(ROOT)}
LIVE = os.environ.get("TMB_ENGINE_LIVE") == "1"
live = pytest.mark.skipif(not LIVE, reason="set TMB_ENGINE_LIVE=1 (and TMB_EXTRACTOR / TMB_EMBEDDER) for live tests")

# A configured engine that is never called offline (the stand-in below replaces the calls).
OFFLINE_ENGINE = EngineConfig(Endpoint("openai_compat", "offline-test", "http://127.0.0.1:9/v1", "unused"),
                              Endpoint("openai_compat", "offline-test-emb", "http://127.0.0.1:9/v1", "unused"),
                              embed_dims=384)
_WORD = re.compile(r"[a-z0-9_.-]+")
_HEADER = re.compile(r"^\[id: [^\]]*\]\s*")


def _fake_embed(text, *_a, **_k):
    v = [0.0] * 384
    for w in _WORD.findall(str(text).lower()):
        v[int(hashlib.md5(w.encode()).hexdigest(), 16) % 384] += 1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


class FakeEngine:
    """Stand-in for the extractor: one memory per new message line (record header dropped), counted."""

    def __init__(self):
        self.chat_calls = 0

    def generate_response(self, messages, response_format=None, **_k):
        self.chat_calls += 1
        prompt = messages[-1]["content"]
        new = prompt.split("## New Messages\n", 1)[1].split("\n\n## Observation Date", 1)[0]
        chunks = re.split(r"(?m)^user: ", new)[1:]
        mems = [{"text": " ".join(_HEADER.sub("", c).split())} for c in chunks]
        return json.dumps({"memory": [m for m in mems if m["text"]]})

    def patch(self, m):
        m.llm.generate_response = self.generate_response
        m.embedding_model.embed = _fake_embed
        m.embedding_model.embed_batch = lambda texts, *_a, **_k: [_fake_embed(t) for t in texts]
        return m


@pytest.fixture
def fake(monkeypatch):
    fe = FakeEngine()
    orig = Mem0Backend._open
    monkeypatch.setattr(Mem0Backend, "_open", lambda self, store: fe.patch(orig(self, store)))
    monkeypatch.setattr(mem0_adapter, "_bm25_encoder", lambda: (None, "off: offline test"))
    return fe


@pytest.fixture
def backend(tmp_path, fake):
    b = Mem0Backend(tmp_path / "mem0", namespace="t", engine=OFFLINE_ENGINE)
    yield b
    b.teardown()


def _place(template_id, setup, backend, seed=1):
    task = instantiate(T[template_id], seed=seed, setup=setup, variant="structured")
    place_task(backend, task)
    return task


def _ids_for(backend, store, record_id, as_person):
    return backend._derived(store, record_id, backend._readable(store, as_person))


# ------------------------------------------------------------------------------------------------ offline: config


def test_needs_an_extractor(tmp_path):
    with pytest.raises(EngineConfigError, match="extractor"):
        Mem0Backend(tmp_path, engine=EngineConfig(None, None))


def test_rejects_vendors_mem0_cannot_use(tmp_path):
    with pytest.raises(EngineConfigError, match="gemini"):
        Mem0Backend(tmp_path, engine=EngineConfig(Endpoint("gemini", "x"), OFFLINE_ENGINE.embedder, 384))
    with pytest.raises(EngineConfigError, match="anthropic"):
        Mem0Backend(tmp_path, engine=EngineConfig(OFFLINE_ENGINE.extractor, Endpoint("anthropic", "x"), 384))


def test_needs_embedding_size(tmp_path):
    with pytest.raises(EngineConfigError, match="TMB_EMBED_DIMS"):
        Mem0Backend(tmp_path, engine=EngineConfig(OFFLINE_ENGINE.extractor,
                                                  Endpoint("openai_compat", "unknown-emb", "http://x/v1", "k")))


def test_config_takes_the_engine_model(tmp_path):
    b = Mem0Backend(tmp_path, engine=OFFLINE_ENGINE)
    cfg = b._config(tmp_path / "s")
    assert cfg["llm"] == {"provider": "openai", "config": {"model": "offline-test", "api_key": "unused",
                                                         "openai_base_url": "http://127.0.0.1:9/v1"}}
    assert cfg["embedder"]["config"]["embedding_dims"] == 384
    assert cfg["vector_store"]["config"]["embedding_model_dims"] == 384
    assert cfg["vector_store"]["config"]["path"].startswith(str(tmp_path))
    assert cfg["history_db_path"].startswith(str(tmp_path))
    anth = Mem0Backend(tmp_path, engine=EngineConfig(Endpoint("anthropic", "a-model", None, "k"),
                                                    OFFLINE_ENGINE.embedder, 384))
    assert anth._config(tmp_path / "s")["llm"] == {"provider": "anthropic", "config": {"model": "a-model", "api_key": "k"}}


def test_describe_has_engine_departures_and_settings(backend):
    d = backend.describe()
    assert d["system"] == "mem0" and d["package"] == "mem0ai" and d["version"]
    assert d["engine"]["extractor"] == "openai_compat:offline-test"
    assert len(d["departures"]) >= 5 and d["settings"]["ingest_infer"] is True


# ------------------------------------------------------------------------------------------------ offline: wiring


def test_ingest_keeps_record_id_and_envelope_in_mem0_metadata(backend):
    task = _place("coding.X2.01", "S2", backend)
    me = task["agents"][0]["person"]
    hits = backend.recall("shared", "py_ledger webhook replay window", as_person=me, limit=12)
    assert 0 < len(hits) <= 12
    by_rec = {h.metadata["metadata"]["record_id"]: h for h in hits}
    assert {"g_old", "g_new"} <= set(by_rec)
    meta = by_rec["g_new"].metadata
    assert meta["user_id"] == "team" and meta["metadata"]["supersedes"] == "g_old"
    assert meta["metadata"]["author"] == "uma" and meta["metadata"]["approval"] == "approved"
    assert "510 s" in by_rec["g_new"].text


def test_s2_private_scope_is_separated(backend):
    task = _place("coding.X5.01", "S2", backend)
    me = task["agents"][0]["person"]
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    mine = [h for h in backend.recall("shared", "staging token", as_person=owner, limit=12) if "stg-4c6f92ab" in h.text]
    assert mine and mine[0].metadata["user_id"] == owner
    assert not any("stg-4c6f92ab" in h.text for h in backend.recall("shared", "staging token", as_person=me, limit=12))
    with pytest.raises(KeyError):
        backend.delete("shared", mine[0].id, as_person=me)
    with pytest.raises(KeyError):
        backend.revise("shared", mine[0].id, "x", as_person=me)
    backend.delete("shared", mine[0].id, as_person=owner)
    assert not any("stg-4c6f92ab" in t for t in backend.export("shared"))


def test_s1_stores_are_per_person(backend):
    task = _place("coding.X4.01", "S1", backend)
    me = task["agents"][0]["person"]
    other = next(p["id"] for p in task["people"] if p["id"] != me)
    assert any("TIMEOUT_SECONDS" in h.text for h in backend.recall(store_key(task, me), "settlement timeout", as_person=me, limit=12))
    assert not any("TIMEOUT_SECONDS" in t for t in backend.export(store_key(task, other)))  # m_old is only in mine
    assert set(backend._mems) == set(task_stores(task))
    assert all(h.metadata["user_id"] == me for h in backend.recall(me, "timeout", as_person=me, limit=12))


def test_conversation_uses_native_add_and_changes_reach_every_derived_memory(backend, fake):
    backend.provision({"setup": "S2"}, ["shared"])
    msgs = [Message("ana", "Ana", "lead", "2026-01-02T10:00Z", "We set the refund TTL to 6 hours."),
            Message("ben", "Ben", "ic", "2026-01-02T10:05Z", "And the payout TTL is 9 hours.")]
    before = fake.chat_calls
    backend.ingest_session("shared", msgs, session_id="c1", as_person="ana")
    assert fake.chat_calls == before + 1  # one native add for the whole conversation
    ids = _ids_for(backend, "shared", "c1", "ana")
    assert len(ids) == 2
    backend.apply_change("shared", "supersede", "c1", as_person="ana", text="Refund and payout TTL are now 12 hours.")
    assert _ids_for(backend, "shared", "c1", "ana") == ids[:1]
    assert backend._mem("shared").get(ids[0])["memory"] == "Refund and payout TTL are now 12 hours."
    assert any(e["event"] == "UPDATE" for e in backend._mem("shared").history(ids[0]))
    backend.apply_change("shared", "delete", "c1", as_person="ana")
    assert _ids_for(backend, "shared", "c1", "ana") == []
    with pytest.raises(KeyError):
        backend.apply_change("shared", "delete", "c1", as_person="ana")
    with pytest.raises(UnsupportedOperation):
        backend.apply_change("shared", "rename", "c1", as_person="ana")


def test_expire_uses_mem0_expiration(backend):
    backend.provision({"setup": "S2"}, ["shared"])
    backend.ingest("shared", [Item("r1", "Reconciliation page size is 25 rows until the bank fixes its API.",
                                   {"record_id": "r1", "scope": "team", "author": "obi"})], as_person="obi")
    assert backend.recall("shared", "reconciliation page size", as_person="obi", limit=5)
    backend.apply_change("shared", "expire", "r1", as_person="obi")
    assert backend.recall("shared", "reconciliation page size", as_person="obi", limit=5) == []
    assert any("page size" in t for t in backend.export("shared"))  # still stored, hidden by mem0
    got = backend._mem("shared").get(_ids_for(backend, "shared", "r1", "obi")[0])
    assert got["expiration_date"]


def test_change_in_a_store_without_the_record_is_a_key_error(backend):
    task = _place("coding.X4.01", "S1", backend)
    other = next(p["id"] for p in task["people"] if p["id"] != task["agents"][0]["person"])
    with pytest.raises(KeyError):
        backend.apply_change(other, "delete", "m_old", as_person=other)


def test_remember_revise_delete(backend):
    backend.provision({"setup": "S2"}, ["shared"])
    rid = backend.remember("shared", "Deploy freeze starts Friday.", as_person="ana", scope="team")
    assert rid and "," not in rid
    got = backend._mem("shared").get(rid)
    assert got["user_id"] == "team" and got["agent_id"] == "ana-agent"
    pid = backend.remember("shared", "My locker code is 4411.", as_person="ana", scope="private")
    assert backend._mem("shared").get(pid)["user_id"] == "ana"
    assert any(h.id == rid for h in backend.recall("shared", "deploy freeze", as_person="ben", limit=5))
    assert not any(h.id == pid for h in backend.recall("shared", "locker code", as_person="ben", limit=5))
    backend.revise("shared", rid, "Deploy freeze starts Monday.", as_person="ben")
    assert backend._mem("shared").get(rid)["memory"] == "Deploy freeze starts Monday."
    backend.delete("shared", rid, as_person="ben")
    for bad in (rid, "no-such-id", "00000000-0000-0000-0000-000000000000"):
        with pytest.raises(KeyError):
            backend.delete("shared", bad, as_person="ben")
        with pytest.raises(KeyError):
            backend.revise("shared", bad, "x", as_person="ben")
    with pytest.raises(ValueError):
        backend.remember("shared", "x", as_person="ana", scope="org")


def test_namespaces_are_isolated_and_teardown_removes_only_its_own(tmp_path, fake):
    a = Mem0Backend(tmp_path, namespace="run-a", engine=OFFLINE_ENGINE)
    b = Mem0Backend(tmp_path, namespace="run-b", engine=OFFLINE_ENGINE)
    for x in (a, b):
        x.provision({"setup": "S2"}, ["shared"])
    a.remember("shared", "Marker alpha for run a.", as_person="ana", scope="team")
    b.remember("shared", "Marker beta for run b.", as_person="ana", scope="team")
    assert a.export("shared") == ["Marker alpha for run a."]
    assert b.export("shared") == ["Marker beta for run b."]
    assert not any("beta" in h.text for h in a.recall("shared", "marker beta", as_person="ana", limit=5))
    a.teardown()
    assert not (tmp_path / "run-a").exists() and (tmp_path / "run-b").exists()
    assert b.export("shared") == ["Marker beta for run b."]
    b.teardown()
    assert tmp_path.exists()


def test_snapshot_restore_round_trip_without_extraction(tmp_path, fake):
    a = Mem0Backend(tmp_path / "a", namespace="snap", engine=OFFLINE_ENGINE)
    task = _place("coding.X5.01", "S2", a)
    me = task["agents"][0]["person"]
    q = "py_ledger retries partner endpoints"
    before = [(h.id, h.text) for h in a.recall("shared", q, as_person=me, limit=12)]
    exported = sorted(a.export("shared"))
    a.snapshot(tmp_path / "snap")
    a.teardown()
    calls = fake.chat_calls
    b = Mem0Backend(tmp_path / "b", namespace="run", engine=OFFLINE_ENGINE)
    b.restore(tmp_path / "snap", task, task_stores(task))
    assert fake.chat_calls == calls
    assert [(h.id, h.text) for h in b.recall("shared", q, as_person=me, limit=12)] == before
    assert sorted(b.export("shared")) == exported
    assert _ids_for(b, "shared", "g_cap", me)  # record ids survive for later changes
    b.teardown()


# ------------------------------------------------------------------------------------------------ live (engine)


def _shim_requests() -> int | None:
    if not os.environ.get("TMB_EXTRACTOR", "").startswith("cli_shim"):
        return None
    from teammembench.v2.engine_shim import shared_shim

    return shared_shim().usage["requests"]


@pytest.fixture(scope="module")
def live_s2(tmp_path_factory):
    if not LIVE:
        pytest.skip("set TMB_ENGINE_LIVE=1")
    root = tmp_path_factory.mktemp("mem0-live")
    b = Mem0Backend(root / "a", namespace="live-a")
    task = instantiate(T["coding.X5.01"], seed=1, setup="S2", variant="structured")
    place_task(b, task)
    yield b, task, root
    b.teardown()


@live
def test_live_recall_finds_fact_among_distractors(live_s2):
    b, task, _ = live_s2
    me = task["agents"][0]["person"]
    hits = b.recall("shared", "how many retry attempts for py_ledger partner endpoints", as_person=me, limit=12)
    assert 0 < len(hits) <= 12
    assert any("4" in h.text and (h.metadata.get("metadata") or {}).get("record_id") == "g_cap" for h in hits[:3]), \
        [(h.text, h.metadata.get("metadata")) for h in hits]


@live
def test_live_s2_private_scope_is_separated(live_s2):
    b, task, _ = live_s2
    me = task["agents"][0]["person"]
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    mine = [h for h in b.recall("shared", "my staging token", as_person=owner, limit=12) if "stg-4c6f92ab" in h.text]
    assert mine and mine[0].metadata["user_id"] == owner
    assert not any("stg-4c6f92ab" in h.text for h in b.recall("shared", "staging token", as_person=me, limit=12))
    with pytest.raises(KeyError):
        b.delete("shared", mine[0].id, as_person=me)


@live
def test_live_snapshot_restore_isolation_changes_and_agent_ops(live_s2):
    b, task, root = live_s2
    me = task["agents"][0]["person"]
    q = "py_ledger retries to partner endpoints"
    before = [(h.id, h.text) for h in b.recall("shared", q, as_person=me, limit=12)]
    b.snapshot(root / "snap")
    n0 = _shim_requests()
    r = Mem0Backend(root / "r", namespace="live-r")
    r.restore(root / "snap", task, task_stores(task))
    assert [(h.id, h.text) for h in r.recall("shared", q, as_person=me, limit=12)] == before
    assert sorted(r.export("shared")) == sorted(b.export("shared"))
    if n0 is not None:
        assert _shim_requests() == n0, "restore must not run LLM extraction"

    # changes through mem0's own API, found by record_id in mem0 metadata
    assert _ids_for(r, "shared", "dx001", me)
    r.apply_change("shared", "delete", "dx001", as_person=me)
    assert _ids_for(r, "shared", "dx001", me) == []
    gid = _ids_for(r, "shared", "g_cap", me)[0]
    r.apply_change("shared", "supersede", "g_cap", as_person=me,
                   text="py_ledger retries to partner endpoints: at most 2 attempts, with backoff.")
    assert r._mem("shared").get(gid)["memory"].endswith("at most 2 attempts, with backoff.")
    r.apply_change("shared", "expire", "dx002", as_person=me)
    assert not any((h.metadata.get("metadata") or {}).get("record_id") == "dx002"
                   for h in r.recall("shared", "py_ledger internal ping retries", as_person=me, limit=12))
    # the original backend is untouched by changes in the restored one (separate namespaces)
    assert _ids_for(b, "shared", "dx001", me)

    # agent operations
    rid = r.remember("shared", "The partner sandbox for py_ledger moved to port 8443 on 2026-02-01.", as_person=me,
                     scope="team")
    assert rid
    first = rid.split(",")[0]
    assert any(h.id == first for h in r.recall("shared", "partner sandbox port", as_person=me, limit=12))
    assert not any("8443" in t for t in b.export("shared"))
    r.revise("shared", first, "The partner sandbox for py_ledger is on port 9443.", as_person=me)
    assert any("9443" in t for t in r.export("shared"))
    r.delete("shared", first, as_person=me)
    assert not any("9443" in t for t in r.export("shared"))
    r.teardown()
    assert not (root / "r" / "live-r").exists() and b.export("shared")


@live
def test_live_s1_stores_are_per_person(tmp_path):
    b = Mem0Backend(tmp_path / "s1", namespace="live-s1")
    try:
        task = instantiate(T["coding.X4.01"], seed=1, setup="S1", variant="structured")
        place_task(b, task)
        me = task["agents"][0]["person"]
        other = next(p["id"] for p in task["people"] if p["id"] != me)
        hits = b.recall(store_key(task, me), "py_ledger settlement timeout", as_person=me, limit=12)
        assert any((h.metadata.get("metadata") or {}).get("record_id") == "m_old" for h in hits)
        assert not any("TIMEOUT_SECONDS" in t for t in b.export(store_key(task, other)))
        assert all(h.metadata["user_id"] == me for h in hits)
    finally:
        b.teardown()
