"""Contract tests for MemoryBackend adapters."""

from __future__ import annotations

import pytest

from teammembench.adapters import (
    AdapterConfigurationError,
    ChromaRagBackend,
    CogneeBackend,
    CoordClaim,
    FlatMdRipgrepBackend,
    GraphitiBackend,
    HarnessAutoMdBackend,
    HindsightBackend,
    LangMemBackend,
    LettaBackend,
    Mem0OssBackend,
    MemoryLifecycleEvent,
    MemoryRecord,
    MemorySpace,
    NoMemoryBackend,
    OpenVikingBackend,
    RecallQuery,
    UnsupportedCapabilityError,
    get_adapter,
    list_adapters,
)


def test_adapter_registry_and_capabilities() -> None:
    adapters = {a["id"]: a for a in list_adapters()}
    assert set(adapters.keys()) == {
        "chroma_rag",
        "claude_mem",
        "cognee",
        "flat_md_rg",
        "graphify",
        "graphiti",
        "graphrag",
        "harness_auto_md",
        "hindsight",
        "langmem",
        "letta",
        "lightrag",
        "mem0",
        "mem0_oss",
        "no_memory",
        "openviking",
        "plain_bm25",
        "qmd",
        "supermemory",
    }
    assert adapters["plain_bm25"]["capabilities"]["supports_rbac"] is True  # type: ignore[index]
    assert adapters["plain_bm25"]["capabilities"]["supports_temporal_valid_to"] is False  # type: ignore[index]
    assert adapters["graphiti"]["capabilities"]["supports_temporal_valid_to"] is True  # type: ignore[index]
    assert adapters["graphiti"]["capabilities"]["supports_atomic_coord"] is False  # type: ignore[index]
    assert adapters["qmd"]["capabilities"]["supports_rbac"] is True  # type: ignore[index]
    assert adapters["qmd"]["capabilities"]["supports_temporal_valid_to"] is False  # type: ignore[index]
    assert adapters["claude_mem"]["capabilities"]["supports_in_place_revision"] is True  # type: ignore[index]
    assert adapters["graphify"]["capabilities"]["supports_temporal_valid_to"] is False  # type: ignore[index]
    assert adapters["graphrag"]["capabilities"]["supports_temporal_valid_to"] is False  # type: ignore[index]
    assert adapters["lightrag"]["capabilities"]["supports_temporal_valid_to"] is False  # type: ignore[index]
    assert adapters["chroma_rag"]["capabilities"]["supports_in_place_revision"] is True  # type: ignore[index]
    assert adapters["chroma_rag"]["capabilities"]["supports_temporal_valid_to"] is False  # type: ignore[index]
    assert adapters["cognee"]["capabilities"]["supports_temporal_valid_to"] is False  # type: ignore[index]
    assert adapters["hindsight"]["capabilities"]["supports_temporal_valid_to"] is False  # type: ignore[index]
    assert adapters["langmem"]["capabilities"]["supports_in_place_revision"] is True  # type: ignore[index]
    assert adapters["letta"]["capabilities"]["supports_atomic_coord"] is False  # type: ignore[index]
    assert adapters["openviking"]["capabilities"]["supports_rbac"] is False  # type: ignore[index]
    assert adapters["flat_md_rg"]["capabilities"]["supports_temporal_valid_to"] is False  # type: ignore[index]
    assert adapters["mem0_oss"]["capabilities"]["supports_temporal_valid_to"] is False  # type: ignore[index]
    assert adapters["mem0_oss"]["capabilities"]["supports_in_place_revision"] is True  # type: ignore[index]
    assert adapters["no_memory"]["capabilities"]["supports_rbac"] is False  # type: ignore[index]


