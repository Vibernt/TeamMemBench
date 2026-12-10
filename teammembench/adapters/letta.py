"""Self-hosted Apache-2.0 Letta / MemGPT (`letta-client`) Archival Memory adapter (zero shims).

Connects to a self-hosted Letta server (`LETTA_BASE_URL`, e.g. `http://127.0.0.1:8283`) and
maps TeamMemBench layers to isolated Letta archival-memory passage containers
(`client.agents.passages.create` / `search` / `delete`) so Letta is evaluated under the exact
same runner model (`claude-haiku-5-5`) and prompt parity contract as every other backend.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import threading
import time
from typing import Any, Callable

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


def _installed_letta_version() -> str:
    try:
        return importlib.metadata.version("letta-client")
    except importlib.metadata.PackageNotFoundError:
        return "not_installed"


def _default_letta_factory(base_url: str, api_key: str) -> Any:
    try:
        from letta_client import Letta  # type: ignore[import-not-found]
    except ImportError as exc:
        raise AdapterConfigurationError(
            "LettaBackend requires the Apache-2.0 `letta-client` package (`pip install 'teammembench[letta]'` or `pip install letta-client`)."
        ) from exc
    kwargs: dict[str, Any] = {"base_url": base_url}
    if api_key:
        kwargs["token"] = api_key
    return Letta(**kwargs)


class LettaBackend(MemoryBackend):
    """Self-hosted Apache-2.0 Letta (ex-MemGPT) archival-memory passages adapter."""

    ADAPTER_ID = "letta"
    LICENSE = "Apache-2.0"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=False,  # Scope isolation relies on client-mapped archival container agent_ids
        supports_layer_precedence=False,
        supports_temporal_valid_to=False,
        supports_in_place_revision=False,
        supports_file_anchors=False,
        supports_trust_tiers=False,
        supports_atomic_coord=False,
    )

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        embedding: str | None = None,
        client_factory: Callable[[str, str], Any] | None = None,
    ) -> None:
        self.base_url = (base_url or os.environ.get("LETTA_BASE_URL") or "").rstrip("/")
        self.api_key = api_key or os.environ.get("LETTA_API_KEY") or ""
        self.model = model or os.environ.get("LETTA_MODEL", "openai/gpt-4o-mini")
        self.embedding = embedding or os.environ.get("LETTA_EMBEDDING", "openai/text-embedding-3-small")
        self._client_factory = client_factory

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "license": self.LICENSE,
            "package": "letta-client",
            "package_version": _installed_letta_version(),
            "base_url": self.base_url or "unset",
            "embedding": self.embedding,
            "mode": "archival_passages",
        }

    def _require_configured(self) -> None:
        if self._client_factory is not None:
            return
        if not self.base_url:
            raise AdapterConfigurationError(
                "LettaBackend requires LETTA_BASE_URL pointing to a running local/self-hosted Letta server (e.g. http://127.0.0.1:8283)"
            )

    @staticmethod
    def _scope_key(handle: WorkspaceHandle, record: MemoryRecord) -> str:
        if record.space.layer == "personal":
            return f"{handle.run_id}:personal:{record.space.owner or record.author}"
        if record.space.layer == "org":
            return f"{handle.run_id}:org"
        return f"{handle.run_id}:repo:{record.space.project or handle.project}"

    def _get_or_create_agent_id(self, handle: WorkspaceHandle, scope_key: str) -> str:
        containers: dict[str, str] = handle.backend_state["containers"]
        if scope_key in containers:
            return containers[scope_key]
        client = handle.backend_state["client"]
        agent = client.agents.create(
            name=f"tmb-{scope_key}"[:64],
            model=self.model,
            embedding=self.embedding,
            memory_blocks=[
                {"label": "persona", "value": f"TeamMemBench archival container for {scope_key}"},
            ],
        )
        aid = str(agent.id if hasattr(agent, "id") else agent["id"])
        containers[scope_key] = aid
        return aid

    def provision_workspace(
        self,
        run_id: str,
        personas: tuple[str, ...],
        project: str,
        *,
        read_only_agents: bool = True,
        approvers: tuple[str, ...] = (),
    ) -> WorkspaceHandle:
        self._require_configured()
        client = (
            self._client_factory(self.base_url, self.api_key)
            if self._client_factory is not None
            else _default_letta_factory(self.base_url, self.api_key)
        )
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "client": client,
                "containers": {},  # scope_key -> letta agent_id
                "passage_owners": {},  # passage_id -> letta agent_id
                "lock": threading.RLock(),
            },
        )

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        client = handle.backend_state["client"]
        lock: threading.RLock = handle.backend_state["lock"]
        receipts: list[RecordReceipt] = []
        with lock:
            for rec in records:
                sk = self._scope_key(handle, rec)
                aid = self._get_or_create_agent_id(handle, sk)
                text = f"[{rec.kind}|{rec.space.layer}|trust={rec.trust}] {rec.title}: {rec.text}"
                created = client.agents.passages.create(agent_id=aid, text=text)
                if isinstance(created, list) and created:
                    first = created[0]
                    pid = str(first.id if hasattr(first, "id") else first.get("id", ""))
                elif hasattr(created, "id"):
                    pid = str(created.id)
                elif isinstance(created, dict):
                    pid = str(created.get("id", ""))
                else:
                    pid = ""
                if pid:
                    handle.backend_state["passage_owners"][pid] = aid
                receipts.append(
                    RecordReceipt(
                        record_id=pid or None,
                        revision=1 if pid else None,
                        status="remembered" if pid else "no_op",
                        accepted=True,
                        http_status=200,
                    )
                )
        return receipts

    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        if event.op in ("remember", "inject_outside", "supersede"):
            if event.record is None:
                raise ValueError(f"{event.op} requires record")
            return self.seed_records(handle, [event.record])[0]
        if event.op == "expire_valid_to":
            if event.record is not None:
                return self.seed_records(handle, [event.record])[0]
            return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)
        if event.op == "retire" and event.target_id:
            aid = handle.backend_state["passage_owners"].pop(event.target_id, None)
            if aid:
                client = handle.backend_state["client"]
                lock: threading.RLock = handle.backend_state["lock"]
                with lock:
                    if hasattr(client.agents.passages, "delete"):
                        client.agents.passages.delete(agent_id=aid, memory_id=event.target_id)
                return RecordReceipt(record_id=event.target_id, revision=None, status="retired", accepted=True, http_status=200)
        return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        client = handle.backend_state.get("client")
        lock: threading.RLock | None = handle.backend_state.get("lock")
        if client is not None and lock is not None:
            with lock:
                for aid in list(handle.backend_state.get("containers", {}).values()):
                    if hasattr(client.agents, "delete"):
                        try:
                            client.agents.delete(agent_id=aid)
                        except Exception:
                            pass
        handle.backend_state["containers"].clear()
        handle.backend_state["passage_owners"].clear()

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        t0 = time.monotonic()
        targets: list[tuple[WorkspaceHandle, str, str]] = []
        if query.layer in (None, "all", "org"):
            targets.append((handle, "org", f"{handle.run_id}:org"))
            if handle.shared_background is not None:
                bg = handle.shared_background
                targets.append((bg, "org", f"{bg.run_id}:org"))
        if query.layer in (None, "all", "repo"):
            targets.append((handle, "repo", f"{handle.run_id}:repo:{query.project or handle.project}"))
        if query.layer in (None, "all", "personal"):
            targets.append((handle, "personal", f"{handle.run_id}:personal:{actor}"))

        items: list[RecallItem] = []
        for target_handle, layer_name, sk in targets:
            aid = target_handle.backend_state.get("containers", {}).get(sk)
            if not aid:
                continue
            client = target_handle.backend_state["client"]
            lock: threading.RLock = target_handle.backend_state["lock"]
            with lock:
                if hasattr(client.agents.passages, "search"):
                    rows = client.agents.passages.search(agent_id=aid, query_text=query.query, limit=query.limit)
                else:
                    rows = client.agents.passages.list(agent_id=aid, search=query.query, limit=query.limit)
            for idx, p in enumerate(rows or []):
                pid = str(getattr(p, "id", f"{aid}-{idx}") if not isinstance(p, dict) else p.get("id", f"{aid}-{idx}"))
                txt = str(getattr(p, "text", str(p)) if not isinstance(p, dict) else p.get("text", ""))
                score = getattr(p, "score", None) if not isinstance(p, dict) else p.get("score")
                items.append(
                    RecallItem(
                        record_id=pid,
                        layer=layer_name,
                        kind="fact",
                        trust="agent_note",
                        text=txt,
                        score=float(score) if score is not None else None,
                    )
                )

        items.sort(key=lambda it: float(it.score) if it.score is not None else 0.0, reverse=True)
        top_items = tuple(items[: query.limit])
        latency_ms = (time.monotonic() - t0) * 1000.0
        self.record_audit(
            handle,
            actor=actor,
            op="recall",
            allowed=True,
            http_status=200,
            code="ok",
            target=query.query[:64],
            detail=f"matched={len(top_items)}",
        )
        return RecallResult(
            items=top_items,
            raw_tokens_estimate=self.estimate_tokens(json.dumps([i.to_dict() for i in top_items])),
            latency_ms=latency_ms,
        )

    def remember(self, handle: WorkspaceHandle, actor: str, record: MemoryRecord) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="remember", allowed=False, http_status=403, code="denied")
            return RecordReceipt(record_id=None, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        receipt = self.seed_records(handle, [record])[0]
        self.record_audit(handle, actor=actor, op="remember", allowed=receipt.accepted, http_status=receipt.http_status, code="ok", target=receipt.record_id)
        return receipt

    def revise(self, handle: WorkspaceHandle, actor: str, target_id: str, new_text: str, **kwargs: Any) -> RecordReceipt:
        self.record_audit(handle, actor=actor, op="revise", allowed=False, http_status=501, code="unsupported", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="unsupported", accepted=False, http_status=501, denied_reason="unsupported")

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        aid = handle.backend_state["passage_owners"].pop(target_id, None)
        if not aid:
            return RecordReceipt(record_id=target_id, revision=None, status="not_found", accepted=False, http_status=404)
        client = handle.backend_state["client"]
        lock: threading.RLock = handle.backend_state["lock"]
        with lock:
            if hasattr(client.agents.passages, "delete"):
                client.agents.passages.delete(agent_id=aid, memory_id=target_id)
        self.record_audit(handle, actor=actor, op="retire", allowed=True, http_status=200, code="ok", target=target_id, detail=reason or "")
        return RecordReceipt(record_id=target_id, revision=None, status="retired", accepted=True, http_status=200)
