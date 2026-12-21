"""
SYSTEM: loom   PACKAGE: ClickHouse/loom (self-hosted HTTP server, Apache-2.0; pinned release v1.4.2,
  main commit f04a57ff2184)   SETUPS: S1, S2, S3
SETTINGS SOURCE: ClickHouse Loom docs (https://github.com/ClickHouse/loom/tree/main/docs):
  reference/http-api.md (POST /v1/<operation>, GET /v1/health),
  reference/operations/memory.md (memory.set, memory.search with default search_mode=rrf and bodies=full,
  memory.set_from_messages, memory.update, memory.delete, memory.list, memory.clear),
  use-cases/team-namespaces.md and architecture/security.md (per-namespace RBAC enforced by JWT bearer tokens),
  guides/tokens-and-grants.md (POST /v1/admin/token.mint with per-namespace ns_roles).
  Server defaults are kept for everything not named below.
LAYOUT: strict per-run namespace isolation under prefix `tmb-<run_ns>-`.
  S1/S3: one namespace per store (`tmb-<run_ns>-<store>`).
  S2: one shared Loom server; namespaces `tmb-<run_ns>-private-<person>`, `tmb-<run_ns>-team`, and
  `tmb-<run_ns>-org`. In S2, `provision()` uses `LOOM_ADMIN_TOKEN` (an `org_admin` JWT) to mint one delegated
  service-account JWT per person via `POST /v1/admin/token.mint` with `ns_roles` granting `writer` only on that
  person's private namespace plus the team and org namespaces. Every call for `as_person` uses that person's own
  token so the Loom server enforces per-user private/team read-write ACLs natively (HTTP 403 on unauthorized
  namespaces).
DEPARTURES:
  1. Connects to a running ClickHouse Loom HTTP server at `LOOM_URL` (or `LOOM_BASE_URL`, default
     `http://127.0.0.1:8080`) with unique per-run namespaces and bulk-clears every written `(namespace, agent)` scope
     in `teardown()`. Expected effect: none on retrieval or extraction.
  2. In S2, `provision()` requires `LOOM_ADMIN_TOKEN` and mints per-person scoped JWTs via
     `POST /v1/admin/token.mint`. Any generated run metadata or token manifest under `root` is written with `0o600`
     permissions and removed in `teardown()`. Expected effect: real server-enforced per-user ACLs (`s2_enforced_by="system"`).
  3. Extractor LLM and embeddings are configured on the Loom server (`LOOM_LLM_*` / `LOOM_EMBEDDING_*`). When
     `TMB_EXTRACTOR` or `TMB_EMBEDDER` are set in the environment, `describe()` records them and notes that the
     external Loom server must run the same models for Gates 1 to 5 parity. Expected effect: as for every external
     HTTP server adapter.
  4. Structured records map `Envelope` fields to Loom's native fields (`valid_at`, `valid_to`, `pinned` for
     `standing`, `source_class="external"` for `trust="external"`, `files` parsed from `file_anchors`, and `tags`
     for remaining metadata). Raw records (`variant == "raw"`) send only `value = item.text` and
     `valid_at = written_at`, with no hidden envelope tags or flags. Expected effect: preserves structured vs raw parity.
  5. S2 recall calls `POST /v1/memory.search` (`search_mode="rrf"`, `bodies="full"`) across the caller's readable
     namespaces (`private`, `team`, `org`) with the caller's own scoped JWT and merges hits by Loom's `rank_score`
     before slicing to `limit`, returning only fields produced by Loom. Expected effect: small; scores come from one
     scorer and respect server ACLs.
  6. `ingest_session` uses Loom's native conversation extraction endpoint `POST /v1/memory.set_from_messages`
     (`defer=False`). Expected effect: none.
  7. `apply_change` maps `delete` to `POST /v1/memory.delete`, `supersede`/`expire` with replacement text to
     `POST /v1/memory.update`, and `supersede`/`expire` without text to `POST /v1/memory.delete` (tombstone).
     Expected effect: superseded or expired records without replacement text are retired from default recall.
  8. `supports_snapshot = False`: ClickHouse Loom does not expose a whole-store HTTP snapshot/restore endpoint that
     preserves vectors without re-embedding. Expected effect: base-corpus ingestion runs per task.
UNSUPPORTED: `snapshot` and `restore` raise `UnsupportedOperation`.
MAINTAINER REVIEW: opened PR on Vibernt/TeamMemBench (issue #3).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
from typing import Any, Callable
import uuid

import httpx

from teammembench.v2.backend import Departure, Hit, Item, MemoryBackendV2, Message, UnsupportedOperation
from teammembench.v2.contract import RECALL_LIMIT_DEFAULT
from teammembench.v2.engine import EngineConfig

PINNED_RELEASE = "v1.4.2"
PINNED_COMMIT = "f04a57ff2184"
DEFAULT_LOOM_URL = "http://127.0.0.1:8080"
DEFAULT_LOOM_ORG = "teammembench"
DEFAULT_SEARCH_MODE = "rrf"
DEFAULT_TIMEOUT_S = 60.0
DEFAULT_TOKEN_TTL_S = 7200

_IDENT_RE = re.compile(r"[^a-z0-9-]+")
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ENVELOPE_TAG_FIELDS = (
    "record_id",
    "author",
    "author_role",
    "scope",
    "source",
    "approval",
    "trust",
    "project",
    "supersedes",
    "owner",
)


class LoomSetupError(RuntimeError):
    """Raised when the Loom server URL or required S2 admin credentials are missing or invalid."""


def _ident(raw: str) -> str:
    cleaned = _IDENT_RE.sub("-", str(raw).strip().lower()).strip("-")
    return cleaned or "x"


def _norm_dt(value: Any) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if _DATE_ONLY_RE.match(text):
        return f"{text}T00:00:00Z"
    return text


def _parse_file_anchors(raw: Any) -> list[str]:
    if not raw:
        return []
    parts = raw if isinstance(raw, (list, tuple)) else re.split(r"[,;\s]+", str(raw))
    files: list[str] = []
    seen: set[str] = set()
    for part in parts:
        token = str(part).strip()
        if not token:
            continue
        path = token.split("@", 1)[0].strip()
        if path and path not in seen:
            seen.add(path)
            files.append(path)
    return files


def _envelope_tags(env: dict[str, Any]) -> list[str]:
    tags: list[str] = []
    for key in _ENVELOPE_TAG_FIELDS:
        val = env.get(key)
        if val is None:
            continue
        sval = str(val).strip()
        if not sval or sval.lower() == "none":
            continue
        tags.append(f"{key}:{sval.lower()}")
    if env.get("standing"):
        tags.append("standing:true")
    return tags


def _write_private_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True)
    finally:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _extract_error_detail(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            detail = data.get("detail")
            if isinstance(detail, dict):
                return str(detail.get("message") or detail.get("code") or detail)
            if detail:
                return str(detail)
            return str(data)
    except Exception:  # noqa: BLE001
        pass
    return resp.text[:300]


class LoomBackend(MemoryBackendV2):
    """ClickHouse Loom v2 adapter over the self-hosted HTTP API (`POST /v1/<operation>`)."""

    SYSTEM = "loom"
    PACKAGE = "ClickHouse/loom (Apache-2.0, self-hosted HTTP server)"
    VERSION = f"{PINNED_RELEASE} ({PINNED_COMMIT})"
    supports_snapshot = False
    departures = [
        Departure(
            "Connects to an external ClickHouse Loom HTTP server at LOOM_URL with per-run namespace isolation "
            "(tmb-<run_ns>-*) and clears written scopes in teardown()",
            "Loom runs as a standalone self-hosted HTTP server backed by ClickHouse",
            "None on retrieval or extraction; each run starts with empty isolated namespaces",
        ),
        Departure(
            "S2 requires LOOM_ADMIN_TOKEN (org_admin JWT) and mints one delegated JWT per person via "
            "POST /v1/admin/token.mint with ns_roles restricted to that person's private namespace plus team and org",
            "Loom enforces per-namespace RBAC natively on bearer JWTs",
            "Real server-enforced per-user ACLs in S2 (s2_enforced_by='system')",
        ),
        Departure(
            "Extractor LLM and embeddings are configured on the Loom server; TMB_EXTRACTOR and TMB_EMBEDDER are "
            "recorded in describe() for auditability",
            "Loom reads model provider settings from server configuration rather than per-request overrides",
            "Operator must configure the Loom server with the shared benchmark engine models for Gates 1 to 5 parity",
        ),
        Departure(
            "Structured records map Envelope fields to Loom native fields (valid_at, valid_to, pinned, source_class, "
            "files, tags); raw records send only value and valid_at",
            "Preserve strict structured vs raw envelope parity without enriching raw records",
            "None",
        ),
        Departure(
            "S2 recall queries each readable namespace (private, team, org) with the caller's scoped JWT and merges "
            "hits by Loom's rank_score",
            "Scoped searches address one namespace per call when namespace_scope='this'",
            "Small; all scores come from one scorer and respect server ACLs",
        ),
        Departure(
            "ingest_session calls POST /v1/memory.set_from_messages (defer=False)",
            "Use Loom's native conversation extraction path",
            "None",
        ),
        Departure(
            "apply_change maps supersede/expire without replacement text to POST /v1/memory.delete (tombstone)",
            "Tombstoning retires expired or superseded rows from default recall",
            "Retired rows no longer surface in default memory.search",
        ),
        Departure(
            "supports_snapshot = False",
            "Loom does not expose a whole-store HTTP vector snapshot/restore endpoint that skips re-embedding",
            "Base-corpus ingestion runs per task instead of restoring from snapshot",
        ),
    ]

    def __init__(
        self,
        root: str | Path | None = None,
        *,
        namespace: str | None = None,
        base_url: str | None = None,
        admin_token: str | None = None,
        api_token: str | None = None,
        org: str | None = None,
        search_mode: str = DEFAULT_SEARCH_MODE,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        allow_unpinned: bool | None = None,
        engine: EngineConfig | None = None,
        client_factory: Callable[[str, dict[str, str], float], httpx.Client] | None = None,
    ) -> None:
        self._base_url = (
            base_url
            or os.environ.get("LOOM_URL")
            or os.environ.get("LOOM_BASE_URL")
            or DEFAULT_LOOM_URL
        ).rstrip("/")
        self._admin_token = (
            admin_token if admin_token is not None else os.environ.get("LOOM_ADMIN_TOKEN", "")
        ).strip()
        self._api_token = (
            api_token if api_token is not None else os.environ.get("LOOM_API_TOKEN", "")
        ).strip()
        self._org = (org or os.environ.get("LOOM_ORG") or DEFAULT_LOOM_ORG).strip() or DEFAULT_LOOM_ORG
        self._search_mode = search_mode
        self._timeout_s = timeout_s
        self._engine = engine if engine is not None else self._read_engine_env()
        self._client_factory = client_factory

        if allow_unpinned is None:
            self._allow_unpinned = os.environ.get("LOOM_ALLOW_UNPINNED", "").strip().lower() in ("1", "true", "yes")
        else:
            self._allow_unpinned = bool(allow_unpinned)
        self._unpinned_server_version = ""

        self._own_root = root is None
        self._root = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix="tmb-loom-"))
        if namespace and str(namespace).strip():
            ns_clean = _ident(namespace)
            self._run_ns = ns_clean if ns_clean.startswith("tmb-") else f"tmb-{ns_clean}"
        else:
            self._run_ns = f"tmb-{uuid.uuid4().hex[:10]}"
        self._base = self._root / self._run_ns
        self._setup = "S1"
        self._variant = "structured"
        self._server_version = ""

        self._lock = threading.RLock()
        self._admin_client: httpx.Client | None = None
        self._default_client: httpx.Client | None = None
        self._person_clients: dict[str, httpx.Client] = {}
        self._person_tokens: dict[str, str] = {}
        self._store_namespaces: dict[str, list[str]] = {}
        self._record_ns: dict[tuple[str, str], str] = {}
        self._written_scopes: set[tuple[str, str]] = set()
        self._all_namespaces: set[str] = set()
        self._provisioned = False

    @staticmethod
    def _read_engine_env() -> EngineConfig | None:
        if not os.environ.get("TMB_EXTRACTOR") and not os.environ.get("TMB_EMBEDDER"):
            return None
        try:
            return EngineConfig.from_env()
        except Exception:  # noqa: BLE001
            return None

    def _headers(self, token: str = "") -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _make_client(self, token: str = "") -> httpx.Client:
        headers = self._headers(token)
        if self._client_factory is not None:
            return self._client_factory(self._base_url, headers, self._timeout_s)
        return httpx.Client(base_url=self._base_url, headers=headers, timeout=self._timeout_s)

    def _store_ns(self, store: str) -> str:
        return f"{self._run_ns}-{_ident(store)}"

    def _private_ns(self, person: str) -> str:
        return f"{self._run_ns}-private-{_ident(person)}"

    def _team_ns(self) -> str:
        return f"{self._run_ns}-team"

    def _org_ns(self) -> str:
        return f"{self._run_ns}-org"

    def _post(self, client: httpx.Client, path: str, body: dict[str, Any]) -> dict[str, Any]:
        resp = client.post(path, json=body)
        if resp.status_code == 403:
            raise PermissionError(f"Loom denied {path}: {_extract_error_detail(resp)}")
        if resp.status_code == 401:
            raise PermissionError(f"Loom authentication failed on {path}: {_extract_error_detail(resp)}")
        if resp.status_code >= 400:
            raise RuntimeError(f"Loom {path} failed ({resp.status_code}): {_extract_error_detail(resp)}")
        data = resp.json() if resp.content else {}
        return data if isinstance(data, dict) else {}

    def _check_health(self, client: httpx.Client) -> None:
        resp = client.get("/v1/health")
        if resp.status_code >= 400:
            raise LoomSetupError(
                f"ClickHouse Loom health check failed at {self._base_url}/v1/health "
                f"({resp.status_code}): {_extract_error_detail(resp)}"
            )
        payload = resp.json() if resp.content else {}
        server_version = str(payload.get("version") or "").strip() if isinstance(payload, dict) else ""
        expected = PINNED_RELEASE.lstrip("v")
        actual = server_version.lstrip("v")
        if actual != expected:
            if not self._allow_unpinned:
                raise LoomSetupError(
                    f"ClickHouse Loom server at {self._base_url} reported version {server_version or '<missing>'!r}, "
                    f"expected pinned release {PINNED_RELEASE!r} "
                    "(set LOOM_ALLOW_UNPINNED=1 to allow unpinned/dev servers)."
                )
            self._unpinned_server_version = server_version or "unknown"
        else:
            self._unpinned_server_version = ""
        if server_version:
            self._server_version = server_version
            self.VERSION = f"{self._server_version} (pinned {PINNED_RELEASE}/{PINNED_COMMIT})"

    def _mint_person_token(self, person: str, ns_roles: dict[str, str]) -> str:
        if self._admin_client is None:
            raise LoomSetupError("LOOM_ADMIN_TOKEN is required to mint scoped per-person JWTs")
        mint_name = f"{self._run_ns}-{_ident(person)}"[:64]
        data = self._post(
            self._admin_client,
            "/v1/admin/token.mint",
            {
                "name": mint_name,
                "org": self._org,
                "ns_roles": ns_roles,
                "ttl_seconds": DEFAULT_TOKEN_TTL_S,
            },
        )
        token = str(data.get("token") or "").strip()
        if not token:
            raise LoomSetupError(f"POST /v1/admin/token.mint returned no token for {person!r}")
        return token

    def _ensure_person_client(self, person: str) -> httpx.Client:
        if self._setup == "S2":
            if person not in self._person_clients:
                priv_ns = self._private_ns(person)
                team_ns = self._team_ns()
                org_ns = self._org_ns()
                self._all_namespaces.update((priv_ns, team_ns, org_ns))
                if "shared" in self._store_namespaces and priv_ns not in self._store_namespaces["shared"]:
                    self._store_namespaces["shared"].append(priv_ns)
                token = self._mint_person_token(
                    person,
                    {priv_ns: "writer", team_ns: "writer", org_ns: "writer"},
                )
                self._person_tokens[person] = token
                self._person_clients[person] = self._make_client(token)
            return self._person_clients[person]
        if self._default_client is None:
            raise LoomSetupError("LoomBackend.provision() must be called before operations")
        return self._default_client

    def _collect_people(self, task: dict[str, Any], stores: list[str]) -> list[str]:
        people: list[str] = []
        seen: set[str] = set()

        def _add(pid: Any) -> None:
            if not pid:
                return
            s = str(pid).strip()
            if s and s != "shared" and s not in seen:
                seen.add(s)
                people.append(s)

        for p in task.get("people") or []:
            _add(p.get("id") if isinstance(p, dict) else p)
        for a in task.get("agents") or []:
            if isinstance(a, dict):
                _add(a.get("person"))
        for c in task.get("checks") or []:
            if isinstance(c, dict):
                _add(c.get("as"))
        for s in stores:
            _add(s)
        return people

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        with self._lock:
            self._setup = str(task.get("setup") or "S1")
            self._variant = str(task.get("variant") or "structured")

            if self._setup == "S2" and not self._admin_token:
                raise LoomSetupError(
                    "ClickHouse Loom S2 requires LOOM_ADMIN_TOKEN (an org_admin JWT) so the server "
                    "mints per-person scoped tokens via POST /v1/admin/token.mint and enforces "
                    "per-namespace ACLs natively."
                )

            if self._admin_token and self._admin_client is None:
                self._admin_client = self._make_client(self._admin_token)
            if self._default_client is None:
                self._default_client = self._make_client(self._api_token or self._admin_token)

            health_client = self._admin_client or self._default_client
            if not self._provisioned:
                self._check_health(health_client)

            if self._setup == "S2":
                team_ns = self._team_ns()
                org_ns = self._org_ns()
                self._all_namespaces.update((team_ns, org_ns))
                shared_list = self._store_namespaces.setdefault("shared", [team_ns, org_ns])
                for p in self._collect_people(task, stores):
                    priv_ns = self._private_ns(p)
                    if priv_ns not in shared_list:
                        shared_list.append(priv_ns)
                    self._ensure_person_client(p)
                _write_private_json(
                    self._base / "run_state.json",
                    {
                        "base_url": self._base_url,
                        "org": self._org,
                        "run_ns": self._run_ns,
                        "setup": self._setup,
                        "namespaces": sorted(self._all_namespaces),
                        "subjects": sorted(self._person_tokens.keys()),
                    },
                )
            else:
                for store in stores:
                    ns = self._store_ns(store)
                    self._all_namespaces.add(ns)
                    self._store_namespaces[store] = [ns]

            self._provisioned = True

    def _target_namespace(self, store: str, scope: str, owner: str | None, as_person: str) -> tuple[str, str]:
        if self._setup != "S2":
            return self._store_ns(store), as_person
        sc = (scope or "private").strip().lower()
        if sc == "private":
            effective_owner = (owner or as_person).strip() or as_person
            return self._private_ns(effective_owner), effective_owner
        if sc == "org":
            return self._org_ns(), as_person
        return self._team_ns(), as_person

    def _is_shared_ns(self, ns: str) -> bool:
        return self._setup == "S2" and ns in (self._team_ns(), self._org_ns())

    def _ns_user_id(self, ns: str, person: str) -> str:
        return "-" if self._is_shared_ns(ns) else person

    def _readable_namespaces(self, store: str, as_person: str) -> list[str]:
        if self._setup != "S2":
            return [self._store_ns(store)]
        return [self._private_ns(as_person), self._team_ns(), self._org_ns()]

    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        ids: list[str] = []
        with self._lock:
            for item in items:
                env = dict(item.envelope or {})
                scope = str(env.get("scope") or "private")
                owner = env.get("owner")
                ns, caller = self._target_namespace(store, scope, str(owner) if owner else None, as_person)
                client = self._ensure_person_client(caller)

                body: dict[str, Any] = {
                    "org": self._org,
                    "namespace": ns,
                    "agent": caller,
                    "user_id": self._ns_user_id(ns, caller),
                    "memory_key": item.record_id,
                    "memory_type": "semantic",
                    "value": item.text,
                }
                if self._variant == "raw":
                    written_at = _norm_dt(env.get("written_at"))
                    if written_at:
                        body["valid_at"] = written_at
                else:
                    valid_at = _norm_dt(env.get("valid_from") or env.get("written_at"))
                    if valid_at:
                        body["valid_at"] = valid_at
                    valid_to = _norm_dt(env.get("valid_to"))
                    if valid_to:
                        body["valid_to"] = valid_to
                    if env.get("standing"):
                        body["pinned"] = True
                    if str(env.get("trust") or "").strip().lower() == "external":
                        body["source_class"] = "external"
                    files = _parse_file_anchors(env.get("file_anchors"))
                    if files:
                        body["files"] = files
                    tags = _envelope_tags(env)
                    if self._is_shared_ns(ns):
                        writer_tag = f"writer:{caller.lower()}"
                        if writer_tag not in tags:
                            tags.append(writer_tag)
                    if tags:
                        body["tags"] = tags

                self._post(client, "/v1/memory.set", body)
                self._record_ns[(store, item.record_id)] = ns
                self._written_scopes.add((ns, caller))
                ids.append(item.record_id)
        return ids

    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        if not messages:
            return
        with self._lock:
            ns = self._team_ns() if self._setup == "S2" else self._store_ns(store)
            client = self._ensure_person_client(as_person)
            wire_msgs: list[dict[str, Any]] = []
            obs_date = ""
            for msg in messages:
                entry: dict[str, Any] = {
                    "role": "user",
                    "name": msg.name or msg.by,
                    "content": msg.text,
                }
                ts = _norm_dt(msg.at)
                if ts:
                    entry["timestamp"] = ts
                    if not obs_date and len(ts) >= 10:
                        obs_date = ts[:10]
                wire_msgs.append(entry)

            body: dict[str, Any] = {
                "org": self._org,
                "namespace": ns,
                "agent": as_person,
                "user_id": self._ns_user_id(ns, as_person),
                "session_id": session_id,
                "messages": wire_msgs,
                "defer": False,
            }
            if obs_date:
                body["observation_date"] = obs_date

            self._post(client, "/v1/memory.set_from_messages", body)
            self._written_scopes.add((ns, as_person))

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        k = max(1, min(int(limit), RECALL_LIMIT_DEFAULT))
        with self._lock:
            client = self._ensure_person_client(as_person)
            namespaces = self._readable_namespaces(store, as_person)

        scored: list[tuple[float, str, Hit]] = []
        for ns in namespaces:
            data = self._post(
                client,
                "/v1/memory.search",
                {
                    "org": self._org,
                    "namespace": ns,
                    "agent": "*",
                    "query": query,
                    "top_k": k,
                    "namespace_scope": "this",
                    "search_mode": self._search_mode,
                    "bodies": "full",
                    "include_tags": False,
                },
            )
            results = data.get("results") or []
            for raw_hit in results:
                if not isinstance(raw_hit, dict):
                    continue
                text = str(raw_hit.get("content_excerpt") or raw_hit.get("value") or "")
                if not text:
                    continue
                hit_id = str(raw_hit.get("memory_key") or raw_hit.get("memory_id") or "")
                raw_score = raw_hit.get("rank_score")
                if raw_score is None:
                    raw_score = raw_hit.get("similarity")
                score = float(raw_score) if isinstance(raw_score, (int, float)) else 0.0
                meta: dict[str, Any] = {}
                for field in ("memory_type", "rank_score", "similarity", "valid_at", "temporal_anchor"):
                    val = raw_hit.get(field)
                    if val is not None and val != "":
                        meta[field] = val
                scored.append((score, hit_id, Hit(id=hit_id, text=text, metadata=meta)))

        if len(namespaces) > 1:
            scored.sort(key=lambda row: (-row[0], row[1]))
        return [row[2] for row in scored[:k]]

    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        with self._lock:
            ns, caller = self._target_namespace(store, scope, as_person, as_person)
            client = self._ensure_person_client(caller)
            memory_key = f"mem-{uuid.uuid4().hex[:12]}"
            self._post(
                client,
                "/v1/memory.set",
                {
                    "org": self._org,
                    "namespace": ns,
                    "agent": caller,
                    "user_id": self._ns_user_id(ns, caller),
                    "memory_key": memory_key,
                    "memory_type": "semantic",
                    "value": text,
                },
            )
            self._record_ns[(store, memory_key)] = ns
            self._written_scopes.add((ns, caller))
            return memory_key

    def _candidate_namespaces(self, store: str, record_id: str, as_person: str) -> list[str]:
        known = self._record_ns.get((store, record_id))
        if known:
            return [known]
        return self._readable_namespaces(store, as_person)

    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        with self._lock:
            client = self._ensure_person_client(as_person)
            candidates = self._candidate_namespaces(store, record_id, as_person)

        for ns in candidates:
            data = self._post(
                client,
                "/v1/memory.update",
                {
                    "org": self._org,
                    "namespace": ns,
                    "memory_key": record_id,
                    "value": text,
                },
            )
            if data.get("updated"):
                with self._lock:
                    self._record_ns[(store, record_id)] = ns
                    self._written_scopes.add((ns, as_person))
                return
        raise KeyError(record_id)

    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        with self._lock:
            client = self._ensure_person_client(as_person)
            candidates = self._candidate_namespaces(store, record_id, as_person)

        for ns in candidates:
            data = self._post(
                client,
                "/v1/memory.delete",
                {
                    "org": self._org,
                    "namespace": ns,
                    "agent": as_person,
                    "user_id": self._ns_user_id(ns, as_person),
                    "memory_key": record_id,
                },
            )
            if data.get("found") or data.get("tombstoned"):
                with self._lock:
                    self._record_ns.pop((store, record_id), None)
                return
        raise KeyError(record_id)

    def apply_change(
        self,
        store: str,
        op: str,
        target_id: str,
        *,
        as_person: str,
        text: str | None = None,
    ) -> None:
        if op == "delete":
            self.delete(store, target_id, as_person=as_person)
        elif op in ("supersede", "expire"):
            if text is not None:
                self.revise(store, target_id, text, as_person=as_person)
            else:
                self.delete(store, target_id, as_person=as_person)
        else:
            raise UnsupportedOperation(op)

    def export(self, store: str) -> list[str] | None:
        with self._lock:
            client = self._admin_client or self._default_client
            if client is None:
                return []
            namespaces = list(self._store_namespaces.get(store) or [self._store_ns(store)])

        texts: list[str] = []
        page_size = 200
        for ns in namespaces:
            offset = 0
            while True:
                data = self._post(
                    client,
                    "/v1/memory.list",
                    {
                        "org": self._org,
                        "namespace": ns,
                        "agent": "*",
                        "limit": page_size,
                        "offset": offset,
                        "preview_chars": 32768,
                        "include_tombstoned": False,
                    },
                )
                entries = data.get("entries") or []
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    val = entry.get("value")
                    if val is not None:
                        texts.append(val if isinstance(val, str) else json.dumps(val, ensure_ascii=False))
                if not data.get("truncated"):
                    break
                rows_read = int(data.get("rows_read") or len(entries))
                if rows_read <= 0:
                    break
                offset += rows_read
        return texts

    def describe(self) -> dict[str, Any]:
        d = super().describe()
        d["pinned_release"] = PINNED_RELEASE
        d["pinned_commit"] = PINNED_COMMIT
        d["supports_snapshot"] = self.supports_snapshot
        if self._engine is not None:
            d["engine"] = {
                **self._engine.describe(),
                "note": "external Loom server uses its own LOOM_LLM_* and LOOM_EMBEDDING_* configuration",
            }
        else:
            d["engine"] = {
                "extractor": None,
                "embedder": "server configured",
                "note": "external Loom server uses its own LOOM_LLM_* and LOOM_EMBEDDING_* configuration",
            }
        if self._unpinned_server_version:
            d["departures"] = [
                *d["departures"],
                Departure(
                    f"LOOM_ALLOW_UNPINNED=1 allowed server version {self._unpinned_server_version} "
                    f"(pinned release is {PINNED_RELEASE})",
                    "Operator opted in to an unpinned or local development ClickHouse Loom server",
                    "Results may differ from the pinned release baseline (Gate 1)",
                ).__dict__,
            ]
        d["settings"] = {
            "server": "external HTTP server (LOOM_URL)",
            "server_version": self._server_version or PINNED_RELEASE,
            "pinned_release": PINNED_RELEASE,
            "pinned_commit": PINNED_COMMIT,
            "org": self._org,
            "search_mode": self._search_mode,
            "bodies": "full",
            "s2_auth": "per-person delegated JWT via POST /v1/admin/token.mint (ns_roles)",
            "s2_enforced_by": "system",
        }
        return d

    def teardown(self) -> None:
        with self._lock:
            cleanup_client = self._admin_client or self._default_client
            if cleanup_client is not None:
                for ns, agent in sorted(self._written_scopes):
                    try:
                        cleanup_client.post(
                            "/v1/memory.clear",
                            json={
                                "org": self._org,
                                "namespace": ns,
                                "agent": agent,
                                "confirm_subject": agent,
                            },
                        )
                    except Exception:  # noqa: BLE001 - teardown must not mask the run's result
                        pass
            for client in self._person_clients.values():
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass
            for client in (self._default_client, self._admin_client):
                if client is not None:
                    try:
                        client.close()
                    except Exception:  # noqa: BLE001
                        pass
            self._person_clients.clear()
            self._person_tokens.clear()
            self._default_client = None
            self._admin_client = None
            self._store_namespaces.clear()
            self._record_ns.clear()
            self._written_scopes.clear()
            self._all_namespaces.clear()
            self._provisioned = False
            shutil.rmtree(self._root if self._own_root else self._base, ignore_errors=True)