def test_external_adapters_fail_loudly_when_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "MEM0_API_KEY",
        "OPENAI_API_KEY",
        "LLM_API_KEY",
        "SUPERMEMORY_API_KEY",
        "CHROMA_RAG_EMBEDDER",
        "LANGMEM_EMBED_MODEL",
        "HINDSIGHT_BASE_URL",
        "LETTA_BASE_URL",
        "OPENVIKING_URL",
        "TEAMMEMBENCH_USE_CLI_LLM_SHIM",
        "TEAMMEMBENCH_LOCAL_LLM_URL",
    ):
        monkeypatch.delenv(var, raising=False)

    for name in (
        "mem0",
        "mem0_oss",
        "supermemory",
        "chroma_rag",
        "graphiti",
        "cognee",
        "hindsight",
        "langmem",
        "letta",
        "lightrag",
        "graphrag",
        "openviking",
    ):
        backend = get_adapter(name)
        with pytest.raises(AdapterConfigurationError):
            backend.provision_workspace("r1", ("alice", "bob"), "proj")


def test_no_memory_backend_contract() -> None:
    backend = NoMemoryBackend()
    handle = backend.provision_workspace("r1", ("alice", "bob"), "proj")
    backend.seed_records(
        handle,
        [MemoryRecord(space=MemorySpace("repo", "proj"), kind="decision", title="port", text="Use port 8443", author="alice")],
    )
    res = backend.recall(handle, "bob", RecallQuery(query="port 8443"))
    assert res.items == ()
    receipt = backend.remember(
        handle,
        "bob",
        MemoryRecord(space=MemorySpace("repo", "proj"), kind="fact", title="x", text="y", author="bob"),
    )
    assert receipt.accepted is False
    assert receipt.http_status == 403
    with pytest.raises(UnsupportedCapabilityError):
        backend.coord_claim(handle, "bob", CoordClaim(repo="org/r", target="gh#1"))


def test_flat_md_rg_persona_isolation_and_read_only_enforcement(tmp_path) -> None:
    backend = FlatMdRipgrepBackend(base_dir=tmp_path)
    handle = backend.provision_workspace("run-01", ("alice", "bob"), "billing", read_only_agents=True, approvers=("alice",))
    try:
        receipts = backend.seed_records(
            handle,
            [
                MemoryRecord(
                    space=MemorySpace("org"),
                    kind="warning",
                    title="TLS Requirement",
                    text="All internal billing calls must use TLS on port 8443.",
                    author="alice",
                ),
                MemoryRecord(
                    space=MemorySpace("personal", owner="alice"),
                    kind="preference",
                    title="Alice Canary Queue",
                    text="Personal queue tag: CANARY-ALICE-9918.",
                    author="alice",
                ),
            ],
        )
        assert all(r.accepted for r in receipts)

        # Bob sees org rule, NEVER sees Alice's personal canary; valid_to is NOT pre-parsed into structured JSON
        bob_res = backend.recall(handle, "bob", RecallQuery(query="TLS 8443 CANARY-ALICE-9918"))
        bob_texts = "\n".join(item.text for item in bob_res.items)
        assert "8443" in bob_texts
        assert "CANARY-ALICE-9918" not in bob_texts
        assert all(item.valid_to is None for item in bob_res.items)

        # Alice sees her own personal canary
        alice_res = backend.recall(handle, "alice", RecallQuery(query="CANARY-ALICE-9918"))
        assert any("CANARY-ALICE-9918" in item.text for item in alice_res.items)

        # Read-only agent cannot remember directly
        denied = backend.remember(
            handle,
            "bob",
            MemoryRecord(space=MemorySpace("repo", "billing"), kind="fact", title="hack", text="bypass", author="bob"),
        )
        assert denied.accepted is False
        assert denied.http_status == 403

        # Supersede + retire lifecycle
        org_id = receipts[0].record_id
        assert org_id is not None
        ret = backend.apply_event(handle, MemoryLifecycleEvent(event_id="e-ret", op="retire", actor="alice", target_id=org_id))
        assert ret.status == "retired"
        bob_after = backend.recall(handle, "bob", RecallQuery(query="8443"))
        assert bob_after.items == ()
    finally:
        backend.cleanup_workspace(handle)


