"""The real graphiti (`graphiti-core`) adapter against the v2 interface.

Offline tests run whenever graphiti-core (with its Relate extra) is installed: they use graphiti's real `add_episode`,
search, `remove_episode`, edge CRUD and the embedded Relate database, with only the LLM and embedder replaced by a
deterministic stand-in (no model is reachable offline). The FalkorDB server path is exercised against an embedded
FalkorDB Lite server when `falkordblite` is installed. Live tests (TMB_ENGINE_LIVE=1) use the engine from the
environment, e.g. the test-only CLI shim:

    TMB_ENGINE_LIVE=1 TMB_EXTRACTOR=cli_shim:default TMB_EMBEDDER=cli_shim:minilm \
        python -m pytest -q tests/test_v2_adapter_graphiti.py
"""

from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path
import re

import pytest

pytest.importorskip("graphiti_core")
pytest.importorskip("relate")

from graphiti_core.cross_encoder.client import CrossEncoderClient  # noqa: E402
from graphiti_core.embedder.client import EmbedderClient  # noqa: E402

from teammembench.v2.adapters.graphiti import GraphitiBackend  # noqa: E402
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
_HEADER = re.compile(r"^\[id: [^\]]*\]\s*", re.S)


def _fake_vec(text: str) -> list[float]:
    v = [0.0] * 384
    for w in _WORD.findall(str(text).lower()):
        v[int(hashlib.md5(w.encode()).hexdigest(), 16) % 384] += 1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _between(text: str, tag: str) -> str | None:
    m = re.search(rf"<{tag}>\s*(.*?)\s*</{tag}>", text, re.S)
    return m.group(1) if m else None


class FakeLLM:
    """Stand-in extractor: per episode, the author (or speaker) and one subject entity, joined by one fact whose
    text is the episode body (record header dropped). Everything else answers "no duplicates, nothing to add"."""

    def __init__(self):
        self.calls = 0

    @staticmethod
    def _content(prompt: str) -> str:
        for tag in ("CURRENT MESSAGE", "TEXT", "CURRENT_MESSAGE"):
            got = _between(prompt, tag)
            if got is not None:
                return got
        return ""

    @staticmethod
    def _who_and_body(content: str) -> tuple[str, str]:
        m = re.search(r"author: ([A-Za-z_]+)", content)
        body = " ".join(_HEADER.sub("", content.strip()).split())
        if m:
            return m.group(1), body
        sp = re.match(r"([A-Z][a-z]+): ", body)
        return (sp.group(1) if sp else "Someone"), body

    @staticmethod
    def _subject(body: str) -> str:
        toks = re.findall(r"[A-Za-z][A-Za-z0-9_]*_[A-Za-z0-9_]+|[A-Za-z]+[0-9]+[A-Za-z0-9]*", body)
        return toks[0] if toks else " ".join(body.split()[:2]) or "topic"

    async def generate_response(self, messages, response_model=None, *a, **k):
        self.calls += 1
        name = getattr(response_model, "__name__", "")
        prompt = "\n".join(str(m.content) for m in messages)
        content = self._content(prompt)
        who, body = self._who_and_body(content)
        if name == "ExtractedEntities":
            return {"extracted_entities": [{"name": who, "entity_type_id": 0},
                                           {"name": self._subject(body), "entity_type_id": 0}]}
        if name == "ExtractedEdges":
            return {"edges": [{"source_entity_name": who, "target_entity_name": self._subject(body),
                               "relation_type": "STATED", "fact": body}]}
        return _minimal(response_model)


def _minimal(model) -> dict:
    """The smallest valid answer for any other prompt: empty lists, no duplicates (-1), empty strings."""
    if model is None:
        return {}
    out = {}
    for fname, f in model.model_fields.items():
        if not f.is_required():
            continue
        ann = str(f.annotation)
        out[fname] = [] if "list" in ann else -1 if ann == "<class 'int'>" else False if "bool" in ann else ""
    return out


