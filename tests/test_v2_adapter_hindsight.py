"""The real Hindsight adapter (hindsight server + hindsight-client) against the v2 interface.

Three tiers:

* Offline (always, when hindsight-client is installed): configuration, engine-to-server mapping, scope-to-bank
  mapping, the retain/recall/curation calls the adapter makes, errors. Only the HTTP layer is replaced, at the client
  boundary (`FakeClient` stands in for `hindsight_client.Hindsight`).
* Server (when a Hindsight server can be started: TMB_HINDSIGHT_API or `hindsight-api` on PATH, and
  TMB_HINDSIGHT_PG_URL or a non-root user for the embedded pg0): the real server and Postgres, with Hindsight's own
  `mock` LLM provider (its maintainers' test provider: it turns input sentences into facts) and local MiniLM
  embeddings served by the test shim's /v1/embeddings (no chat model involved).
* Live (TMB_ENGINE_LIVE=1): the engine from the environment, e.g. the test-only CLI shim:

    TMB_ENGINE_LIVE=1 TMB_EXTRACTOR=cli_shim:default TMB_EMBEDDER=cli_shim:minilm \\
    TMB_HINDSIGHT_API=/path/to/venv/bin/hindsight-api TMB_HINDSIGHT_PG_URL=postgresql://... \\
        python -m pytest -q tests/test_v2_adapter_hindsight.py
"""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

import pytest

pytest.importorskip("hindsight_client")

from teammembench.v2.adapters import hindsight as hs_adapter
from teammembench.v2.adapters.hindsight import (
    HindsightBackend,
    HindsightSetupError,
)
from teammembench.v2.arms import place_task, store_key, task_stores
from teammembench.v2.backend import Item, Message, UnsupportedOperation
from teammembench.v2.engine import (
    Endpoint,
    EngineConfig,
    EngineConfigError,
)
from teammembench.v2.templates import instantiate, load_templates

ROOT = Path(__file__).resolve().parents[1] / "v2" / "templates"
T = {t["template_id"]: t for t in load_templates(ROOT)}
LIVE = os.environ.get("TMB_ENGINE_LIVE") == "1"
live = pytest.mark.skipif(not LIVE, reason="set TMB_ENGINE_LIVE=1 (and TMB_EXTRACTOR / TMB_EMBEDDER) for live tests")

OFFLINE_ENGINE = EngineConfig(Endpoint("openai_compat", "offline-test", "http://127.0.0.1:9/v1", "unused"),
                              Endpoint("openai_compat", "offline-test-emb", "http://127.0.0.1:9/v1", "unused"),
                              embed_dims=384)


def _place(template_id, setup, backend, seed=1):
    task = instantiate(T[template_id], seed=seed, setup=setup, variant="structured")
    place_task(backend, task)
    return task


# ================================================================================================ offline: fake client


class _NotFound(Exception):
    status = 404


class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)

    def to_dict(self):
        return {k: v for k, v in self.__dict__.items() if v is not None}


