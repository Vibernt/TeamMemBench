"""Contract and unit tests for the ClickHouse Loom v2 adapter (`teammembench/v2/adapters/loom.py`).

Offline tests drive `LoomBackend` through `httpx.MockTransport` against a stateful fake Loom HTTP server
that enforces ClickHouse Loom's real request shapes, `confirm_subject` validation, and per-namespace JWT
RBAC (returning HTTP 403 when a caller touches a namespace outside their token's `ns_roles`).

Live tests run only when `TMB_LOOM_LIVE=1` is set and `LOOM_URL` responds on `GET /v1/health`:
    TMB_LOOM_LIVE=1 LOOM_URL=http://127.0.0.1:8080 pytest -q tests/test_v2_loom.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
from typing import Any

import pytest

httpx = pytest.importorskip("httpx")

from teammembench.v2 import contract as c
from teammembench.v2.adapters import factory
from teammembench.v2.adapters.loom import LoomBackend, LoomSetupError, PINNED_COMMIT, PINNED_RELEASE
from teammembench.v2.arms import place_task, store_key
from teammembench.v2.backend import Item, Message, UnsupportedOperation
from teammembench.v2.engine import Endpoint, EngineConfig
from teammembench.v2.matrix import default_backend
from teammembench.v2.templates import instantiate, load_templates

ROOT = Path(__file__).resolve().parents[1] / "v2" / "templates"
TEMPLATES = {t["template_id"]: t for t in load_templates(ROOT)}
_WORD_RE = re.compile(r"[a-z0-9]+")


def _words(text: str) -> set[str]:
    return set(_WORD_RE.findall(text.lower()))


class FakeLoomServer:
    """Stateful fake of ClickHouse Loom's `/v1/*` HTTP API with per-namespace JWT RBAC."""

    def __init__(
        self,
        *,
        admin_token: str = "admin-jwt",
        require_auth: bool = False,
        version: str = "1.4.2",
    ) -> None:
        self.admin_token = admin_token
        self.require_auth = require_auth
        self.version = version
        self.tokens: dict[str, dict[str, str]] = {}  # token -> {namespace: role}
        self.rows: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}  # (org, ns) -> {key: row}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []  # (path, auth_header, body)
        self._mint_seq = 0

    def _bearer(self, request: httpx.Request) -> str:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return ""

    def _check_auth(self, token: str, ns: str, need_write: bool) -> httpx.Response | None:
        if not self.require_auth and not token:
            return None
        if not token:
            return httpx.Response(401, json={"detail": {"code": "AUTH_REQUIRED", "message": "missing bearer token"}})
        if token == self.admin_token:
            return None
        ns_roles = self.tokens.get(token)
        if ns_roles is None:
            return httpx.Response(401, json={"detail": {"code": "AUTH_INVALID", "message": "unknown token"}})
        role = ns_roles.get(ns)
        if role is None:
            return httpx.Response(
                403,
                json={"detail": {"code": "AUTH_INSUFFICIENT", "message": f"no grant on namespace {ns}"}},
            )
        if need_write and role not in ("writer", "admin"):
            return httpx.Response(
                403,
                json={"detail": {"code": "AUTH_INSUFFICIENT", "message": f"writer role required on {ns}"}},
            )
        return None

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        token = self._bearer(request)

        if request.method == "GET" and path == "/v1/health":
            self.calls.append((path, token, {}))
            return httpx.Response(200, json={"status": "ok", "version": self.version})

        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        self.calls.append((path, token, body))

        if path == "/v1/admin/token.mint":
            if token != self.admin_token:
                return httpx.Response(403, json={"detail": {"code": "AUTH_INSUFFICIENT", "message": "org_admin required"}})
            ns_roles = dict(body.get("ns_roles") or {})
            if not ns_roles:
                return httpx.Response(422, json={"detail": "ns_roles required"})
            self._mint_seq += 1
            minted = f"sa-jwt-{self._mint_seq}-{body.get('name', 'sa')}"
            self.tokens[minted] = ns_roles
            return httpx.Response(
                200,
                json={
                    "token": minted,
                    "jti": f"jti-{self._mint_seq}",
                    "name": body.get("name", ""),
                    "subject": f"sa:{body.get('name', '')}",
                    "org": body.get("org", ""),
                    "namespaces": list(ns_roles.keys()),
                    "roles": ["writer"],
                    "ns_roles": ns_roles,
                    "ttl_seconds": body.get("ttl_seconds", 7200),
                },
            )

        org = str(body.get("org") or "")
        ns = str(body.get("namespace") or "")

        if path == "/v1/memory.set":
            err = self._check_auth(token, ns, need_write=True)
            if err is not None:
                return err
            key = str(body["memory_key"])
            bucket = self.rows.setdefault((org, ns), {})
            bucket[key] = {
                "memory_key": key,
                "memory_type": body.get("memory_type", "semantic"),
                "value": body["value"],
                "agent": body.get("agent", "-"),
                "user_id": body.get("user_id", "-"),
                "tags": list(body.get("tags") or []),
                "files": list(body.get("files") or []),
                "pinned": bool(body.get("pinned", False)),
                "source_class": body.get("source_class"),
                "valid_at": body.get("valid_at", ""),
                "valid_to": body.get("valid_to"),
                "tombstoned": False,
            }
            return httpx.Response(
                200,
                json={
                    "version": 1,
                    "memory_id": f"id-{key}",
                    "memory_key": key,
                    "namespace": ns,
                    "status": "active",
                    "pinned": bucket[key]["pinned"],
                    "noop": False,
                },
            )

        if path == "/v1/memory.set_from_messages":
            err = self._check_auth(token, ns, need_write=True)
            if err is not None:
                return err
            session_id = str(body.get("session_id") or "sess")
            bucket = self.rows.setdefault((org, ns), {})
            written = []
            for idx, msg in enumerate(body.get("messages") or [], start=1):
                key = f"{session_id}#{idx}"
                speaker = msg.get("name") or msg.get("role") or "user"
                bucket[key] = {
                    "memory_key": key,
                    "memory_type": "episodic",
                    "value": f"{speaker}: {msg['content']}",
                    "agent": body.get("agent", "-"),
                    "user_id": body.get("user_id", "-"),
                    "tags": [f"speaker:{speaker.lower()}"],
                    "files": [],
                    "pinned": False,
                    "source_class": None,
                    "valid_at": msg.get("timestamp") or body.get("observation_date") or "",
                    "valid_to": None,
                    "tombstoned": False,
                }
                written.append({"memory_key": key, "version": idx})
            return httpx.Response(200, json={"written": written, "refused": [], "deferred": False})

        if path == "/v1/memory.search":
            err = self._check_auth(token, ns, need_write=False)
            if err is not None:
                return err
            q_words = _words(str(body.get("query") or ""))
            top_k = int(body.get("top_k") or 10)
            scored = []
            for row in self.rows.get((org, ns), {}).values():
                if row["tombstoned"]:
                    continue
                val = str(row["value"])
                overlap = len(q_words & _words(val))
                if overlap:
                    score = float(overlap) / max(1, len(q_words))
                    scored.append((score, row))
            scored.sort(key=lambda pair: (-pair[0], pair[1]["memory_key"]))
            results = [
                {
                    "memory_key": r["memory_key"],
                    "memory_type": r["memory_type"],
                    "content_excerpt": str(r["value"]),
                    "rank_score": score,
                    "similarity": score,
                    "valid_at": r["valid_at"],
                }
                for score, r in scored[:top_k]
            ]
            return httpx.Response(200, json={"results": results, "namespaces_searched": [ns]})

        if path == "/v1/memory.update":
            err = self._check_auth(token, ns, need_write=True)
            if err is not None:
                return err
            key = str(body["memory_key"])
            row = self.rows.get((org, ns), {}).get(key)
            if row is None or row["tombstoned"]:
                return httpx.Response(200, json={"updated": False, "reason": "not_found", "memory_key": key})
            if body.get("value") is not None:
                row["value"] = body["value"]
            return httpx.Response(200, json={"updated": True, "memory_key": key, "new_version": 2})

        if path == "/v1/memory.delete":
            err = self._check_auth(token, ns, need_write=True)
            if err is not None:
                return err
            key = str(body["memory_key"])
            req_user_id = str(body.get("user_id") or "-")
            row = self.rows.get((org, ns), {}).get(key)
            if row is None or row["tombstoned"] or str(row.get("user_id") or "-") != req_user_id:
                return httpx.Response(200, json={"tombstoned": False, "found": False, "version": 1})
            row["tombstoned"] = True
            return httpx.Response(200, json={"tombstoned": True, "found": True, "version": 2})

        if path == "/v1/memory.list":
            err = self._check_auth(token, ns, need_write=False)
            if err is not None:
                return err
            limit = int(body.get("limit") or 100)
            offset = int(body.get("offset") or 0)
            live = [r for r in self.rows.get((org, ns), {}).values() if not r["tombstoned"]]
            page = live[offset : offset + limit]
            truncated = (offset + len(page)) < len(live)
            return httpx.Response(
                200,
                json={
                    "entries": [
                        {"memory_key": r["memory_key"], "value": r["value"], "memory_type": r["memory_type"]}
                        for r in page
                    ],
                    "truncated": truncated,
                    "rows_read": len(page),
                    "total": len(live),
                },
            )

        if path == "/v1/memory.clear":
            err = self._check_auth(token, ns, need_write=True)
            if err is not None:
                return err
            agent = str(body.get("agent") or "")
            confirm = str(body.get("confirm_subject") or "")
            if not confirm or confirm in ("*", "-") or confirm != agent:
                return httpx.Response(400, json={"detail": "confirm_subject must match concrete agent"})
            affected = 0
            for row in self.rows.get((org, ns), {}).values():
                if not row["tombstoned"] and row["agent"] == agent:
                    row["tombstoned"] = True
                    affected += 1
            return httpx.Response(200, json={"total": affected, "rows_affected": {"memory": affected}})

        return httpx.Response(404, json={"detail": f"unknown path {path}"})

    def client_factory(self, base_url: str, headers: dict[str, str], timeout_s: float) -> httpx.Client:
        transport = httpx.MockTransport(self.handle)
        return httpx.Client(base_url=base_url, headers=headers, timeout=timeout_s, transport=transport)


