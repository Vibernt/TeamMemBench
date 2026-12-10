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