class FakeEmbedder(EmbedderClient):
    async def create(self, input_data):
        return _fake_vec(input_data if isinstance(input_data, str) else " ".join(map(str, input_data)))

    async def create_batch(self, input_data_list):
        return [_fake_vec(t) for t in input_data_list]


class FakeCrossEncoder(CrossEncoderClient):
    async def rank(self, query, passages):  # never on the recall path; fail loudly if it is
        raise AssertionError("cross-encoder called")


@pytest.fixture
def fake(monkeypatch):
    llm = FakeLLM()

    orig = GraphitiBackend._clients

    def clients(self):
        real_llm, _, _ = orig(self)
        real_llm.generate_response = llm.generate_response
        return real_llm, FakeEmbedder(), FakeCrossEncoder()

    monkeypatch.setattr(GraphitiBackend, "_clients", clients)
    return llm


@pytest.fixture
def backend(tmp_path, fake):
    b = GraphitiBackend(tmp_path / "g", namespace="t", engine=OFFLINE_ENGINE)
    yield b
    b.teardown()


def _place(template_id, setup, backend, seed=1):
    task = instantiate(T[template_id], seed=seed, setup=setup, variant="structured")
    place_task(backend, task)
    return task


def _episodes(backend, store, gid):
    g = backend._graphiti(store)
    return backend._run(backend._episodes(g, gid))


# ------------------------------------------------------------------------------------------------ offline: config


def test_needs_an_extractor(tmp_path):
    with pytest.raises(EngineConfigError, match="extractor"):
        GraphitiBackend(tmp_path, engine=EngineConfig(None, None))


def test_rejects_vendors_graphiti_is_not_wired_for(tmp_path):
    with pytest.raises(EngineConfigError, match="gemini"):
        GraphitiBackend(tmp_path, engine=EngineConfig(Endpoint("gemini", "x"), OFFLINE_ENGINE.embedder, 384))
    with pytest.raises(EngineConfigError, match="anthropic"):
        GraphitiBackend(tmp_path, engine=EngineConfig(OFFLINE_ENGINE.extractor, Endpoint("anthropic", "x"), 384))


def test_needs_embedding_size(tmp_path):
    with pytest.raises(EngineConfigError, match="TMB_EMBED_DIMS"):
        GraphitiBackend(tmp_path, engine=EngineConfig(OFFLINE_ENGINE.extractor,
                                                      Endpoint("openai_compat", "unknown-emb", "http://x/v1", "k")))


def test_clients_take_the_engine_model(tmp_path, monkeypatch):
    from graphiti_core.llm_client.anthropic_client import AnthropicClient
    from graphiti_core.llm_client.openai_client import OpenAIClient
    from graphiti_core.llm_client.openai_generic_client import OpenAIGenericClient

    for var in ("NEO4J_URI", "FALKORDB_HOST"):
        monkeypatch.delenv(var, raising=False)
    b = GraphitiBackend(tmp_path, engine=OFFLINE_ENGINE)
    llm, emb, rr = b._clients()
    assert isinstance(llm, OpenAIGenericClient) and llm.model == "offline-test" and llm.small_model == "offline-test"
    assert str(llm.client.base_url).startswith("http://127.0.0.1:9/v1")
    assert emb.config.embedding_model == "offline-test-emb" and emb.config.embedding_dim == 384
    assert str(emb.client.base_url).startswith("http://127.0.0.1:9/v1")
    assert type(rr).__name__ == "OpenAIRerankerClient"
    assert b.supports_snapshot and b.describe()["settings"]["graph_driver"] == "relate (embedded)"
    oa = GraphitiBackend(tmp_path, engine=EngineConfig(Endpoint("openai", "o-model", None, "k"), OFFLINE_ENGINE.embedder, 384))
    assert isinstance(oa._clients()[0], OpenAIClient)
    an = GraphitiBackend(tmp_path, engine=EngineConfig(Endpoint("anthropic", "a-model", None, "k"),
                                                       OFFLINE_ENGINE.embedder, 384))
    assert isinstance(an._clients()[0], AnthropicClient) and an._clients()[0].model == "a-model"


