"""
SYSTEM: openviking   PACKAGE: openviking (the OpenViking server, `openviking-server`, AGPL-3.0, run in its own venv)
  + openviking-sdk (its Python HTTP client, `openviking_sdk.SyncHTTPClient`, Apache-2.0) (pin at freeze; developed
  against openviking 0.5.8 and openviking-sdk 0.1.23)   SETUPS: S1, S2, S3
SETTINGS SOURCE: OpenViking docs (https://github.com/volcengine/OpenViking/tree/main/docs/en): configuration/01-server.md
  (ov.conf; `server.root_api_key` turns on api_key auth; storage defaults local), concepts/11-multi-tenant.md (account
  per team, user per person, user keys for data traffic, "Memories: not shared inside an account", resources shared
  inside an account), concepts/15-acl.md and api/08-admin.md (account `acl.enabled`, groups, restricted directories),
  api/12-content.md (`write` with explicit retrieval tags, default processing semantic_and_vectors),
  api/05-sessions.md (session messages + commit = memory extraction, `memory_extraction_config` event tags),
  api/06-retrieval.md (`find`: vector retrieval without rerank or LLM, `read_content`), guides/09-ovpack.md (OVPack
  backup / restore with dense vector snapshots). The server's defaults are kept for everything not named below.
LAYOUT: one OpenViking *account* per store. S1/S3: account `tmb-<ns>-<id>-<person>` with one user, the person (their
  own install). S2: one account for the org with a user per person (each with its own user key: the server resolves
  identity from the key), an operator admin `tmb-op-<hex>` (account management, backup/restore), group `team` holding
  every person, account ACL on, and the team directory `viking://resources/team` restricted to `group:team` (manage).
  Records by scope: private -> the owner's user space `viking://user/<owner>/resources/private/<record_id>.md`
  (written with the owner's key; the server denies every other user by URI owner); team ->
  `viking://resources/team/<record_id>.md` (ACL group:team); org -> `viking://resources/org/<record_id>.md` (account
  wide). S1/S3 use the same paths in the person's own account, without ACL (one user).
DEPARTURES:
  1. One OpenViking server per backend instance, started by the adapter (`openviking-server --config <root>/ov.conf`
     from TMB_OPENVIKING_SERVER, PATH or <repo>/.venv-openviking: the server pins litellm/openai versions that
     conflict with the main environment) on 127.0.0.1 with a generated root key and its workspace under the run's
     folder. OPENVIKING_URL + OPENVIKING_ROOT_API_KEY instead point every run at one existing server, with account ids
     carrying the run's namespace — expected effect: none.
  2. The extractor LLM and embedder are the benchmark's engine model (TMB_EXTRACTOR / TMB_EMBEDDER) through ov.conf:
     `vlm` provider openai with api_base (OpenAI-compatible endpoints) or litellm `anthropic/<model>`; `embedding.dense`
     provider openai with api_base, dimension = the engine's embedding size, input text. OpenViking's defaults are a
     Volcengine model and a local bge-small-zh embedder. In OPENVIKING_URL mode the server's own model config is used
     and must be set to the engine model — preregistration D2 — expected effect: as for every LLM-using system.
  3. Records are written with OpenViking's content write API (`write`, wait=true, default processing
     semantic_and_vectors: an LLM abstract per file, directory overviews, vectors), one markdown file per record named
     after its record id, text = Item.text; every envelope field is stored as an explicit retrieval tag (`key=value`,
     which OpenViking lower-cases; "=" inside a value becomes ":") — expected effect: none.
  4. Conversations: S1/S3 use OpenViking's native session path as the store's person: create_session (event tags
     session_id / source=conversation via memory_extraction_config), batch_add_messages (role user, peer_id = speaker,
     none for the person's own lines, created_at = message time), commit, then wait for the extraction task. S2 writes
     the transcript as a shared team resource `viking://resources/team/conversations/<session>.md` (`Name (time):
     text` lines, tags session_id / participants / source / written_at), because OpenViking sessions and memories are
     per user and cannot be shared inside an account; team knowledge is shared through resources — expected effect:
     in S2 a conversation is summarised and embedded as a document instead of going through memory extraction.
  5. Recall is OpenViking's `find` (vector retrieval, no rerank, no LLM) with read_content=true, the default target
     (the caller's user root plus shared resources, filtered by the server from the caller's key and ACL), limit =
     the harness limit; the memories / resources / skills lists are merged by OpenViking's score. Hits are returned as
     OpenViking returns them, directory L0/L1 hits included; text = the inlined content (the abstract when the server
     could not read the hit) — expected effect: none beyond OpenViking's own ranking.
  6. Changes: every file tagged record_id=<target> (or session_id=<target>) that the acting person can see; delete ->
     `rm`; supersede / expire with new text -> `write` replace (tags kept); supersede / expire without text -> no-op
     (OpenViking has no superseded status or validity window; the structured header carries valid_to) — expected
     effect: none in current templates.
  7. Agent `remember` writes a note file with `write` (private: `viking://user/<me>/resources/notes/`, team:
     `viking://resources/team/notes/`) and returns its URI, instead of the MCP `remember` tool (session commit +
     background extraction), because remember must return an id the agent can revise or delete and S2 team scope
     must be shared — expected effect: notes are stored verbatim. `revise` = `write` replace, `delete` = `rm` (the
     MCP `forget`), both on a URI from recall or a record id; the server's NotFound / PermissionDenied -> KeyError.
  8. S1/S3: every operation acts as the store's person (the only user of their own install), whoever the harness
     names as the actor (a teammate's change lands in each person's own store) — expected effect: none.
  9. Snapshots use OVPack backup with dense vectors (`backup_ovpack(include_vectors=True)`) per account and restore
     into a fresh account with `restore_ovpack(on_conflict="overwrite", vector_mode="require")`. OVPack carries
     neither explicit retrieval tags nor ACL entries nor users and groups, so the adapter saves those next to the
     package and re-applies them with `set_tags`, `acl_set` and the admin API — no LLM or embedding call — expected
     effect: none; the restored stores hold what OpenViking built.
ISOLATION: own-server mode: a server process and workspace per backend instance under root/<namespace>. URL mode:
  accounts `tmb-<namespace>-<random>-<store>`; this backend only touches its own accounts and teardown deletes only
  those. No module-level state (the SDK's own shared event-loop thread aside).
SNAPSHOT: see departure 9; per store `<store>.ovpack` plus openviking.json (layout, users, groups, ACL, tags).
EXPORT: every file of the store's account (OVPack backup without vectors: records, notes, memories, directory
  overviews and abstracts, session archives) plus the per-file abstracts OpenViking keeps in its index.
UNSUPPORTED: none of the agent operations (remember scope=team in S1/S3 is stored private: one-person store).
MAINTAINER REVIEW: not yet invited.
"""

