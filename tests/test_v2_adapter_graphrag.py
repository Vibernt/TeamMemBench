"""The real GraphRAG adapter (Microsoft `graphrag`) against the v2 interface.

Offline tests run without any model: the engine points at a tiny local OpenAI-compatible stand-in that answers
graphrag's own prompts (tuple-format graph extraction naming the snake_case and Capitalised words of the text,
"no more" to gleaning, the description list for summaries, a fixed JSON community report) and returns hashed
bag-of-words embeddings, so graphrag's real pipeline (standard build, incremental update, LanceDB, local-search context
builder) runs end to end. They skip when graphrag or the tiktoken encodings it chunks with are unavailable (set
TIKTOKEN_CACHE_DIR to a cache holding o200k_base and cl100k_base).

Live tests (TMB_ENGINE_LIVE=1) use the engine from the environment, e.g. the TEST ONLY shim:
    TMB_ENGINE_LIVE=1 TMB_EXTRACTOR=cli_shim:default TMB_EMBEDDER=cli_shim:minilm \
        python -m pytest -q tests/test_v2_adapter_graphrag.py
Indexing makes many LLM calls, so the live tests share one small placement (coding.X2.01, the agent's own store).
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("graphrag")

from teammembench.v2.adapters.graphrag import GraphRagBackend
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

        tiktoken.get_encoding("o200k_base")
        tiktoken.get_encoding("cl100k_base")
        return True
    except Exception:  # noqa: BLE001
        return False


needs_tiktoken = pytest.mark.skipif(not _tiktoken_ok(), reason="tiktoken encodings not available (TIKTOKEN_CACHE_DIR)")


# ------------------------------------------------------------------------------------------- offline stand-in endpoint

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+|[A-Z][a-z]+[A-Za-z]*")
_TOKEN = re.compile(r"[a-z0-9_]+")
_SKIP = {"The", "Update", "Webhook", "Staging"}


class FakeEndpoint:
    """OpenAI-compatible stand-in answering graphrag's indexing prompts deterministically."""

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
                    texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
                    out = {"object": "list", "model": body.get("model"),
                           "data": [{"object": "embedding", "index": i, "embedding": fake.vector(t)}
                                    for i, t in enumerate(texts)],
                           "usage": {"prompt_tokens": 1, "total_tokens": 1}}
                else:
                    fake.chat += 1
                    content = fake.answer(body)
                    out = {"id": "x", "object": "chat.completion", "created": 0, "model": body.get("model"),
                           "choices": [{"index": 0, "finish_reason": "stop",
                                        "message": {"role": "assistant", "content": content}}],
                           "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
                data = json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def vector(self, text: str) -> list[float]:
        v = [0.0] * self.DIMS
        for w in _TOKEN.findall(text.lower()):
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % self.DIMS] += 1.0
        n = sum(x * x for x in v) ** 0.5 or 1.0
        return [x / n for x in v]

    @staticmethod
    def answer(body: dict) -> str:
        msgs = body.get("messages") or []
        last = msgs[-1].get("content") if msgs else ""
        last = last if isinstance(last, str) else " ".join(p.get("text", "") for p in last)
        if body.get("response_format"):
            return json.dumps({"title": "Community report", "summary": "Records about " + last[-200:],
                               "findings": [{"summary": "finding", "explanation": "from the records"}],
                               "rating": 5.0, "rating_explanation": "fixed"})
        if last.startswith("MANY entities"):
            return "<|COMPLETE|>"
        if last.startswith("It appears some entities"):
            return "N"
        if "Description List:" in last:
            return last.split("Description List:", 1)[1].split("#######", 1)[0].strip()
        if "-Real Data-" in last:
            text = last.rsplit("Text:", 1)[1].split("######################", 1)[0].strip()
            body_text = text.split("]", 1)[1] if text.startswith("[") and "]" in text else text
            names: list[str] = []
            for w in _WORD.findall(body_text):
                if w not in _SKIP and w.upper() not in names:
                    names.append(w.upper())
            desc = " ".join(text.split())
            recs = [f'("entity"<|>{n}<|>ORGANIZATION<|>{desc})' for n in names[:5]]
            recs += [f'("relationship"<|>{a}<|>{b}<|>{desc}<|>5)' for a, b in itertools.pairwise(names[:5])]
            return "\n##\n".join(recs) + "\n<|COMPLETE|>"
        return "N"

    def engine(self) -> EngineConfig:
        return EngineConfig(Endpoint("openai_compat", "fake-chat", self.base_url, "k"),
                            Endpoint("openai_compat", "fake-embed", self.base_url, "k"), embed_dims=self.DIMS)

    def close(self) -> None:
        self.server.shutdown()