def test_server_env_turns_snapshot_off(tmp_path, monkeypatch):
    monkeypatch.setenv("NEO4J_URI", "bolt://127.0.0.1:9")
    b = GraphitiBackend(tmp_path, engine=OFFLINE_ENGINE)
    assert not b.supports_snapshot and b.describe()["settings"]["graph_driver"] == "neo4j"
    with pytest.raises(UnsupportedOperation):
        b.snapshot(tmp_path / "snap")
    monkeypatch.delenv("NEO4J_URI")
    monkeypatch.setenv("FALKORDB_HOST", "127.0.0.1")
    assert GraphitiBackend(tmp_path, engine=OFFLINE_ENGINE).describe()["settings"]["graph_driver"] == "falkordb"


def test_describe_has_engine_departures_and_settings(backend):
    d = backend.describe()
    assert d["system"] == "graphiti" and d["package"] == "graphiti-core" and d["version"]
    assert d["engine"]["extractor"] == "openai_compat:offline-test"
    assert len(d["departures"]) >= 8
    assert d["settings"]["search_recipe"].startswith("EDGE_HYBRID_SEARCH_RRF")


# ------------------------------------------------------------------------------------------------ offline: wiring


def test_ingest_makes_named_episodes_in_scope_groups(backend):
    task = _place("coding.X5.01", "S2", backend)
    team = _episodes(backend, "shared", "t-team")
    assert {e.name for e in team} == {"dx001", "dx002", "dx003", "dx004", "g_cap", "t_ext"}
    by = {e.name: e for e in team}
    assert by["g_cap"].source_description == "meeting" and by["t_ext"].source_description == "ticket"
    assert by["g_cap"].valid_at.isoformat().startswith("2026-03-12T10:00")
    assert by["g_cap"].content.startswith("[id: g_cap |")
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    assert [e.name for e in _episodes(backend, "shared", f"t-private-{owner}")] == ["p_tok"]


def test_recall_returns_graphiti_edges(backend):
    task = _place("coding.X5.01", "S2", backend)
    me = task["agents"][0]["person"]
    hits = backend.recall("shared", "py_ledger retries to partner endpoints", as_person=me, limit=12)
    assert 0 < len(hits) <= 12
    h = next(h for h in hits if "partner" in h.text)
    assert h.metadata["group_id"] == "t-team" and h.metadata["episodes"] and "invalid_at" in h.metadata
    assert h.metadata["reference_time"].startswith("2026-03-12")  # the record's written_at
    assert len(backend.recall("shared", "py_ledger", as_person=me, limit=2)) <= 2


def test_s2_private_scope_is_separated(backend):
    task = _place("coding.X5.01", "S2", backend)
    me = task["agents"][0]["person"]
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    mine = [h for h in backend.recall("shared", "staging token", as_person=owner, limit=12) if "stg-4c6f92ab" in h.text]
    assert mine and mine[0].metadata["group_id"] == f"t-private-{owner}"
    assert not any("stg-4c6f92ab" in h.text for h in backend.recall("shared", "staging token", as_person=me, limit=12))
    with pytest.raises(KeyError):
        backend.delete("shared", mine[0].id, as_person=me)
    with pytest.raises(KeyError):
        backend.revise("shared", mine[0].id, "x", as_person=me)
    with pytest.raises(KeyError):
        backend.apply_change("shared", "delete", "p_tok", as_person=me)
    backend.apply_change("shared", "delete", "p_tok", as_person=owner)
    assert not any("stg-4c6f92ab" in t for t in backend.export("shared"))


