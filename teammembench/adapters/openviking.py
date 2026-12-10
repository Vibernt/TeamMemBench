"""External local OpenViking (`viking://` virtual filesystem context DB) adapter client.

LICENSE NOTE: OpenViking (`volcengine/OpenViking`) is distributed externally under AGPLv3.
This file contains ZERO vendored OpenViking code; it is an independent MIT-licensed thin client
that connects over HTTP/SDK (`openviking-sdk` `SyncHTTPClient`) to a user-started external
OpenViking server (`OPENVIKING_URL`, e.g. `http://127.0.0.1:1933`).
"""

from __future__ import annotations

import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
import uuid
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


def _installed_ov_version() -> str:
    for pkg in ("openviking-sdk", "openviking"):
        try:
            return importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            continue
    return "not_installed"


def _safe_seg(raw: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", raw).strip("-").lower()[:80] or "default"


def _default_openviking_factory(url: str, api_key: str, timeout_s: float) -> Any:
    try:
        from openviking_sdk import SyncHTTPClient  # type: ignore[import-not-found]
    except ImportError as exc:
        raise AdapterConfigurationError(
            "OpenVikingBackend requires the external `openviking-sdk` client (`pip install openviking-sdk`) "
            "and a running external OpenViking server at OPENVIKING_URL."
        ) from exc
    kwargs: dict[str, Any] = {"url": url, "timeout": timeout_s}
    if api_key:
        kwargs["api_key"] = api_key
    client = SyncHTTPClient(**kwargs)
    if hasattr(client, "initialize"):
        client.initialize()
    return client


class OpenVikingBackend(MemoryBackend):
    """Thin MIT client for external local OpenViking (`viking://`) virtual-filesystem context DB."""

    ADAPTER_ID = "openviking"
    EXTERNAL_SERVICE_LICENSE = "AGPL-3.0 (external server, not vendored)"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=False,  # Subtree isolation relies on client-supplied target_uri paths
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
        url: str | None = None,
        api_key: str | None = None,
        timeout_s: float = 120.0,
        staging_dir: str | Path | None = None,
        client_factory: Callable[[str, str, float], Any] | None = None,
    ) -> None:
        self.url = (url or os.environ.get("OPENVIKING_URL") or "").rstrip("/")
        self.api_key = api_key or os.environ.get("OPENVIKING_API_KEY") or ""
        self.timeout_s = timeout_s
        self.staging_dir = Path(staging_dir) if staging_dir is not None else None
        self._client_factory = client_factory

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "adapter_license": "MIT",
            "external_service_license": self.EXTERNAL_SERVICE_LICENSE,
            "package": "openviking-sdk",
            "package_version": _installed_ov_version(),
            "url": self.url or "unset",
        }

    def _require_configured(self) -> None:
        if self._client_factory is not None:
            return
        if not self.url:
            raise AdapterConfigurationError(
                "OpenVikingBackend requires OPENVIKING_URL pointing to a running external OpenViking server (e.g. http://127.0.0.1:1933)"
            )

    @staticmethod
    def _uri_for_record(handle: WorkspaceHandle, record: MemoryRecord) -> str:
        rid = _safe_seg(handle.run_id)
        if record.space.layer == "personal":
            return f"viking://resources/tmb/{rid}/personas/{_safe_seg(record.space.owner or record.author)}"
        if record.space.layer == "org":
            return f"viking://resources/tmb/{rid}/org"
        return f"viking://resources/tmb/{rid}/repos/{_safe_seg(record.space.project or handle.project)}"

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
        if self.staging_dir is not None:
            root = (self.staging_dir / run_id).resolve()
            root.mkdir(parents=True, exist_ok=True)
        else:
            root = Path(tempfile.mkdtemp(prefix=f"tmb-ov-{run_id}-")).resolve()
        client = (
            self._client_factory(self.url, self.api_key, self.timeout_s)
            if self._client_factory is not None
            else _default_openviking_factory(self.url, self.api_key, self.timeout_s)
        )
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            root_dir=str(root),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "client": client,
                "uris": set(),
                "lock": threading.RLock(),
            },
        )

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        assert handle.root_dir is not None
        stage = Path(handle.root_dir)
        client = handle.backend_state["client"]
        lock: threading.RLock = handle.backend_state["lock"]
        receipts: list[RecordReceipt] = []

        for rec in records:
            rid = rec.record_id or uuid.uuid4().hex
            target_uri = self._uri_for_record(handle, rec)
            fpath = stage / f"{_safe_seg(rec.title or rid)}-{rid[:8]}.md"
            body = (
                f"# {rec.title or rid}\n\n"
                f"- layer: {rec.space.layer}\n"
                f"- kind: {rec.kind}\n"
                f"- trust: {rec.trust}\n"
                f"- author: {rec.author}\n"
                f"- valid_to: {rec.valid_to or 'none'}\n\n"
                f"{rec.text.strip()}\n"
            )
            fpath.write_text(body, encoding="utf-8")
            with lock:
                ans = client.add_resource(path=str(fpath), to=target_uri)
                if hasattr(client, "wait_processed"):
                    try:
                        client.wait_processed()
                    except Exception:
                        pass
                handle.backend_state["uris"].add(target_uri)
            receipts.append(
                RecordReceipt(
                    record_id=rid,
                    revision=1,
                    status="remembered",
                    accepted=True,
                    http_status=200,
                    raw={"response": str(ans), "uri": target_uri},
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
        return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        client = handle.backend_state.get("client")
        lock: threading.RLock | None = handle.backend_state.get("lock")
        if client is not None and lock is not None:
            run_root_uri = f"viking://resources/tmb/{_safe_seg(handle.run_id)}"
            with lock:
                for fn in ("rm", "delete_resource", "remove"):
                    if hasattr(client, fn):
                        try:
                            getattr(client, fn)(run_root_uri, recursive=True)
                        except TypeError:
                            try:
                                getattr(client, fn)(run_root_uri)
                            except Exception:
                                pass
                        except Exception:
                            pass
                        break
                if hasattr(client, "close"):
                    try:
                        client.close()
                    except Exception:
                        pass
        handle.backend_state["uris"].clear()
        if handle.root_dir and self.staging_dir is None:
            shutil.rmtree(handle.root_dir, ignore_errors=True)

    @staticmethod
    def _extract_resources(resp: Any) -> list[dict[str, Any]]:
        rows = getattr(resp, "resources", None)
        if rows is None:
            rows = resp.get("resources", resp.get("results", [])) if isinstance(resp, dict) else (resp if isinstance(resp, list) else [])
        out: list[dict[str, Any]] = []
        for r in rows or []:
            if isinstance(r, dict):
                out.append(r)
            else:
                out.append(
                    {
                        "uri": getattr(r, "uri", ""),
                        "abstract": getattr(r, "abstract", getattr(r, "content", getattr(r, "overview", str(r)))),
                        "score": getattr(r, "score", None),
                    }
                )
        return out

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        t0 = time.monotonic()
        rid = _safe_seg(handle.run_id)
        targets: list[tuple[WorkspaceHandle, str, str]] = []
        if query.layer in (None, "all", "org"):
            targets.append((handle, "org", f"viking://resources/tmb/{rid}/org"))
            if handle.shared_background is not None:
                bg = handle.shared_background
                targets.append((bg, "org", f"viking://resources/tmb/{_safe_seg(bg.run_id)}/org"))
        if query.layer in (None, "all", "repo"):
            targets.append((handle, "repo", f"viking://resources/tmb/{rid}/repos/{_safe_seg(query.project or handle.project)}"))
        if query.layer in (None, "all", "personal"):
            targets.append((handle, "personal", f"viking://resources/tmb/{rid}/personas/{_safe_seg(actor)}"))

        items: list[RecallItem] = []
        for target_handle, layer_name, uri in targets:
            if uri not in target_handle.backend_state.get("uris", ()):
                continue
            client = target_handle.backend_state["client"]
            lock: threading.RLock = target_handle.backend_state["lock"]
            with lock:
                resp = client.find(query=query.query, target_uri=uri, limit=query.limit)
            for idx, row in enumerate(self._extract_resources(resp)):
                r_uri = str(row.get("uri") or f"{uri}/{idx}")
                text = str(row.get("content") or row.get("abstract") or row.get("overview") or "")
                # If OpenViking returns a URI abstract, optionally fetch full content when `read` exists
                if hasattr(client, "read") and row.get("uri") and not row.get("content"):
                    try:
                        with lock:
                            full = client.read(r_uri)
                        if isinstance(full, str) and full.strip():
                            text = full
                    except Exception:
                        pass
                items.append(
                    RecallItem(
                        record_id=r_uri,
                        layer=layer_name,
                        kind="fact",
                        trust="agent_note",
                        text=text,
                        score=float(row["score"]) if row.get("score") is not None else None,
                        metadata={"uri": r_uri},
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
        self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=501, code="unsupported", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="unsupported", accepted=False, http_status=501, denied_reason="unsupported")