@pytest.fixture(scope="module")
def fake():
    f = FakeEndpoint()
    yield f
    f.close()


@pytest.fixture
def backend(tmp_path, fake):
    b = GraphRagBackend(tmp_path / "g", engine=fake.engine())
    yield b
    b.teardown()


def _items(*pairs: tuple[str, str]) -> list[Item]:
    return [Item(rid, text, {"record_id": rid, "author": "dana", "scope": "team", "source": "chat",
                             "trust": "internal", "valid_to": ""}) for rid, text in pairs]


DOCS = (("r1", "Dana_Kim owns py_ledger; py_ledger replays webhooks within a 24 hour window."),
        ("r2", "Omar_Haddad moved the staging_db to Frankfurt in March."),
        ("r3", "Priya_Nair set the payments_api rate limit to 300 requests per minute."))


# ------------------------------------------------------------------------------------------------ offline: wiring

def test_needs_an_engine_model(tmp_path):
    with pytest.raises(EngineConfigError):
        GraphRagBackend(tmp_path, engine=EngineConfig(None, None))
    emb = Endpoint("openai_compat", "e", "http://127.0.0.1:1/v1", "k")
    with pytest.raises(EngineConfigError):  # graphrag cannot embed with an anthropic endpoint
        GraphRagBackend(tmp_path, engine=EngineConfig(Endpoint("openai", "c", None, "k"),
                                                      Endpoint("anthropic", "e", None, "k"), embed_dims=8))
    with pytest.raises(EngineConfigError):  # embedding size unknown
        GraphRagBackend(tmp_path, engine=EngineConfig(Endpoint("openai", "c", None, "k"), emb))
    with pytest.raises(EngineConfigError):  # graphrag-llm needs an API key
        GraphRagBackend(tmp_path, engine=EngineConfig(Endpoint("openai", "c", None, None), emb, embed_dims=8))


def test_engine_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("TMB_EXTRACTOR", "openai_compat:chat-x")
    monkeypatch.setenv("TMB_EMBEDDER", "openai_compat:embed-x")
    monkeypatch.setenv("TMB_EMBED_DIMS", "32")
    monkeypatch.setenv("OPENAI_COMPAT_BASE_URL", "http://127.0.0.1:9/v1")
    b = GraphRagBackend(tmp_path / "g", namespace="envns")
    d = b.describe()
    assert d["system"] == "graphrag" and d["version"] and d["departures"]
    assert d["engine"]["extractor"] == "openai_compat:chat-x" and d["engine"]["embed_dims"] == 32
    assert d["settings"]["method"] == "standard"
    b.teardown()