from __future__ import annotations

import datetime as dt
import importlib.metadata
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid
import zipfile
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
TEAM_GROUP = "team"
TEAM_DIR = "viking://resources/team"
ORG_DIR = "viking://resources/org"
_SNAP_META = "openviking.json"
_ID = re.compile(r"[^A-Za-z0-9_.-]")
_START_TIMEOUT_S = float(os.environ.get("TMB_OPENVIKING_START_TIMEOUT", "180"))
_TASK_TIMEOUT_S = float(os.environ.get("TMB_OPENVIKING_TASK_TIMEOUT", "1800"))
_HTTP_TIMEOUT_S = 900.0
_TEXT_SUFFIXES = (".md", ".txt", ".json", ".jsonl", ".yaml", ".yml", ".toml")


class OpenVikingSetupError(RuntimeError):
    """The OpenViking server cannot be found or started."""


def _ident(raw: str) -> str:
    """An OpenViking identifier segment ([A-Za-z0-9_.@-], no leading '.')."""
    s = _ID.sub("-", str(raw)).strip(".") or "x"
    return s[:120]


def _tag_value(v: Any) -> str | None:
    if v is None or isinstance(v, (dict, list, tuple, set)):
        return None
    s = ("true" if v else "false") if isinstance(v, bool) else str(v)
    s = s.replace("=", ":").replace("\n", " ").strip()
    return s or None


def _tags(fields: dict[str, Any]) -> list[str]:
    """Explicit retrieval tags (`key=value`) for every scalar field with a value."""
    out = []
    for k, v in fields.items():
        val = _tag_value(v)
        if val is not None:
            out.append(f"{_ID.sub('_', str(k))}={val}")
    return out