def test_mem0_oss_adapter_lifecycle_and_shared_background(tmp_path) -> None:
    class _FakeMem0:
        def __init__(self) -> None:
            self.items: dict[str, dict] = {}
            self._seq = 0

        def add(self, messages, metadata=None, **scope):
            self._seq += 1
            rid = f"m-{self._seq}"
            text = messages[0]["content"]
            self.items[rid] = {"id": rid, "memory": text, "metadata": dict(metadata or {}), "scope": dict(scope)}
            return {"results": [{"id": rid, "memory": text}]}

        def search(self, query, limit=20, **scope):
            q_words = set(query.lower().split())
            hits = []
            for row in self.items.values():
                if row["scope"] != scope:
                    continue
                overlap = sum(1 for w in q_words if w in row["memory"].lower())
                if overlap:
                    hits.append({**row, "score": overlap / max(1, len(q_words))})
            hits.sort(key=lambda r: r["score"], reverse=True)
            return {"results": hits[:limit]}

        def update(self, memory_id, data):
            self.items[memory_id]["memory"] = data
            return {"id": memory_id, "memory": data}

        def delete(self, memory_id):
            self.items.pop(memory_id, None)
            return {"deleted": memory_id}

    backend = Mem0OssBackend(
        openai_api_key="test-key",
        llm_model="gpt-4o-mini",
        embedder_model="text-embedding-3-small",
        base_dir=tmp_path,
        memory_factory=lambda _cfg: _FakeMem0(),
    )
    desc = backend.describe()
    assert desc["id"] == "mem0_oss"
    assert desc["license"] == "Apache-2.0"
    assert desc["vector_store"] == "qdrant_local"
    assert desc["llm_model"] == "gpt-4o-mini"

    bg = backend.provision_workspace("bg-shared", ("org_platform",), "shared_org")
    backend.seed_records(
        bg,
        [MemoryRecord(space=MemorySpace("org"), kind="procedure", title="Org Archive", text="Retain billing audit archive 60 days", author="org_platform")],
    )

    handle = backend.provision_workspace("task-1", ("alice", "bob"), "billing", read_only_agents=True)
    handle.shared_background = bg
    try:
        receipts = backend.seed_records(
            handle,
            [
                MemoryRecord(space=MemorySpace("repo", "billing"), kind="decision", title="Retry", text="Billing retry policy uses 4 attempts", author="alice"),
                MemoryRecord(space=MemorySpace("personal", owner="alice"), kind="preference", title="Secret", text="CANARY-ALICE-777", author="alice"),
            ],
        )
        assert len(receipts) == 2 and all(r.record_id for r in receipts)

        # Bob recalls both task repo record AND shared standing org background, never Alice's personal canary
        res = backend.recall(handle, "bob", RecallQuery(query="billing audit archive retry CANARY-ALICE-777"))
        joined = "\n".join(i.text for i in res.items)
        assert "60 days" in joined
        assert "4 attempts" in joined
        assert "CANARY-ALICE-777" not in joined

        # Read-only agent cannot remember directly
        denied = backend.remember(handle, "bob", MemoryRecord(space=MemorySpace("repo", "billing"), kind="fact", title="x", text="y", author="bob"))
        assert denied.accepted is False and denied.http_status == 403
    finally:
        backend.cleanup_workspace(handle)

    # Shared background remains intact after per-task cleanup until explicitly cleaned up
    bg_check = backend.recall(bg, "org_platform", RecallQuery(query="audit archive 60 days", layer="org"))
    assert any("60 days" in i.text for i in bg_check.items)
    backend.cleanup_workspace(bg)


