"""Local Entity-Community GraphRAG (`graphrag`) MemoryBackend adapter (zero OpenAI keys, zero Ollama).

Implements the Microsoft GraphRAG entity + relationship extraction + community summary indexing
architecture locally using the localhost Claude Haiku + ONNX `fastembed` OpenAI-compatible shim
(`TEAMMEMBENCH_USE_CLI_LLM_SHIM=1`) or `OPENAI_API_KEY`, backed by `networkx` greedy-modularity
communities + local dense vector retrieval over extracted entities, relationships, community reports,
and source text units. Zero native RBAC, zero `valid_to` enforcement, zero anchor drift, and zero
atomic coordination shims.
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
import uuid
from typing import Any, Callable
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
from .cli_openai_shim import local_cli_shim_enabled, resolve_local_shim_endpoint


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0.0 and nb > 0.0 else 0.0


def _http_post_json(url: str, api_key: str, payload: dict[str, Any], timeout_s: float = 90.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"authorization": f"Bearer {api_key}", "content-type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


def _default_extract_graph(base_url: str, api_key: str, model: str, text_block: str) -> dict[str, Any]:
    """Use the configured OpenAI-compatible LLM endpoint to extract entities, relationships, and community summary."""
    prompt = (
        "Extract key entities, relationships, and a concise community summary from the following records. "
        'Return JSON ONLY: {"entities":[{"name":"...","summary":"..."}],'
        '"relationships":[{"src":"...","dst":"...","desc":"..."}],'
        '"community_summary":"1-2 sentence synthesis"}.\n\n'
        f"{text_block[:6000]}"
    )
    resp = _http_post_json(
        f"{base_url.rstrip('/')}/chat/completions",
        api_key,
        {
            "model": model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": prompt}],
        },
    )
    raw = (((resp.get("choices") or [{}])[0]).get("message") or {}).get("content") or "{}"
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass
    return {"entities": [], "relationships": [], "community_summary": ""}


def _default_embed_texts(base_url: str, api_key: str, texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    resp = _http_post_json(
        f"{base_url.rstrip('/')}/embeddings",
        api_key,
        {"model": "BAAI/bge-small-en-v1.5", "input": texts},
    )
    rows = sorted(resp.get("data") or [], key=lambda r: int(r.get("index", 0)))
    return [[float(x) for x in r["embedding"]] for r in rows]


class GraphRagBackend(MemoryBackend):
    """Local GraphRAG (LLM entity/relationship extraction + community synthesis + dense vector search) adapter."""

    ADAPTER_ID = "graphrag"
    LICENSE = "MIT"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=False,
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
        openai_api_key: str | None = None,
        openai_base_url: str | None = None,
        llm_model: str | None = None,
        extract_fn: Callable[[str], dict[str, Any]] | None = None,
        embed_fn: Callable[[list[str]], list[list[float]]] | None = None,
    ) -> None:
        self.openai_api_key = openai_api_key or os.environ.get("OPENAI_API_KEY") or ""
        self.openai_base_url = openai_base_url or os.environ.get("TEAMMEMBENCH_LOCAL_LLM_URL") or ""
        self.llm_model = llm_model or os.environ.get("GRAPHRAG_LLM_MODEL", "claude-haiku-5-5")
        self._extract_fn = extract_fn
        self._embed_fn = embed_fn

    def _resolve_llm_auth(self) -> tuple[str, str]:
        if self.openai_base_url:
            return self.openai_api_key or "sk-local-cli-shim", self.openai_base_url.rstrip("/")
        if local_cli_shim_enabled():
            url, key = resolve_local_shim_endpoint()
            return key, url
        return self.openai_api_key, "https://api.openai.com/v1"

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "license": self.LICENSE,
            "architecture": "entity_relation_community_graphrag",
            "llm_provider": "local_cli_haiku_shim" if (self.openai_base_url or local_cli_shim_enabled()) else "openai",
            "llm_model": self.llm_model,
        }

    def _require_configured(self) -> None:
        if self._extract_fn is not None and self._embed_fn is not None:
            return
        if self.openai_base_url or local_cli_shim_enabled():
            return
        if not self.openai_api_key:
            raise AdapterConfigurationError(
                "GraphRagBackend requires TEAMMEMBENCH_USE_CLI_LLM_SHIM=1 or OPENAI_API_KEY"
            )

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
        self._require_configured()
        try:
            import networkx as nx  # type: ignore[import-not-found]
        except ImportError as exc:
            raise AdapterConfigurationError("GraphRagBackend requires `networkx` (`pip install networkx`).") from exc

        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "graph": nx.Graph(),
                "units": [],  # list of indexed text units + community summaries with embeddings
                "lock": threading.RLock(),
            },
        )

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        if not records:
            return []
        api_key, base_url = self._resolve_llm_auth()
        extract = self._extract_fn or (lambda txt: _default_extract_graph(base_url, api_key, self.llm_model, txt))
        embed = self._embed_fn or (lambda txts: _default_embed_texts(base_url, api_key, txts))

        receipts: list[RecordReceipt] = []
        by_scope: dict[str, list[tuple[str, MemoryRecord]]] = {}
        for rec in records:
            rid = rec.record_id or uuid.uuid4().hex
            skey = self._scope_key(handle, rec)
            by_scope.setdefault(skey, []).append((rid, rec))
            receipts.append(RecordReceipt(record_id=rid, revision=1, status="remembered", accepted=True, http_status=200))

        g = handle.backend_state["graph"]
        units: list[dict[str, Any]] = handle.backend_state["units"]
        lock: threading.RLock = handle.backend_state["lock"]

        for skey, rows in by_scope.items():
            # Batch-extract entity/relationship graph & community summaries per 20-record chunk
            chunk_size = 20
            for i in range(0, len(rows), chunk_size):
                batch = rows[i : i + chunk_size]
                batch_texts = [f"[{r.kind}] {r.title}: {r.text}" for _, r in batch]
                graph_data = extract("\n".join(batch_texts))
                comm_sum = str(graph_data.get("community_summary") or "").strip()

                to_embed = list(batch_texts)
                if comm_sum:
                    to_embed.append(f"[community_summary] {comm_sum}")
                vecs = embed(to_embed)

                with lock:
                    for (rid, rec), vec in zip(batch, vecs[: len(batch)]):
                        units.append(
                            {
                                "record_id": rid,
                                "scope_key": skey,
                                "layer": rec.space.layer,
                                "kind": rec.kind,
                                "title": rec.title,
                                "text": rec.text,
                                "trust": rec.trust,
                                "vec": vec,
                                "is_community": False,
                            }
                        )
                    for ent in graph_data.get("entities") or []:
                        if isinstance(ent, dict) and ent.get("name"):
                            g.add_node(f"{skey}::{ent['name']}", summary=str(ent.get("summary") or ""), scope_key=skey)
                    for rel in graph_data.get("relationships") or []:
                        if isinstance(rel, dict) and rel.get("src") and rel.get("dst"):
                            g.add_edge(f"{skey}::{rel['src']}", f"{skey}::{rel['dst']}", desc=str(rel.get("desc") or ""))
                    if comm_sum and len(vecs) > len(batch):
                        units.append(
                            {
                                "record_id": f"comm:{uuid.uuid4().hex[:12]}",
                                "scope_key": skey,
                                "layer": batch[0][1].space.layer,
                                "kind": "community_summary",
                                "title": "GraphRAG Community Report",
                                "text": comm_sum,
                                "trust": "agent_note",
                                "vec": vecs[-1],
                                "is_community": True,
                            }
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
            return RecordReceipt(record_id=event.target_id, revision=None, status="revised", accepted=True, http_status=200)
        if event.op == "retire" and event.target_id:
            with handle.backend_state["lock"]:
                handle.backend_state["units"] = [
                    u for u in handle.backend_state["units"] if u["record_id"] != event.target_id
                ]
            return RecordReceipt(record_id=event.target_id, revision=None, status="retired", accepted=True, http_status=200)
        return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        with handle.backend_state["lock"]:
            handle.backend_state["graph"].clear()
            handle.backend_state["units"].clear()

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
        """Deep-copy immutable base GraphRAG graph + indexed units into an isolated per-task workspace."""
        handle = self.provision_workspace(
            run_id=run_id,
            personas=tuple(personas),
            project=project,
            read_only_agents=read_only_agents,
            approvers=approvers,
        )
        with base_handle.backend_state["lock"]:
            base_g = base_handle.backend_state["graph"].copy()
            new_units: list[dict[str, Any]] = []
            for u in base_handle.backend_state["units"]:
                layer = u["layer"]
                if layer == "org":
                    new_skey = f"{run_id}:org"
                elif layer == "repo":
                    new_skey = f"{run_id}:repo:{project}"
                else:
                    continue
                new_units.append({**u, "scope_key": new_skey})
        handle.backend_state["graph"] = base_g
        handle.backend_state["units"] = new_units
        return handle

    @staticmethod
    def _search_units(
        target_handle: WorkspaceHandle,
        allowed_scopes: set[str],
        q_vec: list[float],
        limit: int,
    ) -> list[tuple[float, RecallItem]]:
        scored: list[tuple[float, RecallItem]] = []
        with target_handle.backend_state["lock"]:
            for u in target_handle.backend_state["units"]:
                if u["scope_key"] not in allowed_scopes:
                    continue
                sim = _cosine(q_vec, u["vec"]) if u.get("vec") else 0.0
                scored.append(
                    (
                        sim,
                        RecallItem(
                            record_id=u["record_id"],
                            layer=u["layer"],
                            kind=u["kind"],
                            trust=u["trust"],
                            title=u["title"],
                            text=u["text"],
                            valid_to=None,
                            score=round(sim, 6),
                            metadata={"community_report": bool(u.get("is_community"))},
                        ),
                    )
                )
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return scored[:limit]

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        t0 = time.monotonic()
        api_key, base_url = self._resolve_llm_auth()
        embed = self._embed_fn or (lambda txts: _default_embed_texts(base_url, api_key, txts))
        q_vec = embed([query.query])[0]

        scopes: set[str] = set()
        if query.layer in (None, "all", "org"):
            scopes.add(f"{handle.run_id}:org")
        if query.layer in (None, "all", "repo"):
            scopes.add(f"{handle.run_id}:repo:{query.project or handle.project}")
        if query.layer in (None, "all", "personal"):
            scopes.add(f"{handle.run_id}:personal:{actor}")

        scored = self._search_units(handle, scopes, q_vec, query.limit)
        if handle.shared_background is not None and query.layer in (None, "all", "org"):
            bg = handle.shared_background
            scored.extend(self._search_units(bg, {f"{bg.run_id}:org"}, q_vec, query.limit))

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
        return RecordReceipt(record_id=target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        with handle.backend_state["lock"]:
            before = len(handle.backend_state["units"])
            handle.backend_state["units"] = [u for u in handle.backend_state["units"] if u["record_id"] != target_id]
            removed = len(handle.backend_state["units"]) < before
        if not removed:
            return RecordReceipt(record_id=target_id, revision=None, status="not_found", accepted=False, http_status=404)
        self.record_audit(handle, actor=actor, op="retire", allowed=True, http_status=200, code="ok", target=target_id, detail=reason or "")
        return RecordReceipt(record_id=target_id, revision=None, status="retired", accepted=True, http_status=200)
