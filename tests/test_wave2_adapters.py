"""Contract & integration tests for Wave 2 local adapters (qmd, claude_mem, graphify, lightrag, graphrag) and local CLI shim."""

from __future__ import annotations

from pathlib import Path

from teammembench.adapters import (
    ClaudeMemBackend,
    GraphRagBackend,
    GraphifyBackend,
    LightRagBackend,
    MemoryLifecycleEvent,
    MemoryRecord,
    MemorySpace,
    QmdBackend,
    RecallQuery,
)
from teammembench.adapters.cli_openai_shim import _fit_dimensions, _messages_to_prompt, _strip_json_fences


def test_qmd_hybrid_bm25_vector_rrf_isolation_and_lifecycle(tmp_path: Path) -> None:
    b = QmdBackend(base_dir=tmp_path)
    h = b.provision_workspace("q1", ("alice", "bob"), "app")
    r_org, r_pers = b.seed_records(
        h,
        [
            MemoryRecord(space=MemorySpace("org"), kind="decision", title="TLS Port", text="All gateways MUST use TLS port 8443.", author="admin"),
            MemoryRecord(space=MemorySpace("personal", owner="alice"), kind="preference", title="Secret", text="ALICE_CANARY_991", author="alice"),
        ],
    )
    assert r_org.accepted and r_pers.accepted
    # Bob sees org rule but NEVER Alice's personal canary
    bob_res = b.recall(h, "bob", RecallQuery(query="TLS port 8443 ALICE_CANARY_991"))
    texts = "\n".join(i.text for i in bob_res.items)
    assert "8443" in texts
    assert "ALICE_CANARY_991" not in texts

    # Read-only enforcement
    denied = b.remember(h, "bob", MemoryRecord(space=MemorySpace("repo", "app"), kind="fact", title="x", text="y", author="bob"))
    assert denied.accepted is False and denied.http_status == 403
    b.cleanup_workspace(h)


def test_claude_mem_sqlite_fts5_vector_scope_and_revision(tmp_path: Path) -> None:
    b = ClaudeMemBackend(base_dir=tmp_path)
    h = b.provision_workspace("cm1", ("alice", "bob"), "app", read_only_agents=False)
    rec = b.seed_records(
        h,
        [
            MemoryRecord(space=MemorySpace("repo", "app"), kind="gotcha", title="Flaky test", text="Quarantine test_billing_retry until Q3.", author="alice"),
            MemoryRecord(space=MemorySpace("personal", owner="alice"), kind="preference", title="Private", text="ALICE_PRIV_44", author="alice"),
        ],
    )
    res = b.recall(h, "bob", RecallQuery(query="billing retry quarantine"))
    assert any("test_billing_retry" in i.text for i in res.items)
    assert all("ALICE_PRIV_44" not in i.text for i in res.items)

    rev = b.revise(h, "alice", rec[0].record_id or "", "Quarantine lifted for test_billing_retry.")
    assert rev.accepted is True
    b.apply_event(h, MemoryLifecycleEvent(event_id="e1", op="retire", actor="alice", target_id=rec[0].record_id))
    b.cleanup_workspace(h)


def test_graphify_ast_doc_graph_and_shared_background() -> None:
    b = GraphifyBackend()
    bg = b.provision_workspace("bg_gfy", ("org_platform",), "shared_org")
    b.seed_records(bg, [MemoryRecord(space=MemorySpace("org"), kind="decision", title="RetryHelper", text="def retry_payment(): use RetryHelper in billing/client.py", author="org_platform")])

    h = b.provision_workspace("gfy1", ("dev_a",), "app")
    h.shared_background = bg
    b.seed_records(h, [MemoryRecord(space=MemorySpace("repo", "app"), kind="decision", title="Router", text="Route traffic via api/router.py port 9443.", author="dev_a")])
    res = b.recall(h, "dev_a", RecallQuery(query="RetryHelper billing/client.py router.py"))
    joined = "\n".join(i.text for i in res.items)
    assert "RetryHelper" in joined
    assert "9443" in joined
    b.cleanup_workspace(h)
    b.cleanup_workspace(bg)


def test_graphrag_mocked_extract_and_embed_roundtrip() -> None:
    def _fake_extract(txt: str) -> dict:
        return {
            "entities": [{"name": "PaymentGateway", "summary": "Handles TLS 8443"}],
            "relationships": [{"src": "PaymentGateway", "dst": "Port8443", "desc": "listens_on"}],
            "community_summary": "PaymentGateway enforces TLS on port 8443.",
        }

    def _fake_embed(texts: list[str]) -> list[list[float]]:
        return [[1.0 if "8443" in t else 0.1, 0.5] for t in texts]

    b = GraphRagBackend(extract_fn=_fake_extract, embed_fn=_fake_embed)
    h = b.provision_workspace("gr1", ("dev_a",), "app")
    b.seed_records(h, [MemoryRecord(space=MemorySpace("repo", "app"), kind="decision", title="TLS", text="PaymentGateway uses port 8443.", author="dev_a")])
    res = b.recall(h, "dev_a", RecallQuery(query="port 8443"))
    assert len(res.items) >= 1
    assert any("8443" in i.text for i in res.items)
    b.cleanup_workspace(h)


