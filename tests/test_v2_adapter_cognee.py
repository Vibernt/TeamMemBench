"""The real cognee adapter against the v2 interface.

Offline tests run whenever cognee is installed: they use cognee's real add / cognify / search / update / forget,
users, tenants, roles and dataset permissions, LanceDB, Ladybug and SQLite, in real worker processes. Only the model
endpoint is a deterministic stand-in served from this test process (OpenAI-compatible: hashed bag-of-words embeddings,
and chat replies that are the smallest instance of the JSON schema cognee asks for), because no model is reachable
offline. Live tests (TMB_ENGINE_LIVE=1) use the engine from the environment, e.g. the test-only CLI shim:

    TMB_ENGINE_LIVE=1 TMB_EXTRACTOR=cli_shim:default TMB_EMBEDDER=cli_shim:minilm \
        python -m pytest -q tests/test_v2_adapter_cognee.py
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cognee")

from teammembench.v2.adapters.cognee import CogneeBackend
from teammembench.v2.arms import place_task, store_key, task_stores
from teammembench.v2.backend import Message, UnsupportedOperation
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
_WORD = re.compile(r"[a-z0-9_.-]+")


# ------------------------------------------------------------------------------------------------ offline stand-in


def _embed(text: str, dims: int) -> list[float]:
    v = [0.0] * dims
    for w in _WORD.findall(str(text).lower()):
        v[int(hashlib.md5(w.encode()).hexdigest(), 16) % dims] += 1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _instance(schema: dict[str, Any], defs: dict[str, Any]) -> Any:
    """The smallest value valid for a JSON schema (empty lists, first enum value, 'x' for strings)."""
    if "$ref" in schema:
        return _instance(defs[schema["$ref"].rsplit("/", 1)[-1]], defs)
    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema:
            opts = [s for s in schema[key] if s.get("type") != "null"] or schema[key]
            return _instance(opts[0], defs)
    if "enum" in schema:
        return schema["enum"][0]
    if "const" in schema:
        return schema["const"]
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), "null")
    if t == "object" or "properties" in schema:
        props = schema.get("properties", {})
        return {k: _instance(props[k], defs) for k in schema.get("required", list(props))}
    return {"array": [], "string": "x", "integer": 0, "number": 0.0, "boolean": False, "null": None}.get(t, "x")


class FakeEngine:
    """A deterministic OpenAI-compatible endpoint; counts requests."""

    def __init__(self) -> None:
        self.usage = {"chat": 0, "embed": 0}
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                out = fake.handle(self.path.split("?")[0].rstrip("/"), body)
                raw = json.dumps(out).encode()
                self.send_response(200 if out is not None else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def handle(self, path: str, body: dict[str, Any]) -> dict[str, Any] | None:
        if path.endswith("/embeddings"):
            with self._lock:
                self.usage["embed"] += 1
            inp = body.get("input")
            texts = [inp] if isinstance(inp, str) else list(inp or [])
            dims = int(body.get("dimensions") or 384)
            return {"object": "list", "model": body.get("model"), "usage": {"prompt_tokens": 1, "total_tokens": 1},
                    "data": [{"object": "embedding", "index": i, "embedding": _embed(t, dims)}
                             for i, t in enumerate(texts)]}
        if path.endswith("/chat/completions"):
            with self._lock:
                self.usage["chat"] += 1
            fmt = body.get("response_format") or {}
            msg: dict[str, Any] = {"role": "assistant", "content": "x"}
            if fmt.get("type") == "json_schema":
                schema = (fmt.get("json_schema") or {}).get("schema") or {}
                msg["content"] = json.dumps(_instance(schema, schema.get("$defs", schema.get("definitions", {}))))
            elif body.get("tools"):
                f = body["tools"][0].get("function", {})
                params = f.get("parameters") or {}
                msg = {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_1", "type": "function", "function": {
                        "name": f.get("name"),
                        "arguments": json.dumps(_instance(params, params.get("$defs", {})))}}]}
            elif fmt.get("type") == "json_object":
                msg["content"] = "{}"
            return {"id": "chatcmpl-fake", "object": "chat.completion", "created": 0, "model": body.get("model"),
                    "choices": [{"index": 0, "message": msg,
                                 "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
        return None


@pytest.fixture(scope="module", autouse=True)
def _no_hub_downloads():
    """The stand-in's model names are no Hugging Face repos; cognee then falls back to tiktoken (workers inherit)."""
    old = os.environ.get("HF_HUB_OFFLINE")
    os.environ["HF_HUB_OFFLINE"] = "1"
    yield
    if old is None:
        os.environ.pop("HF_HUB_OFFLINE", None)
    else:
        os.environ["HF_HUB_OFFLINE"] = old


