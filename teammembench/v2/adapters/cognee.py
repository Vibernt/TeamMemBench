"""
SYSTEM: cognee   PACKAGE: cognee (pin at freeze; developed against 1.6.12), with cognee's local defaults: SQLite
  (relational), LanceDB (vectors), Ladybug (graph; the embedded successor of Kuzu that cognee 1.6 ships as its default)
SETUPS: S1, S2, S3
SETTINGS SOURCE: cognee's packaged guide (cognee/skill.md: "add() is a staging area: ingest now and cognify() later";
  "forget() is the single deletion entry point"; "update(data_id=..., data=..., dataset_id=...)" to replace a document
  in place), cognee.search's docstring (retrieval-only search types), the multi-user permissions docs
  (https://docs.cognee.ai/core-concepts/multi-user-mode/permissions-system/overview and cognee's permissions router:
  tenants, roles, users, dataset ACLs with read / write / delete / share), and cognee's defaults for everything else
  (default chunker and LLM graph extraction in cognify, ENABLE_BACKEND_ACCESS_CONTROL on, so every dataset has its own
  LanceDB and graph files).
DEPARTURES:
  1. Every store runs cognee in its own worker subprocess (root/<namespace>/<store>/{system,data,cache,logs}); this
     backend talks to it over a private socket pair and never imports cognee itself. cognee's configuration is
     process-global: `cognee.config.*` setters write process-wide settings objects, the relational database
     (`get_relational_config()`, an lru-cached singleton) and the system/data roots are one per process, and cognee's
     ContextVars rebind only the graph, vector and file stores and LLM/embedding settings per dataset, not the
     relational database or the roots. Two cognee roots cannot be isolated inside one Python process; one process
     per root is cognee's own unit of deployment (one local install per person in S1/S3, one cognee instance in S2)
     — expected effect: none on results; each worker costs about 6 s to start and about 0.3-0.5 GB of memory.
  2. S2 drives cognee's Python SDK in the one shared worker (the same functions cognee's API server routers call:
     add, cognify, search, update, forget and the users / tenants / roles / permissions methods, with the acting user
     passed explicitly) instead of HTTP with logins — keyless local runs — expected effect: none; access control is
     enforced by cognee's own permission checks as in the server (X5 in S2 is system-enforced).
  3. S2 layout (cognee's documented team model): an org admin user owns tenant `org`, role `team` and dataset `team`;
     every person is a user in the tenant and in the role; the role holds read, write and delete on `team`; every
     person owns dataset `private:<person>` (cognee gives a dataset's creator read, write, delete and share). Users
     are created password-less (`create_user(email, None)`) because nobody logs in over HTTP. Team records are added
     as their author, private records as their owner — expected effect: none.
  4. Recall uses `SearchType.CHUNKS` (retrieval-only vector search over document chunks, "Returns: ranked text chunks
     with metadata") instead of search's default HYBRID_COMPLETION, which has an LLM write an answer: recall must
     return items the agent can cite, revise and delete. The graph that cognify builds (entities, summaries) is still
     built and exported, but does not rank recall — expected effect: recall quality is cognee's chunk retrieval.
  5. S2 recall searches exactly the datasets cognee says the person may read (`get_all_user_permission_datasets(user,
     "read")`: their own private dataset and `team`), named explicitly so cognee's dataset routing does not skip one;
     search's top_k is per dataset, so the per-dataset lists are merged by cognee's own score (cosine distance, lower
     is better) and cut to `limit` — expected effect: small; one scorer.
  6. cognify batching: `ingest` and `ingest_session` stage records with `cognee.add` and cognify runs once over
     everything staged, right before the next read or change (recall, export, snapshot, apply_change, an agent
     write) — add() is cognee's documented staging step and the harness ingests one record per call. Agent writes
     (`remember`) run add then cognify at once — expected effect: the same graph with fewer pipeline runs.
  7. Envelope fields are stored natively as each data item's `external_metadata` (cognee copies it onto every chunk
     and returns it in recall payloads), and record_id is also the data item's `label`. Texts are added as
     `DataItem(literal_text=True)` so a record that looks like a URL or a file path is stored as text, never fetched
     — expected effect: none.
  8. A conversation (X6) is one text document of "Name: text" lines (label = session id; external_metadata holds
     session_id, participants, written_at, source=conversation), added then cognified. cognee's session memory
     (remember(session_id=...)) stores an agent's own question/answer turns, not a multi-person transcript — expected
     effect: none expected.
  9. Changes go through cognee's documented APIs on every data item whose label is the record id: `delete` →
     `cognee.forget(data_id=..., dataset_id=...)` (removes the document, its chunks, graph nodes and vectors;
     `cognee.delete` is deprecated in 1.6); `supersede` or `expire` with new text → `cognee.update(...)`, which keeps
     the data id, label and metadata and re-extracts the changed chunks; `supersede` / `expire` without text are
     no-ops (cognee has no superseded status or validity window; the structured header carries valid_to) — expected
     effect: none in current templates beyond the system's own behaviour.
  10. Agent ids: recall hit ids are cognee data ids (the chunk's document id); `revise` → `cognee.update`, `delete` →
     `cognee.forget`. A record id (the data item's label, shown in the structured header) is accepted too. cognee's
     PermissionDeniedError on someone else's private item is reported as KeyError (not visible to this person) —
     expected effect: none.
  11. The extractor LLM and embedder are the benchmark's one engine model (TMB_EXTRACTOR / TMB_EMBEDDER), set through
     cognee's documented environment settings: vendor openai → LLM_PROVIDER=openai; OpenAI-compatible endpoints
     (openai_compat, cli_shim) → LLM_PROVIDER=custom with model `openai/<model>` and LLM_ENDPOINT; anthropic →
     LLM_PROVIDER=anthropic. Embeddings: openai → EMBEDDING_PROVIDER=openai with `openai/<model>`; OpenAI-compatible
     endpoints → EMBEDDING_PROVIDER=openai_compatible (cognee's engine for such servers); EMBEDDING_DIMENSIONS = the
     engine's embedding size — preregistration D2 — expected effect: as for every LLM-using system.
  12. Worker environment: TELEMETRY_DISABLED=1; logs under the store folder, LOG_LEVEL=WARNING unless set; AWS
     credentials are not passed on (cognee builds an S3 filesystem from them on every add, but storage is local);
     TIKTOKEN_CACHE_DIR defaults to the tokenizer files bundled in litellm (a cognee dependency that points tiktoken
     at the same folder once it is imported; cognee's chunk tokenizer can load first, and tiktoken's download host
     may be unreachable); with the test-only cli_shim embedder HF_HUB_OFFLINE=1 (its model name is no Hugging Face
     repo; cognee falls back to tiktoken as on any tokenizer miss) — expected effect: none.
  13. ENABLE_BACKEND_ACCESS_CONTROL=true is set explicitly in every store; it is cognee's default whenever the stores
     support it — expected effect: none.
ISOLATION: each store is its own cognee root (system, data, cache, logs) under root/<namespace>/<store>, served by its
  own worker process, so two backends never share a relational database, graph, vector store or setting, even in one
  harness process. User emails and dataset names carry no namespace because the folder is the namespace.
SNAPSHOT: every store's worker cognifies what is staged and exits; its folder (SQLite relational db, per-dataset
  LanceDB and Ladybug files, the stored document texts) is copied, logs and lock files left out. Restore copies the
  folders under the new namespace and rewrites the store's old absolute folder path in the relational db (data file
  locations and the LanceDB url are stored as absolute paths), then reopens them: no LLM or embedding call. The
  Ladybug graph keeps the old path in TextDocument nodes' `raw_data_location` property; cognee reads documents through
  the relational rows, so it is informational only. A backend that took a snapshot keeps working: its workers
  restart on the next call and are provisioned again (users, tenant, role and datasets are found, not recreated).
FAILURES: a worker that dies is reported as an error on that call and on every later call to its store (it held the
  staged, not yet cognified records), never restarted silently.
EXPORT: for every dataset in the store, through `cognee.export` (pydantic graph snapshot): chunk texts, summaries and
  entities ("name: description").
UNSUPPORTED: none of the agent operations. `expire` without text is a no-op (see 9).
MAINTAINER REVIEW: not yet invited.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import importlib.util
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import traceback
import uuid
import weakref
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

from teammembench.v2.backend import (
    Departure,
    Hit,
    Item,
    MemoryBackendV2,
    Message,
    UnsupportedOperation,
)
from teammembench.v2.engine import EngineConfig, EngineConfigError

EXTRACTOR_VENDORS = ("openai", "openai_compat", "cli_shim", "anthropic")
EMBEDDER_VENDORS = ("openai", "openai_compat", "cli_shim")
SHARED = "shared"
TEAM_DATASET = "team"
MAIN_DATASET = "main_dataset"  # cognee's DEFAULT_DATASET_NAME
ORG_ADMIN = "org-admin"
TENANT = "org"
ROLE = "team"
EMAIL_DOMAIN = "team.example"
_SNAP_FILE = "cognee.json"
_SAFE = re.compile(r"[^A-Za-z0-9_@+-]")
_REPO_ROOT = Path(__file__).resolve().parents[3]
# cognee errors that mean "no such item for this person" (the agent sees KeyError, as in every adapter)
_NOT_VISIBLE = {"PermissionDeniedError", "UpdateTargetNotFoundError", "DataNotFoundError", "DocumentNotFoundError",
                "UnauthorizedDataAccessError", "DatasetNotFoundError", "EntityNotFoundError", "KeyError"}
_SKIP_COPY = re.compile(r"(^|/)(logs|pipeline_run_locks)(/|$)|\.lock$|-shm$")


def _safe(name: str) -> str:
    """Folder names, email local parts and dataset names (cognee rejects dots and spaces in dataset names)."""
    return _SAFE.sub("_", str(name)) or "_"


def _meta(env: dict[str, Any]) -> dict[str, Any]:
    """Envelope fields cognee can keep in external_metadata (JSON scalars; empty fields left out)."""
    return {k: v for k, v in env.items() if isinstance(v, (str, int, float, bool)) and v != "" and k != "node_set"}


def _cognee_version() -> str:
    try:
        return importlib.metadata.version("cognee")
    except importlib.metadata.PackageNotFoundError:
        return ""


def _litellm_tokenizers() -> str | None:
    spec = importlib.util.find_spec("litellm")
    if spec is None or not spec.origin:
        return None
    d = Path(spec.origin).parent / "litellm_core_utils" / "tokenizers"
    return str(d) if d.is_dir() else None


# ==================================================================================================== parent side


class _Worker:
    """One cognee root served by one subprocess. Calls are serialised per worker; workers run in parallel."""

    def __init__(self, folder: Path, env: dict[str, str], cfg: dict[str, Any]) -> None:
        self.folder = folder
        self._env = env
        self._cfg = cfg
        self._proc: subprocess.Popen | None = None
        self._conn: Connection | None = None
        self._ready = False
        self._lock = threading.RLock()
        self._boot: dict[str, Any] | None = None  # the last provision call, replayed when a stopped worker restarts
        self._dead = ""
        self.version = ""

    @property
    def log_path(self) -> Path:
        return self.folder / "logs" / "worker.out"

    def start(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            self.folder.mkdir(parents=True, exist_ok=True)
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            mine, theirs = socket.socketpair()
            env = dict(self._env)
            env["TMB_COGNEE_WORKER_FD"] = str(theirs.fileno())
            env["TMB_COGNEE_WORKER_CFG"] = json.dumps(self._cfg)
            with open(self.log_path, "ab") as log:
                self._proc = subprocess.Popen(
                    [sys.executable, "-c", "from teammembench.v2.adapters.cognee import _worker_main; _worker_main()"],
                    cwd=str(self.folder), env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                    pass_fds=(theirs.fileno(),))
            theirs.close()
            self._conn = Connection(mine.detach())
            self._ready = False

    def _recv(self) -> Any:
        assert self._conn is not None
        try:
            status, payload = self._conn.recv()
        except (EOFError, OSError) as e:
            # staged-but-not-cognified state lived in that process: never restart it silently
            self._dead = f"cognee worker for {self.folder.name} died: {self.log_tail()}"
            raise RuntimeError(self._dead) from e
        if status == "ok":
            return payload
        name, msg, tb = payload
        if name in _NOT_VISIBLE:
            raise KeyError(msg)
        if name == "UnsupportedOperation":
            raise UnsupportedOperation(msg)
        if name in ("ValueError", "EngineConfigError"):
            raise ValueError(msg)
        raise RuntimeError(f"cognee {name}: {msg}\n{tb}")

    def _send(self, method: str, kw: dict[str, Any]) -> Any:
        assert self._conn is not None
        self._conn.send((method, kw))
        return self._recv()

    def call(self, method: str, **kw: Any) -> Any:
        with self._lock:
            if self._dead:
                raise RuntimeError(self._dead)
            self.start()
            if not self._ready:
                info = self._recv()
                self.version = (info or {}).get("version", "")
                self._ready = True
                if self._boot is not None and method != "provision":  # a restart after stop(): same users, ids
                    self._send("provision", self._boot)
            if method == "provision":
                self._boot = dict(kw)
            return self._send(method, kw)

    def log_tail(self, n: int = 3000) -> str:
        try:
            with open(self.log_path, "rb") as f:
                f.seek(max(0, f.seek(0, os.SEEK_END) - n))
                return f.read().decode("utf-8", errors="replace")
        except OSError:
            return "(no worker log)"

    def stop(self, timeout: float = 60.0) -> None:
        with self._lock:
            proc, conn = self._proc, self._conn
            self._proc, self._conn, self._ready = None, None, False
            if proc is None:
                return
            try:
                if conn is not None and proc.poll() is None:
                    conn.send(("shutdown", {}))
                    if conn.poll(timeout):
                        conn.recv()
            except (EOFError, OSError):
                pass
            finally:
                if conn is not None:
                    conn.close()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)


def _kill_all(workers: dict[str, _Worker]) -> None:
    for w in list(workers.values()):
        p = w._proc
        if p is not None and p.poll() is None:
            p.kill()


class CogneeBackend(MemoryBackendV2):
    SYSTEM = "cognee"
    PACKAGE = "cognee"
    departures = [
        Departure("each store runs cognee in its own worker subprocess",
                  "cognee's config, relational db and roots are process-global; no isolation of two roots in one "
                  "process", "none on results; ~6 s start and ~0.3-0.5 GB per worker"),
        Departure("S2 drives cognee's Python SDK (the functions the API server's routers call) with the acting user, "
                  "not HTTP with logins", "keyless local runs", "none; cognee's own permission checks enforce access"),
        Departure("S2: tenant 'org', role 'team' with read/write/delete on dataset 'team' (owned by an org admin), "
                  "dataset 'private:<person>' owned by each person; password-less users",
                  "cognee's documented team model; nobody logs in over HTTP", "none"),
        Departure("recall uses SearchType.CHUNKS, not the default HYBRID_COMPLETION",
                  "recall must return items, not an LLM-written answer",
                  "recall quality is cognee's chunk retrieval; the graph is built and exported but does not rank"),
        Departure("S2 recall searches the datasets cognee says the person may read, named explicitly, and merges the "
                  "per-dataset lists by cognee's score", "search's top_k is per dataset; avoid dataset routing",
                  "small; one scorer"),
        Departure("ingest stages with cognee.add; cognify runs once over staged data before the next read or change; "
                  "agent writes cognify at once", "add() is cognee's staging step; the harness ingests one record "
                  "per call", "same graph, fewer pipeline runs"),
        Departure("envelope in each data item's external_metadata, record_id also as its label; texts added as "
                  "DataItem(literal_text=True)", "pass every field cognee can store; never fetch URL-like text",
                  "none"),
        Departure("a conversation is one 'Name: text' document, then cognify",
                  "cognee's session memory holds an agent's own Q&A turns, not a multi-person transcript",
                  "none expected"),
        Departure("delete → cognee.forget; supersede/expire with text → cognee.update; without text → no-op",
                  "cognee's documented deletion and in-place update; no superseded status or validity window",
                  "none beyond the system's own behaviour"),
        Departure("hit ids are cognee data ids; a record id (label) is accepted too; PermissionDeniedError → KeyError",
                  "the agent revises and deletes what recall returned; the header shows record ids", "none"),
        Departure("extractor LLM and embedder are the benchmark's engine model (LLM_PROVIDER openai/custom/anthropic,"
                  " EMBEDDING_PROVIDER openai/openai_compatible)", "one engine model for every system (D2)",
                  "as for every LLM-using system"),
        Departure("worker env: telemetry off, logs in the store, LOG_LEVEL=WARNING, no AWS credentials, tiktoken "
                  "files from litellm's bundle, HF_HUB_OFFLINE with the test-only shim embedder",
                  "no phoning home; local storage; offline tokenizer", "none"),
        Departure("ENABLE_BACKEND_ACCESS_CONTROL=true set explicitly", "cognee's default when supported", "none"),
    ]
    supports_snapshot = True

    def __init__(self, root: str | Path | None = None, *, namespace: str | None = None,
                 engine: EngineConfig | None = None) -> None:
        if importlib.util.find_spec("cognee") is None:  # cognee itself is only imported in the workers
            raise ImportError("cognee is not installed (pip install cognee)")
        self.VERSION = _cognee_version()
        self.engine = engine if engine is not None else EngineConfig.from_env()
        self._llm = self.engine.require_extractor(self.SYSTEM, EXTRACTOR_VENDORS)
        self._emb = self.engine.embedder
        self._dims: int | None = None
        if self._emb is not None:
            self.engine.require_embedder(self.SYSTEM, EMBEDDER_VENDORS)
            self._dims = self.engine.dims()
            if not self._dims:
                raise EngineConfigError(f"cognee needs the embedding size of {self._emb.model!r}: set TMB_EMBED_DIMS")
        self._own_root = root is None
        self._root = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix="tmb-cognee-"))
        self._ns = _safe(namespace or uuid.uuid4().hex[:12])
        self._base = (self._root / self._ns).resolve()
        self._workers: dict[str, _Worker] = {}
        self._lock = threading.RLock()
        self._setup = "S1"
        self._people: list[str] = []
        self._finalizer = weakref.finalize(self, _kill_all, self._workers)

    # ---------------------------------------------------------------- configuration

    def _env(self, folder: Path) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items()
               if k not in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")
               and not k.startswith(("LLM_", "EMBEDDING_", "TMB_COGNEE_WORKER"))}
        env.update({
            "SYSTEM_ROOT_DIRECTORY": str(folder / "system"),
            "DATA_ROOT_DIRECTORY": str(folder / "data"),
            "CACHE_ROOT_DIRECTORY": str(folder / "cache"),
            "COGNEE_LOGS_DIR": str(folder / "logs"),
            "COGNEE_REPOS_DIR": str(folder / "repos"),
            "ENABLE_BACKEND_ACCESS_CONTROL": "true",
            "TELEMETRY_DISABLED": "1",
            "PYTHONPATH": os.pathsep.join([str(_REPO_ROOT)] + ([os.environ["PYTHONPATH"]]
                                                                if os.environ.get("PYTHONPATH") else [])),
        })
        env.setdefault("LOG_LEVEL", "WARNING")
        tok = _litellm_tokenizers()
        if tok and not os.environ.get("TIKTOKEN_CACHE_DIR"):
            env["TIKTOKEN_CACHE_DIR"] = tok
        env.update(self._llm_env())
        env.update(self._embed_env())
        if self._emb is not None and self._emb.vendor == "cli_shim":
            env["HF_HUB_OFFLINE"] = "1"
        return env

    def _llm_env(self) -> dict[str, str]:
        e = self._llm
        out = {"LLM_API_KEY": e.api_key or "unused"}
        if e.vendor == "anthropic":
            out.update(LLM_PROVIDER="anthropic", LLM_MODEL=e.model)
        elif e.vendor == "openai":
            out.update(LLM_PROVIDER="openai", LLM_MODEL=e.model)
            if e.base_url:
                out["LLM_ENDPOINT"] = e.base_url
        else:  # an OpenAI-compatible endpoint: cognee's "custom" provider, litellm-style model name
            out.update(LLM_PROVIDER="custom", LLM_MODEL=f"openai/{e.model}", LLM_ENDPOINT=e.base_url or "")
        return out

    def _embed_env(self) -> dict[str, str]:
        e = self._emb
        if e is None:  # TMB_EMBEDDER empty: cognee's own default embedder
            return {}
        out = {"EMBEDDING_DIMENSIONS": str(self._dims), "EMBEDDING_API_KEY": e.api_key or "unused"}
        if e.vendor == "openai":
            out.update(EMBEDDING_PROVIDER="openai", EMBEDDING_MODEL=f"openai/{e.model}")
            if e.base_url:
                out["EMBEDDING_ENDPOINT"] = e.base_url
        else:
            out.update(EMBEDDING_PROVIDER="openai_compatible", EMBEDDING_MODEL=e.model,
                       EMBEDDING_ENDPOINT=e.base_url or "")
        return out

    def _folder(self, store: str) -> Path:
        return self._base / _safe(store)

    def _worker(self, store: str) -> _Worker:
        with self._lock:
            w = self._workers.get(store)
            if w is None:
                folder = self._folder(store)
                cfg = {"mode": "team" if store == SHARED else "personal", "store": store}
                w = self._workers[store] = _Worker(folder, self._env(folder), cfg)
                w.start()
            return w

    def _call(self, store: str, method: str, **kw: Any) -> Any:
        w = self._worker(store)
        res = w.call(method, **kw)
        if w.version and not self.VERSION:
            self.VERSION = w.version
        return res

    # ---------------------------------------------------------------- harness side

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        self._setup = task.get("setup", self._setup)
        self._people = [p["id"] for p in task.get("people", [])]
        for s in stores:  # start every worker first so their imports overlap
            self._worker(s)
        for s in stores:
            self._call(s, "provision", people=self._people)

    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        rows = []
        for it in items:
            meta = _meta(it.envelope or {})
            meta["record_id"] = it.record_id
            rows.append({"text": it.text, "label": it.record_id, "meta": meta,
                         "scope": (it.envelope or {}).get("scope"), "owner": (it.envelope or {}).get("owner")})
        return self._call(store, "stage", rows=rows, actor=as_person)

    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        if not messages:
            return
        text = "\n".join(f"{m.name}: {m.text}" for m in messages)
        meta = {"record_id": session_id, "session_id": session_id, "source": "conversation",
                "participants": ",".join(dict.fromkeys(m.by for m in messages)), "written_at": messages[0].at}
        self._call(store, "stage", rows=[{"text": text, "label": session_id, "meta": meta, "scope": "team",
                                          "owner": None}], actor=as_person)

    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        if op not in ("supersede", "expire", "delete"):
            raise UnsupportedOperation(op)
        if op == "delete":
            self._call(store, "forget", ident=target_id, actor=as_person)
        elif text is not None:
            self._call(store, "update", ident=target_id, text=text, actor=as_person)
        else:  # no superseded status or validity window in cognee: the record must exist, nothing changes
            self._call(store, "locate", ident=target_id, actor=as_person)

    # ---------------------------------------------------------------- agent side

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        rows = self._call(store, "search", query=query, actor=as_person, limit=int(limit))
        return [Hit(r["id"], r["text"], r["metadata"]) for r in rows[:limit]]

    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        if scope not in ("private", "team"):
            raise ValueError(f"scope must be private or team, got {scope!r}")
        meta = {"author": as_person, "scope": scope, "source": "agent"}
        if scope == "private":
            meta["owner"] = as_person
        ids = self._call(store, "stage", rows=[{"text": text, "label": None, "meta": meta, "scope": scope,
                                                "owner": as_person}], actor=as_person, cognify=True)
        return ",".join(ids)

    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        self._call(store, "update", ident=record_id, text=text, actor=as_person)

    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        self._call(store, "forget", ident=record_id, actor=as_person)

    # ---------------------------------------------------------------- grading side

    def export(self, store: str) -> list[str] | None:
        return self._call(store, "export")

    def describe(self) -> dict[str, Any]:
        d = super().describe()
        d["engine"] = self.engine.describe()
        d["settings"] = {
            "graph_database": "ladybug (cognee default)", "vector_database": "lancedb (cognee default)",
            "relational_database": "sqlite (cognee default)", "backend_access_control": True,
            "recall_search_type": "CHUNKS", "cognify": "cognee defaults (LLM graph extraction)",
            "llm_provider": self._llm_env()["LLM_PROVIDER"],
            "embedding_provider": self._embed_env().get("EMBEDDING_PROVIDER", "cognee default"),
            "embedding_dims": self._dims, "process_model": "one worker subprocess per store",
            "s2_layout": "tenant org, role team (read/write/delete on dataset team), dataset private:<person>",
        }
        return d

    # ---------------------------------------------------------------- pipeline side

    def snapshot(self, dest: Path) -> None:
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        with self._lock:
            stores = sorted(self._workers)
            folders = {}
            for s in stores:
                w = self._workers[s]
                w.call("flush")
                w.stop()  # a closed store copies consistently; the worker restarts on the next call
                _copy_tree(w.folder, dest / "stores" / _safe(s))
                folders[s] = str(w.folder)
        (dest / _SNAP_FILE).write_text(json.dumps({"version": self.VERSION, "stores": stores, "folders": folders,
                                                  "dims": self._dims, "setup": self._setup,
                                                  "people": self._people}), encoding="utf-8")

    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        src = Path(src)
        meta = json.loads((src / _SNAP_FILE).read_text(encoding="utf-8"))
        if meta.get("dims") != self._dims:
            raise EngineConfigError(f"snapshot has {meta.get('dims')}-dim vectors, this engine {self._dims}")
        with self._lock:
            for s in meta["stores"]:
                if s in self._workers:
                    raise RuntimeError(f"restore needs a fresh backend; store {s!r} is already open")
                new = self._folder(s)
                _copy_tree(src / "stores" / _safe(s), new)
                _relocate(new / "system" / "databases" / "cognee_db", meta["folders"][s], str(new))
        self.provision(task, stores)

    def teardown(self) -> None:
        with self._lock:
            for w in list(self._workers.values()):
                try:
                    w.stop(timeout=30)
                except Exception:  # noqa: BLE001, S110 - best-effort cleanup
                    pass
            self._workers.clear()
            shutil.rmtree(self._base, ignore_errors=True)
            if self._own_root:
                shutil.rmtree(self._root, ignore_errors=True)


def _copy_tree(src: Path, dst: Path) -> None:
    """Copy a closed cognee root, leaving out logs and lock files."""
    for p in sorted(Path(src).rglob("*")):
        rel = p.relative_to(src).as_posix()
        if p.is_dir() or _SKIP_COPY.search(rel):
            continue
        out = Path(dst) / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, out)


def _relocate(db: Path, old: str, new: str) -> None:
    """Rewrite a restored store's absolute folder path in cognee's relational db (file locations, LanceDB url)."""
    if old == new or not db.exists():
        return
    con = sqlite3.connect(str(db))
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for t in tables:
            cols = [r[1] for r in con.execute(f'PRAGMA table_info("{t}")')
                    if (r[2] or "").upper() in ("", "TEXT", "VARCHAR", "JSON", "CHAR") or "CHAR" in (r[2] or "").upper()]
            for c in cols:
                con.execute(f'UPDATE "{t}" SET "{c}" = replace("{c}", ?, ?) WHERE instr("{c}", ?) > 0',
                            (old, new, old))
        con.commit()
    finally:
        con.close()


# ==================================================================================================== worker side


def _plain(x: Any) -> Any:
    return json.loads(json.dumps(x, default=str))


class _Store:
    """Runs inside a worker process: one cognee root, configured by the environment before cognee is imported."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        import cognee
        from cognee import SearchType
        from cognee.tasks.ingestion.data_item import DataItem

        self.cognee, self.SearchType, self.DataItem = cognee, SearchType, DataItem
        self.version = getattr(cognee, "__version__", "")
        self.team = cfg["mode"] == "team"
        self.pending: set[str] = set()  # dataset ids with staged, not yet cognified data
        self.people: dict[str, str] = {}  # person -> cognee user id
        self.private: dict[str, str] = {}  # person -> their private dataset id (S2)
        self.ids: dict[str, Any] = {}

    # ------------------------------------------------------------ helpers

    async def _rows(self, stmt):
        from cognee.infrastructure.databases.relational import get_relational_engine

        async with get_relational_engine().get_async_session() as session:
            return (await session.execute(stmt)).scalars().all()

    async def _user(self, uid: Any):
        from cognee.modules.users.methods import get_user

        return await get_user(uuid.UUID(str(uid)))

    async def _dataset(self, name: str, owner) -> str:
        from cognee.modules.data.methods import create_authorized_dataset
        from cognee.modules.data.models import Dataset
        from sqlalchemy import select

        got = await self._rows(select(Dataset).where(Dataset.name == name, Dataset.owner_id == owner.id))
        if got:
            return str(got[0].id)
        return str((await create_authorized_dataset(name, owner)).id)

    async def _person(self, person: str):
        """The cognee user for a person (S2: created on first sight as a tenant and team-role member)."""
        from cognee.modules.users.methods import create_user, get_default_user
        from cognee.modules.users.models import User
        from sqlalchemy import select

        if not self.team:
            return await get_default_user()
        person = _safe(person)
        if person in self.people:
            return await self._user(self.people[person])
        email = f"{person}@{EMAIL_DOMAIN}"
        got = await self._rows(select(User).where(User.email == email))
        if got:
            user = got[0]
        else:
            from cognee.modules.users.roles.methods import add_user_to_role
            from cognee.modules.users.tenants.methods import add_user_to_tenant

            user = await create_user(email, None, is_verified=True)
            await add_user_to_tenant(user.id, self.ids["tenant"], self.ids["admin"], set_as_active_tenant=True)
            await add_user_to_role(user.id, self.ids["role"], self.ids["admin"])
            user = await self._user(user.id)
        self.people[person] = str(user.id)
        self.private[person] = await self._dataset(f"private:{person}", user)
        return user

    async def _provision_team(self) -> None:
        from cognee.modules.users.methods import create_user
        from cognee.modules.users.models import Role, Tenant, User
        from cognee.modules.users.permissions.methods import (
            get_principal,
            give_permission_on_dataset,
        )
        from cognee.modules.users.roles.methods import create_role
        from cognee.modules.users.tenants.methods import create_tenant
        from sqlalchemy import select

        email = f"{ORG_ADMIN}@{EMAIL_DOMAIN}"
        got = await self._rows(select(User).where(User.email == email))
        admin = got[0] if got else await create_user(email, None, is_verified=True)
        self.ids["admin"] = admin.id
        tenants = await self._rows(select(Tenant).where(Tenant.name == TENANT, Tenant.owner_id == admin.id))
        self.ids["tenant"] = tenants[0].id if tenants else await create_tenant(TENANT, admin.id)
        roles = await self._rows(select(Role).where(Role.name == ROLE, Role.tenant_id == self.ids["tenant"]))
        fresh_role = not roles
        self.ids["role"] = roles[0].id if roles else await create_role(ROLE, admin.id)
        admin = await self._user(admin.id)
        self.ids["team_dataset"] = await self._dataset(TEAM_DATASET, admin)
        if fresh_role:
            principal = await get_principal(self.ids["role"])
            for perm in ("read", "write", "delete"):
                await give_permission_on_dataset(principal, uuid.UUID(self.ids["team_dataset"]), perm)

    async def _target(self, row: dict[str, Any], actor: str) -> tuple[Any, dict[str, Any]]:
        """(acting user, add() kwargs naming the dataset) for one record."""
        if not self.team:
            return await self._person(actor), {"dataset_name": MAIN_DATASET}
        if row.get("scope") == "private":
            owner = row.get("owner") or actor
            user = await self._person(owner)
            return user, {"dataset_id": uuid.UUID(self.private[_safe(owner)])}
        user = await self._person(actor)
        return user, {"dataset_id": uuid.UUID(self.ids["team_dataset"])}

    async def _cognify(self, dataset_ids: set[str]) -> None:
        from cognee.modules.data.models import Dataset
        from sqlalchemy import select

        for ds in sorted(dataset_ids):
            got = await self._rows(select(Dataset).where(Dataset.id == uuid.UUID(ds)))
            if got:
                owner = await self._user(got[0].owner_id)
                await self.cognee.cognify(datasets=[uuid.UUID(ds)], user=owner)
            self.pending.discard(ds)

    async def _find(self, ident: str) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """(data id, dataset id) of a cognee data id, or of every data item labelled with a record id. A storage
        lookup only: whether the acting person may touch them is cognee's permission check in update / forget."""
        from cognee.modules.data.models import Data
        from sqlalchemy import select

        try:
            did = uuid.UUID(str(ident))
        except ValueError:
            did = None
        if did is not None:
            rows = await self._rows(select(Data).where((Data.id == did) | (Data.legacy_id == did)))
        else:
            rows = await self._rows(select(Data).where(Data.label == str(ident)))
        return [(r.id, r.dataset_id) for r in rows if r.dataset_id is not None]

    # ------------------------------------------------------------ operations (called by the parent)

    async def op_provision(self, people: list[str]) -> None:
        from cognee.modules.engine.operations.setup import setup

        await setup()
        if self.team:
            await self._provision_team()
            for p in people:
                await self._person(p)
        else:
            await self._person("")

    async def op_stage(self, rows: list[dict[str, Any]], actor: str, cognify: bool = False) -> list[str]:
        ids: list[str] = []
        touched: set[str] = set()
        for row in rows:
            user, where = await self._target(row, actor)
            item = self.DataItem(row["text"], label=row.get("label"), external_metadata=row.get("meta") or None,
                                 literal_text=True)
            res = await self.cognee.add([item], user=user, **where)
            ids += [str(x) for x in (getattr(res, "data_ids", None) or [])]
            ds = str(getattr(res, "dataset_id", "") or "")
            if ds:
                touched.add(ds)
        self.pending |= touched
        if cognify:
            await self._cognify(touched)
        return ids

    async def op_flush(self) -> None:
        await self._cognify(set(self.pending))

    async def op_locate(self, ident: str, actor: str) -> list[str]:
        from cognee.modules.users.permissions.methods import (
            get_specific_user_permission_datasets,
        )

        found = await self._find(ident)
        if not found:
            raise KeyError(ident)
        user = await self._person(actor)
        await get_specific_user_permission_datasets(user.id, "read", sorted({ds for _, ds in found}))
        return [str(d) for d, _ in found]

    async def op_update(self, ident: str, text: str, actor: str) -> None:
        await self.op_flush()
        found = await self._find(ident)
        if not found:
            raise KeyError(ident)
        user = await self._person(actor)
        for did, ds in found:
            await self.cognee.update(data_id=did, data=self.DataItem(text, literal_text=True), dataset_id=ds,
                                     user=user)

    async def op_forget(self, ident: str, actor: str) -> None:
        await self.op_flush()
        found = await self._find(ident)
        if not found:
            raise KeyError(ident)
        user = await self._person(actor)
        for did, ds in found:
            await self.cognee.forget(data_id=did, dataset_id=ds, user=user)

    async def op_search(self, query: str, actor: str, limit: int) -> list[dict[str, Any]]:
        from cognee.modules.users.permissions.methods import (
            get_all_user_permission_datasets,
        )

        await self.op_flush()
        user = await self._person(actor)
        readable = [d.id for d in await get_all_user_permission_datasets(user, "read")]
        if not readable:
            return []
        try:
            res = await self.cognee.search(query_text=query or " ", query_type=self.SearchType.CHUNKS,
                                           dataset_ids=readable, user=user, top_k=limit)
        except Exception as e:
            if type(e).__name__ in ("NoDataError", "CollectionNotFoundError", "DatabaseNotCreatedError"):
                return []
            raise
        hits: list[tuple[float, int, dict[str, Any]]] = []
        for group in res or []:
            rows = group.get("search_result") if isinstance(group, dict) else getattr(group, "search_result", None)
            name = group.get("dataset_name") if isinstance(group, dict) else getattr(group, "dataset_name", None)
            dsid = group.get("dataset_id") if isinstance(group, dict) else getattr(group, "dataset_id", None)
            for r in rows or []:
                if not isinstance(r, dict):
                    continue
                meta = {k: v for k, v in r.items() if k != "text"}
                meta["dataset_name"], meta["dataset_id"] = name, dsid
                score = r.get("score")
                hits.append((float(score) if score is not None else float("inf"), len(hits),
                             {"id": str(r.get("document_id") or r.get("id")), "text": str(r.get("text", "")),
                              "metadata": meta}))
        hits.sort(key=lambda h: (h[0], h[1]))
        return _plain([h for _, _, h in hits[:limit]])

    async def op_export(self) -> list[str]:
        from cognee.modules.data.models import Dataset
        from sqlalchemy import select

        await self.op_flush()
        out: list[str] = []
        for ds in await self._rows(select(Dataset)):
            owner = await self._user(ds.owner_id)
            try:
                snap = await self.cognee.export(ds.id, user=owner)
            except Exception as e:
                if type(e).__name__ in ("NoDataError", "DatabaseNotCreatedError", "EntityNotFoundError"):
                    continue
                raise
            for n in snap.nodes:
                kind = type(n).__name__
                if kind in ("DocumentChunk", "TextSummary") and getattr(n, "text", None):
                    out.append(str(n.text))
                elif kind == "Entity" and getattr(n, "name", None):
                    desc = getattr(n, "description", "") or ""
                    out.append(f"{n.name}: {desc}" if desc else str(n.name))
        return out

    async def close(self) -> None:
        try:
            await self.cognee.wait_for_background_tasks(timeout=30)
        except Exception:  # noqa: BLE001, S110 - best-effort cleanup
            pass
        for mod, attr in (("cognee.infrastructure.databases.graph.get_graph_engine", "_create_graph_engine"),
                          ("cognee.infrastructure.databases.vector.create_vector_engine", "_create_vector_engine")):
            try:
                getattr(sys.modules[mod], attr).cache_clear()
            except Exception:  # noqa: BLE001, S110 - best-effort cleanup
                pass
        try:
            from cognee.infrastructure.databases.relational import get_relational_engine

            await get_relational_engine().engine.dispose()
        except Exception:  # noqa: BLE001, S110 - best-effort cleanup
            pass