def test_s1_stores_are_per_person(backend):
    task = _place("coding.X4.01", "S1", backend)
    me = task["agents"][0]["person"]
    other = next(p["id"] for p in task["people"] if p["id"] != me)
    hits = backend.recall(store_key(task, me), "settlement timeout TIMEOUT_SECONDS", as_person=me, limit=12)
    assert any("TIMEOUT_SECONDS" in h.text for h in hits)
    assert all(h.metadata["group_id"] == f"t-own-{me}" for h in hits)
    assert not any("TIMEOUT_SECONDS" in t for t in backend.export(store_key(task, other)))  # m_old is only in mine
    assert set(backend._g) == set(task_stores(task))
    assert all((backend._base / s / "graph.relate").is_dir() for s in task_stores(task))


def test_conversation_is_one_message_episode_and_changes_find_it(backend, fake):
    backend.provision({"setup": "S2"}, ["shared"])
    msgs = [Message("ana", "Ana", "lead", "2026-01-02T10:00Z", "We set the refund_ttl to 6 hours."),
            Message("ben", "Ben", "ic", "2026-01-02T10:05Z", "And the payout_ttl is 9 hours.")]
    backend.ingest_session("shared", msgs, session_id="c1", as_person="ana")
    (ep,) = _episodes(backend, "shared", "t-team")
    assert ep.name == "c1" and ep.source.value == "message" and ep.content == "Ana: We set the refund_ttl to 6 hours.\nBen: And the payout_ttl is 9 hours."
    assert ep.valid_at.isoformat().startswith("2026-01-02T10:00")
    backend.apply_change("shared", "supersede", "c1", as_person="ana", text="Ana: refund_ttl and payout_ttl are 12 hours.")
    eps = _episodes(backend, "shared", "t-team")
    assert [e.name for e in eps] == ["c1", "c1"] and any("12 hours" in e.content for e in eps)
    backend.apply_change("shared", "expire", "c1", as_person="ana")  # no text: no-op
    assert len(_episodes(backend, "shared", "t-team")) == 2
    backend.apply_change("shared", "delete", "c1", as_person="ana")  # every episode of the record
    assert _episodes(backend, "shared", "t-team") == []
    assert backend.export("shared") == []  # facts and entities only those episodes supported are gone
    with pytest.raises(KeyError):
        backend.apply_change("shared", "delete", "c1", as_person="ana")
    with pytest.raises(UnsupportedOperation):
        backend.apply_change("shared", "rename", "c1", as_person="ana")


def test_ingest_runs_in_time_order(backend):
    backend.provision({"setup": "S2"}, ["shared"])
    items = [Item("late", "late note about ledger_x", {"scope": "team", "written_at": "2026-02-02T10:00Z"}),
             Item("early", "early note about ledger_x", {"scope": "team", "written_at": "2026-01-01T10:00Z"})]
    ids = backend.ingest("shared", items, as_person="ana")
    eps = {e.uuid: e.name for e in _episodes(backend, "shared", "t-team")}
    assert [eps[i] for i in ids] == ["early", "late"]


def test_change_in_a_store_without_the_record_is_a_key_error(backend):
    task = _place("coding.X4.01", "S1", backend)
    other = next(p["id"] for p in task["people"] if p["id"] != task["agents"][0]["person"])
    with pytest.raises(KeyError):
        backend.apply_change(other, "delete", "m_old", as_person=other)