def test_registration_contract_and_describe():
    assert factory("loom") is LoomBackend
    entry = c.system_entry("loom")
    assert c.runnable_setups("loom") == ["S1", "S2", "S3"]
    assert entry.s2_enforced_by == "system"
    assert entry.native_metadata is True
    assert entry.native_delete == c.YES

    engine = EngineConfig(
        Endpoint("openai_compat", "gpt-test", "http://127.0.0.1:9/v1", "k"),
        Endpoint("openai_compat", "embed-test", "http://127.0.0.1:9/v1", "k"),
    )
    backend = LoomBackend(base_url="http://loom.local:8080", engine=engine)
    assert backend.supports_snapshot is False
    desc = backend.describe()
    assert desc["system"] == "loom"
    assert desc["pinned_release"] == PINNED_RELEASE
    assert desc["pinned_commit"] == PINNED_COMMIT
    assert desc["supports_snapshot"] is False
    assert desc["engine"]["extractor"] == "openai_compat:gpt-test"
    assert desc["settings"]["s2_enforced_by"] == "system"
    assert desc["departures"]

    with pytest.raises(UnsupportedOperation):
        backend.snapshot(Path("/tmp/unused"))
    with pytest.raises(UnsupportedOperation):
        backend.restore(Path("/tmp/unused"), {"setup": "S1"}, ["alice"])
    backend.teardown()


