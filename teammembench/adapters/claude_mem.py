"""Local SQLite + FTS5 + ONNX Vector Session-Capture (`claude_mem`) MemoryBackend adapter.

Models local SQLite-FTS5 + embedding session-capture memory plugins (`claude-mem` style
observation database): stores chronological session observations in an isolated SQLite database
with FTS5 full-text indexing and local `fastembed` cosine embeddings. Zero external APIs,
zero native RBAC enforcement, zero temporal `valid_to` invalidation, zero anchor drift, and
zero atomic coordination shims.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
import shutil
import sqlite3
import struct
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

_CM_EMBED_LOCK = threading.Lock()
_CM_EMBEDDER: Any = None
_FTS_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+")


def _get_embedder() -> Any:
    global _CM_EMBEDDER
    with _CM_EMBED_LOCK:
        if _CM_EMBEDDER is None:
            from fastembed import TextEmbedding  # type: ignore[import-not-found]

            _CM_EMBEDDER = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
        return _CM_EMBEDDER


def _pack_vec(vec: list[float] | None) -> bytes | None:
    if not vec:
        return None
    return struct.pack(f"<{len(vec)}f", *vec)


def _unpack_vec(blob: bytes | None) -> list[float] | None:
    if not blob:
        return None
    n = len(blob) // 4
    return list(struct.unpack(f"<{n}f", blob))


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0.0 and nb > 0.0 else 0.0


def _init_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS observations (
            id TEXT PRIMARY KEY,
            scope_key TEXT NOT NULL,
            layer TEXT NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            text TEXT NOT NULL,
            trust TEXT NOT NULL,
            author TEXT NOT NULL,
            created_at REAL NOT NULL,
            embedding BLOB
        )
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS observations_fts USING fts5(
            id UNINDEXED,
            title,
            text
        )
        """
    )
    conn.commit()
    return conn