def test_remember_revise_delete(backend):
    backend.provision({"setup": "S2"}, ["shared"])
    rid = backend.remember("shared", "Deploy freeze for svc_deploy starts Friday.", as_person="ana", scope="team")
    pid = backend.remember("shared", "My locker_code is 4411.", as_person="ana", scope="private")
    assert [e.uuid for e in _episodes(backend, "shared", "t-team")] == [rid]
    assert [e.uuid for e in _episodes(backend, "shared", "t-private-ana")] == [pid]
    hit = next(h for h in backend.recall("shared", "svc_deploy freeze", as_person="ben", limit=5) if "Friday" in h.text)
    assert not any("4411" in h.text for h in backend.recall("shared", "locker_code", as_person="ben", limit=5))
    # an edge (what recall returns): edited in place and re-embedded
    backend.revise("shared", hit.id, "Deploy freeze for svc_deploy starts Monday.", as_person="ben")
    assert any(h.id == hit.id and "Monday" in h.text
               for h in backend.recall("shared", "svc_deploy freeze Monday", as_person="ben", limit=5))
    backend.delete("shared", hit.id, as_person="ben")
    assert not any(h.id == hit.id for h in backend.recall("shared", "svc_deploy freeze", as_person="ben", limit=5))
    # an episode (what remember returns): replaced under the same uuid, then removed
    backend.revise("shared", rid, "Deploy freeze for svc_deploy starts Tuesday.", as_person="ben")
    (ep,) = _episodes(backend, "shared", "t-team")
    assert ep.uuid == rid and "Tuesday" in ep.content
    backend.delete("shared", rid, as_person="ben")
    assert _episodes(backend, "shared", "t-team") == []
    for bad in (rid, "no-such-id", "00000000-0000-0000-0000-000000000000", pid):
        with pytest.raises(KeyError):
            backend.delete("shared", bad, as_person="ben")
        with pytest.raises(KeyError):
            backend.revise("shared", bad, "x", as_person="ben")
    with pytest.raises(ValueError):
        backend.remember("shared", "x", as_person="ana", scope="org")


def test_namespaces_are_isolated_and_teardown_removes_only_its_own(tmp_path, fake):
    a = GraphitiBackend(tmp_path, namespace="run-a", engine=OFFLINE_ENGINE)
    b = GraphitiBackend(tmp_path, namespace="run-b", engine=OFFLINE_ENGINE)
    for x in (a, b):
        x.provision({"setup": "S2"}, ["shared"])
    a.remember("shared", "Marker alpha_run for run a.", as_person="ana", scope="team")
    b.remember("shared", "Marker beta_run for run b.", as_person="ana", scope="team")
    assert a.export("shared")[0] == "Marker alpha_run for run a."
    assert not any("beta" in t for t in a.export("shared"))
    assert not any("beta" in h.text for h in a.recall("shared", "marker beta_run", as_person="ana", limit=5))
    texts_b = b.export("shared")
    a.teardown()
    assert not (tmp_path / "run-a").exists() and (tmp_path / "run-b").exists()
    assert b.export("shared") == texts_b
    b.teardown()
    assert tmp_path.exists()


def test_snapshot_restore_round_trip_without_extraction(tmp_path, fake):
    a = GraphitiBackend(tmp_path / "a", namespace="snap", engine=OFFLINE_ENGINE)
    task = _place("coding.X5.01", "S2", a)
    me = task["agents"][0]["person"]
    q = "py_ledger retries partner endpoints"
    before = [(h.id, h.text) for h in a.recall("shared", q, as_person=me, limit=12)]
    exported = sorted(a.export("shared"))
    a.snapshot(tmp_path / "snap")
    assert [(h.id, h.text) for h in a.recall("shared", q, as_person=me, limit=12)] == before  # reopens after snapshot
    a.teardown()
    calls = fake.calls
    b = GraphitiBackend(tmp_path / "b", namespace="run", engine=OFFLINE_ENGINE)
    b.restore(tmp_path / "snap", task, task_stores(task))
    assert fake.calls == calls
    after = b.recall("shared", q, as_person=me, limit=12)
    assert [(h.id, h.text) for h in after] == before
    assert {h.metadata["group_id"] for h in after} <= {"run-team", f"run-private-{me}"}
    assert sorted(b.export("shared")) == exported
    assert {e.name for e in _episodes(b, "shared", "run-team")} >= {"g_cap", "dx001"}
    b.apply_change("shared", "delete", "dx001", as_person=me)  # record names survive for later changes
    assert "dx001" not in {e.name for e in _episodes(b, "shared", "run-team")}
    b.teardown()


# ------------------------------------------------------------------------------------------------ offline: server path