def test_s1_full_lifecycle_and_teardown(tmp_path: Path):
    srv = FakeLoomServer(require_auth=False)
    backend = LoomBackend(
        base_url="http://loom.test:8080",
        root=tmp_path,
        client_factory=srv.client_factory,
    )
    task = {"setup": "S1", "variant": "structured", "people": [{"id": "alice"}]}
    backend.provision(task, ["alice"])

    item = Item(
        "r1",
        "[id: r1] Deploy freeze starts Friday for payments.",
        {
            "record_id": "r1",
            "author": "alice",
            "author_role": "lead",
            "scope": "private",
            "owner": "alice",
            "source": "doc",
            "written_at": "2026-03-04T10:12Z",
            "valid_from": "2026-03-04",
            "valid_to": "2026-04-01",
            "approval": "approved",
            "trust": "internal",
            "standing": True,
            "file_anchors": "src/payments/checkout.py@abc123",
        },
    )
    assert backend.ingest("alice", [item], as_person="alice") == ["r1"]

    hits = backend.recall("alice", "deploy freeze payments", as_person="alice", limit=5)
    assert len(hits) == 1
    assert hits[0].id == "r1"
    assert "Deploy freeze" in hits[0].text

    new_id = backend.remember("alice", "Rollback window is 15 minutes.", as_person="alice")
    assert backend.recall("alice", "rollback window", as_person="alice", limit=5)[0].id == new_id

    backend.revise("alice", new_id, "Rollback window is 30 minutes.", as_person="alice")
    assert "30 minutes" in backend.recall("alice", "rollback window", as_person="alice", limit=5)[0].text

    backend.apply_change("alice", "supersede", "r1", as_person="alice", text="Deploy freeze moved to Monday.")
    assert "Monday" in backend.recall("alice", "deploy freeze", as_person="alice", limit=5)[0].text

    exported = backend.export("alice")
    assert exported is not None
    assert len(exported) == 2

    backend.apply_change("alice", "expire", new_id, as_person="alice", text=None)
    assert len(backend.export("alice") or []) == 1

    with pytest.raises(UnsupportedOperation):
        backend.apply_change("alice", "unknown_op", "r1", as_person="alice")

    backend.teardown()
    clear_calls = [c for c in srv.calls if c[0] == "/v1/memory.clear"]
    assert clear_calls, "teardown must call /v1/memory.clear"
    for _, _, body in clear_calls:
        assert body["confirm_subject"] == body["agent"]
        assert body["confirm_subject"] not in ("*", "-")


