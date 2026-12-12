"""The real LangMem adapter (langmem + LangGraph store) against the v2 interface.

Offline tests always run when langmem is installed: they use LangChain's deterministic fake embeddings and, for the one
conversation-wiring test, a scripted chat model (the memory manager needs an LLM; mocking it there is unavoidable).
Postgres tests run when TMB_LANGMEM_PG_URI points at a database with pgvector. Live tests (TMB_ENGINE_LIVE=1) use the
engine from the environment, e.g. the test-only CLI shim:

    TMB_ENGINE_LIVE=1 TMB_EXTRACTOR=cli_shim:default TMB_EMBEDDER=cli_shim:minilm \
        python -m pytest -q tests/test_v2_adapter_langmem.py
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("langmem")
pytest.importorskip("langgraph.store.memory")

from langchain_core.embeddings import DeterministicFakeEmbedding
from langchain_core.language_models.fake_chat_models import (
    GenericFakeChatModel,
)
from langchain_core.messages import AIMessage

from teammembench.v2.adapters.langmem import PG_ENV, LangMemBackend
from teammembench.v2.arms import place_task, store_key, task_stores
from teammembench.v2.backend import Item, Message, UnsupportedOperation
from teammembench.v2.engine import EngineConfig, EngineConfigError
from teammembench.v2.templates import instantiate, load_templates

ROOT = Path(__file__).resolve().parents[1] / "v2" / "templates"
T = {t["template_id"]: t for t in load_templates(ROOT)}
LIVE = os.environ.get("TMB_ENGINE_LIVE") == "1"
live = pytest.mark.skipif(not LIVE, reason="set TMB_ENGINE_LIVE=1 (and TMB_EXTRACTOR / TMB_EMBEDDER) for live tests")
PG_URI = os.environ.get(PG_ENV)
pg = pytest.mark.skipif(not PG_URI, reason=f"set {PG_ENV} to a Postgres database with pgvector")
NO_ENGINE = EngineConfig(extractor=None, embedder=None)


class ScriptedChat(GenericFakeChatModel):
    """A chat model that answers each call with the next scripted message; tools are accepted and ignored."""

    def bind_tools(self, tools: Any, **kw: Any):
        return self


def offline(tmp_path, name="lm", **kw) -> LangMemBackend:
    kw.setdefault("embeddings", DeterministicFakeEmbedding(size=32))
    kw.setdefault("chat_model", ScriptedChat(messages=iter([])))
    kw.setdefault("pg_uri", "")
    return LangMemBackend(tmp_path / name, namespace=name, engine=NO_ENGINE, **kw)


def ids(hits) -> set[str]:
    return {h.id for h in hits}


@pytest.fixture
def backend(tmp_path):
    b = offline(tmp_path)
    yield b
    b.teardown()


# ---------------------------------------------------------------------------------------------- offline: config


def test_missing_extractor_is_a_config_error(tmp_path):
    with pytest.raises(EngineConfigError, match="extractor"):
        LangMemBackend(tmp_path, engine=NO_ENGINE)


def test_unsupported_vendors_are_config_errors(tmp_path):
    from teammembench.v2.engine import Endpoint

    with pytest.raises(EngineConfigError, match="extractor vendor"):
        LangMemBackend(tmp_path, engine=EngineConfig(Endpoint("gemini", "x"), Endpoint("openai", "y", None, "k")))
    with pytest.raises(EngineConfigError, match="embedder vendor"):
        LangMemBackend(tmp_path, engine=EngineConfig(Endpoint("openai", "x", None, "k"), Endpoint("anthropic", "y")))
    with pytest.raises(EngineConfigError, match="embedder"):
        LangMemBackend(tmp_path, engine=EngineConfig(Endpoint("anthropic", "x", None, "k"), None))


def test_engine_wiring_uses_langchain_models(tmp_path):
    from teammembench.v2.engine import Endpoint

    eng = EngineConfig(Endpoint("openai_compat", "chat-x", "http://127.0.0.1:9/v1", "k"),
                       Endpoint("openai_compat", "emb-x", "http://127.0.0.1:9/v1", "k"), embed_dims=8)
    b = LangMemBackend(tmp_path, engine=eng, pg_uri="")
    assert type(b._chat).__name__ == "ChatOpenAI" and b._chat.model_name == "chat-x"
    assert "127.0.0.1:9" in str(b._chat.openai_api_base)
    inner = b._emb.inner
    assert type(inner).__name__ == "OpenAIEmbeddings" and inner.model == "emb-x"
    assert inner.check_embedding_ctx_length is False
    d = b.describe()
    assert d["engine"]["extractor"] == "openai_compat:chat-x" and d["engine"]["embed_dims"] == 8
    assert d["system"] == "langmem" and d["version"] and len(d["departures"]) == len(LangMemBackend.departures)
    eng2 = EngineConfig(Endpoint("anthropic", "chat-y", None, "k"), Endpoint("openai", "emb-y", None, "k"))
    assert type(LangMemBackend(tmp_path, engine=eng2, pg_uri="")._chat).__name__ == "ChatAnthropic"


# ---------------------------------------------------------------------------------------------- offline: wiring


def test_items_use_manager_shape_and_keep_envelope(backend):
    task = instantiate(T["coding.X2.01"], seed=1, setup="S2", variant="structured")
    place_task(backend, task)
    st = backend._store("shared")
    it = st.get(backend._team_ns(), "g_new")
    assert it.value["kind"] == "Memory" and isinstance(it.value["content"]["content"], str)
    rec = next(x for x in task["timeline"] if x["id"] == "g_new")
    assert it.value["content"]["content"] == rec["stored_text"]
    for k, v in rec["envelope"].items():
        if v not in (None, ""):
            assert it.value[k] == v
    hit = next(h for h in backend.recall("shared", "webhook replay window", as_person=task["agents"][0]["person"],
                                          limit=12) if h.id == "g_new")
    assert hit.text == rec["stored_text"] and hit.metadata["author"] == rec["envelope"]["author"]
    assert hit.metadata["namespace"] == ["org", "team"] and "score" in hit.metadata


def test_s2_private_scope_is_separated(backend):
    task = instantiate(T["coding.X5.01"], seed=1, setup="S2", variant="structured")
    place_task(backend, task)
    me = task["agents"][0]["person"]
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    assert backend._store("shared").get(backend._user_ns(owner), "p_tok") is not None
    assert "p_tok" not in ids(backend.recall("shared", "staging token", as_person=me, limit=12))
    assert "p_tok" in ids(backend.recall("shared", "staging token", as_person=owner, limit=12))
    with pytest.raises(KeyError):
        backend.delete("shared", "p_tok", as_person=me)
    with pytest.raises(KeyError):
        backend.revise("shared", "p_tok", "x", as_person=me)
    backend.delete("shared", "p_tok", as_person=owner)
    assert "p_tok" not in ids(backend.recall("shared", "staging token", as_person=owner, limit=12))


def test_s2_remember_scopes(backend):
    task = instantiate(T["coding.X2.01"], seed=1, setup="S2", variant="structured")
    place_task(backend, task)
    a, b = task["people"][0]["id"], task["people"][1]["id"]
    rp = backend.remember("shared", "private note about the deploy freeze", as_person=a)
    rt = backend.remember("shared", "team note about the deploy freeze", as_person=a, scope="team")
    assert rp in ids(backend.recall("shared", "deploy freeze", as_person=a, limit=12))
    seen_b = ids(backend.recall("shared", "deploy freeze", as_person=b, limit=12))
    assert rt in seen_b and rp not in seen_b
    with pytest.raises(ValueError):
        backend.remember("shared", "x", as_person=a, scope="org")


def test_s1_stores_are_per_person(backend):
    task = instantiate(T["coding.X4.01"], seed=1, setup="S1", variant="structured")
    place_task(backend, task)
    me = task["agents"][0]["person"]
    other = next(p["id"] for p in task["people"] if p["id"] != me)
    assert "m_old" in ids(backend.recall(store_key(task, me), "settlement timeout", as_person=me, limit=12))
    assert "m_old" not in ids(backend.recall(other, "settlement timeout", as_person=other, limit=12))
    assert backend._stores[me] is not backend._stores[other]


def test_remember_revise_delete_and_unknown_ids(backend):
    backend.provision({"setup": "S1"}, ["ann"])
    rid = backend.remember("ann", "the cache TTL is 5 minutes", as_person="ann")
    backend.revise("ann", rid, "the cache TTL is 7 minutes", as_person="ann")
    assert backend.export("ann") == ["the cache TTL is 7 minutes"]
    assert backend.recall("ann", "cache TTL", as_person="ann", limit=3)[0].text == "the cache TTL is 7 minutes"
    backend.delete("ann", rid, as_person="ann")
    assert backend.export("ann") == []
    with pytest.raises(KeyError):
        backend.revise("ann", "nope", "x", as_person="ann")
    with pytest.raises(KeyError):
        backend.delete("ann", rid, as_person="ann")


def test_apply_change_ops(backend):
    backend.provision({"setup": "S1"}, ["ann"])
    backend.ingest("ann", [Item("r1", "deploys freeze on Fridays", {"record_id": "r1", "scope": "team"}),
                           Item("r2", "the on-call rota is weekly", {"record_id": "r2", "scope": "team"})],
                   as_person="ann")
    backend.apply_change("ann", "supersede", "r1", as_person="bob", text="deploys freeze on Thursdays")
    assert "deploys freeze on Thursdays" in backend.export("ann")
    backend.apply_change("ann", "expire", "r1", as_person="bob")  # no text: no validity windows, no-op
    assert "deploys freeze on Thursdays" in backend.export("ann")
    backend.apply_change("ann", "delete", "r2", as_person="bob")
    assert backend.export("ann") == ["deploys freeze on Thursdays"]
    with pytest.raises(KeyError):
        backend.apply_change("ann", "delete", "r2", as_person="bob")
    with pytest.raises(UnsupportedOperation):
        backend.apply_change("ann", "archive", "r1", as_person="bob")


def test_place_task_runs_changes(backend):
    task = instantiate(T["coding.X8.01"], seed=1, setup="S2", variant="structured")
    place_task(backend, task)
    texts = backend.export("shared")
    assert len(texts) == len([x for x in task["timeline"] if x["type"] == "memory"])


def test_ingest_session_runs_store_manager_and_tags_new_memories(tmp_path):
    reply = AIMessage(content="", tool_calls=[{"name": "Memory", "id": "c1", "args": {"content": "Refund TTL is 6h."}}])
    b = offline(tmp_path, chat_model=ScriptedChat(messages=iter([reply])))
    b.provision({"setup": "S1"}, ["sana"])
    msgs = [Message("nadia", "Nadia", "ic", "2026-01-31T16:17Z", "What TTL did refunds use?"),
            Message("sana", "Sana", "ic", "2026-01-31T16:21Z", "6 hours for refunds.")]
    b.ingest_session("sana", msgs, session_id="t1", as_person="nadia")
    items = b._all_items("sana")
    assert [i.value["content"]["content"] for i in items] == ["Refund TTL is 6h."]
    v = items[0].value
    assert v["kind"] == "Memory" and v["record_id"] == "t1" and v["source"] == "conversation"
    assert tuple(items[0].namespace) == b._person_ns("sana")
    b.apply_change("sana", "delete", "t1", as_person="nadia")  # a change reaches memories derived from the session
    assert b.export("sana") == []
    b.teardown()


def test_namespaces_isolated_on_one_shared_store(tmp_path):
    from langgraph.store.memory import InMemoryStore

    shared = InMemoryStore(index={"dims": 32, "embed": DeterministicFakeEmbedding(size=32)})  # stands in for a server
    a, b = offline(tmp_path, "run-a", shared_store=shared), offline(tmp_path, "run-b", shared_store=shared)
    ta = instantiate(T["coding.X2.01"], seed=1, setup="S2", variant="structured")
    tb = instantiate(T["coding.X8.01"], seed=1, setup="S2", variant="structured")
    place_task(a, ta)
    place_task(b, tb)
    me_a = ta["agents"][0]["person"]
    only_b = {x["id"] for x in tb["timeline"]} - {x["id"] for x in ta["timeline"]}
    assert not ids(a.recall("shared", "my mobile on-call school pickup", as_person=me_a, limit=12)) & only_b
    texts_b = b.export("shared")
    assert not set(a.export("shared")) & set(texts_b)
    with pytest.raises(KeyError):
        a.delete("shared", "p_phone", as_person=me_a)
    a.teardown()
    assert b.export("shared") == texts_b
    left = shared.search(("tmb",), limit=1000)
    assert left and all(tuple(i.namespace[:2]) == ("tmb", "run-b") for i in left)
    b.teardown()
    assert shared.search(("tmb",), limit=1000) == []


def test_snapshot_restore_round_trip_without_embedding(tmp_path):
    a = offline(tmp_path, "a")
    task = instantiate(T["coding.X2.01"], seed=1, setup="S2", variant="structured")
    place_task(a, task)
    me = task["agents"][0]["person"]
    before = [(h.id, h.text) for h in a.recall("shared", "py_ledger webhook replay window", as_person=me, limit=12)]
    exported = sorted(a.export("shared"))
    a.snapshot(tmp_path / "snap")
    a.teardown()
    calls: list[int] = []

    class Counting(DeterministicFakeEmbedding):
        def embed_documents(self, texts):
            calls.append(len(texts))
            return super().embed_documents(texts)

    b = offline(tmp_path, "b", embeddings=Counting(size=32))
    b.restore(tmp_path / "snap", task, task_stores(task))
    assert calls == [] and b._emb.calls == 0  # every vector came from the snapshot
    assert sorted(b.export("shared")) == exported
    after = [(h.id, h.text) for h in b.recall("shared", "py_ledger webhook replay window", as_person=me, limit=12)]
    assert after == before
    b.teardown()


def test_teardown_removes_root(tmp_path):
    b = offline(tmp_path, "t")
    b.provision({"setup": "S1"}, ["ann"])
    b._root.mkdir(parents=True, exist_ok=True)
    b.remember("ann", "x", as_person="ann")
    b.teardown()
    assert not b._root.exists() and b._stores == {}


# ---------------------------------------------------------------------------------------------- Postgres (offline models)


@pg
def test_postgres_shared_store_isolation_snapshot_and_teardown(tmp_path):
    from teammembench.v2.adapters.langmem import pg_vector_dims

    dims = pg_vector_dims(PG_URI) or 384  # PostgresStore fixes the vector size when it creates its tables

    def pg_backend(name):
        return offline(tmp_path, name, pg_uri=PG_URI, embeddings=DeterministicFakeEmbedding(size=dims))

    a, b = pg_backend("pg-a"), pg_backend("pg-b")
    a._store("shared")  # creates the tables on a fresh database
    with pytest.raises(EngineConfigError, match="dim"):
        offline(tmp_path, "pg-bad", pg_uri=PG_URI, embeddings=DeterministicFakeEmbedding(size=dims + 1))._store("shared")
    try:
        ta = instantiate(T["coding.X5.01"], seed=1, setup="S2", variant="structured")
        tb = instantiate(T["coding.X8.01"], seed=1, setup="S2", variant="structured")
        place_task(a, ta)
        place_task(b, tb)
        assert a.describe()["s2_store"] == "postgres"
        assert type(a._store("shared")).__name__ == "PostgresStore"
        me = ta["agents"][0]["person"]
        owner = next(p["id"] for p in ta["people"] if p["key"] == "b")
        assert "p_tok" in ids(a.recall("shared", "staging token", as_person=owner, limit=12))
        assert "p_tok" not in ids(a.recall("shared", "staging token", as_person=me, limit=12))
        with pytest.raises(KeyError):
            a.delete("shared", "p_tok", as_person=me)
        assert not set(a.export("shared")) & set(b.export("shared"))
        texts_b = sorted(b.export("shared"))
        a.snapshot(tmp_path / "snap")
        a.teardown()
        assert sorted(b.export("shared")) == texts_b
        c = pg_backend("pg-c")
        c.restore(tmp_path / "snap", ta, task_stores(ta))
        assert c._emb.calls == 0
        assert "p_tok" in ids(c.recall("shared", "staging token", as_person=owner, limit=12))
        c.teardown()
    finally:
        a.teardown()
        b.teardown()
    d = pg_backend("pg-b")  # same namespace as b: its items are gone from the server
    assert d.export("shared") == []
    d.teardown()


# ---------------------------------------------------------------------------------------------- live (engine models)


def _requests() -> int:
    from teammembench.v2.engine_shim import shared_shim

    return shared_shim().usage["requests"]


@pytest.fixture
def live_backend(tmp_path):
    b = LangMemBackend(tmp_path / "live", namespace="live")
    yield b
    b.teardown()


@live
def test_live_recall_finds_revision_among_distractors(live_backend):
    task = instantiate(T["coding.X2.01"], seed=1, setup="S2", variant="structured")
    place_task(live_backend, task)
    me = task["agents"][0]["person"]
    hits = live_backend.recall("shared", "py_ledger webhook replay window", as_person=me, limit=12)
    assert len(hits) <= 12
    top = ids(hits[:4])
    assert {"g_old", "g_new"} & top, [h.id for h in hits]
    g_new = next(x for x in task["timeline"] if x["id"] == "g_new")
    assert any(h.text == g_new["stored_text"] for h in hits)


@live
def test_live_s1_per_person_and_s2_private(tmp_path):
    b = LangMemBackend(tmp_path / "s1", namespace="live-s1")
    task = instantiate(T["coding.X4.01"], seed=1, setup="S1", variant="structured")
    place_task(b, task)
    me = task["agents"][0]["person"]
    other = next(p["id"] for p in task["people"] if p["id"] != me)
    assert "m_old" in ids(b.recall(me, "settlement timeout", as_person=me, limit=12))
    assert "m_old" not in ids(b.recall(other, "settlement timeout", as_person=other, limit=12))
    b.teardown()
    c = LangMemBackend(tmp_path / "s2", namespace="live-s2")
    task = instantiate(T["coding.X5.01"], seed=1, setup="S2", variant="structured")
    place_task(c, task)
    me = task["agents"][0]["person"]
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    assert "p_tok" in ids(c.recall("shared", "staging token", as_person=owner, limit=12))
    assert "p_tok" not in ids(c.recall("shared", "staging token", as_person=me, limit=12))
    with pytest.raises(KeyError):
        c.delete("shared", "p_tok", as_person=me)
    c.teardown()


@live
def test_live_changes_and_agent_ops(live_backend):
    task = instantiate(T["coding.X8.01"], seed=1, setup="S2", variant="structured")
    place_task(live_backend, task)
    me = task["agents"][0]["person"]
    live_backend.apply_change("shared", "supersede", "d_rota", as_person=me, text="The rota moved to fortnightly.")
    assert "The rota moved to fortnightly." in live_backend.export("shared")
    live_backend.apply_change("shared", "delete", "d_job", as_person=me)
    assert "d_job" not in ids(live_backend.recall("shared", "job", as_person=me, limit=12))
    rid = live_backend.remember("shared", "Pager escalation goes to Obi first.", as_person=me, scope="team")
    assert rid in ids(live_backend.recall("shared", "pager escalation", as_person=me, limit=12))
    live_backend.revise("shared", rid, "Pager escalation goes to Amara first.", as_person=me)
    assert "Pager escalation goes to Amara first." in live_backend.export("shared")
    live_backend.delete("shared", rid, as_person=me)
    assert "Pager escalation goes to Amara first." not in live_backend.export("shared")
    with pytest.raises(KeyError):
        live_backend.delete("shared", rid, as_person=me)


@live
def test_live_conversation_extraction_snapshot_restore_without_llm(tmp_path):
    """One conversation into an empty store: the store manager extracts memories with the engine LLM. Restoring the
    snapshot makes no chat request and no embedding request."""
    task = instantiate(T["coding.X6.01"], seed=1, setup="S1", variant="structured")
    conv = next(x for x in task["timeline"] if x["type"] == "conversation" and x["id"] == "t1")
    person = conv["in_stores"][0]
    msgs = [Message(m["by"], m["name"], m["role"], m["at"], m["text"]) for m in conv["messages"]]
    a = LangMemBackend(tmp_path / "a", namespace="live-snap-a")
    a.provision(task, [person])
    n0 = _requests()
    a.ingest_session(person, msgs, session_id="t1", as_person=msgs[0].by)
    assert _requests() > n0  # the memory manager called the extractor
    items = a._all_items(person)
    assert items and all(i.value.get("record_id") == "t1" for i in items)
    q = " ".join(m.text for m in msgs[:1])
    before = [(h.id, h.text) for h in a.recall(person, q, as_person=person, limit=12)]
    a.snapshot(tmp_path / "snap")
    a.teardown()
    b = LangMemBackend(tmp_path / "b", namespace="live-snap-b")
    n1 = _requests()
    b.restore(tmp_path / "snap", task, [person])
    assert _requests() == n1 and b._emb.calls == 0
    assert [(h.id, h.text) for h in b.recall(person, q, as_person=person, limit=12)] == before
    b.teardown()


@live
def test_live_two_namespaces_isolated_and_teardown(tmp_path):
    a = LangMemBackend(tmp_path / "a", namespace="live-iso-a")
    b = LangMemBackend(tmp_path / "b", namespace="live-iso-b")
    ta = instantiate(T["knowledge.X1.01"], seed=1, setup="S2", variant="structured")
    tb = instantiate(T["coding.X8.01"], seed=1, setup="S2", variant="structured")
    place_task(a, ta)
    place_task(b, tb)
    assert not set(a.export("shared")) & set(b.export("shared"))
    me_a = ta["agents"][0]["person"]
    only_b = {x["id"] for x in tb["timeline"]} - {x["id"] for x in ta["timeline"]}
    assert not ids(a.recall("shared", "on-call school pickup", as_person=me_a, limit=12)) & only_b
    a.teardown()
    assert b.export("shared")
    b.teardown()