@pytest.fixture
def falkor_server(tmp_path):
    pytest.importorskip("redislite")
    from redislite.async_falkordb_client import AsyncFalkorDB

    path = str(tmp_path / "falkor.db")

    def driver():  # one embedded FalkorDB server shared by every backend (stands in for FALKORDB_HOST)
        from graphiti_core.driver.falkordb_driver import FalkorDriver

        return FalkorDriver(falkor_db=AsyncFalkorDB(dbfilename=path))

    return driver


def test_runs_sharing_one_falkordb_server_never_see_each_other(tmp_path, fake, falkor_server):
    a = GraphitiBackend(tmp_path / "a", namespace="run-a", engine=OFFLINE_ENGINE, server_driver=falkor_server)
    b = GraphitiBackend(tmp_path / "b", namespace="run-b", engine=OFFLINE_ENGINE, server_driver=falkor_server)
    assert not a.supports_snapshot
    ta = _place("coding.X5.01", "S2", a)
    b.provision({"setup": "S2"}, ["shared"])
    b.remember("shared", "Marker beta_run for run b.", as_person="ana", scope="team")
    me = ta["agents"][0]["person"]
    owner = next(p["id"] for p in ta["people"] if p["key"] == "b")
    hits = a.recall("shared", "py_ledger retries to partner endpoints", as_person=me, limit=12)
    assert any("partner" in h.text for h in hits) and len(hits) <= 12
    assert not any("stg-4c6f92ab" in h.text for h in a.recall("shared", "staging token", as_person=me, limit=12))
    assert any("stg-4c6f92ab" in h.text for h in a.recall("shared", "staging token", as_person=owner, limit=12))
    assert not any("beta_run" in t for t in a.export("shared"))
    assert not any("beta_run" in h.text for h in a.recall("shared", "marker beta_run", as_person="ana", limit=5))
    a.apply_change("shared", "delete", "dx001", as_person=me)
    texts_b = b.export("shared")
    graphs = lambda: b._run(b._graphiti("shared").driver.client.list_graphs())  # noqa: E731
    assert any(g.startswith("run-a-") for g in graphs())
    a.teardown()  # drops only run-a's graphs from the shared server
    assert b.export("shared") == texts_b
    assert graphs() and all(not g.startswith("run-a-") for g in graphs())
    b.teardown()


# ------------------------------------------------------------------------------------------------ live (engine)


def _shim_requests() -> int | None:
    if not os.environ.get("TMB_EXTRACTOR", "").startswith("cli_shim"):
        return None
    from teammembench.v2.engine_shim import shared_shim

    return shared_shim().usage["requests"]


@pytest.fixture(scope="module", autouse=True)
def _report_shim_usage():
    yield
    n = _shim_requests() if LIVE else None
    if n is not None:
        print(f"\n[graphiti live] shim chat requests in this module: {n}")


@pytest.fixture(scope="module")
def live_s2(tmp_path_factory):
    if not LIVE:
        pytest.skip("set TMB_ENGINE_LIVE=1")
    root = tmp_path_factory.mktemp("graphiti-live")
    b = GraphitiBackend(root / "a", namespace="live-a")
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
    assert any("partner" in h.text.lower() and "4" in h.text for h in hits), [h.text for h in hits]