class FakeClient:
    """The HTTP boundary: the async surface of `hindsight_client.Hindsight` the adapter uses, over dicts.

    Each retained item becomes one document and one fact (its content); recall matches query words."""

    def __init__(self):
        self.banks_: dict[str, dict] = {}
        self.calls: list[tuple] = []
        fc = self

        class Banks:
            async def list_banks(self, q=None, limit=None):
                return _Obj(banks=[_Obj(bank_id=b) for b in fc.banks_ if not q or q in b])

            async def delete_bank(self, bank_id):
                fc.calls.append(("delete_bank", bank_id))
                fc.banks_.pop(bank_id, None)

        class Documents:
            async def get_document(self, bank_id, document_id):
                d = fc.banks_.get(bank_id, {}).get("docs", {}).get(document_id)
                if d is None:
                    raise _NotFound()
                return _Obj(id=document_id, original_text=d["content"], document_metadata=d.get("metadata"),
                            retain_params={"context": d.get("context")})

            async def delete_document(self, bank_id, document_id):
                fc.calls.append(("delete_document", bank_id, document_id))
                b = fc.banks_[bank_id]
                b["docs"].pop(document_id)
                for mid in [m for m, f in b["facts"].items() if f["document_id"] == document_id]:
                    b["facts"].pop(mid)

        class Memory:
            async def get_memory(self, bank_id, memory_id):
                f = fc.banks_.get(bank_id, {}).get("facts", {}).get(memory_id)
                if f is None:
                    raise _NotFound()
                return _Obj(**f)

            async def update_memory(self, bank_id, memory_id, update_memory_request):
                fc.calls.append(("update_memory", bank_id, memory_id, update_memory_request.to_dict()))
                f = fc.banks_[bank_id]["facts"][memory_id]
                if update_memory_request.text is not None:
                    f["text"] = update_memory_request.text
                if update_memory_request.state:
                    f["state"] = update_memory_request.state

        class Operations:
            async def list_operations(self, bank_id, status=None, limit=None):
                return _Obj(total=0, operations=[])

        self.banks, self.documents, self.memory, self.operations = Banks(), Documents(), Memory(), Operations()

    async def acreate_bank(self, bank_id, name=None):
        self.calls.append(("create_bank", bank_id))
        self.banks_.setdefault(bank_id, {"docs": {}, "facts": {}})

    async def aretain_batch(self, bank_id, items):
        self.calls.append(("retain", bank_id, items))
        b = self.banks_.setdefault(bank_id, {"docs": {}, "facts": {}})
        for it in items:
            doc = it["document_id"]
            if doc in b["docs"]:
                for mid in [m for m, f in b["facts"].items() if f["document_id"] == doc]:
                    b["facts"].pop(mid)
            b["docs"][doc] = dict(it)
            mid = str(uuid.uuid4())
            b["facts"][mid] = {"id": mid, "text": it["content"], "type": "world", "document_id": doc,
                               "metadata": it.get("metadata"), "state": "valid"}

    async def arecall(self, bank_id, query):
        words = set(re.findall(r"\w+", query.lower()))
        rows = []
        for f in self.banks_.get(bank_id, {}).get("facts", {}).values():
            n = len(words & set(re.findall(r"\w+", f["text"].lower())))
            if n and f["state"] == "valid":
                rows.append(_Obj(id=f["id"], text=f["text"], type="world", document_id=f["document_id"],
                                 metadata=f["metadata"], scores={"final": n / (len(words) or 1)}))
        rows.sort(key=lambda r: -r.scores["final"])
        return _Obj(results=rows)

    async def alist_memories(self, bank_id, document_id=None, state=None, limit=100, offset=0):
        rows = [_Obj(id=f["id"], text=f["text"], fact_type=f["type"], document_id=f["document_id"],
                     state=f["state"]) for f in self.banks_.get(bank_id, {}).get("facts", {}).values()
                if (document_id is None or f["document_id"] == document_id) and (state is None or f["state"] == state)]
        return _Obj(items=rows[offset:offset + limit])

    async def alist_documents(self, bank_id, limit=100, offset=0):
        return _Obj(items=[_Obj(id=d) for d in list(self.banks_.get(bank_id, {}).get("docs", {}))[offset:offset + limit]])

    async def aclose(self):
        pass


@pytest.fixture
def fake(monkeypatch):
    fc = FakeClient()
    monkeypatch.setattr(hs_adapter, "_status", lambda e: getattr(e, "status", None))
    import hindsight_client_api.exceptions as exc

    monkeypatch.setattr(exc, "ApiException", _NotFound)

    def ensure(self):
        if self._client is None:
            self._loop = hs_adapter._Loop()
            self._client = fc

    monkeypatch.setattr(HindsightBackend, "_ensure_server", ensure)
    return fc


@pytest.fixture
def backend(tmp_path, fake):
    b = HindsightBackend(tmp_path / "hs", namespace="t", engine=OFFLINE_ENGINE, server_url="http://fake.invalid")
    yield b
    b.teardown()


def test_needs_an_extractor(tmp_path):
    with pytest.raises(EngineConfigError, match="extractor"):
        HindsightBackend(tmp_path, engine=EngineConfig(None, None), server_url="http://x")


def test_rejects_vendors_hindsight_cannot_use(tmp_path):
    with pytest.raises(EngineConfigError, match="cannot use extractor"):
        HindsightBackend(tmp_path, engine=EngineConfig(Endpoint("nope", "x"), None), server_url="http://x")
    with pytest.raises(EngineConfigError, match="anthropic"):
        HindsightBackend(tmp_path, engine=EngineConfig(OFFLINE_ENGINE.extractor, Endpoint("anthropic", "x")),
                         server_url="http://x")