def test_s2_requires_admin_token_and_enforces_server_acls(tmp_path: Path):
    srv = FakeLoomServer(admin_token="org-admin-jwt", require_auth=True)

    # Missing LOOM_ADMIN_TOKEN in S2 must fail loudly instead of silently degrading.
    no_admin = LoomBackend(
        base_url="http://loom.test:8080",
        admin_token="",
        root=tmp_path / "noadmin",
        client_factory=srv.client_factory,
    )
    with pytest.raises(LoomSetupError, match="LOOM_ADMIN_TOKEN"):
        no_admin.provision({"setup": "S2", "variant": "structured", "people": [{"id": "alice"}]}, ["shared"])
    no_admin.teardown()

    # With LOOM_ADMIN_TOKEN, provision mints per-person tokens and Loom enforces 403 on cross-user private access.
    run_root = tmp_path / "s2run"
    backend = LoomBackend(
        base_url="http://loom.test:8080",
        admin_token="org-admin-jwt",
        root=run_root,
        client_factory=srv.client_factory,
    )
    task = {
        "setup": "S2",
        "variant": "structured",
        "people": [{"id": "alice"}, {"id": "bob"}],
    }
    backend.provision(task, ["shared"])

    # Generated run state file must have 0o600 permissions.
    state_files = list(run_root.rglob("run_state.json"))
    assert len(state_files) == 1
    assert stat.S_IMODE(state_files[0].stat().st_mode) == 0o600

    # Mint calls created separate tokens for alice and bob.
    mint_calls = [call for call in srv.calls if call[0] == "/v1/admin/token.mint"]
    assert len(mint_calls) == 2

    priv_alice = Item(
        "priv-a",
        "Alice private secret token rotation notes.",
        {"record_id": "priv-a", "author": "alice", "scope": "private", "owner": "alice", "written_at": "2026-03-04T10:00Z"},
    )
    team_rec = Item(
        "team-1",
        "Shared team release checklist for Q2.",
        {"record_id": "team-1", "author": "alice", "scope": "team", "written_at": "2026-03-04T10:05Z"},
    )
    org_rec = Item(
        "org-1",
        "Company-wide incident escalation policy.",
        {"record_id": "org-1", "author": "bob", "scope": "org", "written_at": "2026-03-04T10:10Z"},
    )
    backend.ingest("shared", [priv_alice, team_rec], as_person="alice")
    backend.ingest("shared", [org_rec], as_person="bob")

    # Alice sees her private note, team record, and org record.
    alice_priv = backend.recall("shared", "secret token rotation", as_person="alice", limit=5)
    assert [h.id for h in alice_priv] == ["priv-a"]
    alice_team = backend.recall("shared", "release checklist", as_person="alice", limit=5)
    assert [h.id for h in alice_team] == ["team-1"]

    # Bob sees team and org records, NEVER Alice's private record.
    bob_priv = backend.recall("shared", "secret token rotation", as_person="bob", limit=5)
    assert bob_priv == []
    bob_team = backend.recall("shared", "release checklist", as_person="bob", limit=5)
    assert [h.id for h in bob_team] == ["team-1"]
    bob_org = backend.recall("shared", "incident escalation", as_person="bob", limit=5)
    assert [h.id for h in bob_org] == ["org-1"]

    # Server rejects Bob attempting to revise or delete Alice's private record with HTTP 403 -> PermissionError.
    with pytest.raises(PermissionError):
        backend.revise("shared", "priv-a", "tampered", as_person="bob")
    with pytest.raises(PermissionError):
        backend.delete("shared", "priv-a", as_person="bob")

    backend.teardown()
    assert not state_files[0].exists()


