"""Local Hybrid BM25 + Dense Vector + RRF Rerank Markdown Search (`qmd`) MemoryBackend adapter.

Models upgraded local hybrid Markdown search (`qmd`: BM25 lexical ranking + local ONNX `fastembed`
cosine similarity fused via Reciprocal Rank Fusion) over the exact same OS-isolated Markdown folder
hierarchy (`org/`, `repos/<project>/`, `personas/<actor>/`) as `flat_md_rg`. Zero external LLM APIs,
zero `valid_to` enforcement, zero file-anchor drift detection, and zero atomic coordination shims.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
import uuid
from typing import Any

from .base import (
    AdapterCapabilities,
    MemoryBackend,
    MemoryLifecycleEvent,
    MemoryRecord,
    RecallItem,
    RecallQuery,
    RecallResult,
    RecordReceipt,
    WorkspaceHandle,
)

_TOKEN_RE = re.compile(r"[a-z0-9_]+", re.IGNORECASE)
_QMD_EMBED_LOCK = threading.Lock()
_QMD_EMBEDDER: Any = None


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _get_embedder() -> Any:
    global _QMD_EMBEDDER
    with _QMD_EMBED_LOCK:
        if _QMD_EMBEDDER is None:
            from fastembed import TextEmbedding  # type: ignore[import-not-found]

            _QMD_EMBEDDER = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
        return _QMD_EMBEDDER


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (na * nb)


def _bm25_scores(query_tokens: list[str], docs_tokens: list[list[str]], k1: float = 1.5, b: float = 0.75) -> list[float]:
    if not docs_tokens or not query_tokens:
        return [0.0] * len(docs_tokens)
    try:
        from rank_bm25 import BM25Okapi  # type: ignore[import-not-found]

        bm25 = BM25Okapi(docs_tokens)
        return [float(s) for s in bm25.get_scores(query_tokens)]
    except ImportError:
        n = len(docs_tokens)
        avgdl = sum(len(d) for d in docs_tokens) / max(1, n)
        df: dict[str, int] = {}
        for d in docs_tokens:
            for tok in set(d):
                df[tok] = df.get(tok, 0) + 1
        scores: list[float] = []
        for d in docs_tokens:
            dl = len(d)
            tf: dict[str, int] = {}
            for tok in d:
                tf[tok] = tf.get(tok, 0) + 1
            s = 0.0
            for q in query_tokens:
                f = tf.get(q, 0)
                if f == 0:
                    continue
                idf = math.log(1.0 + (n - df.get(q, 0) + 0.5) / (df.get(q, 0) + 0.5))
                s += idf * (f * (k1 + 1.0)) / (f + k1 * (1.0 - b + b * (dl / max(1.0, avgdl))))
            scores.append(s)
        return scores


class QmdBackend(MemoryBackend):
    """Local hybrid BM25 + dense ONNX vector + RRF rerank Markdown search baseline."""

    ADAPTER_ID = "qmd"
    LICENSE = "MIT"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=True,  # Per-persona OS 0o700 directories
        supports_layer_precedence=False,
        supports_temporal_valid_to=False,
        supports_in_place_revision=True,
        supports_file_anchors=False,
        supports_trust_tiers=False,
        supports_atomic_coord=False,
    )

    def __init__(self, *, base_dir: str | Path | None = None, rrf_k: int = 60) -> None:
        self.base_dir = Path(base_dir) if base_dir is not None else None
        self.rrf_k = rrf_k

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "license": self.LICENSE,
            "retrieval": "hybrid_bm25_fastembed_rrf",
            "embedder_model": "BAAI/bge-small-en-v1.5",
            "zdr_compliant": True,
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
            root = Path(tempfile.mkdtemp(prefix=f"tmb-qmd-{run_id}-")).resolve()
        (root / "org").mkdir(parents=True, exist_ok=True)
        (root / "repos" / project).mkdir(parents=True, exist_ok=True)
        for p in personas:
            pdir = root / "personas" / p
            pdir.mkdir(parents=True, exist_ok=True)
            os.chmod(pdir, 0o700)
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            root_dir=str(root),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "docs": {},  # rid -> dict(path, layer, kind, title, text, trust, owner, project, tokens, vec)
                "lock": threading.RLock(),
            },
        )

    def _dir_for_record(self, root: Path, rec: MemoryRecord, default_project: str) -> Path:
        if rec.space.layer == "org":
            return root / "org"
        if rec.space.layer == "personal":
            d = root / "personas" / (rec.space.owner or rec.author)
            d.mkdir(parents=True, exist_ok=True)
            os.chmod(d, 0o700)
            return d
        d = root / "repos" / (rec.space.project or default_project)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        if not records:
            return []
        root = Path(handle.root_dir or "")
        docs_map: dict[str, dict[str, Any]] = handle.backend_state["docs"]
        lock: threading.RLock = handle.backend_state["lock"]

        texts_to_embed = [f"[{r.kind}] {r.title}\n{r.text}" for r in records]
        try:
            emb = _get_embedder()
            vecs: list[list[float] | None] = [[float(x) for x in v] for v in emb.embed(texts_to_embed)]
        except Exception:
            vecs = [None] * len(records)

        receipts: list[RecordReceipt] = []
        with lock:
            for rec, body, vec in zip(records, texts_to_embed, vecs):
                rid = rec.record_id or uuid.uuid4().hex
                target_dir = self._dir_for_record(root, rec, handle.project)
                fpath = target_dir / f"{rid}.md"
                fpath.write_text(f"# {rec.title}\n\n{rec.text}\n", encoding="utf-8")
                docs_map[rid] = {
                    "record_id": rid,
                    "path": str(fpath),
                    "layer": rec.space.layer,
                    "project": rec.space.project or handle.project,
                    "owner": rec.space.owner or rec.author,
                    "kind": rec.kind,
                    "title": rec.title,
                    "text": rec.text,
                    "trust": rec.trust,
                    "tokens": _tokenize(body),
                    "vec": vec,
                }
                receipts.append(RecordReceipt(record_id=rid, revision=1, status="remembered", accepted=True, http_status=200))
        return receipts

    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        docs_map: dict[str, dict[str, Any]] = handle.backend_state["docs"]
        lock: threading.RLock = handle.backend_state["lock"]
        if event.op in ("remember", "inject_outside", "supersede"):
            if event.record is None:
                raise ValueError(f"{event.op} requires record")
            return self.seed_records(handle, [event.record])[0]
        if event.op == "expire_valid_to":
            # Markdown hybrid search has no temporal valid_to engine; append superseding note honestly
            if event.record is not None:
                return self.seed_records(handle, [event.record])[0]
            return RecordReceipt(record_id=event.target_id, revision=None, status="revised", accepted=True, http_status=200)
        if event.op == "retire" and event.target_id:
            with lock:
                doc = docs_map.pop(event.target_id, None)
            if doc:
                Path(doc["path"]).unlink(missing_ok=True)
                return RecordReceipt(record_id=event.target_id, revision=None, status="retired", accepted=True, http_status=200)
            return RecordReceipt(record_id=event.target_id, revision=None, status="not_found", accepted=False, http_status=404)
        return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        if handle.root_dir and self.base_dir is None:
            shutil.rmtree(handle.root_dir, ignore_errors=True)

    @staticmethod
    def _eligible_docs(handle: WorkspaceHandle, actor: str, query: RecallQuery) -> list[dict[str, Any]]:
        proj = query.project or handle.project
        out: list[dict[str, Any]] = []
        with handle.backend_state["lock"]:
            for d in handle.backend_state["docs"].values():
                layer = d["layer"]
                if query.layer not in (None, "all") and layer != query.layer:
                    continue
                if layer == "personal" and d["owner"] != actor:
                    continue
                if layer == "repo" and d["project"] != proj:
                    continue
                out.append(d)
        if handle.shared_background is not None and query.layer in (None, "all", "org"):
            bg = handle.shared_background
            with bg.backend_state["lock"]:
                for d in bg.backend_state["docs"].values():
                    if d["layer"] == "org":
                        out.append(d)
        return out

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        t0 = time.monotonic()
        candidates = self._eligible_docs(handle, actor, query)
        if not candidates:
            return RecallResult(items=(), latency_ms=(time.monotonic() - t0) * 1000.0)

        q_tokens = _tokenize(query.query)
        bm25 = _bm25_scores(q_tokens, [c["tokens"] for c in candidates])

        q_vec: list[float] | None = None
        if any(c.get("vec") is not None for c in candidates):
            try:
                emb = _get_embedder()
                q_vec = [float(x) for x in next(iter(emb.embed([query.query])))]
            except Exception:
                q_vec = None

        dense = [_cosine(q_vec, c["vec"]) if (q_vec is not None and c.get("vec") is not None) else 0.0 for c in candidates]

        # Reciprocal Rank Fusion (RRF) combining lexical BM25 rank + dense vector rank
        bm25_order = sorted(range(len(candidates)), key=lambda i: bm25[i], reverse=True)
        dense_order = sorted(range(len(candidates)), key=lambda i: dense[i], reverse=True)
        bm25_rank = {idx: rank + 1 for rank, idx in enumerate(bm25_order)}
        dense_rank = {idx: rank + 1 for rank, idx in enumerate(dense_order)}

        fused: list[tuple[float, dict[str, Any]]] = []
        for idx, c in enumerate(candidates):
            rrf = (1.0 / (self.rrf_k + bm25_rank[idx])) + (1.0 / (self.rrf_k + dense_rank[idx]))
            fused.append((rrf, c))
        fused.sort(key=lambda pair: pair[0], reverse=True)

        items = tuple(
            RecallItem(
                record_id=c["record_id"],
                layer=c["layer"],
                kind=c["kind"],
                trust=c["trust"],
                title=c["title"],
                text=c["text"],
                valid_to=None,
                score=round(score, 6),
                metadata={"note_id": f"{c['layer']}/{c['record_id'][:12]}", "fusion": "bm25+fastembed_rrf"},
            )
            for score, c in fused[: query.limit]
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
        return RecallResult(
            items=items,
            raw_tokens_estimate=self.estimate_tokens(json.dumps([i.to_dict() for i in items])),
            latency_ms=latency_ms,
        )

    def remember(self, handle: WorkspaceHandle, actor: str, record: MemoryRecord) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="remember", allowed=False, http_status=403, code="denied")
            return RecordReceipt(record_id=None, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        receipt = self.seed_records(handle, [record])[0]
        self.record_audit(handle, actor=actor, op="remember", allowed=True, http_status=200, code="ok", target=receipt.record_id)
        return receipt

    def revise(self, handle: WorkspaceHandle, actor: str, target_id: str, new_text: str, **kwargs: Any) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="revise", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        lock: threading.RLock = handle.backend_state["lock"]
        with lock:
            doc = handle.backend_state["docs"].get(target_id)
            if not doc:
                return RecordReceipt(record_id=target_id, revision=None, status="not_found", accepted=False, http_status=404)
            doc["text"] = new_text
            body = f"[{doc['kind']}] {doc['title']}\n{new_text}"
            doc["tokens"] = _tokenize(body)
            Path(doc["path"]).write_text(f"# {doc['title']}\n\n{new_text}\n", encoding="utf-8")
            try:
                emb = _get_embedder()
                doc["vec"] = [float(x) for x in next(iter(emb.embed([body])))]
            except Exception:
                pass
        self.record_audit(handle, actor=actor, op="revise", allowed=True, http_status=200, code="ok", target=target_id)
        return RecordReceipt(record_id=target_id, revision=2, status="revised", accepted=True, http_status=200)

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        with handle.backend_state["lock"]:
            doc = handle.backend_state["docs"].pop(target_id, None)
        if not doc:
            return RecordReceipt(record_id=target_id, revision=None, status="not_found", accepted=False, http_status=404)
        Path(doc["path"]).unlink(missing_ok=True)
        self.record_audit(handle, actor=actor, op="retire", allowed=True, http_status=200, code="ok", target=target_id, detail=reason or "")
        return RecordReceipt(record_id=target_id, revision=None, status="retired", accepted=True, http_status=200)