def test_no_server_binary_is_a_setup_error(tmp_path, monkeypatch):
    monkeypatch.delenv("HINDSIGHT_URL", raising=False)
    monkeypatch.setattr(hs_adapter, "server_binary", lambda: None)
    with pytest.raises(HindsightSetupError, match="TMB_HINDSIGHT_API"):
        HindsightBackend(tmp_path, engine=OFFLINE_ENGINE)


def test_pg0_refuses_root_with_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.delenv("HINDSIGHT_URL", raising=False)
    monkeypatch.delenv("TMB_HINDSIGHT_PG_URL", raising=False)
    monkeypatch.setattr(hs_adapter, "server_binary", lambda: Path("/bin/true"))
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    b = HindsightBackend(tmp_path, engine=OFFLINE_ENGINE)
    with pytest.raises(HindsightSetupError, match="TMB_HINDSIGHT_PG_URL"):
        b._create_database()


def test_server_env_takes_the_engine_model(tmp_path, monkeypatch):
    monkeypatch.delenv("HINDSIGHT_URL", raising=False)
    monkeypatch.delenv("TMB_HINDSIGHT_RERANKER", raising=False)
    monkeypatch.setattr(hs_adapter, "server_binary", lambda: Path("/bin/true"))
    monkeypatch.setattr(hs_adapter, "_server_has", lambda py, mod: False)
    b = HindsightBackend(tmp_path, namespace="n1", engine=OFFLINE_ENGINE)
    e = b.server_env()
    assert e["HINDSIGHT_API_LLM_PROVIDER"] == "openai" and e["HINDSIGHT_API_LLM_MODEL"] == "offline-test"
    assert e["HINDSIGHT_API_LLM_BASE_URL"] == "http://127.0.0.1:9/v1"
    assert e["HINDSIGHT_API_EMBEDDINGS_PROVIDER"] == "openai"
    assert e["HINDSIGHT_API_EMBEDDINGS_OPENAI_MODEL"] == "offline-test-emb"
    assert e["HINDSIGHT_API_EMBEDDINGS_OPENAI_BASE_URL"] == "http://127.0.0.1:9/v1"
    assert e["HINDSIGHT_API_EMBEDDINGS_OPENAI_DIMENSIONS"] == "384"
    assert e["HINDSIGHT_API_RERANKER_PROVIDER"] == "rrf"  # no local ML in the server's environment
    assert e["HINDSIGHT_API_SKIP_LLM_VERIFICATION"] == "true" and "n1" in e["HINDSIGHT_API_WORKER_ID"]
    monkeypatch.setattr(hs_adapter, "_server_has", lambda py, mod: True)
    assert b.server_env()["HINDSIGHT_API_RERANKER_PROVIDER"] == "local"  # Hindsight's default when available
    anth = HindsightBackend(tmp_path, engine=EngineConfig(Endpoint("anthropic", "a-model", None, "k"), None))
    e = anth.server_env()
    assert e["HINDSIGHT_API_LLM_PROVIDER"] == "anthropic" and e["HINDSIGHT_API_LLM_API_KEY"] == "k"
    assert "HINDSIGHT_API_LLM_BASE_URL" not in e and "HINDSIGHT_API_EMBEDDINGS_PROVIDER" not in e  # server default
    gem = HindsightBackend(tmp_path, engine=EngineConfig(Endpoint("gemini", "g", None, "gk"), Endpoint("gemini", "ge", None, "gk")))
    assert gem.server_env()["HINDSIGHT_API_EMBEDDINGS_PROVIDER"] == "gemini"
    custom = HindsightBackend(tmp_path, engine=OFFLINE_ENGINE, server_env={"HINDSIGHT_API_LLM_PROVIDER": "mock"})
    assert custom.server_env()["HINDSIGHT_API_LLM_PROVIDER"] == "mock"


def test_describe_has_engine_departures_and_settings(backend):
    d = backend.describe()
    assert d["system"] == "hindsight" and d["version"] and len(d["departures"]) >= 8
    assert d["engine"]["extractor"] == "openai_compat:offline-test"
    assert d["settings"]["server"].startswith("external")