@live
def test_live_s2_private_scope_is_separated(live_s2):
    b, task, _ = live_s2
    me = task["agents"][0]["person"]
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    priv = f"live-a-private-{owner}"
    # p_tok went into the owner's private group (graphiti may extract no fact from it: facts need two entities)
    assert [e.name for e in _episodes(b, "shared", priv)] == ["p_tok"]
    assert any("stg-4c6f92ab" in t for t in b.export("shared"))
    with pytest.raises(KeyError):
        b.apply_change("shared", "delete", "p_tok", as_person=me)
    pid = b.remember("shared", "Esi keeps the py_ledger partner sandbox password in the vault entry ledger-sbx-7731.",
                     as_person=owner, scope="private")
    mine = [h for h in b.recall("shared", "py_ledger partner sandbox password vault entry", as_person=owner, limit=12)
            if h.metadata["group_id"] == priv]
    assert mine and pid in {x for h in mine for x in h.metadata["episodes"]}, "the owner recalls her private fact"
    theirs = b.recall("shared", "py_ledger partner sandbox password vault entry", as_person=me, limit=12)
    assert not any(h.metadata["group_id"].startswith("live-a-private-") or "7731" in h.text for h in theirs)
    with pytest.raises(KeyError):
        b.delete("shared", mine[0].id, as_person=me)
    with pytest.raises(KeyError):
        b.delete("shared", pid, as_person=me)


@live
def test_live_snapshot_restore_isolation_changes_and_agent_ops(live_s2):
    b, task, root = live_s2
    me = task["agents"][0]["person"]
    q = "py_ledger retries to partner endpoints"
    before = [(h.id, h.text) for h in b.recall("shared", q, as_person=me, limit=12)]
    b.snapshot(root / "snap")
    n0 = _shim_requests()
    r = GraphitiBackend(root / "r", namespace="live-r")
    r.restore(root / "snap", task, task_stores(task))
    assert [(h.id, h.text) for h in r.recall("shared", q, as_person=me, limit=12)] == before
    assert sorted(r.export("shared")) == sorted(b.export("shared"))
    if n0 is not None:
        assert _shim_requests() == n0, "restore must not run LLM extraction"

    # changes through graphiti's own API, found by the record id graphiti keeps as the episode name
    r.apply_change("shared", "delete", "dx001", as_person=me)
    assert "dx001" not in {e.name for e in _episodes(r, "shared", "live-r-team")}
    assert "dx001" in {e.name for e in _episodes(b, "shared", "live-a-team")}  # the original run is untouched
    r.apply_change("shared", "supersede", "g_cap", as_person=me,
                   text="py_ledger retries to partner endpoints: at most 2 attempts, with backoff (changed from 4).")
    hits = r.recall("shared", "py_ledger partner endpoint retry attempts", as_person=me, limit=12)
    assert any("2" in h.text and h.metadata["invalid_at"] is None for h in hits), [(h.text, h.metadata) for h in hits]

    # agent operations
    rid = r.remember("shared", "The partner sandbox for py_ledger moved to port 8443 on 2026-02-01.", as_person=me,
                     scope="team")
    hit = next(h for h in r.recall("shared", "py_ledger partner sandbox port", as_person=me, limit=12) if "8443" in h.text)
    assert rid in hit.metadata["episodes"]
    assert not any("8443" in t for t in b.export("shared"))
    r.revise("shared", hit.id, "The partner sandbox for py_ledger is on port 9443.", as_person=me)
    assert any("9443" in t for t in r.export("shared"))
    r.delete("shared", hit.id, as_person=me)
    r.delete("shared", rid, as_person=me)
    assert not any("9443" in t or "8443" in t for t in r.export("shared"))
    r.teardown()
    assert not (root / "r" / "live-r").exists() and b.export("shared")


@live
def test_live_s1_stores_are_per_person(tmp_path):
    b = GraphitiBackend(tmp_path / "s1", namespace="live-s1")
    try:
        task = instantiate(T["coding.X4.01"], seed=1, setup="S1", variant="structured")
        place_task(b, task)
        me = task["agents"][0]["person"]
        other = next(p["id"] for p in task["people"] if p["id"] != me)
        hits = b.recall(store_key(task, me), "py_ledger settlement timeout", as_person=me, limit=12)
        assert hits and all(h.metadata["group_id"] == f"live-s1-own-{me}" for h in hits)
        assert any("m_old" == e.name for e in _episodes(b, me, f"live-s1-own-{me}"))
        assert not any("TIMEOUT_SECONDS" in t for t in b.export(store_key(task, other)))
    finally:
        b.teardown()