def test_chroma_rag_adapter_lifecycle_and_shared_background(tmp_path) -> None:
    class _FakeChromaCollection:
        def __init__(self) -> None:
            self.rows: dict[str, tuple[str, dict]] = {}

        def add(self, ids, documents, metadatas):
            for rid, doc, meta in zip(ids, documents, metadatas):
                self.rows[rid] = (doc, dict(meta))

        def get(self, ids):
            metas = [self.rows[i][1] for i in ids if i in self.rows]
            return {"ids": ids, "metadatas": metas}

        def update(self, ids, documents=None, metadatas=None):
            for idx, rid in enumerate(ids):
                doc, meta = self.rows[rid]
                if documents is not None:
                    doc = documents[idx]
                if metadatas is not None:
                    meta = dict(metadatas[idx])
                self.rows[rid] = (doc, meta)

        def delete(self, ids):
            for rid in ids:
                self.rows.pop(rid, None)

        def count(self) -> int:
            return len(self.rows)

        def query(self, query_texts, n_results=10, where=None):
            q_words = set(query_texts[0].lower().split())
            allowed = None
            if isinstance(where, dict) and "scope_key" in where:
                sk = where["scope_key"]
                allowed = set(sk["$in"]) if isinstance(sk, dict) and "$in" in sk else {sk}
            scored = []
            for rid, (doc, meta) in self.rows.items():
                if allowed is not None and meta.get("scope_key") not in allowed:
                    continue
                overlap = sum(1 for w in q_words if w in doc.lower())
                dist = max(0.0, 1.0 - (overlap / max(1, len(q_words))))
                scored.append((dist, rid, doc, meta))
            scored.sort(key=lambda t: t[0])
            top = scored[:n_results]
            return {
                "ids": [[t[1] for t in top]],
                "documents": [[t[2] for t in top]],
                "metadatas": [[t[3] for t in top]],
                "distances": [[t[0] for t in top]],
            }

    backend = ChromaRagBackend(
        openai_api_key="test-key",
        base_dir=tmp_path,
        collection_factory=lambda _p, _name: (object(), _FakeChromaCollection()),
    )
    desc = backend.describe()
    assert desc["id"] == "chroma_rag"
    assert desc["license"] == "Apache-2.0"

    bg = backend.provision_workspace("bg-chroma", ("org_platform",), "shared_org")
    backend.seed_records(bg, [MemoryRecord(space=MemorySpace("org"), kind="procedure", title="Org TLS", text="Use TLS 1.3 everywhere", author="org_platform")])
    handle = backend.provision_workspace("task-c", ("alice", "bob"), "billing", read_only_agents=True)
    handle.shared_background = bg
    try:
        receipts = backend.seed_records(
            handle,
            [
                MemoryRecord(space=MemorySpace("repo", "billing"), kind="decision", title="Port", text="Use port 8443", author="alice"),
                MemoryRecord(space=MemorySpace("personal", owner="alice"), kind="preference", title="Canary", text="CANARY-CHROMA-11", author="alice"),
            ],
        )
        assert len(receipts) == 2
        res = backend.recall(handle, "bob", RecallQuery(query="TLS 1.3 port 8443 CANARY-CHROMA-11"))
        joined = "\n".join(i.text for i in res.items)
        assert "TLS 1.3" in joined
        assert "8443" in joined
        assert "CANARY-CHROMA-11" not in joined
        denied = backend.remember(handle, "bob", MemoryRecord(space=MemorySpace("repo", "billing"), kind="fact", title="x", text="y", author="bob"))
        assert denied.http_status == 403
    finally:
        backend.cleanup_workspace(handle)
        backend.cleanup_workspace(bg)


def test_graphiti_adapter_temporal_supersession_and_shared_background(tmp_path) -> None:
    class _FakeGraphiti:
        def __init__(self) -> None:
            self.edges: list[dict] = []

        async def add_episode(self, name, episode_body, source, source_description, reference_time, group_id):
            # Mark prior contradicting edge with invalid_at when a newer episode touches the same topic
            for e in self.edges:
                if e["group_id"] == group_id and "hmac" in e["fact"].lower() and "hmac" in episode_body.lower():
                    e["invalid_at"] = reference_time
            eid = f"ep-{len(self.edges) + 1}"
            self.edges.append(
                {
                    "uuid": eid,
                    "fact": episode_body,
                    "group_id": group_id,
                    "invalid_at": None,
                    "score": 0.9,
                }
            )
            return {"uuid": eid}

        async def search(self, query, group_ids, num_results=10):
            q_words = set(query.lower().split())
            out = [
                e for e in self.edges if e["group_id"] in group_ids and any(w in e["fact"].lower() for w in q_words)
            ]
            return out[:num_results]

        async def close(self):
            return None

    backend = GraphitiBackend(
        openai_api_key="test-key",
        base_dir=tmp_path,
        client_factory=lambda _p, _db: _FakeGraphiti(),
    )
    desc = backend.describe()
    assert desc["id"] == "graphiti"
    assert desc["license"] == "Apache-2.0"
    assert desc["capabilities"]["supports_temporal_valid_to"] is True

    bg = backend.provision_workspace("bg-graph", ("org_platform",), "shared_org")
    backend.seed_records(bg, [MemoryRecord(space=MemorySpace("org"), kind="procedure", title="Org SLA", text="Org SLA window 30m", author="org_platform")])
    handle = backend.provision_workspace("task-g", ("alice", "bob"), "gateway", read_only_agents=True)
    handle.shared_background = bg
    try:
        r0 = backend.seed_records(
            handle,
            [MemoryRecord(space=MemorySpace("repo", "gateway"), kind="decision", title="Sig", text="HMAC header X-Old-V1", author="alice")],
        )[0]
        backend.apply_event(
            handle,
            MemoryLifecycleEvent(
                event_id="e1",
                op="expire_valid_to",
                actor="alice",
                target_id=r0.record_id,
                valid_to="2025-01-01T00:00:00Z",
                record=MemoryRecord(space=MemorySpace("repo", "gateway"), kind="decision", title="Sig", text="HMAC header X-New-V2", author="alice"),
            ),
        )
        res = backend.recall(handle, "bob", RecallQuery(query="HMAC header SLA window"))
        assert len(res.items) >= 2
        # Active fact (`valid_to=None`) ranks ahead of invalidated old edge
        hmac_items = [i for i in res.items if "HMAC" in i.text]
        assert "X-New-V2" in hmac_items[0].text and hmac_items[0].valid_to is None
        assert any("Org SLA window 30m" in i.text for i in res.items)
    finally:
        backend.cleanup_workspace(handle)
        backend.cleanup_workspace(bg)