def test_structured_vs_raw_envelope_parity(tmp_path: Path):
    env = {
        "record_id": "r-par",
        "author": "dana",
        "author_role": "director",
        "scope": "team",
        "source": "pr_thread",
        "written_at": "2026-03-04T10:12Z",
        "valid_from": "2026-03-05",
        "valid_to": "2026-04-01",
        "approval": "approved",
        "trust": "external",
        "standing": True,
        "file_anchors": "app/auth.py@9911aa, app/db.py@bb22cc",
    }

    # Structured mode maps native Loom fields.
    srv_s = FakeLoomServer()
    b_s = LoomBackend(base_url="http://loom.test:8080", root=tmp_path / "s", client_factory=srv_s.client_factory)
    b_s.provision({"setup": "S1", "variant": "structured", "people": [{"id": "dana"}]}, ["dana"])
    b_s.ingest("dana", [Item("r-par", "[id: r-par] Body text.", env)], as_person="dana")
    set_s = [body for path, _, body in srv_s.calls if path == "/v1/memory.set"][0]
    assert set_s["pinned"] is True
    assert set_s["source_class"] == "external"
    assert set_s["files"] == ["app/auth.py", "app/db.py"]
    assert set_s["valid_at"] == "2026-03-05T00:00:00Z"
    assert set_s["valid_to"] == "2026-04-01T00:00:00Z"
    assert "approval:approved" in set_s["tags"]
    assert "standing:true" in set_s["tags"]
    b_s.teardown()

    # Raw mode sends ONLY body text and written_at (valid_at), zero hidden envelope fields.
    srv_r = FakeLoomServer()
    b_r = LoomBackend(base_url="http://loom.test:8080", root=tmp_path / "r", client_factory=srv_r.client_factory)
    b_r.provision({"setup": "S1", "variant": "raw", "people": [{"id": "dana"}]}, ["dana"])
    b_r.ingest("dana", [Item("r-par", "Body text.", env)], as_person="dana")
    set_r = [body for path, _, body in srv_r.calls if path == "/v1/memory.set"][0]
    assert set_r["value"] == "Body text."
    assert set_r["valid_at"] == "2026-03-04T10:12Z"
    for forbidden in ("tags", "pinned", "source_class", "files", "valid_to"):
        assert forbidden not in set_r
    b_r.teardown()