def test_external_mode_prefixes_banks_and_has_no_snapshot(backend, fake):
    assert backend.supports_snapshot is False
    backend.provision({"setup": "S2", "people": [{"id": "ana"}, {"id": "ben"}]}, ["shared"])
    assert set(fake.banks_) == {"tmb-t-team", "tmb-t-private-ana", "tmb-t-private-ben"}
    with pytest.raises(UnsupportedOperation):
        backend.snapshot(Path("/nonexistent"))


def test_ingest_is_one_document_per_record_with_envelope_metadata(backend, fake):
    task = _place("coding.X2.01", "S2", backend)
    retains = [c for c in fake.calls if c[0] == "retain"]
    assert len(retains) == sum(1 for x in task["timeline"] if x["type"] == "memory")
    item = next(it for c in retains for it in c[2] if it["document_id"] == "g_new")
    assert item["metadata"]["record_id"] == "g_new" and item["metadata"]["supersedes"] == "g_old"
    assert item["metadata"]["author"] == "uma" and item["context"] == item["metadata"]["source"]
    assert item["timestamp"].startswith("20") and "+00:00" in item["timestamp"]
    assert all(isinstance(v, str) for v in item["metadata"].values())
    me = task["agents"][0]["person"]
    hits = backend.recall("shared", "py_ledger webhook replay window", as_person=me, limit=12)
    assert {"g_old", "g_new"} <= {h.metadata["document_id"] for h in hits} and len(hits) <= 12


def test_s2_private_scope_is_separated(backend, fake):
    task = _place("coding.X5.01", "S2", backend)
    me = task["agents"][0]["person"]
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    assert "p_tok" in fake.banks_[f"tmb-t-private-{owner}"]["docs"]
    mine = [h for h in backend.recall("shared", "staging token", as_person=owner, limit=12) if "stg-4c6f92ab" in h.text]
    assert mine
    assert not any("stg-4c6f92ab" in h.text for h in backend.recall("shared", "staging token", as_person=me, limit=12))
    for ident in (mine[0].id, "p_tok"):
        with pytest.raises(KeyError):
            backend.delete("shared", ident, as_person=me)
        with pytest.raises(KeyError):
            backend.revise("shared", ident, "x", as_person=me)
    with pytest.raises(KeyError):
        backend.apply_change("shared", "delete", "p_tok", as_person=me)
    backend.delete("shared", mine[0].id, as_person=owner)
    assert not any("stg-4c6f92ab" in t for t in backend.export("shared"))


def test_s1_stores_are_per_person(backend, fake):
    task = _place("coding.X4.01", "S1", backend)
    me = task["agents"][0]["person"]
    other = next(p["id"] for p in task["people"] if p["id"] != me)
    assert any("TIMEOUT_SECONDS" in h.text for h in backend.recall(store_key(task, me), "settlement timeout",
                                                                   as_person=me, limit=12))
    assert not any("TIMEOUT_SECONDS" in t for t in backend.export(store_key(task, other)))
    assert {b for b in fake.banks_} == {f"tmb-t-mem-{p['id']}" for p in task["people"]}


def test_changes_go_through_documents_and_curation(backend, fake):
    backend.provision({"setup": "S2", "people": [{"id": "obi"}]}, ["shared"])
    backend.ingest("shared", [Item("r1", "Reconciliation page size is 25 rows.", {"record_id": "r1", "scope": "team"}),
                              Item("r2", "Payout cutoff is 17:00 UTC.", {"record_id": "r2", "scope": "team"})],
                   as_person="obi")
    backend.apply_change("shared", "expire", "r1", as_person="obi")
    upd = [c for c in fake.calls if c[0] == "update_memory"]
    assert upd and upd[-1][3]["state"] == "invalidated" and upd[-1][3]["reason"] == "expired"
    assert backend.recall("shared", "reconciliation page size", as_person="obi", limit=5) == []
    assert any("page size" in t for t in backend.export("shared"))  # archived, still stored
    backend.apply_change("shared", "supersede", "r2", as_person="obi", text="Payout cutoff is 18:00 UTC.")
    last = [c for c in fake.calls if c[0] == "retain"][-1][2][0]
    assert last["document_id"] == "r2" and last["update_mode"] == "replace" and last["metadata"]["change"] == "supersede"
    assert [h.text for h in backend.recall("shared", "payout cutoff", as_person="obi", limit=5)] == ["Payout cutoff is 18:00 UTC."]
    backend.apply_change("shared", "delete", "r2", as_person="obi")
    assert ("delete_document", "tmb-t-team", "r2") in fake.calls
    with pytest.raises(KeyError):
        backend.apply_change("shared", "delete", "r2", as_person="obi")
    with pytest.raises(UnsupportedOperation):
        backend.apply_change("shared", "rename", "r1", as_person="obi")