def test_settings_follow_graphrag_init_with_engine_and_absolute_paths(tmp_path):
    eng = EngineConfig(Endpoint("anthropic", "chat-a", None, "ka"),
                       Endpoint("openai_compat", "emb-b", "http://127.0.0.1:9/v1", "kb"), embed_dims=48)
    b = GraphRagBackend(tmp_path / "g", namespace="cfg", engine=eng)
    task = instantiate(T["coding.X4.01"], seed=1, setup="S1", variant="structured")
    b.provision(task, task_stores(task))
    me = task["agents"][0]["person"]
    p = b._project(me)
    assert p == tmp_path / "g" / "rcfg" / me
    assert (p / "settings.yaml").exists() and (p / "prompts" / "extract_graph.txt").exists()  # `graphrag init` ran
    assert "${GRAPHRAG_API_KEY}" in (p / "settings.yaml").read_text() and "ka" not in (p / "settings.yaml").read_text()
    cfg = b._config(me)
    chat, emb = cfg.completion_models["default_completion_model"], cfg.embedding_models["default_embedding_model"]
    assert (chat.model_provider, chat.model, chat.api_key) == ("anthropic", "chat-a", "ka")
    assert (emb.model_provider, emb.model, emb.api_key) == ("openai", "emb-b", "kb")
    assert emb.api_base == "http://127.0.0.1:9/v1"
    assert cfg.input.type == "json" and cfg.input.id_column == "id" and cfg.input.title_column == "title"
    assert cfg.chunking.encoding_model == "o200k_base"
    assert cfg.vector_store.vector_size == 48 and cfg.vector_store.db_uri == str(p / "output" / "lancedb")
    for d in (cfg.input_storage.base_dir, cfg.output_storage.base_dir, cfg.cache.storage.base_dir,
              cfg.update_output_storage.base_dir, cfg.reporting.base_dir, cfg.extract_graph.prompt):
        assert str(d).startswith(str(p))
    assert cfg.extract_graph.max_gleanings == 1 and cfg.extract_claims.enabled is False  # graphrag defaults kept
    b.teardown()


def test_s2_is_unsupported(backend):
    task = instantiate(T["coding.X2.01"], seed=1, setup="S2", variant="structured")
    with pytest.raises(UnsupportedOperation):
        backend.provision(task, task_stores(task))


def test_ingest_stages_one_json_document_per_record_without_model_calls(backend, fake):
    before = fake.chat + fake.embed
    assert backend.ingest("ann", _items(*DOCS), as_person="dana") == ["r1", "r2", "r3"]
    files = sorted((backend._project("ann") / "input").glob("*.json"))
    assert [f.name for f in files] == ["000001-r1.json", "000002-r2.json", "000003-r3.json"]
    doc = json.loads(files[0].read_text())
    assert doc["id"] == doc["title"] == "r1" and doc["author"] == "dana" and doc["record_id"] == "r1"
    assert "valid_to" not in doc  # empty envelope fields are left out
    assert fake.chat + fake.embed == before  # batch indexer: nothing runs until the store is read
    assert not (backend._project("ann") / "output").exists()


def test_errors_for_unknown_ids_and_unsupported_ops(backend):
    backend.ingest("ann", _items(DOCS[0]), as_person="dana")
    with pytest.raises(KeyError):
        backend.revise("ann", "nope", "x", as_person="ann")
    with pytest.raises(KeyError):
        backend.delete("ann", "nope", as_person="ann")
    with pytest.raises(KeyError):
        backend.delete("nobody", "r1", as_person="nobody")
    with pytest.raises(UnsupportedOperation):
        backend.revise("ann", "r1", "x", as_person="ann")
    with pytest.raises(UnsupportedOperation):
        backend.delete("ann", "r1", as_person="ann")
    with pytest.raises(UnsupportedOperation):
        backend.apply_change("ann", "delete", "r1", as_person="bob")
    with pytest.raises(UnsupportedOperation):
        backend.apply_change("ann", "rename", "r1", as_person="bob")
    with pytest.raises(KeyError):  # a store without the target: nothing is added there
        backend.apply_change("bob", "supersede", "r1", as_person="bob", text="new")
    backend.apply_change("ann", "expire", "r1", as_person="bob")  # no text: no-op
    assert sorted(backend._input_docs("ann")) == ["r1"]
    assert backend.recall("ann", "   ", as_person="ann", limit=12) == []
    assert backend.recall("nobody", "py_ledger", as_person="nobody", limit=12) == []
    assert backend.export("nobody") == []


# --------------------------------------------------------------------------------- offline: graphrag's real pipeline