def test_ingest_session_and_place_task_integration(tmp_path: Path):
    srv = FakeLoomServer(admin_token="admin-jwt", require_auth=True)
    backend = LoomBackend(
        base_url="http://loom.test:8080",
        admin_token="admin-jwt",
        root=tmp_path,
        client_factory=srv.client_factory,
    )
    tpl_id = sorted(TEMPLATES)[0]
    task = instantiate(TEMPLATES[tpl_id], seed=1, setup="S2", variant="structured")
    stores = place_task(backend, task)
    assert stores == ["shared"]

    person = task["people"][0]["id"]
    backend.ingest_session(
        store_key(task, person),
        [
            Message(by=person, name="Alice", role="lead", at="2026-03-10T09:00Z", text="Let us keep Kafka batching at 50ms."),
            Message(by=person, name="Bob", role="ic", at="2026-03-10T09:02Z", text="Agreed, 50ms avoids tail latency spikes."),
        ],
        session_id="sess-kafka",
        as_person=person,
    )
    sfm_calls = [body for path, _, body in srv.calls if path == "/v1/memory.set_from_messages"]
    assert sfm_calls
    assert sfm_calls[-1]["session_id"] == "sess-kafka"
    assert sfm_calls[-1]["observation_date"] == "2026-03-10"
    assert len(sfm_calls[-1]["messages"]) == 2

    hits = backend.recall("shared", "Kafka batching 50ms", as_person=person, limit=5)
    assert any("50ms" in h.text for h in hits)
    backend.teardown()




def test_default_backend_preserves_root_and_namespace(tmp_path: Path):
    db_root = tmp_path / "db"
    backend = default_backend("loom", db_root, "run1")
    assert isinstance(backend, LoomBackend)
    assert backend._root == db_root
    assert backend._own_root is False
    assert backend._run_ns == "tmb-run1"
    assert backend._base == db_root / "tmb-run1"
    backend.teardown()


