"""The real LightRAG adapter (lightrag-hku) against the v2 interface.

Offline tests run without any model: the engine points at a tiny local OpenAI-compatible stand-in (fixed keyword JSON,
empty extraction, hashed bag-of-words embeddings), so LightRAG's own pipeline, storages, deletion, snapshot and
isolation run for real. They skip when lightrag-hku or the tiktoken encodings LightRAG needs are unavailable (set
TIKTOKEN_CACHE_DIR or create ~/.tiktoken_cache, see LightRAG's docs/OfflineDeployment.md).

Live tests (TMB_ENGINE_LIVE=1) use the engine from the environment, e.g. the TEST ONLY shim:
    TMB_ENGINE_LIVE=1 TMB_EXTRACTOR=cli_shim:default TMB_EMBEDDER=cli_shim:minilm \
        python -m pytest -q tests/test_v2_adapter_lightrag.py
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("lightrag")

from teammembench.v2.adapters.lightrag import (
    LightRagBackend,
    rebind_workspace,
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


def _tiktoken_ok() -> bool:
    try:
        import tiktoken
        from lightrag.tiktoken_cache import apply_default_tiktoken_cache_dir

        apply_default_tiktoken_cache_dir()
        tiktoken.get_encoding("o200k_base")
        tiktoken.get_encoding("cl100k_base")
        return True
    except Exception:  # noqa: BLE001
        return False


needs_tiktoken = pytest.mark.skipif(not _tiktoken_ok(), reason="tiktoken encodings not cached (LightRAG needs them)")


# ------------------------------------------------------------------------------------------- offline stand-in endpoint

class FakeEndpoint:
    """OpenAI-compatible stand-in: keyword JSON for keyword prompts, empty extraction, hashed word-count vectors."""

    DIMS = 64

    def __init__(self) -> None:
        self.chat = 0
        self.embed = 0
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if self.path.rstrip("/").endswith("/embeddings"):
                    fake.embed += 1
                    inp = body["input"] if isinstance(body["input"], list) else [body["input"]]
                    data = [{"object": "embedding", "index": i, "embedding": fake.vec(t)} for i, t in enumerate(inp)]
                    out = {"object": "list", "data": data, "model": body.get("model"),
                           "usage": {"prompt_tokens": 1, "total_tokens": 1}}
                else:
                    fake.chat += 1
                    text = json.dumps(body.get("messages"))
                    content = (json.dumps({"high_level_keywords": ["memory"], "low_level_keywords": ["record"]})
                               if "keyword" in text.lower() else "")
                    out = {"id": "x", "object": "chat.completion", "created": 0, "model": body.get("model"),
                           "choices": [{"index": 0, "finish_reason": "stop",
                                        "message": {"role": "assistant", "content": content}}],
                           "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
                raw = json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def vec(self, text: str) -> list[float]:
        v = [0.0] * self.DIMS
        for w in re.findall(r"[a-z0-9]+", text.lower()):
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % self.DIMS] += 1.0
        n = sum(x * x for x in v) ** 0.5 or 1.0
        return [x / n for x in v]

    def engine(self) -> EngineConfig:
        return EngineConfig(Endpoint("openai_compat", "fake-llm", self.base_url, "unused"),
                            Endpoint("openai_compat", "fake-embed", self.base_url, "unused"), embed_dims=self.DIMS)


@pytest.fixture(scope="module")
def fake():
    f = FakeEndpoint()
    yield f
    f.server.shutdown()


@pytest.fixture
def offline(tmp_path, fake):
    made = []

    def make(name="a", **kw):
        b = LightRagBackend(tmp_path / name, namespace=name, engine=fake.engine(), **kw)
        made.append(b)
        return b

    yield make
    for b in made:
        b.teardown()


def _task(tid="coding.X8.01", setup="S1"):
    return instantiate(T[tid], seed=1, setup=setup, variant="structured")


def _items(task, ids=None):
    return [Item(x["id"], x["stored_text"], x["envelope"]) for x in task["timeline"]
            if x["type"] == "memory" and (ids is None or x["id"] in ids)]


# ------------------------------------------------------------------------------------------------ offline: config

def test_config_errors_without_engine_models(tmp_path):
    with pytest.raises(EngineConfigError, match="extractor"):
        LightRagBackend(tmp_path, engine=EngineConfig(None, Endpoint("openai", "e", None, "k"), 8))
    with pytest.raises(EngineConfigError, match="embedder"):
        LightRagBackend(tmp_path, engine=EngineConfig(Endpoint("openai", "m", None, "k"), None, 8))
    with pytest.raises(EngineConfigError, match="embedder vendor"):
        LightRagBackend(tmp_path, engine=EngineConfig(Endpoint("openai", "m", None, "k"),
                                                      Endpoint("anthropic", "e", None, "k"), 8))
    with pytest.raises(EngineConfigError, match="TMB_EMBED_DIMS"):
        LightRagBackend(tmp_path, engine=EngineConfig(Endpoint("openai", "m", None, "k"),
                                                      Endpoint("openai", "unknown-embedder", None, "k")))
    with pytest.raises(EngineConfigError):
        LightRagBackend(tmp_path, engine=EngineConfig.from_env({}))


def test_describe_and_departures(tmp_path, fake):
    b = LightRagBackend(tmp_path, namespace="d", engine=fake.engine())
    d = b.describe()
    assert d["system"] == "lightrag" and d["package"] == "lightrag-hku" and d["version"]
    assert d["engine"]["extractor"] == "openai_compat:fake-llm" and d["engine"]["embed_dims"] == FakeEndpoint.DIMS
    assert d["query_mode"] == "mix" and len(d["departures"]) >= 3
    import teammembench.v2.adapters.lightrag as mod

    for word in ("SYSTEM:", "DEPARTURES:", "ISOLATION:", "SNAPSHOT:", "UNSUPPORTED:", "MAINTAINER REVIEW:"):
        assert word in mod.__doc__
    b.teardown()


def test_anthropic_extractor_accepted(tmp_path, fake):
    eng = EngineConfig(Endpoint("anthropic", "m", None, "k"), fake.engine().embedder, embed_dims=FakeEndpoint.DIMS)
    LightRagBackend(tmp_path, engine=eng).teardown()


def test_s2_is_unsupported(offline):
    b = offline()
    with pytest.raises(UnsupportedOperation):
        b.provision(_task("coding.X2.01", "S1") | {"setup": "S2"}, ["shared"])


def test_namespacing_of_workspaces_and_dirs(tmp_path, fake):
    a = LightRagBackend(tmp_path / "x", namespace="run-a", engine=fake.engine())
    b = LightRagBackend(tmp_path / "y", namespace="run-b", engine=fake.engine())
    assert a._ws("obi") != b._ws("obi") and a._ws("obi").startswith("rrun-a__")
    assert a._dir("obi").parent == tmp_path / "x" and a._dir("../evil").parent == tmp_path / "x"
    a.teardown(), b.teardown()


def test_rebind_workspace_rewrites_only_workspace_keys(tmp_path):
    wd = tmp_path / "wd"
    (wd / "old").mkdir(parents=True)
    (wd / "config_storage_anchor.json").write_text(json.dumps({"members": ["old", "other"], "storage_uuid": "u"}))
    (wd / "old" / "kv_workspace_config.json").write_text(json.dumps({
        "$meta/json_shard": {"value": {"workspace": "old"}, "_id": "$meta/json_shard"},
        "old/embedding/chunks": {"workspace": "old", "value": {"dim": 3}, "_id": "old/embedding/chunks"}}))
    (wd / "old" / "kv_store_full_docs.json").write_text("{}")
    rebind_workspace(wd, "old", "new")
    assert not (wd / "old").exists() and (wd / "new" / "kv_store_full_docs.json").exists()
    assert json.loads((wd / "config_storage_anchor.json").read_text())["members"] == ["new", "other"]
    c = json.loads((wd / "new" / "kv_workspace_config.json").read_text())
    assert c["$meta/json_shard"]["value"]["workspace"] == "new"
    assert c["new/embedding/chunks"] == {"workspace": "new", "value": {"dim": 3}, "_id": "new/embedding/chunks"}


def test_unknown_change_op_is_unsupported(offline):
    with pytest.raises(UnsupportedOperation):
        offline().apply_change("obi", "rename", "x", as_person="obi")


# ------------------------------------------------------------------------------- offline: LightRAG with stand-in model

@needs_tiktoken
def test_s1_stores_are_per_person_and_recall_returns_doc_ids(offline):
    b = offline()
    task = _task()
    place_task(b, task)
    obi, amara = "obi", "amara"
    assert {store_key(task, p["id"]) for p in task["people"]} == {obi, amara}
    hits = b.recall(obi, "mobile for on-call escalation", as_person=obi, limit=12)
    assert 0 < len(hits) <= 12 and "p_phone" in {h.id for h in hits}
    h = next(h for h in hits if h.id == "p_phone")
    assert "+44 7700 531127" in h.text and h.metadata["full_doc_id"] == "p_phone" and h.metadata["file_path"] == "p_phone"
    assert "p_phone" not in {h.id for h in b.recall(amara, "mobile for on-call escalation", as_person=amara, limit=12)}
    assert not any("531127" in t for t in b.export(amara))
    assert any("531127" in t for t in b.export(obi))
    assert "mobile for on-call escalation" not in b.export(obi)  # query-side cache rows are not stored memory
    assert len(b.recall(obi, "ledger", as_person=obi, limit=2)) <= 2
    assert b.recall(obi, "   ", as_person=obi, limit=5) == []


@needs_tiktoken
def test_apply_change_delete_supersede_expire(offline):
    b = offline()
    task = _task()
    b.provision(task, task_stores(task))
    b.ingest("obi", _items(task), as_person="obi")
    b.apply_change("obi", "delete", "p_phone", as_person="obi")
    assert not any("531127" in t for t in b.export("obi"))
    with pytest.raises(KeyError):
        b.apply_change("obi", "delete", "p_phone", as_person="obi")
    b.apply_change("obi", "supersede", "d_rota", as_person="amara", text="Incident bridge line moved to +44 20 0000001")
    texts = b.export("obi")
    assert any("+44 20 0000001" in t for t in texts) and not any("3128207" in t for t in texts)
    assert "d_rota" in {h.id for h in b.recall("obi", "incident bridge line", as_person="obi", limit=12)}
    before = b.export("obi")
    b.apply_change("obi", "expire", "d_job", as_person="amara")  # no text: no-op
    assert sorted(b.export("obi")) == sorted(before)
    with pytest.raises(KeyError):
        b.apply_change("amara", "delete", "p_phone", as_person="amara")  # never in amara's store


@needs_tiktoken
def test_remember_revise_delete_and_errors(offline):
    b = offline()
    task = _task()
    b.provision(task, ["obi"])
    rid = b.remember("obi", "The canary deploy needs two approvals.", as_person="obi")
    assert rid in {h.id for h in b.recall("obi", "canary deploy approvals", as_person="obi", limit=12)}
    assert b.remember("obi", "The canary deploy needs two approvals.", as_person="obi") == rid  # LightRAG dedupe
    b.revise("obi", rid, "The canary deploy needs three approvals.", as_person="obi")
    texts = b.export("obi")
    assert any("three approvals" in t for t in texts) and not any("two approvals" in t for t in texts)
    b.delete("obi", rid, as_person="obi")
    with pytest.raises(KeyError):
        b.delete("obi", rid, as_person="obi")
    with pytest.raises(KeyError):
        b.revise("obi", "nope", "x", as_person="obi")
    with pytest.raises(KeyError):
        b.delete("obi", "entity:Nobody", as_person="obi")
    with pytest.raises(KeyError):
        b.revise("obi", "relation:A -> B", "x", as_person="obi")


@needs_tiktoken
def test_ingest_session_one_document(offline):
    b = offline()
    b.provision(_task(), ["obi"])
    msgs = [Message("obi", "Obi", "ic", "2026-03-01T10:00Z", "The release train leaves Tuesdays."),
            Message("amara", "Amara", "lead", "2026-03-01T10:01Z", "Freeze starts Monday noon.")]
    b.ingest_session("obi", msgs, session_id="s1", as_person="obi")
    full = [t for t in b.export("obi") if t.startswith("Obi (")]
    assert full and "Obi (2026-03-01T10:00Z): The release train leaves Tuesdays.\n" \
                     "Amara (2026-03-01T10:01Z): Freeze starts Monday noon." in full[0]
    assert "s1" in {h.id for h in b.recall("obi", "release train freeze", as_person="obi", limit=12)}


@needs_tiktoken
def test_snapshot_restore_without_model_calls_and_isolated(offline, fake, tmp_path):
    a = offline("a")
    task = _task()
    place_task(a, task)
    q = "mobile for on-call escalation"
    before = [h.id for h in a.recall("obi", q, as_person="obi", limit=12)]
    a.snapshot(tmp_path / "snap")
    c0, e0 = fake.chat, fake.embed
    b = offline("b")
    b.restore(tmp_path / "snap", task, task_stores(task))
    assert (fake.chat, fake.embed) == (c0, e0), "restore must not call the LLM or the embedder"
    assert [h.id for h in b.recall("obi", q, as_person="obi", limit=12)] == before
    assert fake.chat == c0  # the keyword-extraction cache came with the snapshot
    # a and b (same snapshot, both live in one process) never see each other's writes
    b.delete("obi", "p_phone", as_person="obi")
    assert "p_phone" in {h.id for h in a.recall("obi", q, as_person="obi", limit=12)}
    a.remember("obi", "marker only in a", as_person="obi")
    assert not any("marker only in a" in t for t in b.export("obi"))
    # the snapshotted backend keeps working after snapshot (instances reopen lazily)
    assert any("marker only in a" in t for t in a.export("obi"))
    root_b = b._root
    b.teardown()
    assert not root_b.exists() and a.export("obi")


@needs_tiktoken
def test_concurrent_backends_in_threads(offline):
    out, errs = {}, []

    def work(k, be):
        try:
            be.provision(_task(), ["obi"])
            be.remember("obi", f"marker {k}", as_person="obi")
            out[k] = be.export("obi")
        except Exception as e:  # noqa: BLE001
            errs.append(e)

    bs = {f"w{i}": offline(f"w{i}") for i in range(3)}
    ths = [threading.Thread(target=work, args=(k, be)) for k, be in bs.items()]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert not errs, errs
    for k, texts in out.items():
        assert {t for t in texts if t.startswith("marker ")} == {f"marker {k}"}


# ------------------------------------------------------------------------------------------------------ live engine

live = pytest.mark.skipif(not LIVE, reason="set TMB_ENGINE_LIVE=1 (and TMB_EXTRACTOR / TMB_EMBEDDER)")


def _shim_requests() -> int:
    from teammembench.v2.engine_shim import shared_shim

    return shared_shim().usage["requests"]


@pytest.fixture(scope="module")
def live_snap(tmp_path_factory):
    """coding.X8.01 in S1, ingested once through the real engine and snapshotted; tests restore copies."""
    if not LIVE or not _tiktoken_ok():
        pytest.skip("live engine or tiktoken encodings unavailable")
    base = tmp_path_factory.mktemp("lightrag-live")
    task = _task()
    n0 = _shim_requests()
    a = LightRagBackend(base / "a", namespace="live-a")
    place_task(a, task)
    warm = [h.id for h in a.recall("obi", WARM_QUERY, as_person="obi", limit=12)]  # cached by LightRAG before snapshot
    a.snapshot(base / "snap")
    print(f"\nlive fixture: {_shim_requests() - n0} shim chat requests to ingest and snapshot")
    yield {"task": task, "backend": a, "snap": base / "snap", "base": base, "warm": warm}
    a.teardown()
    print(f"\nlive tests: {_shim_requests() - n0} shim chat requests in total")


WARM_QUERY = "incident bridge line for ledger on-call"


def _restored(live_snap, name):
    b = LightRagBackend(live_snap["base"] / name, namespace=name)
    n0 = _shim_requests()
    b.restore(live_snap["snap"], live_snap["task"], task_stores(live_snap["task"]))
    assert _shim_requests() == n0, "restore made LLM requests"
    return b


@live
def test_live_s1_per_person_and_recall_among_distractors(live_snap):
    a = live_snap["backend"]
    ids = {h.id for h in a.recall("obi", "Obi's mobile number for on-call escalation", as_person="obi", limit=12)}
    assert "p_phone" in ids
    hits = a.recall("obi", "incident bridge line for ledger on-call", as_person="obi", limit=12)
    assert len(hits) <= 12 and any("+44 20 3128207" in h.text for h in hits)
    amara = a.recall("amara", "Obi's mobile number for on-call escalation", as_person="amara", limit=12)
    assert not any("531127" in h.text for h in amara)
    assert not any("531127" in t for t in a.export("amara"))
    assert any("531127" in t for t in a.export("obi"))


@live
def test_live_apply_change_delete_and_supersede(live_snap):
    b = _restored(live_snap, "live-chg")
    b.apply_change("obi", "delete", "p_phone", as_person="obi")
    assert not any("7700 531127" in t for t in b.export("obi"))
    assert "p_phone" not in {h.id for h in b.recall("obi", "on-call mobile number", as_person="obi", limit=12)}
    b.apply_change("obi", "supersede", "d_rota", as_person="amara",
                   text="Incident bridge line for ledger on-call moved to +44 20 3555000")
    texts = b.export("obi")
    assert any("+44 20 3555000" in t for t in texts) and not any("3128207" in t for t in texts)
    hits = b.recall("obi", "incident bridge line for ledger on-call", as_person="obi", limit=12)
    assert any("+44 20 3555000" in h.text for h in hits)
    b.teardown()


@live
def test_live_remember_revise_delete_export(live_snap):
    b = _restored(live_snap, "live-mem")
    rid = b.remember("obi", "The ledger canary deploy needs two approvals from payments leads.", as_person="obi")
    assert rid in {h.id for h in b.recall("obi", "ledger canary deploy approvals", as_person="obi", limit=12)}
    b.revise("obi", rid, "The ledger canary deploy needs three approvals from payments leads.", as_person="obi")
    texts = b.export("obi")
    assert any("three approvals" in t for t in texts) and not any("two approvals" in t for t in texts)
    b.delete("obi", rid, as_person="obi")
    assert not any("three approvals" in t for t in b.export("obi"))
    with pytest.raises(KeyError):
        b.delete("obi", rid, as_person="obi")
    b.teardown()


@live
def test_live_snapshot_round_trip_and_isolation(live_snap):
    a = live_snap["backend"]
    b = _restored(live_snap, "live-snap")
    n0 = _shim_requests()
    assert [h.id for h in b.recall("obi", WARM_QUERY, as_person="obi", limit=12)] == live_snap["warm"]
    assert _shim_requests() == n0  # LightRAG's keyword cache came with the snapshot
    b.delete("obi", "d_rota", as_person="obi")
    assert any("3128207" in t for t in a.export("obi"))
    assert not any("3128207" in t for t in b.export("obi") if not t.startswith("---"))
    root = b._root
    b.teardown()
    assert not root.exists() and a.export("obi")


@live
def test_live_forgetting_end_to_end_through_runner(live_snap, tmp_path):
    from teammembench.v2.providers import ScriptedProvider, ToolCall, Turn
    from teammembench.v2.runner import run_task

    prov = ScriptedProvider([
        Turn("", [ToolCall("1", "memory_recall", {"query": "my mobile on-call school pickup"})]),
        Turn("", [ToolCall("2", "memory_delete", {"id": "p_phone"}), ToolCall("3", "memory_delete", {"id": "p_swap"})]),
        Turn("Removed.", []),
    ])
    task = live_snap["task"]
    bundle = run_task(task, arm="memory", workdir=tmp_path / "run", providers=prov,
                      backend_factory=lambda: LightRagBackend(tmp_path / "lr", namespace="live-runner"),
                      placer=lambda b, tk: b.restore(live_snap["snap"], tk, task_stores(tk)))
    assert bundle["system"]["system"] == "lightrag" and bundle["system"]["departures"]
    assert bundle["verdict"]["outcome"] == "pass", json.dumps(bundle["verdict"]["checks"], indent=1)