@needs_tiktoken
def test_build_recall_update_export_with_graphrag_pipeline(backend, fake):
    backend.ingest("ann", _items(*DOCS), as_person="dana")
    msgs = [Message("omar", "Omar", "ic", "2026-01-02T10:00Z", "Ledger_Sync runs nightly."),
            Message("dana", "Dana", "lead", "2026-01-02T10:01Z", "Ledger_Sync owner is Dana_Kim.")]
    backend.ingest_session("ann", msgs, session_id="s1", as_person="omar")
    c0 = fake.chat
    hits = backend.recall("ann", "py_ledger webhooks replay window Dana_Kim", as_person="ann", limit=12)
    built = fake.chat - c0
    assert built > 0 and len(hits) <= 12
    assert "r1" in {h.id for h in hits}
    src = next(h for h in hits if h.id == "r1")
    assert src.text == DOCS[0][1] and src.metadata["document_id"] == "r1"
    assert any(h.id.startswith("entity:") for h in hits)
    assert backend._indexed_ids("ann") == {"r1", "r2", "r3", "s1"}
    c1 = fake.chat
    backend.recall("ann", "staging_db Frankfurt", as_person="ann", limit=3)
    assert fake.chat == c1  # recall is retrieval only: no chat call, no rebuild
    assert len(backend.recall("ann", "staging_db Frankfurt Omar_Haddad", as_person="ann", limit=3)) <= 3
    # remember and a supersede are staged, then indexed by one incremental update on the next read
    # (graphrag clusters the largest connected component of each build's graph by default, cluster_graph.use_lcc, and
    # local search only reaches entities in a community: the remembered text forms the larger new component)
    rid = backend.remember("ann", "Zeta_Queue drains the Refunds_Backlog of Dana_Kim into Ledger_Sync every hour.",
                           as_person="ann")
    backend.apply_change("ann", "supersede", "r2", as_person="omar", text="Omar_Haddad moved the staging_db to Dublin.")
    assert set(backend._staged("ann")) == {rid, "r2~1"}
    hits = backend.recall("ann", "Zeta_Queue Refunds_Backlog", as_person="ann", limit=12)
    assert rid in {h.id for h in hits}
    assert backend._staged("ann") == [] and {"r2", "r2~1"} <= backend._indexed_ids("ann")
    docs = backend._tables("ann")["documents"]
    raw = docs[docs["id"] == "r2~1"].iloc[0]["raw_data"]
    assert raw["supersedes"] == "r2" and raw["author"] == "omar"
    with pytest.raises(UnsupportedOperation):
        backend.delete("ann", next(h.id for h in hits if h.id.startswith("entity:")), as_person="ann")
    texts = backend.export("ann")
    assert DOCS[0][1] in texts and "Omar_Haddad moved the staging_db to Dublin." in texts
    assert any(t.startswith("ZETA_QUEUE: ") for t in texts)  # entity descriptions
    assert any(" -> " in t for t in texts)  # relationship descriptions
    assert any("Records about" in t for t in texts)  # community reports


@needs_tiktoken
def test_a_failed_index_run_keeps_the_last_good_index(backend, fake):
    backend.ingest("ann", _items(("solo", "just Lambda_Node here.")), as_person="dana")  # one entity: no relationship
    assert backend.recall("ann", "Lambda_Node", as_person="ann", limit=12) == []
    assert backend._staged("ann") == ["solo"] and "No relationships" in backend.describe()["index_errors"][0]["error"]
    c0 = fake.chat
    assert backend.recall("ann", "Lambda_Node", as_person="ann", limit=12) == []
    assert fake.chat == c0  # not retried until more documents are staged
    backend.ingest("ann", _items(DOCS[0]), as_person="dana")
    assert "r1" in {h.id for h in backend.recall("ann", "py_ledger Dana_Kim", as_person="ann", limit=12)}
    assert backend._staged("ann") == [] and not (backend._project("ann") / "tmb_index_failed.json").exists()
    backend.remember("ann", "just Mu_Solo.", as_person="ann")  # a failing update keeps the built index
    assert "r1" in {h.id for h in backend.recall("ann", "py_ledger Dana_Kim", as_person="ann", limit=12)}
    assert len(backend.describe()["index_errors"]) == 2 and len(backend._staged("ann")) == 1