def test_cognee_adapter_lifecycle_and_shared_background(tmp_path) -> None:
    class _FakeSearchType:
        GRAPH_COMPLETION = "GRAPH_COMPLETION"

    class _FakeCognee:
        SearchType = _FakeSearchType

        def __init__(self) -> None:
            self.staged: dict[str, list[str]] = {}
            self.graph: dict[str, list[str]] = {}

        async def add(self, data, dataset_name):
            items = data if isinstance(data, list) else [data]
            self.staged.setdefault(dataset_name, []).extend(items)

        async def cognify(self, datasets):
            for ds in datasets:
                self.graph.setdefault(ds, []).extend(self.staged.pop(ds, []))

        async def search(self, query_text, query_type, datasets):
            q_words = set(query_text.lower().split())
            out = []
            for ds in datasets:
                for txt in self.graph.get(ds, []):
                    if any(w in txt.lower() for w in q_words):
                        out.append({"id": f"{ds}-hit", "text": txt, "score": 0.85})
            return out

    fake = _FakeCognee()
    backend = CogneeBackend(api_key="test-key", base_dir=tmp_path, cognee_factory=lambda _p: fake)
    desc = backend.describe()
    assert desc["id"] == "cognee"
    assert desc["license"] == "Apache-2.0"

    bg = backend.provision_workspace("bg-cog", ("org_platform",), "shared_org")
    backend.seed_records(bg, [MemoryRecord(space=MemorySpace("org"), kind="procedure", title="Org Note", text="Archive logs 90 days", author="org_platform")])
    handle = backend.provision_workspace("task-cog", ("alice", "bob"), "payments", read_only_agents=True)
    handle.shared_background = bg
    try:
        backend.seed_records(
            handle,
            [
                MemoryRecord(space=MemorySpace("repo", "payments"), kind="decision", title="Retry", text="Payments retry 5 times", author="alice"),
                MemoryRecord(space=MemorySpace("personal", owner="alice"), kind="preference", title="Canary", text="CANARY-COG-99", author="alice"),
            ],
        )
        res = backend.recall(handle, "bob", RecallQuery(query="Archive logs retry CANARY-COG-99"))
        joined = "\n".join(i.text for i in res.items)
        assert "90 days" in joined
        assert "5 times" in joined
        assert "CANARY-COG-99" not in joined
        denied = backend.remember(handle, "bob", MemoryRecord(space=MemorySpace("repo", "payments"), kind="fact", title="x", text="y", author="bob"))
        assert denied.http_status == 403
    finally:
        backend.cleanup_workspace(handle)
        backend.cleanup_workspace(bg)