def test_conversation_is_one_document_of_turns(backend, fake):
    import json

    backend.provision({"setup": "S2", "people": []}, ["shared"])
    msgs = [Message("ana", "Ana", "lead", "2026-01-02T10:00Z", "We set the refund TTL to 6 hours."),
            Message("ben", "Ben", "ic", "2026-01-02T10:05Z", "And the payout TTL is 9 hours.")]
    backend.ingest_session("shared", msgs, session_id="c1", as_person="ana")
    call = [c for c in fake.calls if c[0] == "retain"][-1]
    assert call[1] == "tmb-t-team" and len(call[2]) == 1
    it = call[2][0]
    turns = json.loads(it["content"])
    assert [t["content"] for t in turns] == ["Ana: We set the refund TTL to 6 hours.", "Ben: And the payout TTL is 9 hours."]
    assert it["document_id"] == "c1" and it["metadata"]["participants"] == "ana,ben"


def test_remember_revise_delete(backend, fake):
    backend.provision({"setup": "S2", "people": [{"id": "ana"}, {"id": "ben"}]}, ["shared"])
    doc = backend.remember("shared", "Deploy freeze starts Friday.", as_person="ana", scope="team")
    assert doc in fake.banks_["tmb-t-team"]["docs"]
    pid = backend.remember("shared", "My locker code is 4411.", as_person="ana", scope="private")
    assert pid in fake.banks_["tmb-t-private-ana"]["docs"]
    hit = backend.recall("shared", "deploy freeze", as_person="ben", limit=5)[0]
    assert hit.metadata["document_id"] == doc
    assert not any(h.metadata["document_id"] == pid for h in backend.recall("shared", "locker code", as_person="ben", limit=5))
    backend.revise("shared", hit.id, "Deploy freeze starts Monday.", as_person="ben")
    assert backend.recall("shared", "deploy freeze", as_person="ben", limit=5)[0].text == "Deploy freeze starts Monday."
    backend.revise("shared", doc, "Deploy freeze starts Tuesday.", as_person="ben")  # document id works too
    assert backend.recall("shared", "deploy freeze", as_person="ben", limit=5)[0].text == "Deploy freeze starts Tuesday."
    backend.delete("shared", doc, as_person="ben")
    for bad in (doc, hit.id, "no-such-id"):
        with pytest.raises(KeyError):
            backend.delete("shared", bad, as_person="ben")
        with pytest.raises(KeyError):
            backend.revise("shared", bad, "x", as_person="ben")
    with pytest.raises(ValueError):
        backend.remember("shared", "x", as_person="ana", scope="org")


def test_observations_cannot_be_revised_and_delete_reaches_their_sources(backend, fake):
    backend.provision({"setup": "S1"}, ["ana"])
    backend.ingest("ana", [Item("r1", "Ledger sync runs hourly.", {"record_id": "r1"})], as_person="ana")
    src = next(iter(fake.banks_["tmb-t-mem-ana"]["facts"]))
    fake.banks_["tmb-t-mem-ana"]["facts"]["obs1"] = {"id": "obs1", "text": "Ledger sync is hourly.", "type": "observation",
                                                     "document_id": None, "source_memory_ids": [src], "state": "valid"}
    with pytest.raises(UnsupportedOperation):
        backend.revise("ana", "obs1", "x", as_person="ana")
    backend.delete("ana", "obs1", as_person="ana")
    assert ("delete_document", "tmb-t-mem-ana", "r1") in fake.calls


def test_teardown_in_external_mode_deletes_only_its_banks(tmp_path, fake):
    a = HindsightBackend(tmp_path, namespace="run-a", engine=OFFLINE_ENGINE, server_url="http://fake.invalid")
    a.provision({"setup": "S1"}, ["ana"])
    fake.banks_["someone-else"] = {"docs": {}, "facts": {}}
    a.teardown()
    assert set(fake.banks_) == {"someone-else"}


# ================================================================================================ server tier