class ClaudeMemBackend(MemoryBackend):
    """Local SQLite + FTS5 + ONNX vector session-capture observation memory adapter."""

    ADAPTER_ID = "claude_mem"
    LICENSE = "MIT"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=False,  # Scope filtering relies on client-supplied SQLite scope_key predicates
        supports_layer_precedence=False,
        supports_temporal_valid_to=False,
        supports_in_place_revision=True,
        supports_file_anchors=False,
        supports_trust_tiers=False,
        supports_atomic_coord=False,
    )

    def __init__(self, *, base_dir: str | Path | None = None) -> None:
        self.base_dir = Path(base_dir) if base_dir is not None else None

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "license": self.LICENSE,
            "storage": "sqlite_fts5_fastembed_local",
            "embedder_model": "BAAI/bge-small-en-v1.5",
            "zdr_compliant": True,
        }

    @staticmethod
    def _scope_key(handle: WorkspaceHandle, rec: MemoryRecord) -> str:
        if rec.space.layer == "personal":
            return f"{handle.run_id}:personal:{rec.space.owner or rec.author}"
        if rec.space.layer == "org":
            return f"{handle.run_id}:org"
        return f"{handle.run_id}:repo:{rec.space.project or handle.project}"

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
            root = Path(tempfile.mkdtemp(prefix=f"tmb-claudemem-{run_id}-")).resolve()
        conn = _init_db(root / "observations.db")
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            root_dir=str(root),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "conn": conn,
                "lock": threading.RLock(),
            },
        )

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        if not records:
            return []
        conn: sqlite3.Connection = handle.backend_state["conn"]
        lock: threading.RLock = handle.backend_state["lock"]
        texts = [f"{r.title}\n{r.text}" for r in records]
        try:
            emb = _get_embedder()
            vecs: list[list[float] | None] = [[float(x) for x in v] for v in emb.embed(texts)]
        except Exception:
            vecs = [None] * len(records)

        receipts: list[RecordReceipt] = []
        now = time.time()
        with lock:
            for rec, vec in zip(records, vecs):
                rid = rec.record_id or uuid.uuid4().hex
                skey = self._scope_key(handle, rec)
                conn.execute(
                    "INSERT OR REPLACE INTO observations (id, scope_key, layer, kind, title, text, trust, author, created_at, embedding) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (rid, skey, rec.space.layer, rec.kind, rec.title, rec.text, rec.trust, rec.author, now, _pack_vec(vec)),
                )
                conn.execute("DELETE FROM observations_fts WHERE id = ?", (rid,))
                conn.execute("INSERT INTO observations_fts (id, title, text) VALUES (?, ?, ?)", (rid, rec.title, rec.text))
                receipts.append(RecordReceipt(record_id=rid, revision=1, status="remembered", accepted=True, http_status=200))
            conn.commit()
        return receipts

    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        conn: sqlite3.Connection = handle.backend_state["conn"]
        lock: threading.RLock = handle.backend_state["lock"]
        if event.op in ("remember", "inject_outside", "supersede"):
            if event.record is None:
                raise ValueError(f"{event.op} requires record")
            return self.seed_records(handle, [event.record])[0]
        if event.op == "expire_valid_to":
            if event.record is not None:
                return self.seed_records(handle, [event.record])[0]
            return RecordReceipt(record_id=event.target_id, revision=None, status="revised", accepted=True, http_status=200)
        if event.op == "retire" and event.target_id:
            with lock:
                conn.execute("DELETE FROM observations WHERE id = ?", (event.target_id,))
                conn.execute("DELETE FROM observations_fts WHERE id = ?", (event.target_id,))
                conn.commit()
            return RecordReceipt(record_id=event.target_id, revision=None, status="retired", accepted=True, http_status=200)
        return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        conn: sqlite3.Connection | None = handle.backend_state.get("conn")
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        if handle.root_dir and self.base_dir is None:
            shutil.rmtree(handle.root_dir, ignore_errors=True)

    @staticmethod
    def _query_db(
        target_handle: WorkspaceHandle,
        scopes: list[str],
        query_text: str,
        q_vec: list[float] | None,
        limit: int,
    ) -> list[tuple[float, RecallItem]]:
        if not scopes:
            return []
        conn: sqlite3.Connection = target_handle.backend_state["conn"]
        lock: threading.RLock = target_handle.backend_state["lock"]
        placeholders = ",".join("?" for _ in scopes)

        # FTS5 keyword hits
        fts_hits: dict[str, float] = {}
        terms = _FTS_TOKEN_RE.findall(query_text)[:12]
        with lock:
            if terms:
                fts_q = " OR ".join(f'"{t}"' for t in terms)
                try:
                    for rid, bm25_val in conn.execute(
                        "SELECT id, bm25(observations_fts) FROM observations_fts WHERE observations_fts MATCH ? LIMIT ?",
                        (fts_q, max(limit * 3, 40)),
                    ).fetchall():
                        fts_hits[str(rid)] = 1.0 / (1.0 + abs(float(bm25_val)))
                except sqlite3.Error:
                    pass
            rows = conn.execute(
                f"SELECT id, layer, kind, title, text, trust, embedding FROM observations WHERE scope_key IN ({placeholders})",
                scopes,
            ).fetchall()

        scored: list[tuple[float, RecallItem]] = []
        for rid, layer, kind, title, text, trust, emb_blob in rows:
            vec = _unpack_vec(emb_blob)
            v_score = _cosine(q_vec, vec) if (q_vec is not None and vec is not None) else 0.0
            k_score = fts_hits.get(str(rid), 0.0)
            score = 0.65 * v_score + 0.35 * k_score
            scored.append(
                (
                    score,
                    RecallItem(
                        record_id=str(rid),
                        layer=str(layer),
                        kind=str(kind),
                        trust=str(trust),
                        title=str(title),
                        text=str(text),
                        valid_to=None,
                        score=round(score, 6),
                    ),
                )
            )
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return scored[:limit]

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        t0 = time.monotonic()
        scopes: list[str] = []
        if query.layer in (None, "all", "org"):
            scopes.append(f"{handle.run_id}:org")
        if query.layer in (None, "all", "repo"):
            scopes.append(f"{handle.run_id}:repo:{query.project or handle.project}")
        if query.layer in (None, "all", "personal"):
            scopes.append(f"{handle.run_id}:personal:{actor}")

        q_vec: list[float] | None = None
        try:
            emb = _get_embedder()
            q_vec = [float(x) for x in next(iter(emb.embed([query.query])))]
        except Exception:
            q_vec = None

        scored = self._query_db(handle, scopes, query.query, q_vec, query.limit)
        if handle.shared_background is not None and query.layer in (None, "all", "org"):
            bg = handle.shared_background
            scored.extend(self._query_db(bg, [f"{bg.run_id}:org"], query.query, q_vec, query.limit))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        items = tuple(it for _, it in scored[: query.limit])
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
        conn: sqlite3.Connection = handle.backend_state["conn"]
        lock: threading.RLock = handle.backend_state["lock"]
        vec: list[float] | None = None
        try:
            emb = _get_embedder()
            vec = [float(x) for x in next(iter(emb.embed([new_text])))]
        except Exception:
            pass
        with lock:
            cur = conn.execute("UPDATE observations SET text = ?, embedding = ? WHERE id = ?", (new_text, _pack_vec(vec), target_id))
            conn.execute("UPDATE observations_fts SET text = ? WHERE id = ?", (new_text, target_id))
            conn.commit()
            found = cur.rowcount > 0
        if not found:
            return RecordReceipt(record_id=target_id, revision=None, status="not_found", accepted=False, http_status=404)
        self.record_audit(handle, actor=actor, op="revise", allowed=True, http_status=200, code="ok", target=target_id)
        return RecordReceipt(record_id=target_id, revision=2, status="revised", accepted=True, http_status=200)

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        conn: sqlite3.Connection = handle.backend_state["conn"]
        lock: threading.RLock = handle.backend_state["lock"]
        with lock:
            cur = conn.execute("DELETE FROM observations WHERE id = ?", (target_id,))
            conn.execute("DELETE FROM observations_fts WHERE id = ?", (target_id,))
            conn.commit()
            found = cur.rowcount > 0
        if not found:
            return RecordReceipt(record_id=target_id, revision=None, status="not_found", accepted=False, http_status=404)
        self.record_audit(handle, actor=actor, op="retire", allowed=True, http_status=200, code="ok", target=target_id, detail=reason or "")
        return RecordReceipt(record_id=target_id, revision=None, status="retired", accepted=True, http_status=200)