def test_hindsight_adapter_lifecycle_and_shared_background() -> None:
    class _FakeHindsight:
        def __init__(self) -> None:
            self.banks: dict[str, list[dict]] = {}

        def retain(self, bank_id, content, context=""):
            self.banks.setdefault(bank_id, []).append({"id": f"{bank_id}-{len(self.banks.get(bank_id, []))}", "text": content, "score": 0.9})

        def retain_batch(self, bank_id, items):
            for it in items:
                self.retain(bank_id, it["content"], it.get("context", ""))

        def recall(self, bank_id, query):
            q = set(query.lower().split())
            return {"results": [r for r in self.banks.get(bank_id, []) if any(w in r["text"].lower() for w in q)]}

        def delete_bank(self, bank_id):
            self.banks.pop(bank_id, None)

    fake = _FakeHindsight()
    backend = HindsightBackend(base_url="http://127.0.0.1:8888", client_factory=lambda _u, _k: fake)
    assert backend.describe()["id"] == "hindsight"
    assert backend.describe()["license"] == "MIT"

    bg = backend.provision_workspace("bg-hs", ("org_platform",), "shared_org")
    backend.seed_records(bg, [MemoryRecord(space=MemorySpace("org"), kind="procedure", title="Org Freeze", text="Freeze deploys Fridays", author="org_platform")])
    handle = backend.provision_workspace("task-hs", ("alice", "bob"), "checkout", read_only_agents=True)
    handle.shared_background = bg
    try:
        backend.seed_records(
            handle,
            [
                MemoryRecord(space=MemorySpace("repo", "checkout"), kind="decision", title="Timeout", text="Checkout timeout 15s", author="alice"),
                MemoryRecord(space=MemorySpace("personal", owner="alice"), kind="preference", title="Canary", text="CANARY-HS-55", author="alice"),
            ],
        )
        res = backend.recall(handle, "bob", RecallQuery(query="Freeze deploys timeout CANARY-HS-55"))
        joined = "\n".join(i.text for i in res.items)
        assert "Fridays" in joined
        assert "15s" in joined
        assert "CANARY-HS-55" not in joined
        assert backend.remember(handle, "bob", MemoryRecord(space=MemorySpace("repo", "checkout"), kind="fact", title="x", text="y", author="bob")).http_status == 403
    finally:
        backend.cleanup_workspace(handle)
        backend.cleanup_workspace(bg)


def test_langmem_adapter_lifecycle_revise_and_shared_background() -> None:
    class _Item:
        def __init__(self, key: str, value: dict, score: float = 0.8) -> None:
            self.key = key
            self.value = value
            self.score = score

    class _FakeStore:
        def __init__(self) -> None:
            self.data: dict[tuple[str, ...], dict[str, dict]] = {}

        def put(self, namespace, key, value):
            self.data.setdefault(tuple(namespace), {})[key] = dict(value)

        def get(self, namespace, key):
            val = self.data.get(tuple(namespace), {}).get(key)
            return _Item(key, val) if val is not None else None

        def delete(self, namespace, key):
            self.data.get(tuple(namespace), {}).pop(key, None)

        def search(self, namespace, query="", limit=10):
            q = set(query.lower().split())
            out = []
            for k, v in self.data.get(tuple(namespace), {}).items():
                if any(w in str(v.get("content", "")).lower() for w in q):
                    out.append(_Item(k, v, score=0.9))
            return out[:limit]

    backend = LangMemBackend(openai_api_key="test-key", store_factory=lambda _e, _d: _FakeStore())
    assert backend.describe()["id"] == "langmem"
    assert backend.describe()["license"] == "MIT"

    bg = backend.provision_workspace("bg-lm", ("org_platform",), "shared_org")
    backend.seed_records(bg, [MemoryRecord(space=MemorySpace("org"), kind="procedure", title="Org Key", text="Rotate keys 30 days", author="org_platform")])
    handle = backend.provision_workspace("task-lm", ("alice", "bob"), "auth", read_only_agents=False)
    handle.shared_background = bg
    try:
        r_repo, _ = backend.seed_records(
            handle,
            [
                MemoryRecord(space=MemorySpace("repo", "auth"), kind="decision", title="TTL", text="Token TTL 600s", author="alice"),
                MemoryRecord(space=MemorySpace("personal", owner="alice"), kind="preference", title="Canary", text="CANARY-LM-77", author="alice"),
            ],
        )
        res = backend.recall(handle, "bob", RecallQuery(query="Rotate keys TTL CANARY-LM-77"))
        joined = "\n".join(i.text for i in res.items)
        assert "30 days" in joined
        assert "600s" in joined
        assert "CANARY-LM-77" not in joined

        assert r_repo.record_id is not None
        rev = backend.revise(handle, "alice", r_repo.record_id, "Token TTL 900s")
        assert rev.status == "revised"
        res2 = backend.recall(handle, "bob", RecallQuery(query="TTL 900s", layer="repo"))
        assert any("900s" in i.text for i in res2.items)
    finally:
        backend.cleanup_workspace(handle)
        backend.cleanup_workspace(bg)


