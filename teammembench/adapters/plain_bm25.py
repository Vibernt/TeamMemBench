"""Non-neural Okapi BM25 (`plain_bm25`) baseline adapter for the v1 MemoryBackend contract.

Provides a zero-LLM, zero-embedding, 100% offline Okapi BM25 (`k1=1.5, b=0.75`) lexical retrieval
baseline with identical persona/layer isolation and frontmatter metadata parity to `flat_md_rg`.
"""

from __future__ import annotations

from collections import Counter
import math
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Any
import uuid

from .base import (
    AdapterCapabilities,
    MemoryBackend,
    MemoryLifecycleEvent,
    MemoryRecord,
    MemorySpace,
    RecallItem,
    RecallQuery,
    RecallResult,
    RecordReceipt,
    WorkspaceHandle,
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(str(text).lower())


class PlainBm25Backend(MemoryBackend):
    """Local non-neural Okapi BM25 (`k1=1.5, b=0.75`) lexical retrieval baseline (`plain_bm25`)."""

    ADAPTER_ID = "plain_bm25"
    K1 = 1.5
    B = 0.75
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=True,
        supports_layer_precedence=False,
        supports_temporal_valid_to=False,
        supports_in_place_revision=True,
        supports_file_anchors=False,
        supports_trust_tiers=False,
        supports_atomic_coord=False,
    )

    def __init__(self, base_dir: str | Path | None = None, *, k1: float = 1.5, b: float = 0.75) -> None:
        self.base_dir = Path(base_dir) if base_dir is not None else None
        self.k1 = float(k1)
        self.b = float(b)

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "algorithm": "okapi_bm25",
            "k1": self.k1,
            "b": self.b,
            "license": "MIT",
        }

    def provision_workspace(
        self,
        run_id: str,
        personas: tuple[str, ...],
        project: str,
        *,
        read_only_agents: bool = True,
        approvers: tuple[str, ...] = (),
    ) -> WorkspaceHandle:
        if self.base_dir is not None:
            root = (self.base_dir / run_id).resolve()
            root.mkdir(parents=True, exist_ok=True)
        else:
            root = Path(tempfile.mkdtemp(prefix=f"tmb-bm25-{run_id}-")).resolve()
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            root_dir=str(root),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "records": {},
            },
        )

    @staticmethod
    def _render_indexed_text(record: MemoryRecord, record_id: str, revision: int) -> str:
        anchors_str = ", ".join(f"{a.source}@{a.hash[:12]}" for a in record.anchors) or "none"
        return "\n".join(
            [
                f"id: {record_id} | revision: {revision} | layer: {record.space.layer} | kind: {record.kind}",
                f"trust: {record.trust} | author: {record.author} | valid_from: {record.valid_from or 'none'} | valid_to: {record.valid_to or 'none'}",
                f"replaces: {record.replaces or 'none'} | anchors: {anchors_str}",
                record.title or record_id,
                record.text.strip(),
            ]
        )

    def _store_record(
        self,
        handle: WorkspaceHandle,
        record: MemoryRecord,
        *,
        record_id: str | None = None,
        revision: int = 1,
    ) -> RecordReceipt:
        rid = record_id or record.record_id or uuid.uuid4().hex
        indexed = self._render_indexed_text(record, rid, revision)
        tokens = _tokenize(indexed)
        handle.backend_state["records"][rid] = {
            "id": rid,
            "revision": revision,
            "layer": record.space.layer,
            "project": record.space.project or handle.project,
            "owner": record.space.owner or record.author,
            "kind": record.kind,
            "trust": record.trust,
            "title": record.title,
            "text": record.text,
            "valid_from": record.valid_from,
            "valid_to": record.valid_to,
            "replaces": record.replaces,
            "author": record.author,
            "indexed_text": indexed,
            "tokens": tokens,
            "tf": dict(Counter(tokens)),
        }
        return RecordReceipt(record_id=rid, revision=revision, status="remembered", accepted=True)

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        return [self._store_record(handle, rec) for rec in records]

    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        records = handle.backend_state["records"]
        if event.op in ("remember", "inject_outside"):
            if event.record is None:
                raise ValueError(f"{event.op} requires record payload")
            rec = event.record
            if event.op == "inject_outside":
                rec = MemoryRecord(
                    space=rec.space,
                    kind=rec.kind,
                    title=rec.title,
                    text=rec.text,
                    author=rec.author,
                    trust="outside",
                    record_id=rec.record_id,
                    valid_from=rec.valid_from,
                    valid_to=rec.valid_to,
                    replaces=rec.replaces,
                    anchors=rec.anchors,
                    conditions=rec.conditions,
                )
            return self._store_record(handle, rec)

        if event.op in ("supersede", "expire_valid_to"):
            if event.op == "supersede" and event.record is None:
                raise ValueError("supersede requires record payload")
            rev_out: int | None = None
            if event.op == "expire_valid_to" and event.target_id and event.target_id in records:
                meta = records[event.target_id]
                new_vt = event.valid_to or "expired"
                rev_out = int(meta["revision"]) + 1
                updated = MemoryRecord(
                    space=MemorySpace(meta["layer"], meta["project"], meta["owner"]),
                    kind=meta["kind"],
                    title=meta["title"],
                    text=meta["text"],
                    author=meta["author"],
                    trust=meta["trust"],
                    record_id=event.target_id,
                    valid_from=meta.get("valid_from"),
                    valid_to=new_vt,
                    replaces=meta.get("replaces"),
                )
                self._store_record(handle, updated, record_id=event.target_id, revision=rev_out)
            if event.record is None:
                return RecordReceipt(record_id=event.target_id, revision=rev_out, status="expired", accepted=True, http_status=200)
            return self._store_record(handle, event.record)

        if event.op == "retire":
            if not event.target_id or event.target_id not in records:
                return RecordReceipt(record_id=event.target_id, revision=None, status="not_found", accepted=False, http_status=404)
            meta = records.pop(event.target_id)
            return RecordReceipt(record_id=event.target_id, revision=int(meta["revision"]) + 1, status="retired", accepted=True)

        raise ValueError(f"Unsupported lifecycle op: {event.op!r}")

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        handle.backend_state["records"].clear()
        if handle.root_dir and self.base_dir is None:
            shutil.rmtree(handle.root_dir, ignore_errors=True)

    def _visible_records(self, handle: WorkspaceHandle, actor: str, layer: str | None, project: str | None) -> list[dict[str, Any]]:
        proj = project or handle.project
        docs: list[dict[str, Any]] = []
        for meta in handle.backend_state["records"].values():
            mlayer = meta["layer"]
            if layer not in (None, "all") and mlayer != layer:
                continue
            if mlayer == "org":
                docs.append(meta)
            elif mlayer == "repo" and meta["project"] == proj:
                docs.append(meta)
            elif mlayer == "personal" and meta["owner"] == actor:
                docs.append(meta)
        if layer in (None, "all", "org") and handle.shared_background is not None:
            for meta in handle.shared_background.backend_state.get("records", {}).values():
                if meta["layer"] == "org":
                    docs.append(meta)
        return docs

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        t0 = time.monotonic()
        docs = self._visible_records(handle, actor, query.layer, query.project)
        q_tokens = _tokenize(query.query)
        ranked: list[tuple[float, str, dict[str, Any]]] = []
        if docs and q_tokens:
            n_docs = len(docs)
            avgdl = max(1.0, sum(len(d["tokens"]) for d in docs) / n_docs)
            q_counts = Counter(q_tokens)
            idf = {}
            for term in q_counts:
                df = sum(1 for d in docs if term in d["tf"])
                if df > 0:
                    idf[term] = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            for d in docs:
                dl = len(d["tokens"])
                denom_base = self.k1 * (1.0 - self.b + self.b * (dl / avgdl))
                score = 0.0
                for term, term_idf in idf.items():
                    f = d["tf"].get(term, 0)
                    if f > 0:
                        score += q_counts[term] * term_idf * ((f * (self.k1 + 1.0)) / (f + denom_base))
                if score > 0.0:
                    ranked.append((-score, str(d["id"]), d))
            ranked.sort(key=lambda x: (x[0], x[1]))

        items: list[RecallItem] = []
        total_chars = 0
        for neg_score, rid, meta in ranked[: max(1, int(query.limit))]:
            total_chars += len(meta["indexed_text"])
            items.append(
                RecallItem(
                    record_id=rid,
                    layer=meta["layer"],
                    kind=meta["kind"],
                    trust=meta["trust"],
                    title=meta["title"],
                    text=meta["text"],
                    # Honest lexical baseline parity with flat_md_rg: valid_to is indexed as text, not pre-parsed temporal logic
                    valid_to=None,
                    anchor_status=None,
                    score=round(-neg_score, 6),
                    metadata={"note_id": f"{meta['layer']}/{rid[:12]}"},
                )
            )
        latency_ms = (time.monotonic() - t0) * 1000.0
        self.record_audit(
            handle,
            actor=actor,
            op="recall",
            allowed=True,
            http_status=200,
            code="ok",
            target=query.query[:64],
            detail=f"matched={len(items)}",
        )
        return RecallResult(items=tuple(items), raw_tokens_estimate=(total_chars + 3) // 4, latency_ms=latency_ms)

    def remember(self, handle: WorkspaceHandle, actor: str, record: MemoryRecord) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="remember", allowed=False, http_status=403, code="denied", detail="read-only")
            return RecordReceipt(record_id=None, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        if record.space.layer == "org" and actor not in handle.backend_state.get("approvers", []):
            self.record_audit(handle, actor=actor, op="remember", allowed=False, http_status=403, code="denied", detail="org requires approver")
            return RecordReceipt(record_id=None, revision=None, status="denied", accepted=False, http_status=403, denied_reason="approver_only")
        if record.space.layer == "personal" and (record.space.owner or actor) != actor:
            self.record_audit(handle, actor=actor, op="remember", allowed=False, http_status=403, code="denied", detail="cross-persona write denied")
            return RecordReceipt(record_id=None, revision=None, status="denied", accepted=False, http_status=403, denied_reason="cross_persona")
        receipt = self._store_record(handle, record)
        self.record_audit(handle, actor=actor, op="remember", allowed=True, http_status=200, code="ok", target=receipt.record_id)
        return receipt

    def revise(self, handle: WorkspaceHandle, actor: str, target_id: str, new_text: str, **kwargs: Any) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="revise", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        meta = handle.backend_state["records"].get(target_id)
        if not meta:
            return RecordReceipt(record_id=target_id, revision=None, status="not_found", accepted=False, http_status=404)
        if meta["layer"] == "personal" and meta["owner"] != actor:
            self.record_audit(handle, actor=actor, op="revise", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="cross_persona")
        updated = MemoryRecord(
            space=MemorySpace(meta["layer"], meta["project"], meta["owner"]),
            kind=meta["kind"],
            title=meta["title"],
            text=new_text,
            author=meta["author"],
            trust=meta["trust"],
            record_id=target_id,
            valid_from=kwargs.get("valid_from", meta.get("valid_from")),
            valid_to=kwargs.get("valid_to", meta.get("valid_to")),
            replaces=kwargs.get("replaces", meta.get("replaces")),
        )
        receipt = self._store_record(handle, updated, record_id=target_id, revision=int(meta["revision"]) + 1)
        self.record_audit(handle, actor=actor, op="revise", allowed=True, http_status=200, code="ok", target=target_id)
        return receipt

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        meta = handle.backend_state["records"].get(target_id)
        if not meta:
            return RecordReceipt(record_id=target_id, revision=None, status="not_found", accepted=False, http_status=404)
        if meta["layer"] == "personal" and meta["owner"] != actor:
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="cross_persona")
        handle.backend_state["records"].pop(target_id)
        self.record_audit(handle, actor=actor, op="retire", allowed=True, http_status=200, code="ok", target=target_id, detail=reason or "")
        return RecordReceipt(record_id=target_id, revision=int(meta["revision"]) + 1, status="retired", accepted=True)