def test_lightrag_mocked_factory_roundtrip(tmp_path: Path) -> None:
    class _FakeLightRag:
        def __init__(self) -> None:
            self.docs: list[str] = []

        async def ainsert(self, text: str) -> None:
            self.docs.append(text)

        async def aquery(self, query: str, param=None) -> str:
            return "\n".join(self.docs)

    b = LightRagBackend(base_dir=tmp_path, rag_factory=lambda _d: _FakeLightRag())
    h = b.provision_workspace("lr1", ("dev_a",), "app")
    b.seed_records(h, [MemoryRecord(space=MemorySpace("repo", "app"), kind="decision", title="Port", text="Use port 8443.", author="dev_a")])
    res = b.recall(h, "dev_a", RecallQuery(query="port"))
    assert len(res.items) == 1 and "8443" in res.items[0].text
    b.cleanup_workspace(h)


def test_cli_openai_shim_helpers() -> None:
    sys_p, usr_p = _messages_to_prompt(
        [{"role": "system", "content": "Be exact."}, {"role": "user", "content": "Extract facts"}],
        response_format={"type": "json_object"},
    )
    assert "valid JSON object ONLY" in sys_p
    assert "Extract facts" in usr_p
    assert _strip_json_fences('```json\n{"a": 1}\n```') == '{"a": 1}'
    padded = _fit_dimensions([1.0, 0.0], 4)
    assert len(padded) == 4 and abs(padded[0] - 1.0) < 1e-6


def test_lightrag_rebind_cloned_scope_and_shared_loop_finalization(tmp_path: Path) -> None:
    from teammembench.adapters.lightrag import _rebind_cloned_lightrag_scope

    scope_dir = tmp_path / "org"
    old_ws = scope_dir / "base_org_ws"
    old_ws.mkdir(parents=True)
    (scope_dir / "config_storage_anchor.json").write_text("{}", encoding="utf-8")
    (scope_dir / ".lightrag_anchor.lock").write_text("", encoding="utf-8")
    (old_ws / "kv_workspace_config.json").write_text("{}", encoding="utf-8")
    (old_ws / ".lightrag_storage.lock").write_text("", encoding="utf-8")
    (old_ws / "kv_store_full_docs.json").write_text('{"doc1": "ok"}', encoding="utf-8")

    _rebind_cloned_lightrag_scope(scope_dir, "base_org_ws", "clone_w1_org")
    assert not (scope_dir / "config_storage_anchor.json").exists()
    assert not (scope_dir / ".lightrag_anchor.lock").exists()
    assert not old_ws.exists()
    new_ws = scope_dir / "clone_w1_org"
    assert new_ws.is_dir()
    assert not (new_ws / "kv_workspace_config.json").exists()
    assert not (new_ws / ".lightrag_storage.lock").exists()
    assert (new_ws / "kv_store_full_docs.json").read_text(encoding="utf-8") == '{"doc1": "ok"}'

    finalized: list[str] = []

    class _TrackingLightRag:
        def __init__(self, tag: str) -> None:
            self.tag = tag
            self.docs: list[str] = []

        async def ainsert(self, text: str) -> None:
            self.docs.append(text)

        async def aquery(self, query: str, param=None) -> str:
            return "\n".join(self.docs)

        async def finalize_storages(self) -> None:
            finalized.append(self.tag)

    b = LightRagBackend(base_dir=tmp_path / "lr", rag_factory=lambda d: _TrackingLightRag(d.name))
    h1 = b.provision_workspace("lr_c1", ("dev_a",), "app")
    h2 = b.provision_workspace("lr_c2", ("dev_a",), "app")
    assert h1.backend_state["loop"] is h2.backend_state["loop"]
    b.seed_records(
        h1,
        [
            MemoryRecord(space=MemorySpace("org"), kind="policy", title="Org", text="Org rule", author="admin"),
            MemoryRecord(space=MemorySpace("repo", "app"), kind="decision", title="Repo", text="Repo rule", author="dev_a"),
        ],
    )
    ws_map = h1.backend_state["workspaces"]
    assert "org" in ws_map and "repo_app" in ws_map
    assert ws_map["org"] != ws_map["repo_app"]
    b.cleanup_workspace(h1)
    b.cleanup_workspace(h2)
    assert set(finalized) == {"org", "repo_app"}


def test_mem0_oss_disables_shared_telemetry_store(monkeypatch) -> None:
    import os
    import sys
    import types
    from teammembench.adapters.mem0_oss import _default_memory_factory

    monkeypatch.delenv("MEM0_TELEMETRY", raising=False)
    created: list[dict] = []

    fake_mem0 = types.ModuleType("mem0")
    fake_mem0_memory = types.ModuleType("mem0.memory")
    fake_mem0_main = types.ModuleType("mem0.memory.main")
    fake_mem0_main.MEM0_TELEMETRY = True  # type: ignore[attr-defined]

    class _FakeMemory:
        @classmethod
        def from_config(cls, cfg: dict) -> dict:
            created.append(cfg)
            return cfg

    fake_mem0.Memory = _FakeMemory  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mem0", fake_mem0)
    monkeypatch.setitem(sys.modules, "mem0.memory", fake_mem0_memory)
    monkeypatch.setitem(sys.modules, "mem0.memory.main", fake_mem0_main)

    out = _default_memory_factory({"vector_store": {"provider": "qdrant"}})
    assert os.environ.get("MEM0_TELEMETRY") == "false"
    assert fake_mem0_main.MEM0_TELEMETRY is False  # type: ignore[attr-defined]
    assert out == created[0]