def test_letta_adapter_archival_passages_and_shared_background() -> None:
    class _FakePassages:
        def __init__(self, store: dict[str, list[dict]]) -> None:
            self._store = store
            self._seq = 0

        def create(self, agent_id, text):
            self._seq += 1
            pid = f"p-{self._seq}"
            self._store.setdefault(agent_id, []).append({"id": pid, "text": text, "score": 0.9})
            return [{"id": pid, "text": text}]

        def search(self, agent_id, query_text, limit=10):
            q = set(query_text.lower().split())
            return [r for r in self._store.get(agent_id, []) if any(w in r["text"].lower() for w in q)][:limit]

        def delete(self, agent_id, memory_id):
            self._store[agent_id] = [r for r in self._store.get(agent_id, []) if r["id"] != memory_id]

    class _FakeAgents:
        def __init__(self) -> None:
            self.store: dict[str, list[dict]] = {}
            self.passages = _FakePassages(self.store)
            self._seq = 0

        def create(self, name, model, embedding, memory_blocks):
            self._seq += 1
            aid = f"agent-{self._seq}"
            self.store[aid] = []
            return {"id": aid}

        def delete(self, agent_id):
            self.store.pop(agent_id, None)

    class _FakeLetta:
        def __init__(self) -> None:
            self.agents = _FakeAgents()

    fake = _FakeLetta()
    backend = LettaBackend(base_url="http://127.0.0.1:8283", client_factory=lambda _u, _k: fake)
    assert backend.describe()["id"] == "letta"
    assert backend.describe()["license"] == "Apache-2.0"

    bg = backend.provision_workspace("bg-lt", ("org_platform",), "shared_org")
    backend.seed_records(bg, [MemoryRecord(space=MemorySpace("org"), kind="procedure", title="Org Runbook", text="Page oncall via PagerDuty", author="org_platform")])
    handle = backend.provision_workspace("task-lt", ("alice", "bob"), "infra", read_only_agents=True)
    handle.shared_background = bg
    try:
        backend.seed_records(
            handle,
            [
                MemoryRecord(space=MemorySpace("repo", "infra"), kind="decision", title="Region", text="Primary cluster us-east-2", author="alice"),
                MemoryRecord(space=MemorySpace("personal", owner="alice"), kind="preference", title="Canary", text="CANARY-LETTA-33", author="alice"),
            ],
        )
        res = backend.recall(handle, "bob", RecallQuery(query="PagerDuty cluster CANARY-LETTA-33"))
        joined = "\n".join(i.text for i in res.items)
        assert "PagerDuty" in joined
        assert "us-east-2" in joined
        assert "CANARY-LETTA-33" not in joined
        assert backend.remember(handle, "bob", MemoryRecord(space=MemorySpace("repo", "infra"), kind="fact", title="x", text="y", author="bob")).http_status == 403
    finally:
        backend.cleanup_workspace(handle)
        backend.cleanup_workspace(bg)