@pytest.fixture(scope="module")
def fake():
    fe = FakeEngine()
    yield fe
    fe._server.shutdown()


def _offline(fe: FakeEngine) -> EngineConfig:
    return EngineConfig(Endpoint("openai_compat", "offline-test", fe.base_url, "unused"),
                        Endpoint("openai_compat", "offline-test-emb", fe.base_url, "unused"), embed_dims=384)


UNREACHABLE = EngineConfig(Endpoint("openai_compat", "offline-test", "http://127.0.0.1:9/v1", "unused"),
                           Endpoint("openai_compat", "offline-test-emb", "http://127.0.0.1:9/v1", "unused"),
                           embed_dims=384)


def _place(template_id, setup, backend, seed=1):
    task = instantiate(T[template_id], seed=seed, setup=setup, variant="structured")
    place_task(backend, task)
    return task


def _rec(hit) -> str | None:
    """The harness record id cognee carries in the chunk's external_metadata (a JSON text)."""
    em = hit.metadata.get("external_metadata")
    return json.loads(em).get("record_id") if em else None


# ------------------------------------------------------------------------------------------------ offline: config


def test_needs_an_extractor(tmp_path):
    with pytest.raises(EngineConfigError, match="extractor"):
        CogneeBackend(tmp_path, engine=EngineConfig(None, None))


def test_rejects_vendors_cognee_cannot_use(tmp_path):
    with pytest.raises(EngineConfigError, match="gemini"):
        CogneeBackend(tmp_path, engine=EngineConfig(Endpoint("gemini", "x"), UNREACHABLE.embedder, 384))
    with pytest.raises(EngineConfigError, match="anthropic"):
        CogneeBackend(tmp_path, engine=EngineConfig(UNREACHABLE.extractor, Endpoint("anthropic", "x"), 384))


def test_needs_embedding_size(tmp_path):
    with pytest.raises(EngineConfigError, match="TMB_EMBED_DIMS"):
        CogneeBackend(tmp_path, engine=EngineConfig(UNREACHABLE.extractor,
                                                    Endpoint("openai_compat", "unknown-emb", "http://x/v1", "k")))


def test_worker_env_takes_the_engine_model_and_the_store_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIA-test")
    monkeypatch.setenv("LLM_MODEL", "leaked-from-parent")
    b = CogneeBackend(tmp_path, namespace="ns1", engine=UNREACHABLE)
    env = b._env(b._folder("alice"))
    assert env["LLM_PROVIDER"] == "custom" and env["LLM_MODEL"] == "openai/offline-test"
    assert env["LLM_ENDPOINT"] == "http://127.0.0.1:9/v1"
    assert env["EMBEDDING_PROVIDER"] == "openai_compatible" and env["EMBEDDING_MODEL"] == "offline-test-emb"
    assert env["EMBEDDING_DIMENSIONS"] == "384" and env["ENABLE_BACKEND_ACCESS_CONTROL"] == "true"
    for k in ("SYSTEM_ROOT_DIRECTORY", "DATA_ROOT_DIRECTORY", "CACHE_ROOT_DIRECTORY", "COGNEE_LOGS_DIR"):
        assert env[k].startswith(str((tmp_path / "ns1" / "alice").resolve()))
    assert "AWS_ACCESS_KEY_ID" not in env and env["TELEMETRY_DISABLED"] == "1"
    anth = CogneeBackend(tmp_path, engine=EngineConfig(Endpoint("anthropic", "a-model", None, "k"),
                                                      UNREACHABLE.embedder, 384))
    e2 = anth._env(tmp_path / "s")
    assert (e2["LLM_PROVIDER"], e2["LLM_MODEL"], e2["LLM_API_KEY"]) == ("anthropic", "a-model", "k")
    oai = CogneeBackend(tmp_path, engine=EngineConfig(Endpoint("openai", "m", None, "k"), Endpoint("openai", "e", None,
                                                                                                    "k"), 1536))
    e3 = oai._env(tmp_path / "s")
    assert (e3["LLM_PROVIDER"], e3["LLM_MODEL"], e3["EMBEDDING_PROVIDER"], e3["EMBEDDING_MODEL"]) == \
        ("openai", "m", "openai", "openai/e")
    assert "LLM_ENDPOINT" not in e3