def _iso(ts: str | None) -> str | None:
    """Envelope / message times are minute precision (`2026-03-04T10:12Z`); OpenViking takes full ISO-8601."""
    if not ts:
        return None
    try:
        return dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(dt.UTC) \
            .strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


def _free_port() -> int:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


def _sdk_version() -> str:
    try:
        return importlib.metadata.version("openviking-sdk")
    except importlib.metadata.PackageNotFoundError:
        return ""


def server_binary() -> Path | None:
    """`openviking-server`: TMB_OPENVIKING_SERVER, else PATH, else <repo>/.venv-openviking/bin/openviking-server."""
    p = os.environ.get("TMB_OPENVIKING_SERVER") or shutil.which("openviking-server")
    if p and Path(p).exists():
        return Path(p)
    repo_venv = Path(__file__).resolve().parents[3] / ".venv-openviking" / "bin" / "openviking-server"
    return repo_venv if repo_venv.exists() else None


def _server_package_version(binary: Path | None) -> str:
    """The openviking version installed next to the server binary (read from its dist-info, no import)."""
    if binary is None:
        return ""
    for d in binary.resolve().parent.parent.glob("lib/python*/site-packages/openviking-*.dist-info"):
        return d.name[len("openviking-"):-len(".dist-info")]
    return ""


class _Store:
    """One store = one OpenViking account."""

    def __init__(self, key: str, account: str, shared: bool) -> None:
        self.key = key
        self.account = account
        self.shared = shared            # S2: org account with a user per person and ACL
        self.admin = ""                 # operator admin user id
        self.keys: dict[str, str] = {}  # user id -> user key
        self.clients: dict[str, Any] = {}
        self.group: list[str] = []      # members of group `team` (S2)
        self.dirs: set[str] = set()