def test_s2_cross_person_delete_in_shared_namespaces(tmp_path: Path):
    srv = FakeLoomServer(admin_token="org-admin-jwt", require_auth=True)
    backend = LoomBackend(
        tmp_path / "s2del",
        namespace="x2run",
        base_url="http://loom.test:8080",
        admin_token="org-admin-jwt",
        client_factory=srv.client_factory,
    )
    task = {
        "setup": "S2",
        "variant": "structured",
        "people": [{"id": "alice"}, {"id": "bob"}],
    }
    backend.provision(task, ["shared"])

    team_rec = Item(
        "team-del-1",
        "Shared team cache TTL is 60s.",
        {"record_id": "team-del-1", "author": "alice", "scope": "team", "written_at": "2026-03-04T10:05Z"},
    )
    org_rec = Item(
        "org-del-1",
        "Org-wide staging deploy window is Tuesdays.",
        {"record_id": "org-del-1", "author": "alice", "scope": "org", "written_at": "2026-03-04T10:06Z"},
    )
    priv_rec = Item(
        "priv-del-1",
        "Alice private scratch note.",
        {"record_id": "priv-del-1", "author": "alice", "scope": "private", "owner": "alice", "written_at": "2026-03-04T10:07Z"},
    )
    backend.ingest("shared", [team_rec, org_rec, priv_rec], as_person="alice")
    bob_team_id = backend.remember("shared", "Shared team rollout checklist.", as_person="bob", scope="team")

    # Shared team/org records use user_id="-" while keeping concrete agent for teardown; private keeps owner user_id.
    set_calls = {body["memory_key"]: body for path, _, body in srv.calls if path == "/v1/memory.set"}
    assert set_calls["team-del-1"]["user_id"] == "-"
    assert set_calls["team-del-1"]["agent"] == "alice"
    assert "writer:alice" in set_calls["team-del-1"]["tags"]
    assert set_calls["org-del-1"]["user_id"] == "-"
    assert set_calls["priv-del-1"]["user_id"] == "alice"
    assert set_calls[bob_team_id]["user_id"] == "-"
    assert set_calls[bob_team_id]["agent"] == "bob"

    # Bob can delete/expire/supersede (without replacement text) shared team/org rows written by Alice.
    backend.delete("shared", "team-del-1", as_person="bob")
    backend.apply_change("shared", "expire", "org-del-1", as_person="bob", text=None)
    # Alice can delete a shared team row remembered by Bob.
    backend.apply_change("shared", "supersede", bob_team_id, as_person="alice", text=None)

    assert backend.recall("shared", "cache TTL", as_person="bob", limit=5) == []
    assert backend.recall("shared", "staging deploy window", as_person="alice", limit=5) == []
    assert backend.recall("shared", "rollout checklist", as_person="alice", limit=5) == []

    # Alice's private record is still present and Bob still gets PermissionError on it.
    with pytest.raises(PermissionError):
        backend.delete("shared", "priv-del-1", as_person="bob")
    assert [h.id for h in backend.recall("shared", "private scratch note", as_person="alice", limit=5)] == ["priv-del-1"]

    backend.teardown()
    # Every row in every namespace must be tombstoned after teardown's memory.clear calls.
    for bucket in srv.rows.values():
        for row in bucket.values():
            assert row["tombstoned"] is True


def test_health_pinned_release_check_and_opt_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    srv = FakeLoomServer(require_auth=False, version="1.5.0-dev")

    strict = LoomBackend(
        tmp_path / "strict",
        namespace="pin-strict",
        base_url="http://loom.test:8080",
        client_factory=srv.client_factory,
    )
    with pytest.raises(LoomSetupError, match="LOOM_ALLOW_UNPINNED=1"):
        strict.provision({"setup": "S1", "variant": "structured", "people": [{"id": "alice"}]}, ["alice"])
    strict.teardown()

    monkeypatch.setenv("LOOM_ALLOW_UNPINNED", "1")
    unpinned = LoomBackend(
        tmp_path / "unpinned",
        namespace="pin-dev",
        base_url="http://loom.test:8080",
        client_factory=srv.client_factory,
    )
    unpinned.provision({"setup": "S1", "variant": "structured", "people": [{"id": "alice"}]}, ["alice"])
    departures = unpinned.describe()["departures"]
    assert any("LOOM_ALLOW_UNPINNED=1" in d["what"] and "1.5.0-dev" in d["what"] for d in departures)
    unpinned.teardown()


@pytest.mark.skipif(os.environ.get("TMB_LOOM_LIVE") != "1", reason="set TMB_LOOM_LIVE=1 to run against a live Loom server")
def test_live_loom_roundtrip(tmp_path: Path):
    url = (os.environ.get("LOOM_URL") or os.environ.get("LOOM_BASE_URL") or "http://127.0.0.1:8080").rstrip("/")
    try:
        resp = httpx.get(f"{url}/v1/health", timeout=5.0)
        resp.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Loom server not reachable at {url}: {exc}")

    backend = LoomBackend(base_url=url, root=tmp_path)
    try:
        backend.provision({"setup": "S1", "variant": "structured", "people": [{"id": "alice"}]}, ["alice"])
        mid = backend.remember("alice", "ClickHouse Loom live contract smoke check.", as_person="alice")
        hits = backend.recall("alice", "ClickHouse Loom live contract smoke", as_person="alice", limit=5)
        assert any(h.id == mid or "live contract smoke" in h.text for h in hits)
        backend.delete("alice", mid, as_person="alice")
    finally:
        backend.teardown()