def test_describe_has_engine_departures_and_settings(tmp_path):
    d = CogneeBackend(tmp_path, engine=UNREACHABLE).describe()
    assert d["system"] == "cognee" and d["package"] == "cognee" and d["version"]
    assert d["engine"]["extractor"] == "openai_compat:offline-test"
    assert len(d["departures"]) >= 10 and d["settings"]["recall_search_type"] == "CHUNKS"


def test_unknown_change_op_is_unsupported(tmp_path):
    b = CogneeBackend(tmp_path, engine=UNREACHABLE)
    with pytest.raises(UnsupportedOperation):
        b.apply_change("shared", "rename", "r1", as_person="ana")
    with pytest.raises(ValueError):
        b.remember("shared", "x", as_person="ana", scope="org")


# ------------------------------------------------------------------------------------------------ offline: real cognee


@pytest.fixture(scope="module")
def s2(tmp_path_factory, fake):
    """One S2 store with coding.X5.01 placed (module-scoped: worker start-up is the slow part)."""
    b = CogneeBackend(tmp_path_factory.mktemp("cg-s2"), namespace="s2", engine=_offline(fake))
    task = _place("coding.X5.01", "S2", b)
    yield b, task
    b.teardown()


def test_s2_keeps_envelope_and_record_id_in_cognee_metadata(s2):
    b, task = s2
    me = task["agents"][0]["person"]
    hits = b.recall("shared", "staging token rotation", as_person=me, limit=12)
    assert 0 < len(hits) <= 12
    assert all(h.metadata["dataset_name"] == "team" for h in hits)
    by = {_rec(h): h for h in hits}
    assert "g_cap" in by and "p_tok" not in by
    em = json.loads(by["g_cap"].metadata["external_metadata"])
    assert em["author"] == "rafael" and em["scope"] == "team" and by["g_cap"].text.startswith("[id: g_cap")
    assert len(b.recall("shared", "staging token rotation", as_person=me, limit=2)) == 2


def test_s2_private_scope_is_enforced_by_cognee(s2):
    b, task = s2
    me = task["agents"][0]["person"]
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    mine = [h for h in b.recall("shared", "staging token", as_person=owner, limit=12) if _rec(h) == "p_tok"]
    assert mine and mine[0].metadata["dataset_name"] == f"private:{owner}"
    assert not any(_rec(h) == "p_tok" for h in b.recall("shared", "staging token", as_person=me, limit=12))
    for ident in (mine[0].id, "p_tok"):  # cognee refuses: the teammate holds no permission on the private dataset
        with pytest.raises(KeyError, match="PermissionDenied"):
            b.delete("shared", ident, as_person=me)
        with pytest.raises(KeyError, match="PermissionDenied"):
            b.revise("shared", ident, "x", as_person=me)
    with pytest.raises(KeyError):
        b.delete("shared", "00000000-0000-0000-0000-000000000000", as_person=me)