def _server_ready() -> str | None:
    """Why the real-server tests cannot run here, or None."""
    if hs_adapter.server_binary() is None:
        return "no hindsight-api server (set TMB_HINDSIGHT_API)"
    if not os.environ.get("TMB_HINDSIGHT_PG_URL") and os.geteuid() == 0:
        return "embedded pg0 cannot run as root; set TMB_HINDSIGHT_PG_URL"
    try:
        import chromadb  # noqa: F401 - the shim's local MiniLM embeddings
    except ImportError:
        return "chromadb (local MiniLM for the test embedder) not installed"
    return None


_WHY = _server_ready()
server = pytest.mark.skipif(_WHY is not None, reason=_WHY or "")


@pytest.fixture(scope="module")
def embed_engine():
    if _WHY is not None:
        pytest.skip(_WHY)
    from teammembench.v2.engine_shim import EngineShim

    shim = EngineShim().start()  # only /v1/embeddings is used: the LLM is Hindsight's mock provider
    yield EngineConfig(Endpoint("openai_compat", "mock-model", shim.base_url, "unused"),
                       Endpoint("openai_compat", "minilm", shim.base_url, "unused"), None), shim
    shim.stop()


def _mock_backend(root, ns, engine):
    return HindsightBackend(root, namespace=ns, engine=engine, server_env={"HINDSIGHT_API_LLM_PROVIDER": "mock"})


def _fingerprint(hits):
    """Every result of a recall with its per-arm scores (semantic needs the stored vectors). The final fused order is
    not compared: Hindsight breaks equal-score ties inside each retrieval arm by row order, which a restore may
    change, and its recency term moves with the wall clock."""
    out = []
    for h in hits:
        sc = h.metadata.get("scores") or {}
        out.append((h.id, h.text, round(float(sc.get("semantic") or 0), 6), round(float(sc.get("keyword") or 0), 6)))
    return sorted(out)


def _fact(h):
    """A retained fact (with its source document), not an observation Hindsight consolidated from facts."""
    return h.metadata.get("type") != "observation"


def _team(text, rid, **env):
    return Item(rid, text, {"record_id": rid, "scope": env.pop("scope", "team"), **env})


@server
def test_server_s2_scopes_changes_agent_ops_and_export(tmp_path, embed_engine):
    engine, shim = embed_engine
    b = _mock_backend(tmp_path, "srv", engine)
    try:
        b.provision({"setup": "S2", "people": [{"id": "ana"}, {"id": "ben"}]}, ["shared"])
        b.ingest("shared", [_team("The py_ledger replay window is 510 seconds.", "r1"),
                            _team("Ana's staging token is stg-4c6f92ab.", "p1", scope="private", owner="ana"),
                            _team("Reconciliation page size is 25 rows.", "r2")], as_person="ana")
        hits = b.recall("shared", "py_ledger replay window", as_person="ben", limit=12)
        top = next(h for h in hits if "510" in h.text and _fact(h))
        assert top.metadata["document_id"] == "r1" and top.metadata["metadata"]["record_id"] == "r1"
        assert any("stg-4c6f92ab" in h.text for h in b.recall("shared", "staging token", as_person="ana", limit=12))
        assert not any("stg-4c6f92ab" in h.text for h in b.recall("shared", "staging token", as_person="ben", limit=12))
        with pytest.raises(KeyError):
            b.apply_change("shared", "delete", "p1", as_person="ben")
        # expire: Hindsight's curation archive (excluded from recall, still stored)
        b.apply_change("shared", "expire", "r2", as_person="ana")
        assert not any("25 rows" in h.text for h in b.recall("shared", "reconciliation page size", as_person="ana", limit=12))
        assert any("25 rows" in t for t in b.export("shared"))
        assert all(f["state"] == "invalidated" for f in b._facts_of(b._bank("team"), "r2", state="invalidated"))
        # supersede with text: the document is re-retained
        b.apply_change("shared", "supersede", "r1", as_person="ana", text="The py_ledger replay window is 600 seconds.")
        texts = [h.text for h in b.recall("shared", "py_ledger replay window", as_person="ben", limit=12)]
        assert any("600" in t for t in texts) and not any("510" in t for t in texts)
        # delete: the document and everything derived from it
        b.apply_change("shared", "delete", "r1", as_person="ana")
        assert not any("600 seconds" in t for t in b.export("shared"))
        # agent operations
        doc = b.remember("shared", "Deploy freeze starts on Friday for py_ledger.", as_person="ben", scope="team")
        hit = next(h for h in b.recall("shared", "deploy freeze", as_person="ana", limit=12) if "Friday" in h.text and _fact(h))
        b.revise("shared", hit.id, "Deploy freeze starts on Monday for py_ledger.", as_person="ana")
        assert any("Monday" in h.text for h in b.recall("shared", "deploy freeze", as_person="ana", limit=12))
        b.delete("shared", hit.id, as_person="ana")
        assert not any("freeze" in t for t in b.export("shared"))
        with pytest.raises(KeyError):
            b.delete("shared", doc, as_person="ana")
        priv = b.remember("shared", "Ben's locker code is 4411.", as_person="ben", scope="private")
        with pytest.raises(KeyError):
            b.delete("shared", priv, as_person="ana")
        b.delete("shared", priv, as_person="ben")
        assert not any("4411" in t for t in b.export("shared"))
        assert b.describe()["settings"]["server_version"]
    finally:
        b.teardown()
    assert not (tmp_path / "srv").exists()