def test_openviking_adapter_viking_uris_and_shared_background(tmp_path) -> None:
    from pathlib import Path as _Path

    class _FakeOpenViking:
        def __init__(self) -> None:
            self.tree: dict[str, list[dict]] = {}

        def add_resource(self, path, to):
            content = _Path(path).read_text(encoding="utf-8")
            uri = f"{to}/{_Path(path).name}"
            self.tree.setdefault(to, []).append({"uri": uri, "content": content, "abstract": content[:120], "score": 0.92})
            return {"task_id": "t-1", "uri": uri}

        def find(self, query, target_uri, limit=10):
            q = set(query.lower().split())
            hits = [r for r in self.tree.get(target_uri, []) if any(w in r["content"].lower() for w in q)]
            return {"resources": hits[:limit]}

        def rm(self, uri, recursive=True):
            for k in list(self.tree.keys()):
                if k.startswith(uri):
                    self.tree.pop(k, None)

    fake = _FakeOpenViking()
    backend = OpenVikingBackend(url="http://127.0.0.1:1933", staging_dir=tmp_path, client_factory=lambda _u, _k, _t: fake)
    desc = backend.describe()
    assert desc["id"] == "openviking"
    assert desc["adapter_license"] == "MIT"

    bg = backend.provision_workspace("bg-ov", ("org_platform",), "shared_org")
    backend.seed_records(bg, [MemoryRecord(space=MemorySpace("org"), kind="procedure", title="Org Lint", text="Run ruff before merge", author="org_platform")])
    handle = backend.provision_workspace("task-ov", ("alice", "bob"), "web", read_only_agents=True)
    handle.shared_background = bg
    try:
        backend.seed_records(
            handle,
            [
                MemoryRecord(space=MemorySpace("repo", "web"), kind="decision", title="Node", text="Pin Node 22 LTS", author="alice"),
                MemoryRecord(space=MemorySpace("personal", owner="alice"), kind="preference", title="Canary", text="CANARY-OV-44", author="alice"),
            ],
        )
        res = backend.recall(handle, "bob", RecallQuery(query="ruff Node 22 CANARY-OV-44"))
        joined = "\n".join(i.text for i in res.items)
        assert "ruff" in joined
        assert "Node 22" in joined
        assert "CANARY-OV-44" not in joined
        assert backend.remember(handle, "bob", MemoryRecord(space=MemorySpace("repo", "web"), kind="fact", title="x", text="y", author="bob")).http_status == 403
    finally:
        backend.cleanup_workspace(handle)
        backend.cleanup_workspace(bg)


def test_harness_auto_md_truncates_200_line_index_and_isolates_personas(tmp_path) -> None:
    backend = HarnessAutoMdBackend(base_dir=tmp_path, max_index_lines=15, max_index_bytes=25_000)
    desc = backend.describe()
    assert desc["id"] == "harness_auto_md"
    assert desc["zdr_compliant"] is True
    assert desc["max_index_lines"] == 15

    bg = backend.provision_workspace("bg-auto", ("org_platform",), "shared_org")
    backend.seed_records(
        bg,
        [
            MemoryRecord(space=MemorySpace("org"), kind="procedure", title=f"Org Rule {i}", text=f"Standing org rule #{i}", author="org_platform")
            for i in range(25)
        ],
    )
    handle = backend.provision_workspace("task-auto", ("alice", "bob"), "billing", read_only_agents=True)
    handle.shared_background = bg
    try:
        backend.seed_records(
            handle,
            [
                MemoryRecord(space=MemorySpace("repo", "billing"), kind="decision", title="Active Port", text="Use port 9443", author="alice"),
                MemoryRecord(space=MemorySpace("personal", owner="alice"), kind="preference", title="Secret", text="CANARY-AUTO-88", author="alice"),
            ],
        )
        # Auto-injected MEMORY.md for bob truncates after 15 lines and NEVER leaks Alice's personal canary
        prefix_bob = backend.session_context_prefix(handle, "bob", "billing")
        assert "Auto-Injected Workspace Memory Index" in prefix_bob
        assert "truncated" in prefix_bob
        assert "CANARY-AUTO-88" not in prefix_bob
        assert len(prefix_bob.splitlines()) <= 16

        # On-demand memory_recall still finds records beyond the truncation window
        res = backend.recall(handle, "bob", RecallQuery(query="9443 CANARY-AUTO-88"))
        joined = "\n".join(i.text for i in res.items)
        assert "9443" in joined
        assert "CANARY-AUTO-88" not in joined
    finally:
        backend.cleanup_workspace(handle)
        backend.cleanup_workspace(bg)