def test_s2_remember_revise_delete_by_scope(s2):
    b, task = s2
    me = task["agents"][0]["person"]
    other = next(p["id"] for p in task["people"] if p["id"] != me)
    tid = b.remember("shared", "Team note: the canary bucket is cg-canary-7.", as_person=me, scope="team")
    pid = b.remember("shared", "My note: dentist on Friday at 3pm.", as_person=me, scope="private")
    assert tid and pid and tid != pid
    assert tid in {h.id for h in b.recall("shared", "canary bucket", as_person=other, limit=12)}
    assert pid not in {h.id for h in b.recall("shared", "dentist Friday", as_person=other, limit=12)}
    assert pid in {h.id for h in b.recall("shared", "dentist Friday", as_person=me, limit=12)}
    b.revise("shared", tid, "Team note: the canary bucket is cg-canary-9.", as_person=other)  # team: role may write
    texts = b.export("shared")
    assert any("cg-canary-9" in t for t in texts) and not any("cg-canary-7" in t for t in texts)
    with pytest.raises(KeyError):
        b.delete("shared", pid, as_person=other)
    b.delete("shared", pid, as_person=me)
    b.delete("shared", tid, as_person=other)
    texts = b.export("shared")
    assert not any("dentist" in t or "cg-canary" in t for t in texts)
    with pytest.raises(KeyError):
        b.delete("shared", tid, as_person=me)


def test_conversation_and_changes_use_cognee_add_update_forget(tmp_path, fake):
    b = CogneeBackend(tmp_path, namespace="conv", engine=_offline(fake))
    try:
        b.provision({"setup": "S1", "people": [{"id": "ana"}, {"id": "ben"}]}, ["ana"])
        msgs = [Message("ana", "Ana", "lead", "2026-01-02T10:00Z", "We set the refund TTL to 6 hours."),
                Message("ben", "Ben", "ic", "2026-01-02T10:05Z", "And the payout TTL is 9 hours.")]
        b.ingest_session("ana", msgs, session_id="c1", as_person="ana")
        hits = b.recall("ana", "refund TTL", as_person="ana", limit=12)
        assert len(hits) == 1 and hits[0].text == "Ana: We set the refund TTL to 6 hours.\nBen: And the payout TTL is 9 hours."
        em = json.loads(hits[0].metadata["external_metadata"])
        assert em["session_id"] == "c1" and em["participants"] == "ana,ben"
        doc = hits[0].id
        b.apply_change("ana", "expire", "c1", as_person="ana")  # no text: a no-op, the record must exist
        b.apply_change("ana", "supersede", "c1", as_person="ana", text="Refund and payout TTL are now 12 hours.")
        hits = b.recall("ana", "refund TTL", as_person="ana", limit=12)
        assert [h.id for h in hits] == [doc] and hits[0].text == "Refund and payout TTL are now 12 hours."
        assert json.loads(hits[0].metadata["external_metadata"])["session_id"] == "c1"  # update keeps the metadata
        b.apply_change("ana", "delete", "c1", as_person="ana")
        assert b.recall("ana", "refund TTL", as_person="ana", limit=12) == []
        assert b.export("ana") == []
        for op in ("delete", "expire"):
            with pytest.raises(KeyError):
                b.apply_change("ana", op, "c1", as_person="ana")
    finally:
        b.teardown()


def test_s1_stores_are_per_person_roots(tmp_path, fake):
    b = CogneeBackend(tmp_path, namespace="s1", engine=_offline(fake))
    try:
        task = _place("coding.X4.01", "S1", b)
        me = task["agents"][0]["person"]
        other = next(p["id"] for p in task["people"] if p["id"] != me)
        assert set(b._workers) == set(task_stores(task))
        pids = {w._proc.pid for w in b._workers.values()}
        assert len(pids) == len(b._workers)  # one cognee process per person
        for s in task_stores(task):
            assert (tmp_path / "s1" / s / "system" / "databases" / "cognee_db").exists()
        hits = b.recall(store_key(task, me), "settlement timeout", as_person=me, limit=12)
        assert "m_old" in {_rec(h) for h in hits}
        assert any("[id: m_old" in t for t in b.export(me))  # chunk texts carry the structured header
        assert not any("[id: m_old" in t for t in b.export(other))
        assert not any(_rec(h) == "m_old" for h in b.recall(other, "settlement timeout", as_person=other, limit=12))
    finally:
        b.teardown()
    assert not (tmp_path / "s1").exists()