class OpenVikingBackend(MemoryBackendV2):
    SYSTEM = "openviking"
    PACKAGE = "openviking (server) + openviking-sdk (client)"
    departures = [
        Departure("One OpenViking server per backend instance started by the adapter from its own venv "
                  "(OPENVIKING_URL + OPENVIKING_ROOT_API_KEY: one existing server, namespaced accounts)",
                  "keyless isolated local runs; the server pins packages that conflict with the main environment",
                  "none"),
        Departure("Extractor LLM and embedder are the benchmark's engine model through ov.conf vlm / embedding.dense "
                  "(OpenAI-compatible api_base, or litellm for anthropic); URL mode uses the server's own config",
                  "one engine model for every system (preregistration D2)", "as for every LLM-using system"),
        Departure("Records written with the content write API, one markdown file per record, envelope fields as "
                  "explicit retrieval tags (lower-cased by OpenViking)", "OpenViking's native write path and metadata",
                  "none"),
        Departure("Conversations: S1/S3 native session + commit (memory extraction) as the store's person; S2 the "
                  "transcript is a shared team resource", "OpenViking sessions and memories are per user and cannot "
                  "be shared inside an account; team knowledge is shared through resources",
                  "S2 conversations are summarised and embedded as documents, not memory-extracted"),
        Departure("Recall = find (vector retrieval, no rerank, no LLM) with read_content, default target, lists "
                  "merged by OpenViking's score; directory hits kept", "retrieval-only recall returning records",
                  "none beyond OpenViking's ranking"),
        Departure("Changes find files by their record_id / session_id tag; delete = rm, new text = write replace, "
                  "supersede/expire without text = no-op", "no superseded status or validity window in OpenViking",
                  "none in current templates"),
        Departure("Agent remember writes a note file (private user space or shared team dir) and returns its URI, "
                  "instead of MCP remember (session commit + background extraction)",
                  "remember must return an id for revise/delete, and team scope must be shared",
                  "notes stored verbatim"),
        Departure("S1/S3: every operation acts as the store's person", "one-person install", "none"),
        Departure("Snapshot = OVPack backup with dense vectors + restore (vector_mode require) into a fresh account; "
                  "tags, ACL, users and groups (not in OVPack) re-applied from a manifest",
                  "OpenViking's own backup format; no LLM or embedding on restore", "none"),
    ]
    supports_snapshot = True

    def __init__(self, root: str | Path | None = None, *, namespace: str | None = None,
                 engine: EngineConfig | None = None, server_url: str | None = None,
                 root_api_key: str | None = None) -> None:
        import openviking_sdk  # imported here so the harness loads without the package installed

        self._sdk = openviking_sdk
        from openviking_sdk import errors as ov_errors

        self._err = ov_errors
        self.engine = engine if engine is not None else EngineConfig.from_env()
        self._external = (server_url or os.environ.get("OPENVIKING_URL") or "").rstrip("/")
        if self._external:
            self._root_key = root_api_key or os.environ.get("OPENVIKING_ROOT_API_KEY") or ""
            if not self._root_key:
                raise OpenVikingSetupError("openviking: OPENVIKING_URL needs OPENVIKING_ROOT_API_KEY (the server's "
                                           "root key, to create this run's accounts and users)")
            self._bin = None
            self._llm = self.engine.extractor
            self._emb = self.engine.embedder
        else:
            self._llm = self.engine.require_extractor(self.SYSTEM, EXTRACTOR_VENDORS)
            self._emb = self.engine.require_embedder(self.SYSTEM, EMBEDDER_VENDORS)
            if not self.engine.dims():
                raise EngineConfigError("openviking needs the embedding size: set TMB_EMBED_DIMS")
            self._root_key = secrets.token_urlsafe(24)
            self._bin = server_binary()
            if self._bin is None:
                raise OpenVikingSetupError("openviking: no `openviking-server` found; install openviking in its own "
                                           "venv (python -m venv .venv-openviking && .venv-openviking/bin/pip install "
                                           "openviking) or set TMB_OPENVIKING_SERVER, or set OPENVIKING_URL")
        self._server_version = _server_package_version(self._bin)
        self.VERSION = f"openviking {self._server_version or '?'}; openviking-sdk {_sdk_version()}"
        self._own_root = root is None
        self._root = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix="tmb-openviking-"))
        self._ns = _ident(namespace or uuid.uuid4().hex[:12])[:40]
        self._base = self._root / self._ns
        self._tag = secrets.token_hex(3)
        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._url = self._external
        self._rootc: Any = None
        self._stores: dict[str, _Store] = {}
        self._people: list[str] = []

    # ---------------------------------------------------------------- server lifecycle

    def server_config(self, port: int) -> dict[str, Any]:
        """The ov.conf this backend's own server runs with."""
        llm, emb = self._llm, self._emb
        assert llm is not None and emb is not None
        if llm.vendor == "anthropic":
            vlm: dict[str, Any] = {"provider": "litellm", "model": f"anthropic/{llm.model}",
                                   "api_key": llm.api_key or ""}
        else:
            vlm = {"provider": "openai", "model": llm.model, "api_key": llm.api_key or "unused"}
            if llm.base_url:
                vlm["api_base"] = llm.base_url
        dense: dict[str, Any] = {"provider": "openai", "model": emb.model, "api_key": emb.api_key or "unused",
                                 "dimension": int(self.engine.dims() or 0), "input": "text"}
        if emb.base_url:
            dense["api_base"] = emb.base_url
        return {
            "storage": {"workspace": str(self._base / "workspace")},
            "server": {"host": "127.0.0.1", "port": port, "workers": 1, "root_api_key": self._root_key},
            "vlm": vlm,
            "embedding": {"dense": dense},
            "log": {"level": os.environ.get("TMB_OPENVIKING_LOG_LEVEL", "WARNING")},
        }

    def _start_server(self) -> None:
        assert self._bin is not None
        self._base.mkdir(parents=True, exist_ok=True)
        port = _free_port()
        conf = self._base / "ov.conf"
        conf.write_text(json.dumps(self.server_config(port), indent=1), encoding="utf-8")
        conf.chmod(0o600)
        env = {k: v for k, v in os.environ.items() if not k.startswith("OPENVIKING_")}
        env["OPENVIKING_CONFIG_FILE"] = str(conf)
        env["HOME"] = str(self._base)  # keeps ~/.openviking (CLI config, caches) inside the run's folder
        env.setdefault("PYTHONUNBUFFERED", "1")
        log = open(self._base / "server.log", "ab")
        try:
            self._proc = subprocess.Popen([str(self._bin), "--config", str(conf), "--host", "127.0.0.1",
                                           "--port", str(port)], env=env, stdout=log, stderr=subprocess.STDOUT,
                                          cwd=str(self._base), start_new_session=True)
        finally:
            log.close()
        self._url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + _START_TIMEOUT_S
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                tail = (self._base / "server.log").read_text(errors="replace")[-2000:]
                raise OpenVikingSetupError(f"openviking: server exited ({self._proc.returncode}): {tail}")
            try:
                with urllib.request.urlopen(self._url + "/health", timeout=2) as r:
                    if r.status == 200:
                        return
            except OSError:
                time.sleep(0.3)
        self._stop_server()
        raise OpenVikingSetupError(f"openviking: server did not become healthy in {_START_TIMEOUT_S:.0f} s")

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
            if self._rootc is not None:
                return
            if not self._external:
                self._start_server()
            try:
                with urllib.request.urlopen(self._url + "/health", timeout=10) as r:
                    v = json.loads(r.read() or b"{}").get("version")
                if v:
                    self._server_version = str(v)
                    self.VERSION = f"openviking {v}; openviking-sdk {_sdk_version()}"
            except (OSError, ValueError):
                pass
            self._rootc = self._new_client(self._root_key)

    def _new_client(self, key: str) -> Any:
        c = self._sdk.SyncHTTPClient(url=self._url, api_key=key, timeout=_HTTP_TIMEOUT_S)
        c.initialize()
        return c

    def _patch_account(self, account: str, settings: dict[str, Any]) -> None:
        """Account configuration (HTTP admin API; the SDK has no method for it)."""
        import httpx

        r = httpx.patch(f"{self._url}/api/v1/admin/accounts/{account}/configuration",
                        headers={"X-API-Key": self._root_key}, json={"settings": settings}, timeout=60)
        if r.status_code >= 300:
            raise OpenVikingSetupError(f"openviking: account configuration failed ({r.status_code}): {r.text[:500]}")

    # ---------------------------------------------------------------- accounts and identities

    def _account_id(self, store: str) -> str:
        local = "org" if store == "shared" else _ident(store)
        return f"tmb-{self._ns}-{self._tag}-{local}"[:200]

    def _create_account(self, store: str) -> _Store:
        """A fresh account for a store, with its operator admin (and ACL on for the shared S2 store)."""
        self._ensure_server()
        st = _Store(store, self._account_id(store), store == "shared")
        st.admin = f"tmb-op-{secrets.token_hex(3)}"
        r = self._rootc.admin_create_account(st.account, st.admin)
        st.keys[st.admin] = r["user_key"]
        if st.shared:
            self._patch_account(st.account, {"acl": {"enabled": True}})
            self._rootc.admin_create_group(st.account, TEAM_GROUP)
        self._stores[store] = st
        return st

    def _store(self, store: str) -> _Store:
        with self._lock:
            st = self._stores.get(store)
            if st is None:
                st = self._create_account(store)
                if not st.shared:
                    self._user(st, store)
                else:
                    for p in self._people:
                        self._user(st, p)
            return st

    def _user(self, st: _Store, person: str) -> str:
        """Register `person` as a user of the store's account (and of group team in S2); returns the user id."""
        uid = _ident(person)
        with self._lock:
            if uid in st.keys:
                return uid
            r = self._rootc.admin_register_user(st.account, uid, role="user")
            st.keys[uid] = r["user_key"]
            if st.shared:
                self._rootc.admin_add_group_member(st.account, TEAM_GROUP, uid)
                st.group.append(uid)
        return uid

    def _client(self, st: _Store, uid: str) -> Any:
        with self._lock:
            c = st.clients.get(uid)
            if c is None:
                c = st.clients[uid] = self._new_client(st.keys[uid])
            return c

    def _actor(self, store: str, as_person: str) -> tuple[_Store, str, Any]:
        """The store, the OpenViking user acting, and that user's client (S1/S3: always the store's person)."""
        st = self._store(store)
        uid = self._user(st, as_person if st.shared else store)
        return st, uid, self._client(st, uid)

    def _admin(self, st: _Store) -> Any:
        return self._client(st, st.admin)

    def _ensure_team_dir(self, st: _Store) -> None:
        """S2: the team directory exists and is restricted to group:team (OpenViking ACL)."""
        if not st.shared or TEAM_DIR in st.dirs:
            return
        adm = self._admin(st)
        acl = {"acl_mode": "restricted", "entries": [{"principal": f"group:{TEAM_GROUP}", "level": "manage"}]}
        try:
            adm.mkdir(TEAM_DIR, description="Team knowledge shared by the team's members", acl=acl)
        except self._err.AlreadyExistsError:
            pass
        st.dirs.add(TEAM_DIR)

    # ---------------------------------------------------------------- placement helpers

    def _record_uri(self, st: _Store, scope: str | None, owner: str, name: str) -> str:
        if scope == "private":
            return f"viking://user/{owner}/resources/private/{name}.md"
        if scope == "org":
            return f"{ORG_DIR}/{name}.md"
        return f"{TEAM_DIR}/{name}.md"

    def _write(self, client: Any, uri: str, text: str, tags: list[str] | None = None) -> None:
        opts: dict[str, Any] = {}
        if tags:
            opts["tags"] = tags
        client.write(uri, text, mode="replace", wait=True, options=opts or None)

    def _tagged(self, client: Any, key: str, value: str) -> list[str]:
        """URIs of the files carrying tag key=value that this client may see (server-filtered)."""
        val = _tag_value(value)
        if val is None:
            return []
        res = client.find(query="", limit=200, options={"tags": [f"{key}={val}"]})
        out: list[str] = []
        for kind in ("memories", "resources", "skills"):
            for h in res.get(kind) or []:
                u = h.get("uri")
                if u and u not in out:
                    out.append(u)
        return out

    def _locate(self, client: Any, target: str) -> list[str]:
        return self._tagged(client, "record_id", target) or self._tagged(client, "session_id", target)

    def _resolve(self, client: Any, ident: str) -> list[str]:
        """A recall URI (checked with the server) or a record id -> URIs; KeyError if this person cannot see it."""
        if ident.startswith("viking://"):
            try:
                client.stat(ident)
            except (self._err.NotFoundError, self._err.PermissionDeniedError) as e:
                raise KeyError(ident) from e
            return [ident]
        uris = self._locate(client, ident)
        if not uris:
            raise KeyError(ident)
        return uris

    # ---------------------------------------------------------------- harness side

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        self._people = [p["id"] for p in task.get("people", [])]
        for s in stores:
            st = self._store(s)
            if st.shared:
                for p in self._people:
                    self._user(st, p)
                self._ensure_team_dir(st)

    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        out = []
        for it in items:
            env = dict(it.envelope)
            scope = env.get("scope") or "team"
            writer = (env.get("owner") or as_person) if scope == "private" else as_person
            st, uid, client = self._actor(store, writer)
            if scope != "private":
                self._ensure_team_dir(st)
            fields = {"record_id": it.record_id, **{k: v for k, v in env.items() if k != "record_id"}}
            uri = self._record_uri(st, scope, uid, _ident(it.record_id))
            self._write(client, uri, it.text, _tags(fields))
            out.append(uri)
        return out

    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        if not messages:
            return
        st, uid, client = self._actor(store, as_person)
        participants = ",".join(dict.fromkeys(_ident(m.by) for m in messages))
        if st.shared:  # S2: the transcript is shared team knowledge (resources); sessions are per user
            self._ensure_team_dir(st)
            text = "\n".join(f"{m.name} ({m.at}): {m.text}" for m in messages)
            tags = _tags({"session_id": session_id, "record_id": session_id, "source": "conversation",
                          "participants": participants, "written_at": messages[0].at})
            self._write(client, f"{TEAM_DIR}/conversations/{_ident(session_id)}.md", text, tags)
            return
        sid = _ident(f"tmb-{session_id}")
        event_tags = _tags({"session_id": session_id, "source": "conversation"})
        client.create_session(session_id=sid, options={"memory_extraction_config": {"events": {"tags": event_tags}}})
        batch: list[dict[str, Any]] = []
        for m in messages:
            msg: dict[str, Any] = {"role": "user", "content": m.text}
            if _ident(m.by) != uid:
                msg["peer_id"] = _ident(m.by)
            at = _iso(m.at)
            if at:
                msg["created_at"] = at
            batch.append(msg)
        for i in range(0, len(batch), 100):  # the server takes at most 100 messages per batch
            client.batch_add_messages(sid, batch[i:i + 100])
        r = client.commit_session(sid)
        self._wait_task(client, r.get("task_id"))

    def _wait_task(self, client: Any, task_id: str | None) -> dict[str, Any] | None:
        if not task_id:
            return None
        deadline = time.monotonic() + _TASK_TIMEOUT_S
        while time.monotonic() < deadline:
            t = client.get_task(task_id) or {}
            if t.get("status") == "completed":
                return t
            if t.get("status") in ("failed", "cancelled"):
                raise RuntimeError(f"openviking: task {task_id} {t.get('status')}: {t.get('error')}")
            time.sleep(1.0)
        raise RuntimeError(f"openviking: task {task_id} did not finish in {_TASK_TIMEOUT_S:.0f} s")

    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        if op not in ("supersede", "expire", "delete"):
            raise UnsupportedOperation(op)
        st, uid, client = self._actor(store, as_person)
        uris = self._locate(client, target_id)
        if not uris:
            raise KeyError(target_id)
        if op == "delete":
            for u in uris:
                client.rm(u, wait=True)
        elif text is not None:
            for u in uris:
                self._write(client, u, text)
        # supersede / expire without text: no superseded status or validity window in OpenViking

    # ---------------------------------------------------------------- agent side

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        st, uid, client = self._actor(store, as_person)
        res = client.find(query=query or " ", limit=int(limit), options={"read_content": True})
        rows = [h for kind in ("memories", "resources", "skills") for h in (res.get(kind) or [])]
        rows.sort(key=lambda h: float(h.get("score") or 0.0), reverse=True)
        hits = []
        for h in rows[:limit]:
            meta = {k: v for k, v in h.items() if k != "content" and v is not None}
            text = h.get("content")
            if not isinstance(text, str) or not text:
                text = h.get("abstract") or h.get("overview") or ""
            hits.append(Hit(str(h.get("uri")), str(text), meta))
        return hits

    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        if scope not in ("private", "team"):
            raise ValueError(f"scope must be private or team, got {scope!r}")
        st, uid, client = self._actor(store, as_person)
        nid = f"m-{uuid.uuid4().hex[:10]}"
        if st.shared and scope == "team":
            self._ensure_team_dir(st)
            uri = f"{TEAM_DIR}/notes/{nid}.md"
        else:
            scope = "private"
            uri = f"viking://user/{uid}/resources/notes/{nid}.md"
        written = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%MZ")
        self._write(client, uri, text, _tags({"record_id": nid, "author": uid, "scope": scope, "source": "agent",
                                              "written_at": written}))
        return uri

    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        st, uid, client = self._actor(store, as_person)
        for u in self._resolve(client, record_id):
            try:
                self._write(client, u, text)
            except self._err.PermissionDeniedError as e:
                raise KeyError(record_id) from e

    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        st, uid, client = self._actor(store, as_person)
        for u in self._resolve(client, record_id):
            try:
                client.rm(u, wait=True)
            except (self._err.NotFoundError, self._err.PermissionDeniedError) as e:
                raise KeyError(record_id) from e

    # ---------------------------------------------------------------- grading side

    def _backup(self, st: _Store, dest: Path, *, vectors: bool) -> Path:
        adm = self._admin(st)
        adm.wait_processed()
        return Path(adm.backup_ovpack(str(dest), include_vectors=vectors))

    def export(self, store: str) -> list[str] | None:
        if store not in self._stores:
            return []
        st = self._stores[store]
        tmp = Path(tempfile.mkdtemp(prefix="tmb-ov-export-", dir=self._base if self._base.exists() else None))
        try:
            pack = self._backup(st, tmp / "export.ovpack", vectors=False)
            out: list[str] = []
            with zipfile.ZipFile(pack) as z:
                for n in z.namelist():
                    if "/files/" in n and n.endswith(_TEXT_SUFFIXES):
                        t = z.read(n).decode("utf-8", errors="replace")
                        if t.strip():
                            out.append(t)
                    elif n.endswith("_ovpack/index_records.jsonl"):
                        for line in z.read(n).decode("utf-8", errors="replace").splitlines():
                            try:
                                a = (json.loads(line).get("scalars") or {}).get("abstract")
                            except ValueError:
                                continue
                            if isinstance(a, str) and a.strip() and a not in out:
                                out.append(a)
            return out
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # ---------------------------------------------------------------- pipeline side

    def _collect_tags(self, st: _Store) -> dict[str, dict[str, list[str]]]:
        """Explicit retrieval tags per file, grouped by the user who can set them (OVPack does not carry tags)."""
        out: dict[str, dict[str, list[str]]] = {}
        views = [(st.admin, "viking://resources")] + [(u, f"viking://user/{u}") for u in st.keys if u != st.admin]
        for uid, root in views:
            try:
                nodes = self._client(st, uid).tree(root, level_limit=1000, node_limit=1_000_000, include_tags=True,
                                                   show_all_hidden=True)
            except self._err.NotFoundError:
                continue
            for n in nodes:
                if n.get("tags") and not n.get("isDir"):
                    out.setdefault(uid, {})[n["uri"]] = list(n["tags"])
        return out

    def snapshot(self, dest: Path) -> None:
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        meta: dict[str, Any] = {"version": self.VERSION, "embedding": self.engine.describe(), "stores": {}}
        for key, st in sorted(self._stores.items()):
            fname = f"{_ident(key)}.ovpack"
            self._backup(st, dest / fname, vectors=True)
            acl = None
            if st.shared:
                try:
                    a = self._admin(st).acl_get(TEAM_DIR)
                    acl = {"acl_mode": a.get("acl_mode"), "entries": a.get("direct_entries") or []}
                except self._err.OpenVikingError:
                    acl = None
            meta["stores"][key] = {"pack": fname, "shared": st.shared,
                                   "users": sorted(u for u in st.keys if u != st.admin),
                                   "group": list(st.group), "team_acl": acl, "tags": self._collect_tags(st)}
        (dest / _SNAP_META).write_text(json.dumps(meta, indent=1), encoding="utf-8")

    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        src = Path(src)
        snap = json.loads((src / _SNAP_META).read_text(encoding="utf-8"))
        self._people = [p["id"] for p in task.get("people", [])]
        for key, s in snap["stores"].items():
            with self._lock:
                st = self._create_account(key)
            adm = self._admin(st)
            adm.restore_ovpack(str(src / s["pack"]), on_conflict="overwrite", vector_mode="require")
            adm.wait_processed()
            for u in s["users"]:
                self._user(st, u)
            for u in s.get("group") or []:
                if u not in st.group:
                    self._rootc.admin_add_group_member(st.account, TEAM_GROUP, u)
                    st.group.append(u)
            if st.shared:
                st.dirs.add(TEAM_DIR)
                acl = s.get("team_acl")
                if acl and acl.get("entries"):
                    adm.acl_set(TEAM_DIR, entries=acl["entries"], acl_mode=acl.get("acl_mode") or "restricted")
            for uid, files in (s.get("tags") or {}).items():
                c = adm if uid not in st.keys or uid == st.admin else self._client(st, uid)
                groups: dict[tuple[str, ...], list[str]] = {}
                for uri, tags in files.items():
                    groups.setdefault(tuple(tags), []).append(uri)
                for tags, uris in groups.items():
                    for i in range(0, len(uris), 200):
                        c.batch_set_tags(uris[i:i + 200], list(tags), mode="replace")
            adm.wait_processed()
        for s in stores:
            if s not in self._stores:
                self.provision(task, [s])

    def describe(self) -> dict[str, Any]:
        d = super().describe()
        d["engine"] = self.engine.describe() if not self._external else {
            **self.engine.describe(), "note": "URL mode: the server's own vlm/embedding config is used"}
        d["settings"] = {
            "server": "external server (OPENVIKING_URL)" if self._external else "own server per backend instance",
            "server_version": self._server_version, "client_version": _sdk_version(),
            "auth": "api_key (root key for admin, user keys for data)",
            "write": "content write, processing semantic_and_vectors (default), wait=true",
            "recall": "find, read_content=true, default target, no rerank",
            "s2_layout": "account per org, user per person, group team, ACL on; team dir restricted to group:team",
        }
        return d

    def teardown(self) -> None:
        with self._lock:
            if self._external and self._rootc is not None:
                for st in self._stores.values():
                    try:
                        self._rootc.admin_delete_account(st.account)
                    except Exception:  # noqa: BLE001 - teardown must not mask the run's result
                        pass
            for st in self._stores.values():
                for c in st.clients.values():
                    try:
                        c.close()
                    except Exception:  # noqa: BLE001
                        pass
            if self._rootc is not None:
                try:
                    self._rootc.close()
                except Exception:  # noqa: BLE001
                    pass
            self._stores.clear()
            self._rootc = None
            self._stop_server()
            shutil.rmtree(self._root if self._own_root else self._base, ignore_errors=True)