def _err(e: BaseException) -> tuple[str, str, str]:
    return type(e).__name__, str(e)[:2000], traceback.format_exc()[-4000:]


def _worker_main() -> None:
    """Entry point of a worker process (see `_Worker.start`)."""
    conn = Connection(int(os.environ.pop("TMB_COGNEE_WORKER_FD")))
    cfg = json.loads(os.environ.pop("TMB_COGNEE_WORKER_CFG"))
    try:
        store = _Store(cfg)
    except BaseException as e:  # noqa: BLE001 - reported to the parent
        conn.send(("err", _err(e)))
        return
    conn.send(("ok", {"version": store.version}))
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        while True:
            try:
                method, kw = conn.recv()
            except (EOFError, OSError):
                break
            if method == "shutdown":
                loop.run_until_complete(store.close())
                conn.send(("ok", None))
                break
            try:
                res = loop.run_until_complete(getattr(store, f"op_{method}")(**kw))
                conn.send(("ok", _plain(res)))
            except BaseException as e:  # noqa: BLE001 - reported to the parent
                conn.send(("err", _err(e)))
    finally:
        try:
            loop.close()
        except Exception:  # noqa: BLE001, S110 - best-effort cleanup
            pass
        conn.close()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)  # cognee leaves non-daemon threads behind; the stores are closed above