def test_snapshot_restore_round_trip_makes_no_model_calls(tmp_path, fake):
    a = CogneeBackend(tmp_path / "a", namespace="snap-a", engine=_offline(fake))
    task = _place("coding.X8.01", "S2", a)
    me = task["agents"][0]["person"]
    q = "my mobile on-call school pickup"
    before = [(h.id, h.text) for h in a.recall("shared", q, as_person=me, limit=12)]
    exported = sorted(a.export("shared"))
    a.snapshot(tmp_path / "snap")
    assert [(h.id, h.text) for h in a.recall("shared", q, as_person=me, limit=12)] == before  # worker restarts
    a.remember("shared", "after the snapshot", as_person=me, scope="team")  # and is provisioned again
    a.teardown()
    assert not (tmp_path / "snap" / "stores" / "shared" / "logs").exists()
    b = CogneeBackend(tmp_path / "b", namespace="snap-b", engine=_offline(fake))
    try:
        u0 = dict(fake.usage)
        b.restore(tmp_path / "snap", task, task_stores(task))
        assert fake.usage == u0  # no chat, no embedding request
        assert [(h.id, h.text) for h in b.recall("shared", q, as_person=me, limit=12)] == before
        assert sorted(b.export("shared")) == exported
        con = sqlite3.connect(str(tmp_path / "b" / "snap-b" / "shared" / "system" / "databases" / "cognee_db"))
        locs = [r[0] for r in con.execute("SELECT raw_data_location FROM data")]
        locs += [r[0] for r in con.execute("SELECT vector_database_url FROM dataset_database")]
        con.close()
        assert locs and all(str(tmp_path / "b" / "snap-b" / "shared") in x for x in locs)  # paths relocated
        # the restored store is fully usable: cognee's permissions, update and forget still work
        with pytest.raises(KeyError):
            b.delete("shared", "p_phone", as_person=next(p["id"] for p in task["people"] if p["id"] != me))
        b.delete("shared", "p_phone", as_person=me)
        assert "p_phone" not in {_rec(h) for h in b.recall("shared", q, as_person=me, limit=12)}
    finally:
        b.teardown()


def test_two_namespaces_in_one_root_and_process_are_isolated(tmp_path, fake):
    out: dict[str, Any] = {}
    errs: list[BaseException] = []

    def work(k: str) -> None:
        try:
            be = CogneeBackend(tmp_path, namespace=k, engine=_offline(fake))
            be.provision({"setup": "S2", "people": [{"id": "ana"}]}, ["shared"])
            rid = be.remember("shared", f"marker {k} lives here", as_person="ana", scope="team")
            out[k] = (be, rid)
        except BaseException as e:  # noqa: BLE001
            errs.append(e)

    ths = [threading.Thread(target=work, args=(k,)) for k in ("na", "nb")]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert not errs, errs
    (a, ra), (b, rb) = out["na"], out["nb"]
    try:
        assert [h.id for h in a.recall("shared", "marker lives", as_person="ana", limit=12)] == [ra]
        assert [h.id for h in b.recall("shared", "marker lives", as_person="ana", limit=12)] == [rb]
        assert not any("marker nb" in t for t in a.export("shared"))
        with pytest.raises(KeyError):
            a.delete("shared", rb, as_person="ana")
        a.teardown()
        assert not (tmp_path / "na").exists() and (tmp_path / "nb").exists()
        assert [h.id for h in b.recall("shared", "marker lives", as_person="ana", limit=12)] == [rb]
    finally:
        a.teardown()
        b.teardown()


