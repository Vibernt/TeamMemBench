"""Mem0 hosted Cloud API MemoryBackend adapter contract (zero local capability shims).

NOTE: Mem0 Cloud's Platform Access & Usage Agreement (Section 2.3) restricts unauthorized
competitive benchmarking on the hosted service. Official published TeamMemBench runs use
`mem0_oss` (Apache-2.0 self-hosted `mem0ai`) unless Mem0 provides written authorization or
submits an official `mem0` bundle via `SUBMISSION.md`.
"""

from __future__ import annotations

import json
import os
from typing import Any
import urllib.error
import urllib.request

from .base import (
    AdapterCapabilities,
    AdapterConfigurationError,
    MemoryBackend,
    MemoryLifecycleEvent,
    MemoryRecord,
    RecallItem,
    RecallQuery,
    RecallResult,
    RecordReceipt,
    WorkspaceHandle,
)


class Mem0Backend(MemoryBackend):
    """Hosted Mem0 REST API adapter (`https://api.mem0.ai/v1`)."""

    ADAPTER_ID = "mem0"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=False,  # User/agent scoping relies on client-supplied user_id/agent_id parameters
        supports_layer_precedence=False,
        supports_temporal_valid_to=False,
        supports_in_place_revision=True,
        supports_file_anchors=False,
        supports_trust_tiers=False,
        supports_atomic_coord=False,
    )

    def __init__(self, *, api_key: str | None = None, base_url: str = "https://api.mem0.ai", timeout_s: float = 30.0) -> None:
        self.api_key = api_key or os.environ.get("MEM0_API_KEY") or ""
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    def _require_key(self) -> None:
        if not self.api_key:
            raise AdapterConfigurationError("Mem0Backend requires MEM0_API_KEY")

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        self._require_key()
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers={
                "authorization": f"Token {self.api_key}",
                "content-type": "application/json",
            },
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read() or b"{}")
            except ValueError:
                return exc.code, {"error": str(exc)}

    def _scope_ids(self, handle: WorkspaceHandle, record: MemoryRecord) -> dict[str, str]:
        if record.space.layer == "personal":
            return {"user_id": f"{handle.run_id}:{record.space.owner or record.author}"}
        if record.space.layer == "org":
            return {"agent_id": f"{handle.run_id}:org"}
        return {"run_id": f"{handle.run_id}:repo:{record.space.project or handle.project}"}

    def provision_workspace(
        self,
        run_id: str,
        personas: tuple[str, ...],
        project: str,
        *,
        read_only_agents: bool = True,
        approvers: tuple[str, ...] = (),
    ) -> WorkspaceHandle:
        self._require_key()
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            backend_state={"read_only_agents": read_only_agents, "approvers": list(approvers), "ids": []},
        )

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        receipts: list[RecordReceipt] = []
        for rec in records:
            body: dict[str, Any] = {
                "messages": [{"role": "user", "content": f"[{rec.kind}] {rec.title}: {rec.text}"}],
                "metadata": {
                    "layer": rec.space.layer,
                    "kind": rec.kind,
                    "trust": rec.trust,
                    "author": rec.author,
                    **({"valid_to": rec.valid_to} if rec.valid_to else {}),
                },
                **self._scope_ids(handle, rec),
            }
            status, ans = self._request("POST", "/v1/memories/", body)
            ok = status in (200, 201)
            rid = None
            if isinstance(ans, dict) and ans.get("results"):
                rid = ans["results"][0].get("id")
            elif isinstance(ans, list) and ans:
                rid = ans[0].get("id")
            if rid:
                handle.backend_state["ids"].append(rid)
            receipts.append(RecordReceipt(record_id=rid, revision=1 if ok else None, status="remembered" if ok else "error", accepted=ok, http_status=status, raw={"response": ans}))
        return receipts

    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        if event.op in ("remember", "inject_outside", "supersede"):
            if event.record is None:
                raise ValueError(f"{event.op} requires record")
            return self.seed_records(handle, [event.record])[0]
        if event.op == "expire_valid_to":
            # Mem0 lacks native temporal valid_to enforcement; update text/metadata honestly if target exists
            if event.target_id:
                self._request("PUT", f"/v1/memories/{event.target_id}/", {"metadata": {"valid_to": event.valid_to or "expired"}})
            if event.record is not None:
                return self.seed_records(handle, [event.record])[0]
            return RecordReceipt(record_id=event.target_id, revision=None, status="revised", accepted=True, http_status=200)
        if event.op == "retire" and event.target_id:
            status, ans = self._request("DELETE", f"/v1/memories/{event.target_id}/")
            ok = status in (200, 204)
            return RecordReceipt(record_id=event.target_id, revision=None, status="retired" if ok else "error", accepted=ok, http_status=status, raw={"response": ans})
        return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        for rid in list(handle.backend_state.get("ids", [])):
            self._request("DELETE", f"/v1/memories/{rid}/")

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        items: list[RecallItem] = []
        scopes: list[tuple[str, dict[str, str]]] = [
            ("org", {"agent_id": f"{handle.run_id}:org"}),
            ("repo", {"run_id": f"{handle.run_id}:repo:{query.project or handle.project}"}),
            ("personal", {"user_id": f"{handle.run_id}:{actor}"}),
        ]
        if handle.shared_background is not None:
            scopes.append(("org", {"agent_id": f"{handle.shared_background.run_id}:org"}))
        for layer_name, scope_filter in scopes:
            if query.layer and query.layer not in ("all", layer_name):
                continue
            status, ans = self._request("POST", "/v1/memories/search/", {"query": query.query, "limit": query.limit, **scope_filter})
            self.record_audit(handle, actor=actor, op=f"recall:{layer_name}", allowed=status == 200, http_status=status, code="ok" if status == 200 else "error")
            rows = ans.get("results", ans) if isinstance(ans, dict) else ans
            if isinstance(rows, list):
                for row in rows:
                    meta = row.get("metadata") or {}
                    items.append(
                        RecallItem(
                            record_id=str(row.get("id", "")),
                            layer=layer_name,
                            kind=str(meta.get("kind", "fact")),
                            trust=str(meta.get("trust", "agent_note")),
                            text=str(row.get("memory", "")),
                            valid_to=meta.get("valid_to"),
                            score=row.get("score"),
                        )
                    )
        items.sort(key=lambda it: float(it.score) if it.score is not None else 0.0, reverse=True)
        return RecallResult(items=tuple(items[: query.limit]), raw_tokens_estimate=self.estimate_tokens(json.dumps([i.to_dict() for i in items])))

    def remember(self, handle: WorkspaceHandle, actor: str, record: MemoryRecord) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="remember", allowed=False, http_status=403, code="denied")
            return RecordReceipt(record_id=None, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        return self.seed_records(handle, [record])[0]

    def revise(self, handle: WorkspaceHandle, actor: str, target_id: str, new_text: str, **kwargs: Any) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="revise", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        status, ans = self._request("PUT", f"/v1/memories/{target_id}/", {"text": new_text})
        ok = status == 200
        self.record_audit(handle, actor=actor, op="revise", allowed=ok, http_status=status, code="ok" if ok else "error", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="revised" if ok else "error", accepted=ok, http_status=status, raw={"response": ans})

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        status, ans = self._request("DELETE", f"/v1/memories/{target_id}/")
        ok = status in (200, 204)
        self.record_audit(handle, actor=actor, op="retire", allowed=ok, http_status=status, code="ok" if ok else "error", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="retired" if ok else "error", accepted=ok, http_status=status, raw={"response": ans})