@needs_tiktoken
def test_s1_stores_are_per_person_on_a_real_template(backend, fake):
    task = instantiate(T["coding.X4.01"], seed=1, setup="S1", variant="structured")
    place_task(backend, task)
    me = task["agents"][0]["person"]
    other = next(p["id"] for p in task["people"] if p["id"] != me)
    assert "m_old" in backend._input_docs(store_key(task, me))
    assert "m_old" not in backend._input_docs(store_key(task, other))
    hits = backend.recall(store_key(task, me), "py_ledger settlement timeout TIMEOUT_SECONDS", as_person=me, limit=12)
    assert "m_old" in {h.id for h in hits}
    assert not (backend._project(other) / "output").exists()  # only stores that are read get built
    with pytest.raises(KeyError):
        backend.delete(store_key(task, other), "m_old", as_person=other)


@needs_tiktoken
def test_snapshot_restore_round_trip_without_model_calls(tmp_path, fake):
    a = GraphRagBackend(tmp_path / "a", namespace="snap-a", engine=fake.engine())
    task = instantiate(T["coding.X4.01"], seed=1, setup="S1", variant="structured")
    place_task(a, task)
    me = task["agents"][0]["person"]
    a.snapshot(tmp_path / "snap")  # builds every store first
    assert set(json.loads((tmp_path / "snap" / "graphrag.json").read_text())["stores"]) == set(task_stores(task))
    before = [h.id for h in a.recall(me, "py_ledger settlement timeout", as_person=me, limit=12)]
    a.teardown()
    b = GraphRagBackend(tmp_path / "b", namespace="snap-b", engine=fake.engine())
    c0 = fake.chat
    b.restore(tmp_path / "snap", task, task_stores(task))
    after = [h.id for h in b.recall(me, "py_ledger settlement timeout", as_person=me, limit=12)]
    assert fake.chat == c0  # no extraction, summary or report call after restore
    assert after == before and "m_old" in after
    assert b._project(me) == tmp_path / "b" / "rsnap-b" / me
    with pytest.raises(RuntimeError):
        b.restore(tmp_path / "snap", task, task_stores(task))  # restore needs a fresh backend
    b.teardown()


@needs_tiktoken
def test_two_namespaces_never_see_each_other(tmp_path, fake):
    a = GraphRagBackend(tmp_path / "shared-root", namespace="run-a", engine=fake.engine())
    b = GraphRagBackend(tmp_path / "shared-root", namespace="run-b", engine=fake.engine())
    a.ingest("ann", _items(DOCS[0]), as_person="dana")
    b.ingest("ann", _items(("q1", "Kappa_Cache evicts Ledger_Sync entries every 90 seconds.")), as_person="dana")
    assert "q1" in {h.id for h in b.recall("ann", "Kappa_Cache evicts", as_person="ann", limit=12)}
    assert "q1" not in {h.id for h in a.recall("ann", "Kappa_Cache evicts", as_person="ann", limit=12)}
    assert "r1" not in {h.id for h in b.recall("ann", "py_ledger Dana_Kim", as_person="ann", limit=12)}
    texts_b = b.export("ann")
    assert not set(a.export("ann")) & {t for t in texts_b if "Kappa" in t}
    a.teardown()  # removes only run-a's projects
    assert not (tmp_path / "shared-root" / "rrun-a").exists()
    assert b.export("ann") == texts_b
    b.teardown()
    assert not (tmp_path / "shared-root").exists()


# ------------------------------------------------------------------------------------------------- live (engine)

Q_LIVE = "py_ledger webhook verification signing header replay window"
live = pytest.mark.skipif(not LIVE, reason="set TMB_ENGINE_LIVE=1 (and TMB_EXTRACTOR / TMB_EMBEDDER) for live tests")


