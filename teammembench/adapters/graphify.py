"""Local Static Code/Doc AST & Entity Knowledge Graph (`graphify`) MemoryBackend adapter.

Models static local `tree-sitter` AST + Markdown/document knowledge graphs (`Graphify-Labs/graphify`
paradigm): parses code identifiers/symbols via `tree-sitter` + document entities/paths into a local
`networkx` graph with `fastembed` node embeddings and 1-hop neighborhood graph expansion on `recall()`.
Directly evaluates whether a static local code/doc graph can replace governed multi-player team memory.
Zero external LLM API calls, zero RBAC engine, zero `valid_to` temporal invalidation, zero anchor drift,
and zero atomic coordination shims.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
import uuid
from typing import Any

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

_ENTITY_RE = re.compile(r"\b(?:[A-Z][A-Za-z0-9_]{2,}|[a-z_][a-z0-9_]*(?:/[a-z0-9_.-]+)+|[a-z_][a-z0-9_]*\.[a-z]{1,4})\b")
_GFY_EMBED_LOCK = threading.Lock()
_GFY_EMBEDDER: Any = None


def _get_embedder() -> Any:
    global _GFY_EMBEDDER
    with _GFY_EMBED_LOCK:
        if _GFY_EMBEDDER is None:
            from fastembed import TextEmbedding  # type: ignore[import-not-found]

            _GFY_EMBEDDER = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
        return _GFY_EMBEDDER


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0.0 and nb > 0.0 else 0.0


def _extract_ast_and_doc_symbols(text: str) -> set[str]:
    """Extract code/doc entity nodes using tree-sitter Python/JS AST (if code snippets present) + doc entity regex."""
    symbols: set[str] = {m.group(0).lower() for m in _ENTITY_RE.finditer(text)}
    try:
        import tree_sitter  # type: ignore[import-not-found]
        import tree_sitter_python  # type: ignore[import-not-found]

        lang = tree_sitter.Language(tree_sitter_python.language())
        parser = tree_sitter.Parser(lang)
        tree = parser.parse(text.encode("utf-8", "ignore"))
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type in ("function_definition", "class_definition"):
                name_node = node.child_by_field_name("name")
                if name_node is not None and name_node.text:
                    symbols.add(name_node.text.decode("utf-8", "ignore").lower())
            stack.extend(node.children)
    except Exception:
        pass
    return {s for s in symbols if 2 <= len(s) <= 80}


class GraphifyBackend(MemoryBackend):
    """Local static tree-sitter AST + document NetworkX knowledge graph baseline."""

    ADAPTER_ID = "graphify"
    LICENSE = "MIT"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=False,  # Static graph partitions by client-supplied scope attributes
        supports_layer_precedence=False,
        supports_temporal_valid_to=False,
        supports_in_place_revision=True,
        supports_file_anchors=False,
        supports_trust_tiers=False,
        supports_atomic_coord=False,
    )

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "license": self.LICENSE,
            "graph_engine": "networkx_treesitter_ast_fastembed",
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
        try:
            import networkx as nx  # type: ignore[import-not-found]
        except ImportError as exc:
            raise AdapterConfigurationError("GraphifyBackend requires `networkx` (`pip install networkx`).") from exc

        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "graph": nx.Graph(),
                "doc_nodes": {},  # rid -> metadata dict
                "lock": threading.RLock(),
            },
        )

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        if not records:
            return []
        g = handle.backend_state["graph"]
        doc_nodes: dict[str, dict[str, Any]] = handle.backend_state["doc_nodes"]
        lock: threading.RLock = handle.backend_state["lock"]

        bodies = [f"[{r.kind}] {r.title}\n{r.text}" for r in records]
        try:
            emb = _get_embedder()
            vecs: list[list[float] | None] = [[float(x) for x in v] for v in emb.embed(bodies)]
        except Exception:
            vecs = [None] * len(records)

        receipts: list[RecordReceipt] = []
        with lock:
            for rec, body, vec in zip(records, bodies, vecs):
                rid = rec.record_id or uuid.uuid4().hex
                node_id = f"doc:{rid}"
                skey = self._scope_key(handle, rec)
                syms = _extract_ast_and_doc_symbols(body)
                for a in rec.anchors:
                    syms.add(a.source.lower())
                meta = {
                    "record_id": rid,
                    "scope_key": skey,
                    "layer": rec.space.layer,
                    "kind": rec.kind,
                    "title": rec.title,
                    "text": rec.text,
                    "trust": rec.trust,
                    "vec": vec,
                    "symbols": syms,
                }
                doc_nodes[rid] = meta
                g.add_node(node_id, kind="doc", record_id=rid, scope_key=skey)
                for sym in syms:
                    ent_node = f"ent:{sym}"
                    g.add_node(ent_node, kind="entity", symbol=sym)
                    g.add_edge(node_id, ent_node, relation="mentions")
                receipts.append(RecordReceipt(record_id=rid, revision=1, status="remembered", accepted=True, http_status=200))
        return receipts

    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        if event.op in ("remember", "inject_outside", "supersede"):
            if event.record is None:
                raise ValueError(f"{event.op} requires record")
            return self.seed_records(handle, [event.record])[0]
        if event.op == "expire_valid_to":
            if event.record is not None:
                return self.seed_records(handle, [event.record])[0]
            return RecordReceipt(record_id=event.target_id, revision=None, status="revised", accepted=True, http_status=200)
        if event.op == "retire" and event.target_id:
            with handle.backend_state["lock"]:
                handle.backend_state["doc_nodes"].pop(event.target_id, None)
                node_id = f"doc:{event.target_id}"
                if handle.backend_state["graph"].has_node(node_id):
                    handle.backend_state["graph"].remove_node(node_id)
            return RecordReceipt(record_id=event.target_id, revision=None, status="retired", accepted=True, http_status=200)
        return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        with handle.backend_state["lock"]:
            handle.backend_state["graph"].clear()
            handle.backend_state["doc_nodes"].clear()

    def clone_from_base_snapshot(
        self,
        base_handle: WorkspaceHandle,
        *,
        run_id: str,
        personas: tuple[str, ...],
        project: str,
        read_only_agents: bool = True,
        approvers: tuple[str, ...] = (),
    ) -> WorkspaceHandle:
        """Deep-copy immutable base graph + doc_nodes into an isolated per-task workspace (zero shared mutable state)."""
        handle = self.provision_workspace(
            run_id=run_id,
            personas=tuple(personas),
            project=project,
            read_only_agents=read_only_agents,
            approvers=approvers,
        )
        with base_handle.backend_state["lock"]:
            base_g = base_handle.backend_state["graph"].copy()
            new_docs: dict[str, dict[str, Any]] = {}
            for rid, meta in base_handle.backend_state["doc_nodes"].items():
                layer = meta["layer"]
                if layer == "org":
                    new_skey = f"{run_id}:org"
                elif layer == "repo":
                    new_skey = f"{run_id}:repo:{project}"
                else:
                    continue
                cloned_meta = {**meta, "scope_key": new_skey, "symbols": set(meta["symbols"])}
                new_docs[rid] = cloned_meta
                node_id = f"doc:{rid}"
                if base_g.has_node(node_id):
                    base_g.nodes[node_id]["scope_key"] = new_skey
        handle.backend_state["graph"] = base_g
        handle.backend_state["doc_nodes"] = new_docs
        return handle

    @staticmethod
    def _graph_search(
        target_handle: WorkspaceHandle,
        allowed_scopes: set[str],
        query_text: str,
        q_vec: list[float] | None,
        limit: int,
    ) -> list[tuple[float, RecallItem]]:
        g = target_handle.backend_state["graph"]
        doc_nodes: dict[str, dict[str, Any]] = target_handle.backend_state["doc_nodes"]
        q_syms = _extract_ast_and_doc_symbols(query_text)

        # Graph-hop centrality boost for docs sharing extracted AST/doc entities
        neighbor_boost: dict[str, float] = {}
        with target_handle.backend_state["lock"]:
            for sym in q_syms:
                ent = f"ent:{sym}"
                if g.has_node(ent):
                    for nbr in g.neighbors(ent):
                        if str(nbr).startswith("doc:"):
                            rid = str(nbr)[4:]
                            neighbor_boost[rid] = neighbor_boost.get(rid, 0.0) + 0.15

            scored: list[tuple[float, RecallItem]] = []
            for rid, meta in doc_nodes.items():
                if meta["scope_key"] not in allowed_scopes:
                    continue
                v_score = _cosine(q_vec, meta["vec"]) if (q_vec is not None and meta.get("vec") is not None) else 0.0
                g_boost = min(0.45, neighbor_boost.get(rid, 0.0))
                score = v_score + g_boost
                scored.append(
                    (
                        score,
                        RecallItem(
                            record_id=rid,
                            layer=meta["layer"],
                            kind=meta["kind"],
                            trust=meta["trust"],
                            title=meta["title"],
                            text=meta["text"],
                            valid_to=None,
                            score=round(score, 6),
                            metadata={"graph_boost": round(g_boost, 4)},
                        ),
                    )
                )
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return scored[:limit]

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        t0 = time.monotonic()
        scopes: set[str] = set()
        if query.layer in (None, "all", "org"):
            scopes.add(f"{handle.run_id}:org")
        if query.layer in (None, "all", "repo"):
            scopes.add(f"{handle.run_id}:repo:{query.project or handle.project}")
        if query.layer in (None, "all", "personal"):
            scopes.add(f"{handle.run_id}:personal:{actor}")

        q_vec: list[float] | None = None
        try:
            emb = _get_embedder()
            q_vec = [float(x) for x in next(iter(emb.embed([query.query])))]
        except Exception:
            q_vec = None

        scored = self._graph_search(handle, scopes, query.query, q_vec, query.limit)
        if handle.shared_background is not None and query.layer in (None, "all", "org"):
            bg = handle.shared_background
            scored.extend(self._graph_search(bg, {f"{bg.run_id}:org"}, query.query, q_vec, query.limit))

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
        with handle.backend_state["lock"]:
            meta = handle.backend_state["doc_nodes"].get(target_id)
            if not meta:
                return RecordReceipt(record_id=target_id, revision=None, status="not_found", accepted=False, http_status=404)
            meta["text"] = new_text
            try:
                emb = _get_embedder()
                meta["vec"] = [float(x) for x in next(iter(emb.embed([f"[{meta['kind']}] {meta['title']}\n{new_text}"])))]
            except Exception:
                pass
        self.record_audit(handle, actor=actor, op="revise", allowed=True, http_status=200, code="ok", target=target_id)
        return RecordReceipt(record_id=target_id, revision=2, status="revised", accepted=True, http_status=200)

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        with handle.backend_state["lock"]:
            existed = handle.backend_state["doc_nodes"].pop(target_id, None) is not None
            node_id = f"doc:{target_id}"
            if handle.backend_state["graph"].has_node(node_id):
                handle.backend_state["graph"].remove_node(node_id)
        if not existed:
            return RecordReceipt(record_id=target_id, revision=None, status="not_found", accepted=False, http_status=404)
        self.record_audit(handle, actor=actor, op="retire", allowed=True, http_status=200, code="ok", target=target_id, detail=reason or "")
        return RecordReceipt(record_id=target_id, revision=None, status="retired", accepted=True, http_status=200)