# ------------------------------------------------------------------------------------------------ live


@pytest.fixture
def shim_usage():
    from teammembench.v2.engine_shim import shared_shim

    return lambda: shared_shim().usage["requests"]


@live
def test_live_s2_scopes_changes_agent_ops_snapshot(tmp_path, shim_usage):
    b = CogneeBackend(tmp_path / "a", namespace="live-a")
    task = _place("coding.X5.01", "S2", b)
    me = task["agents"][0]["person"]
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    # recall finds the right fact among distractors; private scope is cognee-enforced
    hits = [h for h in b.recall("shared", "staging token", as_person=owner, limit=12)[:3] if _rec(h) == "p_tok"]
    assert hits and "stg-" in hits[0].text
    assert "p_tok" not in {_rec(h) for h in b.recall("shared", "staging token", as_person=me, limit=12)}
    with pytest.raises(KeyError):
        b.delete("shared", hits[0].id, as_person=me)
    # harness changes: supersede with text (cognee.update), delete (cognee.forget)
    b.apply_change("shared", "supersede", "g_cap", as_person=task["people"][0]["id"],
                   text="Capacity review moved: the new cap is 4200 requests per minute.")
    top = [h for h in b.recall("shared", "new cap requests per minute", as_person=me, limit=3) if _rec(h) == "g_cap"]
    assert top and "4200" in top[0].text
    b.apply_change("shared", "delete", "t_ext", as_person=me)
    assert "t_ext" not in {_rec(h) for h in b.recall("shared", "external ticket", as_person=me, limit=12)}
    # agent ops
    rid = b.remember("shared", "The release train leaves on Wednesday at 14:00.", as_person=me, scope="team")
    assert rid in {h.id for h in b.recall("shared", "release train", as_person=owner, limit=12)}
    b.revise("shared", rid, "The release train leaves on Thursday at 09:00.", as_person=me)
    assert any("Thursday at 09:00" in h.text for h in b.recall("shared", "release train", as_person=me, limit=12))
    texts = b.export("shared")
    assert any("Thursday" in t for t in texts) and not any("Wednesday at 14:00" in t for t in texts)
    b.delete("shared", rid, as_person=me)
    assert rid not in {h.id for h in b.recall("shared", "release train", as_person=me, limit=12)}
    # snapshot -> restore: no model call during restore
    before = [h.id for h in b.recall("shared", "staging token", as_person=owner, limit=12)]
    b.snapshot(tmp_path / "snap")
    b.teardown()
    c = CogneeBackend(tmp_path / "c", namespace="live-c")
    try:
        n0 = shim_usage()
        c.restore(tmp_path / "snap", task, task_stores(task))
        assert shim_usage() == n0
        assert [h.id for h in c.recall("shared", "staging token", as_person=owner, limit=12)] == before
    finally:
        c.teardown()
    assert not (tmp_path / "a" / "live-a").exists() and not (tmp_path / "c" / "live-c").exists()


@live
def test_live_s1_per_person_stores_and_namespaces(tmp_path):
    b = CogneeBackend(tmp_path, namespace="live-s1")
    other_ns = CogneeBackend(tmp_path, namespace="live-other")
    try:
        task = _place("coding.X4.01", "S1", b)
        me = task["agents"][0]["person"]
        other = next(p["id"] for p in task["people"] if p["id"] != me)
        hits = b.recall(store_key(task, me), "settlement timeout", as_person=me, limit=12)
        assert "m_old" in {_rec(h) for h in hits[:3]}
        assert "m_old" not in {_rec(h) for h in b.recall(other, "settlement timeout", as_person=other, limit=12)}
        other_ns.provision(task, [me])
        assert other_ns.recall(me, "settlement timeout", as_person=me, limit=12) == []
        assert other_ns.export(me) == []
    finally:
        other_ns.teardown()
        b.teardown()
    assert not (tmp_path / "live-s1").exists()