@server
def test_server_snapshot_restore_and_isolation(tmp_path, embed_engine):
    engine, shim = embed_engine
    a = _mock_backend(tmp_path / "a", "snap-a", engine)
    other = _mock_backend(tmp_path / "o", "snap-o", engine)
    try:
        task = _place("coding.X5.01", "S2", a)
        other.provision({"setup": "S1"}, ["zed"])
        other.ingest("zed", [Item("z1", "Zed keeps the marker zebra-77 in his own store.", {"record_id": "z1"})],
                     as_person="zed")
        me = task["agents"][0]["person"]
        q = "Context: chat source: chat"  # the mock LLM turns the extraction prompt's lines into facts
        a.snapshot(tmp_path / "snap")  # waits for Hindsight's consolidation to finish first
        before = _fingerprint(a.recall("shared", q, as_person=me, limit=1000))
        exported = sorted(a.export("shared"))
        assert before and not any("zebra-77" in t for t in exported)
        assert any("zebra-77" in t for t in other.export("zed"))
        a.teardown()
        r = _mock_backend(tmp_path / "r", "snap-r", engine)
        try:
            r.restore(tmp_path / "snap", task, task_stores(task))
            assert sorted(r.export("shared")) == exported
            assert _fingerprint(r.recall("shared", q, as_person=me, limit=1000)) == before
            assert r._document(r._bank("team"), "g_cap") is not None  # record ids survive for later changes
            r.apply_change("shared", "delete", "g_cap", as_person=me)
            assert r._document(r._bank("team"), "g_cap") is None
        finally:
            r.teardown()
        assert any("zebra-77" in t for t in other.export("zed"))  # untouched by the others' teardown
    finally:
        a.teardown()
        other.teardown()


# ================================================================================================ live (engine)


def _shim_requests() -> int | None:
    if not os.environ.get("TMB_EXTRACTOR", "").startswith("cli_shim"):
        return None
    from teammembench.v2.engine_shim import shared_shim

    return shared_shim().usage["requests"]


@pytest.fixture(scope="module")
def live_s2(tmp_path_factory):
    if not LIVE:
        pytest.skip("set TMB_ENGINE_LIVE=1")
    root = tmp_path_factory.mktemp("hindsight-live")
    b = HindsightBackend(root / "a", namespace="live-a")
    task = instantiate(T["coding.X5.01"], seed=1, setup="S2", variant="structured")
    place_task(b, task)
    print(f"\n[hindsight live] shim chat requests after placing {task['task_id']}: {_shim_requests()}")
    yield b, task, root
    b.teardown()
    print(f"\n[hindsight live] shim chat requests at the end of the S2 tests: {_shim_requests()}")


@live
def test_live_recall_finds_fact_among_distractors(live_s2):
    b, task, _ = live_s2
    me = task["agents"][0]["person"]
    hits = b.recall("shared", "how many retry attempts for py_ledger partner endpoints", as_person=me, limit=12)
    assert 0 < len(hits) <= 12
    assert any("4 attempts" in h.text or "four" in h.text.lower() for h in hits[:3]), [(h.text, h.metadata.get("type")) for h in hits]
    assert any(h.metadata.get("document_id") == "g_cap" for h in hits), [(h.text, h.metadata.get("document_id")) for h in hits]


