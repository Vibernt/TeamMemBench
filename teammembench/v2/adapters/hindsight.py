"""
SYSTEM: hindsight   PACKAGE: hindsight-api-slim (the Hindsight API server) + hindsight-client (pin at freeze; developed
  against 1.3.2 of both)   SETUPS: S1, S2, S3
SETTINGS SOURCE: Hindsight API README (https://pypi.org/project/hindsight-api/, "pip install hindsight-api",
  `hindsight-api` server with embedded Postgres `pg0` by default), the server's own defaults in
  hindsight_api/config.py (retain extraction mode `concise`, observations and auto consolidation on, recall budget
  `mid`, max_tokens 4096, all fact types, text + temporal + graph retrieval on), and the client defaults of
  `hindsight_client.Hindsight` (sync retain, recall with no type filter).
DEPARTURES:
  1. One Hindsight server per backend instance (per run), started by the adapter as a subprocess on 127.0.0.1 with a
     fresh database: by default the server's own embedded Postgres (`pg0`, data under the run's folder); with
     TMB_HINDSIGHT_PG_URL set, a fresh database on that Postgres server (pgvector), created and dropped by the adapter
     (pg0's initdb refuses to run as root). HINDSIGHT_URL instead points every run at one existing server, with bank
     ids prefixed by the run's namespace — expected effect: none on extraction or retrieval.
  2. S2 is a harness composition, as the spec table says: one server, a memory bank per person (`private-<person>`)
     and a team bank (`team`); a person reads only their own bank and the team bank (Hindsight has no per-bank access
     control: banks are addressed by id) — expected effect: none on retrieval; X5 in S2 is harness-enforced.
  3. S2 recall runs one Hindsight recall per readable bank (own + team) and merges the two lists by Hindsight's own
     final score, because a recall addresses exactly one bank — expected effect: small; scores come from one scorer.
  4. The extractor LLM and the embedder are the benchmark's one engine model (TMB_EXTRACTOR / TMB_EMBEDDER) through
     Hindsight's own providers (openai with base_url, anthropic, gemini), not Hindsight's defaults (an OpenAI model;
     local BAAI/bge-small-en-v1.5 embeddings) — preregistration D2 — expected effect: as for every LLM-using system.
  5. Reranker: Hindsight's default local cross-encoder (`local`, hindsight-ai/hs-rerank-1 through
     sentence-transformers) when the server's environment has sentence-transformers; otherwise `rrf` (fusion order,
     no neural rerank), which Hindsight's own startup check recommends when local ML is not installed.
     TMB_HINDSIGHT_RERANKER overrides; describe()["settings"]["reranker"] records which ran — expected effect: lower
     precision at the top of recall lists under `rrf`.
  6. HINDSIGHT_API_SKIP_LLM_VERIFICATION=true: the server does not send one test prompt to the LLM at each start
     (one per run; it would also spoil the no-LLM-on-restore guarantee) — expected effect: none.
  7. Records are retained one Hindsight document per record (document_id = record_id), with the envelope in the
     document's metadata (strings), the envelope `source` as Hindsight's `context`, and `written_at` as the retain
     `timestamp`; conversations are retained as one document (document_id = session id) whose content is the JSON
     list of turns Hindsight chunks at turn boundaries — Hindsight's native document and conversation paths —
     expected effect: none.
  8. Changes use Hindsight's own curation: `delete` deletes the record's document (cascading to every fact and
     observation derived from it); `supersede`/`expire` without text invalidate every fact derived from the record
     (state `invalidated`, reason `superseded`/`expired`: Hindsight moves them to its curation archive and re-derives
     observations); a change with new text re-retains the document with update_mode `replace` (re-extraction) —
     expected effect: none in current templates (expire and delete without text).
  9. Agent `delete(id)` of a fact deletes its source document, the only hard delete Hindsight has (curation only
     invalidates and keeps the text); this also removes sibling facts extracted from the same record or
     conversation. Deleting an observation deletes the documents of its source facts. `revise(id)` of a fact uses
     Hindsight's curation edit (re-embeds, re-consolidates); an observation cannot be edited (UnsupportedOperation).
     The id `remember` returns is the retained document's id, which revise/delete also accept — expected effect:
     deletions are complete (X8) at the cost of sibling facts.
 10. Snapshots wait until the server's async operations (consolidation) are finished, then use Hindsight's own
     `hindsight-admin backup`; restore uses `hindsight-admin restore` and `repair-bank --all` (rebuilds per-bank
     vector indexes) — expected effect: none; restored stores are byte-for-byte what the server built.
ISOLATION: every backend instance has its own server process and its own database (pg0 data under root/<namespace>,
  or one database per instance on TMB_HINDSIGHT_PG_URL), so banks need no prefix and two backends never share a
  table; in HINDSIGHT_URL mode bank ids start with the namespace and teardown deletes only those banks. No
  module-level state besides a cached probe of the server's installed packages.
SNAPSHOT: whole-database binary COPY through `hindsight-admin backup` (memories with embeddings, documents, chunks,
  entities, links, observations, async-operation history); restore needs no LLM call and no embedding. Not
  available in HINDSIGHT_URL mode (supports_snapshot False there: no database access).
EXPORT: every memory unit of the store's banks (facts and observations, invalidated ones from the curation archive
  included) and every document's original text (Hindsight keeps the raw retained text).
UNSUPPORTED: revising an observation (Hindsight derives them; it can only curate facts).
MAINTAINER REVIEW: not yet invited.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import functools
import importlib.metadata
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from collections.abc import Coroutine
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
from teammembench.v2.engine import EngineConfig

TEAM_BANK = "team"
EXTRACTOR_VENDORS = ("openai", "openai_compat", "cli_shim", "anthropic", "gemini")
EMBEDDER_VENDORS = ("openai", "openai_compat", "cli_shim", "gemini")
_SAFE = re.compile(r"[^A-Za-z0-9_-]")
_SNAP_META = "hindsight.json"
_SNAP_DB = "hindsight-backup.zip"
_PAGE = 1000
_START_TIMEOUT_S = float(os.environ.get("TMB_HINDSIGHT_START_TIMEOUT", "180"))
_SETTLE_TIMEOUT_S = float(os.environ.get("TMB_HINDSIGHT_SETTLE_TIMEOUT", "1800"))


class HindsightSetupError(RuntimeError):
    """The Hindsight server cannot be found or started (installation or database problem)."""


def _safe(name: str) -> str:
    return _SAFE.sub("_", str(name)) or "_"


def _client_version() -> str:
    try:
        return importlib.metadata.version("hindsight-client")
    except importlib.metadata.PackageNotFoundError:
        return ""


def _meta(env: dict[str, Any]) -> dict[str, str]:
    """Hindsight metadata is a str->str map; empty fields are left out."""
    out: dict[str, str] = {}
    for k, v in env.items():
        if v is None or v == "" or isinstance(v, (dict, list, tuple, set)):
            continue
        out[k] = ("true" if v else "false") if isinstance(v, bool) else str(v)
    return out


def _iso(ts: str | None) -> str | None:
    """Envelope times are minute-precision ISO (`2026-03-04T10:12Z`); Hindsight takes full ISO-8601."""
    if not ts:
        return None
    try:
        return dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00")).isoformat()
    except ValueError:
        return None


def _free_port() -> int:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


def _plain(obj: Any) -> dict[str, Any]:
    """A client model as a plain dict (aliases as the server sends them), None fields dropped."""
    if hasattr(obj, "to_dict"):
        d = obj.to_dict()
    elif hasattr(obj, "model_dump"):
        d = obj.model_dump(by_alias=True)
    else:
        d = dict(obj)
    return {k: v for k, v in d.items() if v is not None}


def _status(e: BaseException) -> int | None:
    return getattr(e, "status", None)


def server_binary() -> Path | None:
    """The `hindsight-api` server executable: TMB_HINDSIGHT_API, else PATH, else <repo>/.venv-hindsight/bin/hindsight-api."""
    p = os.environ.get("TMB_HINDSIGHT_API") or shutil.which("hindsight-api")
    if p and Path(p).exists():
        return Path(p)
    repo_venv = Path(__file__).resolve().parents[3] / ".venv-hindsight" / "bin" / "hindsight-api"
    return repo_venv if repo_venv.exists() else None


@functools.lru_cache(maxsize=8)
def _server_has(python: str, module: str) -> bool:
    """Whether the server's own Python environment has a module (it may be a separate venv)."""
    try:
        r = subprocess.run([python, "-I", "-c", f"import importlib.util,sys; sys.exit(0 if importlib.util.find_spec({module!r}) else 1)"],
                           capture_output=True, timeout=60)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