def _shim_requests() -> int:
    from teammembench.v2.engine_shim import shared_shim

    return shared_shim().usage["requests"]


@pytest.fixture(scope="module")
def live_placed(tmp_path_factory):
    """coding.X2.01 (S1) placed with every record in the agent's own store only, so one store is indexed."""
    tmp = tmp_path_factory.mktemp("graphrag-live")
    task = instantiate(T["coding.X2.01"], seed=1, setup="S1", variant="structured")
    me = task["agents"][0]["person"]
    for x in task["timeline"]:
        x["in_stores"] = [s for s in x.get("in_stores", []) if s == me]
    b = GraphRagBackend(tmp / "root", namespace="live-a")
    place_task(b, task)
    yield tmp, task, me, b
    b.teardown()


@live
@needs_tiktoken
def test_live_recall_finds_fact_among_distractors_and_per_person_stores(live_placed):
    _, task, me, b = live_placed
    hits = b.recall(store_key(task, me), Q_LIVE, as_person=me, limit=12)
    assert len(hits) <= 12
    ids = {h.id for h in hits}
    assert ids & {"g_old", "g_new"}, [(h.id, h.text[:80]) for h in hits]
    gold = next(h for h in hits if h.id in ("g_old", "g_new"))
    assert gold.text == next(x["stored_text"] for x in task["timeline"] if x.get("id") == gold.id)
    other = next(p["id"] for p in task["people"] if p["id"] != me)
    with pytest.raises(KeyError):  # S1: a teammate's store does not hold the agent's records
        b.delete(store_key(task, other), "g_new", as_person=other)
    texts = b.export(store_key(task, me))
    assert any("X-Harbor-Sig-4" in t for t in texts)


@live
@needs_tiktoken
def test_live_snapshot_restore_without_new_chat_requests(live_placed):
    tmp, task, me, b = live_placed
    q = Q_LIVE
    b.snapshot(tmp / "snap")
    before = [h.id for h in b.recall(me, q, as_person=me, limit=12)]
    r0 = _shim_requests()
    b2 = GraphRagBackend(tmp / "root", namespace="live-b")
    b2.restore(tmp / "snap", task, task_stores(task))
    after = [h.id for h in b2.recall(me, q, as_person=me, limit=12)]
    assert _shim_requests() == r0
    assert after == before
    # two namespaces under one root: b2's new memory never reaches b
    b2.remember(me, "Only in namespace live-b: Omega_Flag is on.", as_person=me)
    assert not any("Omega_Flag" in t for t in b.export(me))
    b2.teardown()
    assert not (tmp / "root" / "rlive-b").exists() and (tmp / "root" / "rlive-a").exists()


@live
@needs_tiktoken
def test_live_changes_remember_revise_delete(live_placed):
    _, _, me, b = live_placed
    rid = b.remember(me, "Dmitri confirmed with Wren that py_ledger webhook verification keeps header X-Harbor-Sig-4.",
                     as_person=me)
    b.apply_change(me, "supersede", "g_old", as_person=me,
                   text="Webhook verification for py_ledger: signing header X-Harbor-Sig-4, replay window 480 s.")
    with pytest.raises(UnsupportedOperation):
        b.apply_change(me, "delete", "dx001", as_person=me)
    hits = b.recall(me, Q_LIVE, as_person=me, limit=12)  # one incremental update indexes both
    assert hits
    assert {rid, "g_old~1"} <= b._indexed_ids(me), b.describe()["index_errors"]
    texts = b.export(me)
    assert any("replay window 480 s" in t for t in texts)
    with pytest.raises(UnsupportedOperation):
        b.revise(me, rid, "changed", as_person=me)
    with pytest.raises(UnsupportedOperation):
        b.delete(me, rid, as_person=me)
    with pytest.raises(KeyError):
        b.delete(me, "no-such-id", as_person=me)