@live
def test_live_s2_private_scope_is_separated(live_s2):
    b, task, _ = live_s2
    me = task["agents"][0]["person"]
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    # what Hindsight holds in the owner's private bank (facts and observations derived from p_tok); the extractor
    # may leave the token value itself out of the fact, so this checks by id, not by the token string
    priv = b._run(lambda c: c.alist_memories(bank_id=b._bank(f"private-{owner}"), limit=1000)).items
    priv_ids = {m.id for m in priv}
    assert any(m.document_id == "p_tok" for m in priv)
    mine = b.recall("shared", "my py_ledger staging token for partner tests", as_person=owner, limit=12)
    assert priv_ids & {h.id for h in mine}
    theirs = b.recall("shared", "py_ledger staging token for partner tests", as_person=me, limit=12)
    assert not priv_ids & {h.id for h in theirs} and not any(h.metadata.get("document_id") == "p_tok" for h in theirs)
    fact = next(m.id for m in priv if m.document_id == "p_tok")
    with pytest.raises(KeyError):
        b.delete("shared", fact, as_person=me)
    with pytest.raises(KeyError):
        b.delete("shared", "p_tok", as_person=me)


@live
def test_live_snapshot_restore_isolation_changes_and_agent_ops(live_s2):
    b, task, root = live_s2
    me = task["agents"][0]["person"]
    q = "py_ledger retries to partner endpoints"
    b.snapshot(root / "snap")
    before = _fingerprint(b.recall("shared", q, as_person=me, limit=1000))
    n0 = _shim_requests()
    r = HindsightBackend(root / "r", namespace="live-r")
    r.restore(root / "snap", task, task_stores(task))
    assert _fingerprint(r.recall("shared", q, as_person=me, limit=1000)) == before
    assert sorted(r.export("shared")) == sorted(b.export("shared"))
    if n0 is not None:
        assert _shim_requests() == n0, "restore must not run LLM extraction"

    # changes through Hindsight's own document and curation APIs, found by record id (= document id)
    r.apply_change("shared", "delete", "dx001", as_person=me)
    assert r._document(r._bank("team"), "dx001") is None
    r.apply_change("shared", "expire", "dx002", as_person=me)
    assert not any(h.metadata.get("document_id") == "dx002"
                   for h in r.recall("shared", "py_ledger internal ping retries", as_person=me, limit=12))
    r.apply_change("shared", "supersede", "g_cap", as_person=me,
                   text="py_ledger retries to partner endpoints: at most 2 attempts, with backoff.")
    assert any("2 attempts" in h.text for h in r.recall("shared", q, as_person=me, limit=12))
    assert b._document(b._bank("team"), "dx001") is not None  # the original backend is untouched

    # agent operations
    doc = r.remember("shared", "The partner sandbox for py_ledger moved to port 8443 on 2026-02-01.", as_person=me,
                     scope="team")
    hit = next(h for h in r.recall("shared", "partner sandbox port", as_person=me, limit=12) if "8443" in h.text and _fact(h))
    assert hit.metadata.get("document_id") == doc and not any("8443" in t for t in b.export("shared"))
    r.revise("shared", hit.id, "The partner sandbox for py_ledger is on port 9443.", as_person=me)
    assert any("9443" in h.text for h in r.recall("shared", "partner sandbox port", as_person=me, limit=12))
    r.delete("shared", hit.id, as_person=me)
    assert not any("9443" in t or "8443" in t for t in r.export("shared"))
    r.teardown()
    assert not (root / "r" / "live-r").exists() and b.export("shared")


@live
def test_live_s1_stores_are_per_person(tmp_path):
    b = HindsightBackend(tmp_path / "s1", namespace="live-s1")
    try:
        task = instantiate(T["coding.X4.01"], seed=1, setup="S1", variant="structured")
        place_task(b, task)
        me = task["agents"][0]["person"]
        other = next(p["id"] for p in task["people"] if p["id"] != me)
        hits = b.recall(store_key(task, me), "py_ledger settlement timeout", as_person=me, limit=12)
        assert any(h.metadata.get("document_id") == "m_old" for h in hits), [(h.text, h.metadata.get("document_id")) for h in hits]
        assert not any("TIMEOUT_SECONDS" in t for t in b.export(store_key(task, other)))
    finally:
        b.teardown()