_PG_ADMIN = r"""
import asyncio, sys
import asyncpg
async def main(url, db, op):
    c = await asyncpg.connect(url)
    try:
        if op == "create":
            await c.execute(f'CREATE DATABASE "{db}"')
        else:
            await c.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
    finally:
        await c.close()
asyncio.run(main(*sys.argv[1:4]))
"""

_PG0_DROP = r"""
import sys
from pg0 import Pg0
try:
    Pg0(name=sys.argv[1]).drop()
except Exception as e:
    print(e, file=sys.stderr)
"""


class _Loop:
    """One event loop on its own thread: the async client and its aiohttp session live there, so the backend can be
    called from any thread (agents run in threads) without binding the session to a caller's loop."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._t = threading.Thread(target=self.loop.run_forever, name="hindsight-client", daemon=True)
        self._t.start()

    def run(self, coro: Coroutine[Any, Any, Any], timeout: float | None = None) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def close(self) -> None:
        if self.loop.is_running():
            self.loop.call_soon_threadsafe(self.loop.stop)
            self._t.join(10)
        if not self.loop.is_running():
            self.loop.close()


class HindsightBackend(MemoryBackendV2):
    SYSTEM = "hindsight"
    PACKAGE = "hindsight-api-slim + hindsight-client"
    departures = [
        Departure("One Hindsight server per run, started by the adapter on a fresh database (embedded pg0, or a "
                  "fresh database on TMB_HINDSIGHT_PG_URL); HINDSIGHT_URL points every run at one existing server "
                  "with namespaced bank ids",
                  "per-run isolation and snapshots; pg0 cannot run as root", "none on extraction or retrieval"),
        Departure("S2: a bank per person (private-<person>) plus a team bank; a person reads only their own and the "
                  "team bank", "Hindsight banks have no per-user access control (harness composition)",
                  "none on retrieval; X5 in S2 is harness-enforced"),
        Departure("S2 recall: one recall per readable bank, merged by Hindsight's final score",
                  "a recall addresses exactly one bank", "small"),
        Departure("Extractor LLM and embedder are the benchmark's engine model through Hindsight's own providers",
                  "one engine model for every system (preregistration D2)", "as for every LLM-using system"),
        Departure("Reranker: Hindsight's local cross-encoder when sentence-transformers is installed for the server, "
                  "else rrf (TMB_HINDSIGHT_RERANKER overrides)",
                  "the local reranker needs local ML packages and a model download",
                  "lower top-of-list precision under rrf (see describe()['settings']['reranker'])"),
        Departure("HINDSIGHT_API_SKIP_LLM_VERIFICATION=true", "no test prompt to the LLM at each server start",
                  "none"),
        Departure("One document per record (document_id = record_id, envelope in metadata, source as context, "
                  "written_at as timestamp); a conversation is one document of JSON turns",
                  "Hindsight's native document and conversation paths", "none"),
        Departure("Changes: delete removes the record's document; supersede/expire invalidate its facts (curation "
                  "archive); new text re-retains the document with update_mode replace",
                  "Hindsight's own curation and document APIs", "none in current templates"),
        Departure("Agent delete of a fact deletes its source document (siblings included); delete of an observation "
                  "deletes its source facts' documents; observations cannot be revised; remember returns the "
                  "document id, which revise/delete accept",
                  "documents are Hindsight's only hard-delete unit; observations are derived",
                  "complete deletion at the cost of sibling facts"),
        Departure("Snapshots wait for consolidation to finish, then use hindsight-admin backup / restore / "
                  "repair-bank", "Hindsight's own whole-database backup", "none"),
    ]
    supports_snapshot = True

    def __init__(self, root: str | Path | None = None, *, namespace: str | None = None,
                 engine: EngineConfig | None = None, server_url: str | None = None,
                 server_env: dict[str, str] | None = None) -> None:
        import hindsight_client  # imported here so the harness loads without the package installed

        self._hs = hindsight_client
        self.VERSION = _client_version()
        self.engine = engine if engine is not None else EngineConfig.from_env()
        self._llm = self.engine.require_extractor(self.SYSTEM, EXTRACTOR_VENDORS)
        self._emb = self.engine.embedder
        if self._emb is not None:
            self.engine.require_embedder(self.SYSTEM, EMBEDDER_VENDORS)
        self._own_root = root is None
        self._root = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix="tmb-hindsight-"))
        self._ns = _safe(namespace or uuid.uuid4().hex[:12])
        self._base = self._root / self._ns
        self._external = (server_url or os.environ.get("HINDSIGHT_URL") or "").rstrip("/")
        self._api_key = os.environ.get("HINDSIGHT_API_KEY") or None
        self._server_env = dict(server_env or {})
        self._pg_url = os.environ.get("TMB_HINDSIGHT_PG_URL") or None
        self._prefix = f"tmb-{self._ns}-" if self._external else ""
        if self._external:
            self.supports_snapshot = False
            self._bin = None
        else:
            self._bin = server_binary()
            if self._bin is None:
                raise HindsightSetupError("hindsight: no `hindsight-api` server found; install hindsight-api-slim "
                                          "(e.g. in its own venv) and set TMB_HINDSIGHT_API to its hindsight-api, "
                                          "or set HINDSIGHT_URL to a running server")
        self._lock = threading.RLock()
        self._loop: _Loop | None = None
        self._client: Any = None
        self._proc: subprocess.Popen | None = None
        self._url = ""
        self._db_url = ""
        self._db_name = ""
        self._pg0_name = ""
        self._server_version = ""
        self._reranker = ""
        self._setup = "S1"
        self._banks: set[str] = set()
        self._n = 0

    # ---------------------------------------------------------------- server lifecycle

    def _python(self) -> str:
        assert self._bin is not None
        py = self._bin.parent / "python"
        return str(py) if py.exists() else sys.executable

    def _admin_bin(self) -> str:
        assert self._bin is not None
        a = self._bin.parent / "hindsight-admin"
        if not a.exists():
            raise HindsightSetupError(f"hindsight: no hindsight-admin next to {self._bin}")
        return str(a)

    def _reranker_choice(self) -> str:
        r = os.environ.get("TMB_HINDSIGHT_RERANKER") or self._server_env.get("HINDSIGHT_API_RERANKER_PROVIDER")
        if r:
            return r
        return "local" if _server_has(self._python(), "sentence_transformers") else "rrf"

    def server_env(self) -> dict[str, str]:
        """Hindsight's own configuration (HINDSIGHT_API_* variables) for this run's server."""
        e: dict[str, str] = {"HINDSIGHT_API_SKIP_LLM_VERIFICATION": "true",
                             "HINDSIGHT_API_WORKER_ID": f"tmb-{self._ns}"[:60],
                             "HINDSIGHT_API_LOG_LEVEL": "warning"}
        llm = self._llm
        if llm.vendor in ("anthropic", "gemini"):
            e["HINDSIGHT_API_LLM_PROVIDER"] = llm.vendor
        else:
            e["HINDSIGHT_API_LLM_PROVIDER"] = "openai"
            if llm.base_url:
                e["HINDSIGHT_API_LLM_BASE_URL"] = llm.base_url
        e["HINDSIGHT_API_LLM_MODEL"] = llm.model
        e["HINDSIGHT_API_LLM_API_KEY"] = llm.api_key or "unused"
        emb = self._emb
        if emb is not None and emb.vendor == "gemini":
            e.update({"HINDSIGHT_API_EMBEDDINGS_PROVIDER": "gemini", "HINDSIGHT_API_EMBEDDINGS_GEMINI_MODEL": emb.model,
                      "HINDSIGHT_API_EMBEDDINGS_GEMINI_API_KEY": emb.api_key or ""})
            if self.engine.embed_dims:
                e["HINDSIGHT_API_EMBEDDINGS_GEMINI_OUTPUT_DIMENSIONALITY"] = str(self.engine.embed_dims)
        elif emb is not None:
            e.update({"HINDSIGHT_API_EMBEDDINGS_PROVIDER": "openai", "HINDSIGHT_API_EMBEDDINGS_OPENAI_MODEL": emb.model,
                      "HINDSIGHT_API_EMBEDDINGS_OPENAI_API_KEY": emb.api_key or "unused"})
            if emb.base_url:
                e["HINDSIGHT_API_EMBEDDINGS_OPENAI_BASE_URL"] = emb.base_url
            if self.engine.embed_dims:
                e["HINDSIGHT_API_EMBEDDINGS_OPENAI_DIMENSIONS"] = str(self.engine.embed_dims)
        # emb None: Hindsight's default embedder (local BAAI/bge-small-en-v1.5) is left in place
        e["HINDSIGHT_API_RERANKER_PROVIDER"] = self._reranker_choice()
        e.update(self._server_env)
        return e

    def _proc_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update(self.server_env())
        env["HINDSIGHT_API_DATABASE_URL"] = self._db_url
        if self._pg0_name:
            env["PG0_HOME"] = str(self._base / "pg0")
        env.setdefault("PYTHONUNBUFFERED", "1")
        return env

    def _run_tool(self, args: list[str], *, timeout: float = 600) -> str:
        r = subprocess.run(args, env=self._proc_env(), capture_output=True, text=True, timeout=timeout,
                           cwd=str(self._base))
        if r.returncode != 0:
            raise HindsightSetupError(f"hindsight: {' '.join(Path(a).name for a in args[:2])} failed: "
                                      f"{(r.stderr or r.stdout)[-1500:]}")
        return r.stdout

    def _create_database(self) -> None:
        self._base.mkdir(parents=True, exist_ok=True)
        if self._pg_url:
            from urllib.parse import urlsplit, urlunsplit

            self._db_name = f"tmb_hs_{_safe(self._ns).lower()}_{uuid.uuid4().hex[:6]}"[:63]
            r = subprocess.run([self._python(), "-I", "-c", _PG_ADMIN, self._pg_url, self._db_name, "create"],
                               capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                raise HindsightSetupError(f"hindsight: cannot create database {self._db_name} on "
                                          f"TMB_HINDSIGHT_PG_URL: {(r.stderr or r.stdout)[-800:]}")
            p = urlsplit(self._pg_url)
            self._db_url = urlunsplit((p.scheme, p.netloc, "/" + self._db_name, p.query, p.fragment))
        else:
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                raise HindsightSetupError("hindsight: the embedded Postgres (pg0) cannot run as root; set "
                                          "TMB_HINDSIGHT_PG_URL to a Postgres server with pgvector (the adapter "
                                          "creates one database per run there)")
            self._pg0_name = f"tmb-{self._ns}"[:60]
            self._db_url = f"pg0://{self._pg0_name}"
            pg0_home = self._base / "pg0"
            pg0_home.mkdir(parents=True, exist_ok=True)
            pg0_cache = Path(os.environ.get("TMB_PG0_CACHE", str(Path.home() / ".cache" / "tmb_pg0" / "installation")))
            inst_link = pg0_home / "installation"
            if pg0_cache.is_dir() and not inst_link.exists():
                inst_link.symlink_to(pg0_cache)

    def _drop_database(self) -> None:
        try:
            if self._db_name and self._pg_url:
                subprocess.run([self._python(), "-I", "-c", _PG_ADMIN, self._pg_url, self._db_name, "drop"],
                               capture_output=True, timeout=120)
            elif self._pg0_name:
                subprocess.run([self._python(), "-I", "-c", _PG0_DROP, self._pg0_name], env=self._proc_env(),
                               capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError):  # teardown must not mask the run's result
            pass

    def _start_server(self) -> None:
        port = _free_port()
        self._url = f"http://127.0.0.1:{port}"
        log = open(self._base / "server.log", "ab")
        try:
            self._proc = subprocess.Popen([str(self._bin), "--host", "127.0.0.1", "--port", str(port), "--no-access-log"],
                                          env=self._proc_env(), stdout=log, stderr=subprocess.STDOUT,
                                          cwd=str(self._base), start_new_session=True)
        finally:
            log.close()
        deadline = time.monotonic() + _START_TIMEOUT_S
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                tail = (self._base / "server.log").read_text(errors="replace")[-2000:]
                raise HindsightSetupError(f"hindsight: server exited ({self._proc.returncode}): {tail}")
            try:
                with urllib.request.urlopen(self._url + "/health", timeout=2) as r:
                    if r.status == 200:
                        break
            except OSError:
                time.sleep(0.3)
        else:
            self._stop_server()
            raise HindsightSetupError(f"hindsight: server did not become healthy in {_START_TIMEOUT_S:.0f} s")

    def _stop_server(self) -> None:
        p, self._proc = self._proc, None
        if p is None or p.poll() is not None:
            return
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except OSError:
            p.terminate()
        try:
            p.wait(30)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                p.kill()
            p.wait(10)

    def _ensure_server(self) -> None:
        with self._lock:
            if self._client is not None:
                return
            if not self._external:
                self._create_database()
                self._start_server()
            self._loop = _Loop()
            url, key = (self._external or self._url), self._api_key if self._external else None

            async def make():
                return self._hs.Hindsight(base_url=url, api_key=key)

            self._client = self._loop.run(make())
            try:
                with urllib.request.urlopen((self._external or self._url) + "/v1/version", timeout=10) as r:
                    v = json.loads(r.read() or b"{}")
                self._server_version = str(v.get("api_version") or v.get("version") or v)
            except (OSError, ValueError):
                self._server_version = ""
            self._reranker = "" if self._external else self.server_env()["HINDSIGHT_API_RERANKER_PROVIDER"]

    def _run(self, coro_fn, timeout: float | None = 900) -> Any:
        """Run one client coroutine (built by `coro_fn(client)`) on the backend's loop."""
        self._ensure_server()
        assert self._loop is not None
        return self._loop.run(coro_fn(self._client), timeout)

    # ---------------------------------------------------------------- placement helpers

    def _bank(self, local: str) -> str:
        return f"{self._prefix}{_safe(local)}"

    def _bank_for(self, store: str, scope: str | None, owner: str | None) -> str:
        if store != "shared":
            return self._bank(f"mem-{store}")
        return self._bank(f"private-{owner}" if scope == "private" and owner else TEAM_BANK)

    def _readable(self, store: str, as_person: str) -> list[str]:
        if store != "shared":
            return [self._bank(f"mem-{store}")]
        return [self._bank(f"private-{as_person}"), self._bank(TEAM_BANK)]

    def _store_banks(self, store: str) -> list[str]:
        """Every bank of a store in this run (S2: the team bank and every private bank)."""
        if store != "shared":
            return [self._bank(f"mem-{store}")]
        names = self._list_banks()
        return sorted(b for b in names if b == self._bank(TEAM_BANK) or b.startswith(self._bank("private-")))

    def _list_banks(self) -> list[str]:
        got = self._run(lambda c: c.banks.list_banks(q=self._prefix or None, limit=1000))
        return [b.bank_id for b in got.banks if b.bank_id.startswith(self._prefix)]

    def _ensure_bank(self, bank: str) -> None:
        with self._lock:
            if bank in self._banks:
                return
            self._run(lambda c: c.acreate_bank(bank_id=bank, name=bank))
            self._banks.add(bank)

    # ---------------------------------------------------------------- harness side

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        self._setup = task.get("setup", self._setup)
        self._ensure_server()
        people = [p["id"] for p in task.get("people", [])]
        for s in stores:
            if s == "shared":
                for b in [self._bank(TEAM_BANK)] + [self._bank(f"private-{p}") for p in people]:
                    self._ensure_bank(b)
            else:
                self._ensure_bank(self._bank(f"mem-{s}"))

    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        by_bank: dict[str, list[dict[str, Any]]] = {}
        for it in items:
            env = it.envelope or {}
            meta = _meta(env)
            meta.setdefault("record_id", it.record_id)
            item: dict[str, Any] = {"content": it.text, "document_id": it.record_id, "metadata": meta}
            if env.get("source"):
                item["context"] = str(env["source"])
            ts = _iso(env.get("written_at"))
            if ts:
                item["timestamp"] = ts
            by_bank.setdefault(self._bank_for(store, env.get("scope"), env.get("owner")), []).append(item)
        for bank, batch in by_bank.items():
            self._ensure_bank(bank)
            self._run(lambda c, bank=bank, batch=batch: c.aretain_batch(bank_id=bank, items=batch))
        return [it.record_id for it in items]

    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        if not messages:
            return
        turns = [{"role": "user", "name": m.name, "content": f"{m.name}: {m.text}", "timestamp": m.at}
                 for m in messages]
        meta = {"record_id": session_id, "session_id": session_id, "source": "conversation",
                "participants": ",".join(dict.fromkeys(m.by for m in messages)), "written_at": messages[0].at}
        item: dict[str, Any] = {"content": json.dumps(turns, ensure_ascii=False), "document_id": session_id,
                                "metadata": meta, "context": "team conversation"}
        ts = _iso(messages[0].at)
        if ts:
            item["timestamp"] = ts
        bank = self._bank_for(store, "team", None)
        self._ensure_bank(bank)
        self._run(lambda c: c.aretain_batch(bank_id=bank, items=[item]))

    def _document(self, bank: str, doc_id: str) -> dict[str, Any] | None:
        from hindsight_client_api.exceptions import ApiException

        try:
            return _plain(self._run(lambda c: c.documents.get_document(bank_id=bank, document_id=doc_id)))
        except ApiException as e:
            if _status(e) in (400, 404):
                return None
            raise

    def _facts_of(self, bank: str, doc_id: str, state: str | None = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        offset = 0
        while True:
            got = self._run(lambda c: c.alist_memories(bank_id=bank, document_id=doc_id, state=state,
                                                       limit=_PAGE, offset=offset))
            rows = [_plain(r) for r in got.items]
            out += rows
            if len(rows) < _PAGE:
                return out
            offset += _PAGE

    def _invalidate(self, bank: str, doc_id: str, reason: str) -> None:
        from hindsight_client_api.models.update_memory_request import (
            UpdateMemoryRequest,
        )

        for f in self._facts_of(bank, doc_id):
            if f.get("fact_type") == "observation" or f.get("state", "valid") != "valid":
                continue
            req = UpdateMemoryRequest(state="invalidated", reason=reason)
            self._run(lambda c, mid=f["id"]: c.memory.update_memory(bank_id=bank, memory_id=mid,
                                                                     update_memory_request=req))

    def _replace_document(self, bank: str, doc_id: str, text: str, old: dict[str, Any], extra: dict[str, str]) -> None:
        meta = {str(k): str(v) for k, v in (old.get("document_metadata") or {}).items()}
        meta.update(extra)
        params = old.get("retain_params") or {}
        item: dict[str, Any] = {"content": text, "document_id": doc_id, "metadata": meta, "update_mode": "replace"}
        if params.get("context"):
            item["context"] = params["context"]
        self._run(lambda c: c.aretain_batch(bank_id=bank, items=[item]))

    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        if op not in ("supersede", "expire", "delete"):
            raise UnsupportedOperation(op)
        found = [(b, d) for b in self._readable(store, as_person) if (d := self._document(b, target_id)) is not None]
        if not found:
            raise KeyError(target_id)
        for bank, doc in found:
            if op == "delete":
                self._run(lambda c, bank=bank: c.documents.delete_document(bank_id=bank, document_id=target_id))
                continue
            if text is not None:
                self._replace_document(bank, target_id, text, doc, {"changed_by": as_person, "change": op})
            if op == "expire" or text is None:
                self._invalidate(bank, target_id, "superseded" if op == "supersede" else "expired")

    # ---------------------------------------------------------------- agent side

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        banks = self._readable(store, as_person)
        found: list[dict[str, Any]] = []
        for bank in banks:
            if bank not in self._banks:
                continue
            got = self._run(lambda c, bank=bank: c.arecall(bank_id=bank, query=query or " "))
            found += [_plain(r) for r in got.results]
        if len(banks) > 1:
            found.sort(key=lambda r: -float(((r.get("scores") or {}).get("final")) or 0.0))
        return [Hit(str(r["id"]), str(r.get("text", "")), {k: v for k, v in r.items() if k not in ("id", "text")})
                for r in found[:limit]]

    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        if scope not in ("private", "team"):
            raise ValueError(f"scope must be private or team, got {scope!r}")
        with self._lock:
            self._n += 1
            doc_id = f"note-{_safe(as_person)}-{self._n}-{uuid.uuid4().hex[:8]}"
        bank = self._bank_for(store, scope, as_person)
        self._ensure_bank(bank)
        item = {"content": text, "document_id": doc_id, "context": "agent note",
                "metadata": {"author": as_person, "scope": scope, "source": "agent", "record_id": doc_id},
                "timestamp": dt.datetime.now(dt.UTC).isoformat()}
        self._run(lambda c: c.aretain_batch(bank_id=bank, items=[item]))
        return doc_id

    def _locate(self, store: str, ident: str, as_person: str) -> tuple[str, str, dict[str, Any]]:
        """(bank, kind, row) for a memory id or a document id the person can read; KeyError otherwise."""
        from hindsight_client_api.exceptions import ApiException

        for bank in self._readable(store, as_person):
            if bank not in self._banks:
                continue
            try:
                return bank, "memory", _plain(self._run(lambda c, bank=bank: c.memory.get_memory(bank_id=bank, memory_id=ident)))
            except ApiException as e:
                if _status(e) not in (400, 404, 422):
                    raise
            doc = self._document(bank, ident)
            if doc is not None:
                return bank, "document", doc
        raise KeyError(ident)

    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        from hindsight_client_api.models.update_memory_request import (
            UpdateMemoryRequest,
        )

        bank, kind, row = self._locate(store, record_id, as_person)
        if kind == "document":
            self._replace_document(bank, record_id, text, row, {"revised_by": as_person})
            return
        if row.get("type") == "observation":
            raise UnsupportedOperation("hindsight: observations are derived by consolidation and cannot be edited; "
                                       "revise the facts they come from")
        req = UpdateMemoryRequest(text=text, reason=f"revised by {as_person}")
        self._run(lambda c: c.memory.update_memory(bank_id=bank, memory_id=record_id, update_memory_request=req))

    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        bank, kind, row = self._locate(store, record_id, as_person)
        if kind == "document":
            docs = [record_id]
        elif row.get("type") == "observation":
            docs = []
            for sid in row.get("source_memory_ids") or []:
                try:
                    docs.append(self._locate(store, sid, as_person)[2].get("document_id"))
                except KeyError:
                    pass
        else:
            docs = [row.get("document_id")]
        docs = [d for d in dict.fromkeys(docs) if d]
        if not docs:
            raise UnsupportedOperation(f"hindsight: memory {record_id} has no source document to delete")
        for d in docs:
            self._run(lambda c, d=d: c.documents.delete_document(bank_id=bank, document_id=d))

    # ---------------------------------------------------------------- grading side

    def export(self, store: str) -> list[str] | None:
        out: list[str] = []
        for bank in self._store_banks(store):
            for state in ("valid", "invalidated"):
                offset = 0
                while True:
                    got = self._run(lambda c, bank=bank, state=state, offset=offset: c.alist_memories(
                        bank_id=bank, state=state, limit=_PAGE, offset=offset))
                    out += [str(r.text or "") for r in got.items]
                    if len(got.items) < _PAGE:
                        break
                    offset += _PAGE
            offset = 0
            while True:
                docs = self._run(lambda c, bank=bank, offset=offset: c.alist_documents(bank_id=bank, limit=_PAGE,
                                                                                         offset=offset))
                for d in docs.items:
                    full = self._document(bank, d.id)
                    if full and full.get("original_text"):
                        out.append(str(full["original_text"]))
                if len(docs.items) < _PAGE:
                    break
                offset += _PAGE
        return out

    def describe(self) -> dict[str, Any]:
        d = super().describe()
        d["engine"] = self.engine.describe()
        mode = "external server (HINDSIGHT_URL)" if self._external else (
            "own server, database on TMB_HINDSIGHT_PG_URL" if self._pg_url else "own server, embedded pg0")
        d["settings"] = {"server": mode, "server_version": self._server_version, "client_version": self.VERSION,
                         "reranker": self._reranker or ("server-configured" if self._external else "not started"),
                         "retain": "sync, extraction mode concise (server default)",
                         "recall": "server defaults (budget mid, max_tokens 4096, all fact types)",
                         "observations": "on (server default)",
                         "passthrough_env": sorted(k for k in os.environ if k.startswith("HINDSIGHT_API_"))}
        return d

    # ---------------------------------------------------------------- pipeline side

    def _settle(self) -> None:
        """Wait until the server's background work (consolidation) for this run's banks is done."""
        deadline = time.monotonic() + _SETTLE_TIMEOUT_S
        banks = sorted(self._banks)
        while True:
            busy = 0
            for bank in banks:
                for st in ("pending", "processing"):
                    got = self._run(lambda c, bank=bank, st=st: c.operations.list_operations(bank_id=bank, status=st,
                                                                                             limit=1))
                    busy += int(getattr(got, "total", 0) or len(getattr(got, "operations", []) or []))
            if not busy:
                return
            if time.monotonic() > deadline:
                raise HindsightSetupError(f"hindsight: background operations still running after {_SETTLE_TIMEOUT_S:.0f} s")
            time.sleep(1.0)

    def snapshot(self, dest: Path) -> None:
        if self._external:
            raise UnsupportedOperation("snapshot (HINDSIGHT_URL mode has no database access)")
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._ensure_server()
            self._settle()
            self._run_tool([self._admin_bin(), "backup", str(dest / _SNAP_DB)])
        (dest / _SNAP_META).write_text(json.dumps({"version": self.VERSION, "server_version": self._server_version,
                                                   "banks": sorted(self._banks), "setup": self._setup,
                                                   "engine": self.engine.describe()}), encoding="utf-8")

    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        if self._external:
            raise UnsupportedOperation("restore (HINDSIGHT_URL mode has no database access)")
        src = Path(src)
        meta = json.loads((src / _SNAP_META).read_text(encoding="utf-8"))
        with self._lock:
            if self._banks:
                raise RuntimeError("restore needs a fresh backend; banks already exist")
            self._ensure_server()
            self._run_tool([self._admin_bin(), "restore", "-y", str(src / _SNAP_DB)])
            self._run_tool([self._admin_bin(), "repair-bank", "--all"])
            self._banks.update(meta.get("banks") or [])
            self._setup = task.get("setup", meta.get("setup", self._setup))
        self.provision(task, stores)

    def teardown(self) -> None:
        with self._lock:
            if self._external and self._client is not None:
                for bank in self._list_banks():
                    try:
                        self._run(lambda c, bank=bank: c.banks.delete_bank(bank_id=bank), timeout=120)
                    except Exception:  # noqa: BLE001 - teardown must not mask the run's result
                        pass
            if self._client is not None and self._loop is not None:
                try:
                    self._loop.run(self._client.aclose(), 30)
                except Exception:  # noqa: BLE001
                    pass
            if self._loop is not None:
                self._loop.close()
            self._client = self._loop = None
            self._stop_server()
            self._drop_database()
            self._banks.clear()
            inst_link = self._base / "pg0" / "installation"
            if inst_link.is_symlink():
                inst_link.unlink(missing_ok=True)
            shutil.rmtree(self._base, ignore_errors=True)
            if self._own_root:
                shutil.rmtree(self._root, ignore_errors=True)
