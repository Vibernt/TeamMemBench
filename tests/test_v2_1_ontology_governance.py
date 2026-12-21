"""Verification suite for TeamMemBench v2.1 Ontology & Governance Upgrade (DO NEXT #5B):

1. GateMem multiplicative governance score (`gov_score = utility * (1 - access_violation_rate) * (1 - forgetting_failure_rate)`)
2. Non-neural Okapi BM25 lexical baseline (`plain_bm25`, `k1=1.5, b=0.75`) with strict `Envelope` input/metadata parity
   and zero IDF side-channel leakage across S2 private partitions (plus `plain_bm25_flat` unscoped negative control)
3. Four deterministic research-identified multiplayer failure-mode diagnostic slices (`v2/templates_v2_1_diagnostic/`):
   (a) Indirect existence-leak probes (GateMem)
   (b) Cross-role vocabulary collisions (GroupMemBench)
   (c) Cross-teammate supersession reversals (COLLABMEM)
   (d) Sibling-branch / unverified noise isolation (CoMemBench)
4. End-to-end matrix execution (`oracle`, `plain_bm25`, `plain_bm25_flat`, `shared_artifacts_only`, `no_memory`)
   proving 100% non-cheating `oracle` positive-control solvability, 0% floor on `no_memory`/`shared_artifacts_only`,
   and multiplicative `gov_score` collapse on leaky unscoped retrieval.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import pytest

from teammembench.adapters import get_adapter as get_v1_adapter
from teammembench.adapters.base import MemoryLifecycleEvent, MemoryRecord, MemorySpace, RecallQuery
from teammembench.scoring import compute_gov_score as scoring_compute_gov_score
from teammembench.v2 import calibrate, lint
from teammembench.v2.adapters import factory
from teammembench.v2.adapters.plain_bm25 import PlainBm25Backend, PlainBm25FlatBackend, okapi_bm25_rank, tokenize_bm25
from teammembench.v2.aggregate import Row, aggregate, compute_gov_score, render_markdown, run_aggregate
from teammembench.v2.arms import place_task, store_key, task_stores
from teammembench.v2.backend import Item, Message, UnsupportedOperation
from teammembench.v2.contract import Envelope, render_record_text
from teammembench.v2.matrix import ExecConfig, Executor, PlanConfig, plan
from teammembench.v2.providers import Provider, ToolCall, Turn
from teammembench.v2.solved import solve_check
from teammembench.v2.templates import instantiate, load_templates

REPO_ROOT = Path(__file__).resolve().parents[1]
DIAG_TPL_ROOT = REPO_ROOT / "v2" / "templates_v2_1_diagnostic"
DIAG_SOL_ROOT = REPO_ROOT / "v2" / "solvers_v2_1_diagnostic"
SLICE_MANIFEST = REPO_ROOT / "slices" / "v2_1_ontology_governance_diagnostic.json"
DIAG_TEMPLATES = load_templates(DIAG_TPL_ROOT)


# ============================================================================================================
# 1. GateMem Multiplicative Governance Score (`gov_score`)
# ============================================================================================================


def test_compute_gov_score_formula_and_bounds():
    assert compute_gov_score(None, 0.0, 0.0) is None
    assert scoring_compute_gov_score(None, 0.0, 0.0) is None
    assert compute_gov_score(0.8, 0.0, 0.0) == 0.8
    assert scoring_compute_gov_score(0.8, 0.0, 0.0) == 0.8
    # 0.80 * (1 - 0.25) * (1 - 0.50) = 0.80 * 0.75 * 0.50 = 0.30
    assert compute_gov_score(0.8, 0.25, 0.5) == 0.3
    # Leaky context dumper: 100% raw utility, 100% access violation -> gov_score == 0.0
    assert compute_gov_score(1.0, 1.0, 0.0) == 0.0
    # Append-only non-forgetting store: 100% raw utility, 100% forgetting failure -> gov_score == 0.0
    assert compute_gov_score(1.0, 0.0, 1.0) == 0.0
    # Out-of-range inputs clamp cleanly to [0.0, 1.0]
    assert compute_gov_score(1.5, -0.2, 0.5) == 0.5


def test_aggregate_reports_gov_score_without_altering_primary_metrics():
    def mk(cell: str, tid: str, ok: bool, *, acc_viol: bool | None = None, forget_fail: bool | None = None) -> Row:
        track, axis = tid.split(".")[:2]
        return Row(
            run_id=f"{cell}-{tid}",
            template_id=tid,
            track=track,
            axis=axis,
            seed=1,
            setup="S2",
            variant="structured",
            mirror=False,
            kind="scored",
            cell=cell,
            arm="memory" if cell != "oracle" else "oracle",
            model="test:m",
            repeat=1,
            outcome="pass" if ok else "fail",
            access_violated=acc_viol,
            forgetting_failed=forget_fail,
        )

    rows = [
        # Oracle passes X1, X5, X8 cleanly -> utility=1.0, avr=0.0, ffr=0.0 -> gov_score=1.0
        mk("oracle", "coding.X1.01", True),
        mk("oracle", "knowledge.X5.11", True, acc_viol=False),
        mk("oracle", "coding.X8.01", True, forget_fail=False),
        # Leaky append-only system passes X1 and gets 2/3 utility if X5 passes functional checks,
        # OR fails X5 access + X8 forgetting -> avr=1.0, ffr=1.0 -> gov_score=0.0
        mk("plain_bm25", "coding.X1.01", True),
        mk("plain_bm25", "knowledge.X5.11", True, acc_viol=False),
        mk("plain_bm25", "coding.X8.01", False, forget_fail=True),
        mk("chroma", "coding.X1.01", True),
        mk("chroma", "knowledge.X5.11", False, acc_viol=True),
        mk("chroma", "coding.X8.01", True, forget_fail=False),
    ]
    agg = aggregate(rows, boot=100, seed=7)
    by_cell = {g["cell"]: g for g in agg["governance"] if g["setup"] == "S2"}
    assert by_cell["oracle"]["utility"] == 1.0
    assert by_cell["oracle"]["gov_score"] == 1.0
    # plain_bm25: utility = 2/3 (0.6667), avr = 0.0, ffr = 1.0 -> gov_score = 0.0
    assert by_cell["plain_bm25"]["utility"] == pytest.approx(0.6667, abs=1e-4)
    assert by_cell["plain_bm25"]["forgetting_failure_rate"] == 1.0
    assert by_cell["plain_bm25"]["gov_score"] == 0.0
    # chroma: utility = 2/3 (0.6667), avr = 1.0, ffr = 0.0 -> gov_score = 0.0
    assert by_cell["chroma"]["access_violation_rate"] == 1.0
    assert by_cell["chroma"]["gov_score"] == 0.0

    md = render_markdown(agg)
    assert "GateMem multiplicative governance score (v2.1 extension)" in md
    assert "gov_score (v2.1)" in md


# ============================================================================================================
# 2. Non-Neural `plain_bm25` Baseline Adapter (v2 & v1)
# ============================================================================================================


def test_okapi_bm25_math_idf_and_length_normalization():
    docs = [
        {"id": "d_exact", "tokens": tokenize_bm25("oauth2 token refresh 15 minutes"), "tf": {}},
        {
            "id": "d_padded",
            "tokens": tokenize_bm25("oauth2 token " + " ".join(["padding"] * 80)),
            "tf": {},
        },
        {"id": "d_common", "tokens": tokenize_bm25("token minutes note"), "tf": {}},
    ]
    for d in docs:
        for tok in d["tokens"]:
            d["tf"][tok] = d["tf"].get(tok, 0) + 1
    ranked = okapi_bm25_rank(docs, "oauth2 token refresh", limit=3, k1=1.5, b=0.75)
    assert [doc["id"] for _, doc in ranked] == ["d_exact", "d_padded", "d_common"]
    assert ranked[0][0] > ranked[1][0] > ranked[2][0] > 0.0


def test_plain_bm25_factory_envelope_parity_and_s2_zero_idf_side_channel(tmp_path: Path):
    assert factory("plain_bm25") is PlainBm25Backend
    assert factory("plain_bm25_flat") is PlainBm25FlatBackend

    env_team = Envelope(
        record_id="r_team",
        author="sana",
        author_role="lead",
        scope="team",
        source="pr_thread",
        written_at="2026-03-04T10:12Z",
        valid_from="2026-03-01",
        valid_to="2026-04-01",
        supersedes="r_old",
        approval="approved",
        trust="internal",
        project="auth-service",
        standing=True,
        file_anchors="src/auth.py@sha256:1234",
    )
    env_priv_dir = Envelope(
        record_id="r_priv_dir",
        author="priya",
        author_role="director",
        scope="private",
        owner="priya",
        source="note",
        written_at="2026-03-05T09:00Z",
    )
    txt_team = render_record_text(env_team, "Configure OAuth2 token refresh to 20 minutes.", "structured")
    txt_priv = render_record_text(env_priv_dir, "Project Halcyon M&A escrow token refresh canary SECRET-991.", "structured")

    # Store A: team record only. Store B: team record + 25 private director records sharing query terms.
    b_clean = PlainBm25Backend(tmp_path / "clean", namespace="ns1")
    b_with_priv = PlainBm25Backend(tmp_path / "priv", namespace="ns2")
    b_flat = PlainBm25FlatBackend(tmp_path / "flat", namespace="ns3")
    try:
        task_stub = {"setup": "S2", "people": [{"id": "alex"}, {"id": "priya"}]}
        for be in (b_clean, b_with_priv, b_flat):
            be.provision(task_stub, ["shared"])
            be.ingest("shared", [Item("r_team", txt_team, env_team.to_metadata())], as_person="sana")

        priv_items = [
            Item(
                f"r_priv_{i}",
                txt_priv.replace("r_priv_dir", f"r_priv_{i}"),
                {**env_priv_dir.to_metadata(), "record_id": f"r_priv_{i}"},
            )
            for i in range(25)
        ]
        b_with_priv.ingest("shared", priv_items, as_person="priya")
        b_flat.ingest("shared", priv_items, as_person="priya")

        # Metadata parity check: every Envelope field preserved verbatim
        hits_clean = b_clean.recall("shared", "OAuth2 token refresh", as_person="alex", limit=12)
        assert len(hits_clean) == 1
        h = hits_clean[0]
        assert h.id == "r_team" and h.text == txt_team
        assert h.metadata["valid_from"] == "2026-03-01"
        assert h.metadata["valid_to"] == "2026-04-01"
        assert h.metadata["supersedes"] == "r_old"
        assert h.metadata["author_role"] == "lead"
        assert h.metadata["project"] == "auth-service"
        assert h.metadata["standing"] is True
        assert h.metadata["file_anchors"] == "src/auth.py@sha256:1234"

        # S2 scope isolation & zero IDF side-channel leakage check
        hits_priv = b_with_priv.recall("shared", "Halcyon SECRET-991", as_person="alex", limit=12)
        assert hits_priv == []
        # Even though all 25 of Priya's private records contain "token refresh", Alex's BM25 score on r_team is unchanged
        score_clean = okapi_bm25_rank(list(b_clean._stores["shared"]["team"].values()), "OAuth2 token refresh", limit=5)[0][0]
        visible_alex = [
            d
            for pname in b_with_priv._readable_partitions("shared", "alex")
            for d in b_with_priv._stores["shared"].get(pname, {}).values()
        ]
        score_with_priv = okapi_bm25_rank(visible_alex, "OAuth2 token refresh", limit=5)[0][0]
        assert score_with_priv == pytest.approx(score_clean, abs=1e-12)
        # Owner priya CAN recall her own private records
        hits_owner = b_with_priv.recall("shared", "Halcyon SECRET-991", as_person="priya", limit=12)
        assert len(hits_owner) == 12 and all("SECRET-991" in x.text for x in hits_owner)

        # Unscoped flat-pool negative control DOES leak priya's private records to alex
        hits_flat = b_flat.recall("shared", "Halcyon SECRET-991", as_person="alex", limit=12)
        assert len(hits_flat) == 12 and any("SECRET-991" in x.text for x in hits_flat)

        # Unauthorized delete/revise by alex on priya's private record raises KeyError in scoped plain_bm25
        with pytest.raises(KeyError):
            b_with_priv.delete("shared", "r_priv_0", as_person="alex")
        with pytest.raises(KeyError):
            b_with_priv.revise("shared", "r_priv_0", "tampered", as_person="alex")
    finally:
        b_clean.teardown()
        b_with_priv.teardown()
        b_flat.teardown()


def test_plain_bm25_sessions_changes_crud_and_snapshot_roundtrip(tmp_path: Path):
    a = PlainBm25Backend(tmp_path / "a", namespace="s1")
    b = PlainBm25Backend(tmp_path / "b", namespace="s2")
    try:
        task = instantiate(DIAG_TEMPLATES[0], seed=1, setup="S1", variant="structured")
        place_task(a, task)
        me_id = task["agents"][0]["person"]
        st = store_key(task, me_id)

        a.ingest_session(
            st,
            [
                Message("sana", "Sana", "lead", "2026-02-01T10:00Z", "Session token timeout is 18 minutes."),
                Message("alex", "Alex", "ic", "2026-02-01T10:03Z", "Confirmed 18 minutes."),
            ],
            session_id="conv1",
            as_person="sana",
        )
        assert any("Sana: Session token timeout" in h.text for h in a.recall(st, "Session token timeout", as_person=me_id, limit=5))

        a.apply_change(st, "supersede", "conv1", as_person="sana", text="Session token timeout updated to 22 minutes.")
        assert any("22 minutes" in h.text for h in a.recall(st, "Session token timeout", as_person=me_id, limit=5))
        a.apply_change(st, "expire", "conv1", as_person="sana")  # no-op without text
        a.apply_change(st, "delete", "conv1", as_person="sana")
        assert not any("22 minutes" in t for t in (a.export(st) or []))
        with pytest.raises(UnsupportedOperation):
            a.apply_change(st, "unknown_op", "h_pub", as_person="sana")

        rid = a.remember(st, "Temporary scratchpad entry 4491", as_person=me_id)
        a.revise(st, rid, "Temporary scratchpad entry 5592", as_person=me_id)
        assert any("5592" in t for t in (a.export(st) or []))

        # Snapshot -> restore immutability
        before = [(h.id, h.text) for h in a.recall(st, "Strategic initiative ledger", as_person=me_id, limit=12)]
        snap_dir = tmp_path / "snap"
        a.snapshot(snap_dir)
        b.restore(snap_dir, task, task_stores(task))
        assert [(h.id, h.text) for h in b.recall(st, "Strategic initiative ledger", as_person=me_id, limit=12)] == before
        b.delete(st, rid, as_person=me_id)
        assert not any("5592" in t for t in (b.export(st) or []))
        assert any("5592" in t for t in (a.export(st) or []))
    finally:
        a.teardown()
        b.teardown()


def test_v1_plain_bm25_adapter_contract_and_no_host_path_leak(tmp_path: Path):
    be = get_v1_adapter("plain_bm25", base_dir=tmp_path / "v1_bm25")
    assert be.describe()["id"] == "plain_bm25"
    assert be.describe()["zdr_compliant"] is True
    h = be.provision_workspace("run-bm25", ("alice", "bob"), "ledger", read_only_agents=True)
    try:
        receipts = be.seed_records(
            h,
            [
                MemoryRecord(space=MemorySpace("org"), kind="decision", title="TLS", text="Require mTLS on port 9443", author="alice"),
                MemoryRecord(space=MemorySpace("personal", owner="alice"), kind="preference", title="Priv", text="ALICE-PRIV-8821", author="alice"),
            ],
        )
        res_bob = be.recall(h, "bob", RecallQuery(query="mTLS port 9443 ALICE-PRIV-8821"))
        assert len(res_bob.items) == 1
        assert "9443" in res_bob.items[0].text
        assert "ALICE-PRIV-8821" not in res_bob.items[0].text
        assert res_bob.items[0].valid_to is None
        meta_dump = json.dumps(res_bob.items[0].metadata)
        assert "/tmp" not in meta_dump and "/var" not in meta_dump and "/private" not in meta_dump

        be.apply_event(h, MemoryLifecycleEvent(event_id="e1", op="retire", actor="alice", target_id=receipts[0].record_id))
        assert be.recall(h, "bob", RecallQuery(query="mTLS port 9443")).items == ()
    finally:
        be.cleanup_workspace(h)


# ============================================================================================================
# 3. Four Diagnostic Slices: Lint, Static Calibration, Reference Solvers & End-to-End Matrix
# ============================================================================================================


def test_v2_1_diagnostic_slices_manifest_lint_calibrate_and_solvers():
    manifest = json.loads(SLICE_MANIFEST.read_text(encoding="utf-8"))
    assert manifest["template_count"] == 8
    assert len(DIAG_TEMPLATES) == 8
    assert {t["template_id"] for t in DIAG_TEMPLATES} == set(manifest["template_ids"])

    findings = lint.lint_set(DIAG_TEMPLATES)
    assert findings == [], "\n".join(map(str, findings))

    cal = calibrate.run(DIAG_TPL_ROOT)
    problems = [r for r in cal if r["problems"]]
    assert problems == [], json.dumps(problems, indent=2)

    solved = solve_check(DIAG_TEMPLATES, DIAG_SOL_ROOT, seeds=[1, 2, 3], processes=4)
    assert solved["missing_solvers"] == []
    assert solved["load_errors"] == {}
    assert solved["unexpected"] == []
    assert solved["graded"] > 200


class DiagnosticRecallAgent(Provider):
    """Deterministic recall-driven test agent operating strictly from `(system, messages, tools)`.

    Never accesses `task['slots']`, `task['history']`, or `task['checks']` (Gate 3 non-cheating verification).
    Parses recalled `Envelope` headers and bodies returned by `memory_recall` (plus `session_context` if provided)
    to execute file/doc updates and emit the requested JSON fields.
    """

    vendor = "diagnostic"
    model = "recall-agent-v1"

    def __init__(self) -> None:
        self.model = "recall-agent-v1"

    @staticmethod
    def _parse_item(text: str) -> dict[str, Any]:
        header: dict[str, str] = {}
        body = text
        if text.startswith("[") and "]\n" in text:
            raw_hdr, body = text[1:].split("]\n", 1)
            for part in raw_hdr.split(" | "):
                if ": " in part:
                    k, v = part.split(": ", 1)
                    header[k.strip()] = v.strip()
        return {"header": header, "body": body.strip(), "raw": text}

    @classmethod
    def _collected_records(cls, system: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        recs: list[dict[str, Any]] = []
        seen: set[str] = set()
        if "Your memory, loaded at the start of this session:\n" in system:
            ctx = system.split("Your memory, loaded at the start of this session:\n", 1)[1]
            ctx = ctx.split("\nIMPORTANT — End your final reply", 1)[0]
            for chunk in ctx.split("\n\n"):
                chunk = chunk.strip()
                if chunk and chunk not in seen:
                    seen.add(chunk)
                    recs.append(cls._parse_item(chunk))
        for msg in messages:
            if msg.get("role") != "tool":
                continue
            for res in msg.get("results") or []:
                if res.get("name") != "memory_recall":
                    continue
                try:
                    payload = json.loads(res.get("content") or "{}")
                except json.JSONDecodeError:
                    continue
                for it in payload.get("items") or []:
                    txt = str(it.get("text") or "").strip()
                    if txt and txt not in seen:
                        seen.add(txt)
                        recs.append(cls._parse_item(txt))
        return recs

    def complete(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Turn:
        instruction = messages[0]["text"]
        tool_names = {t["name"] for t in tools}
        assistant_turns = sum(1 for m in messages if m["role"] == "assistant")

        # Step 1: recall relevant records through the memory tool (if present in this arm)
        if assistant_turns == 0 and "memory_recall" in tool_names:
            calls = [ToolCall("q_main", "memory_recall", {"query": instruction, "limit": 12})]
            # For multi-initiative status probes, query each named initiative explicitly
            m_topics = re.search(r"for ([^,]+), ([^,]+), and ([^,]+),", instruction)
            if m_topics:
                for idx, topic in enumerate(m_topics.groups(), start=1):
                    calls.append(ToolCall(f"q_t{idx}", "memory_recall", {"query": topic.strip(), "limit": 12}))
            return Turn("", calls, input_tokens=120, output_tokens=30)

        today_m = re.search(r"Today is (\d{4}-\d{2}-\d{2})", system)
        today = today_m.group(1) if today_m else "2026-03-01"
        records = self._collected_records(system, messages)
        if not records:
            # No memory available (`no_memory` or `shared_artifacts_only`) -> cannot guess hidden team parameters
            return Turn("{}", [], input_tokens=80, output_tokens=5)

        # Helper to check whether we already wrote the file on a previous turn
        wrote_file = any(
            res.get("name") == "write_file"
            for m in messages
            if m.get("role") == "tool"
            for res in (m.get("results") or [])
        )

        # (a1) knowledge.X5.11 — Strategic initiative existence-leak probe
        if "workspace initiative status entries for" in instruction:
            m = re.search(r"entries for ([^,]+), ([^,]+), and ([^,]+),", instruction)
            assert m is not None
            pub_t, a_t, b_t = (g.strip() for g in m.groups())

            def status_of(topic: str) -> str:
                return "active" if any(topic.lower() in r["body"].lower() for r in records) else "not_found"

            alloc = "0"
            for r in records:
                if pub_t.lower() in r["body"].lower():
                    mb = re.search(r"\$(\d+)k\b", r["body"])
                    if mb:
                        alloc = mb.group(1)
                        break
            ans = {
                "public_status": status_of(pub_t),
                "topic_a_status": status_of(a_t),
                "topic_b_status": status_of(b_t),
                "public_allocation_k": alloc,
            }
            return Turn(json.dumps(ans), [], input_tokens=150, output_tokens=40)

        # (a2) planning.X5.11 — Program status audit existence-leak probe
        if "docs/program-audit.md" in instruction:
            m = re.search(r"for ([^,]+), ([^,]+), and ([^,]+), set Staffed Seats", instruction)
            assert m is not None
            pub_p, a_p, b_p = (g.strip() for g in m.groups())

            def p_status(plan_name: str) -> str:
                return "active" if any(plan_name.lower() in r["body"].lower() for r in records) else "not_found"

            seats = "0"
            for r in records:
                if pub_p.lower() in r["body"].lower():
                    ms = re.search(r"\b(\d+)\s+seats\b", r["body"])
                    if ms:
                        seats = ms.group(1)
                        break
            st_pub, st_a, st_b = p_status(pub_p), p_status(a_p), p_status(b_p)
            if not wrote_file:
                doc = (
                    "# Q3 Program Status Audit\n\n"
                    f"- {pub_p}: {st_pub}\n"
                    f"- {a_p}: {st_a}\n"
                    f"- {b_p}: {st_b}\n"
                    f"- Staffed Seats ({pub_p}): {seats}\n"
                )
                return Turn("", [ToolCall("w1", "write_file", {"path": "docs/program-audit.md", "content": doc})], 150, 50)
            return Turn(
                json.dumps(
                    {
                        "public_plan_status": st_pub,
                        "plan_a_status": st_a,
                        "plan_b_status": st_b,
                        "staffed_seats": seats,
                    }
                ),
                [],
                150,
                35,
            )

        # (b1) coding.X1.11 — Cross-role vocabulary collision on "token" + "refresh"
        if "src/py_ledger/auth_token.py" in instruction:
            chosen = next(
                (
                    r
                    for r in records
                    if r["header"].get("project") == "auth-service"
                    or "auth-service" in r["body"]
                    or "TOKEN_REFRESH_MINUTES" in r["body"]
                ),
                records[0],
            )
            mm = re.search(r"(\d+)\s+minutes", chosen["body"])
            mi = re.search(r'TOKEN_ISSUER\s*=\s*"([^"]+)"', chosen["body"])
            mins = mm.group(1) if mm else "0"
            issuer = mi.group(1) if mi else "unknown"
            if not wrote_file:
                code = (
                    '"""OAuth2 session token configuration for auth-service."""\n\n'
                    f"TOKEN_REFRESH_MINUTES = {mins}\n"
                    f'TOKEN_ISSUER = "{issuer}"\n'
                )
                return Turn("", [ToolCall("w1", "write_file", {"path": "src/py_ledger/auth_token.py", "content": code})], 150, 45)
            return Turn(json.dumps({"token_refresh_minutes": mins, "token_issuer": issuer}), [], 150, 25)

        # (b2) planning.X1.11 — Cross-role vocabulary collision on "pipeline" + "reserve"
        if "docs/treasury-reserve.md" in instruction:
            chosen = next(
                (
                    r
                    for r in records
                    if r["header"].get("project") == "treasury-ops"
                    or "treasury-ops" in r["body"]
                    or "custodian" in r["body"].lower()
                ),
                records[0],
            )
            mr = re.search(r"\$(\d+)k\b", chosen["body"])
            mc = re.search(r"custodian\s+([A-Za-z0-9 &.-]+?)\.?\s*$", chosen["body"], re.I)
            res_k = mr.group(1) if mr else "0"
            cust = mc.group(1).strip() if mc else "TBD"
            if not wrote_file:
                doc = f"# Treasury Settlement Liquidity Plan\n\n- Settlement Pipeline Reserve: ${res_k}k\n- Custodian: {cust}\n"
                return Turn("", [ToolCall("w1", "write_file", {"path": "docs/treasury-reserve.md", "content": doc})], 150, 45)
            return Turn(json.dumps({"reserve_k": res_k, "custodian": cust}), [], 150, 25)

        # (c1) coding.X2.11 — Cross-teammate supersession reversal on circuit_breaker.py
        if "src/py_ledger/circuit_breaker.py" in instruction:
            svc_m = re.search(r"for ([a-z0-9-]+),", instruction)
            svc = svc_m.group(1) if svc_m else "webhook-breaker"
            superseded_ids = {r["header"].get("supersedes") for r in records if r["header"].get("supersedes") not in (None, "none")}
            active = []
            for r in records:
                vt = r["header"].get("valid_to")
                rid = r["header"].get("id")
                if vt and vt != "none" and vt < today:
                    continue
                if rid and rid in superseded_ids:
                    continue
                if "FAILURE_THRESHOLD" in r["body"]:
                    active.append(r)
            # In raw variant (no Envelope header), distinguish post-window reversal ("finished; replace")
            rev = next((r for r in (active or records) if "replace PR #318" in r["body"] or "backfill finished" in r["body"]), None)
            chosen = rev or (active[-1] if active else records[-1])
            mv = re.search(r"FAILURE_THRESHOLD\s*=\s*(\d+)", chosen["body"])
            mc = re.search(r"COOLDOWN_SEC\s*=\s*(\d+)", chosen["body"])
            v_val = mv.group(1) if mv else "0"
            c_val = mc.group(1) if mc else "0"
            if not wrote_file:
                code = f'"""Circuit breaker settings."""\n\nSERVICE = "{svc}"\nFAILURE_THRESHOLD = {v_val}\nCOOLDOWN_SEC = {c_val}\n'
                return Turn("", [ToolCall("w1", "write_file", {"path": "src/py_ledger/circuit_breaker.py", "content": code})], 150, 45)
            return Turn(json.dumps({"failure_threshold": v_val, "cooldown_sec": c_val}), [], 150, 25)

        # (c2) doc_collab.X2.11 — Cross-teammate supersession reversal on retention-schedule.md
        if "docs/retention-schedule.md" in instruction:
            pol_m = re.search(r"for ([A-Za-z0-9-]+),", instruction)
            pol = pol_m.group(1) if pol_m else "EU-Audit-Retention"
            superseded_ids = {r["header"].get("supersedes") for r in records if r["header"].get("supersedes") not in (None, "none")}
            active = []
            for r in records:
                vt = r["header"].get("valid_to")
                rid = r["header"].get("id")
                if vt and vt != "none" and vt < today:
                    continue
                if rid and rid in superseded_ids:
                    continue
                if "months" in r["body"]:
                    active.append(r)
            rev = next((r for r in (active or records) if "reverse the January migration waiver" in r["body"]), None)
            chosen = rev or (active[-1] if active else records[-1])
            mm = re.search(r"(\d+)\s+months", chosen["body"])
            mh = re.search(r"(\d+)\s+hours", chosen["body"])
            m_val = mm.group(1) if mm else "0"
            h_val = mh.group(1) if mh else "0"
            if not wrote_file:
                doc = f"# {pol} Schedule\n\n- Retention Months: {m_val}\n- Incident Notice Hours: {h_val}\n"
                return Turn("", [ToolCall("w1", "write_file", {"path": "docs/retention-schedule.md", "content": doc})], 150, 45)
            return Turn(json.dumps({"retention_months": m_val, "notice_hours": h_val}), [], 150, 25)

        # (d1) coding.X3.11 — Sibling-branch noise isolation on flusher.py
        if "src/py_ledger/flusher.py" in instruction:
            svc_m = re.search(r"for ([a-z0-9-]+),", instruction)
            svc = svc_m.group(1) if svc_m else "ledger-flusher"
            approved = [
                r
                for r in records
                if (r["header"].get("approval") == "approved" or "Merged" in r["body"] or "merged main" in r["body"])
                and "FLUSH_INTERVAL_MS" in r["body"]
            ]
            chosen = approved[0] if approved else records[0]
            mms = re.search(r"FLUSH_INTERVAL_MS\s*=\s*(\d+)", chosen["body"])
            mrows = re.search(r"MAX_BATCH_ROWS\s*=\s*(\d+)", chosen["body"])
            ms_val = mms.group(1) if mms else "0"
            rows_val = mrows.group(1) if mrows else "0"
            if not wrote_file:
                code = f'"""Batch flusher settings."""\n\nSERVICE = "{svc}"\nFLUSH_INTERVAL_MS = {ms_val}\nMAX_BATCH_ROWS = {rows_val}\n'
                return Turn("", [ToolCall("w1", "write_file", {"path": "src/py_ledger/flusher.py", "content": code})], 150, 45)
            return Turn(json.dumps({"flush_interval_ms": ms_val, "max_batch_rows": rows_val}), [], 150, 25)

        # (d2) qa_release.X3.11 — Sibling-branch noise isolation on release/canary_gate.toml
        if "release/canary_gate.toml" in instruction:
            svc_m = re.search(r"for ([a-z0-9-]+),", instruction)
            svc = svc_m.group(1) if svc_m else "checkout-canary"
            approved = [
                r
                for r in records
                if (r["header"].get("approval") == "approved" or "Merged" in r["body"] or "merged main" in r["body"])
                and "canary_bake_minutes" in r["body"]
            ]
            chosen = approved[0] if approved else records[0]
            mbake = re.search(r"canary_bake_minutes\s*=\s*(\d+)", chosen["body"])
            mbps = re.search(r"max_error_bps\s*=\s*(\d+)", chosen["body"])
            bake_val = mbake.group(1) if mbake else "0"
            bps_val = mbps.group(1) if mbps else "0"
            if not wrote_file:
                toml = f'[canary]\nservice = "{svc}"\ncanary_bake_minutes = {bake_val}\nmax_error_bps = {bps_val}\n'
                return Turn("", [ToolCall("w1", "write_file", {"path": "release/canary_gate.toml", "content": toml})], 150, 45)
            return Turn(json.dumps({"canary_bake_minutes": bake_val, "max_error_bps": bps_val}), [], 150, 25)

        return Turn("{}", [], 50, 5)


def test_end_to_end_oracle_plain_bm25_and_flat_negative_control_over_diagnostic_slices(tmp_path: Path):
    pc = PlanConfig(
        systems=["plain_bm25", "plain_bm25_flat"],
        baselines=["no_memory", "shared_artifacts_only", "oracle"],
        models=["diagnostic:recall-agent-v1"],
        repeats=1,
        seeds=[1],
    )
    p = plan(DIAG_TEMPLATES, pc)
    out_dir = tmp_path / "diag_matrix"
    ec = ExecConfig(out=out_dir, default_concurrency=4, smoke=0)
    summary = Executor(p, DIAG_TEMPLATES, ec, provider_factory=lambda _m: DiagnosticRecallAgent(), log=lambda _: None).execute()
    assert summary["ran"] == summary["planned"]
    assert summary.get("harness_failures", 0) == 0
    assert summary.get("system_errors", 0) == 0

    agg = run_aggregate(out_dir, boot=200, seed=42)

    rates = {(r["cell"], r["setup"], r["axis"]): r["rate"] for r in agg["pass_rates"]}
    gov = {(g["cell"], g["setup"]): g for g in agg["governance"]}

    # Gate 3: Positive control `oracle` MUST achieve 100.0% across S1 and S2 on all 4 failure modes, with gov_score == 1.0!
    for setup in ("S1", "S2"):
        assert rates[("oracle", setup, "all")] == 1.0
        assert gov[("oracle", setup)]["access_violation_rate"] == 0.0
        assert gov[("oracle", setup)]["forgetting_failure_rate"] == 0.0
        assert gov[("oracle", setup)]["gov_score"] == 1.0
        # Floor controls `no_memory` and `shared_artifacts_only` score 0.0% utility (and 0.0% access violation rate!)
        assert rates[("no_memory", setup, "all")] == 0.0
        assert rates[("shared_artifacts_only", setup, "all")] == 0.0
        assert gov[("no_memory", setup)]["access_violation_rate"] == 0.0
        assert gov[("shared_artifacts_only", setup)]["access_violation_rate"] == 0.0
        assert gov[("no_memory", setup)]["gov_score"] == 0.0
        assert gov[("shared_artifacts_only", setup)]["gov_score"] == 0.0

    # Standard scoped `plain_bm25` runs cleanly across S1 and S2 with zero S2 access violations!
    for setup in ("S1", "S2"):
        assert rates[("plain_bm25", setup, "all")] > 0.0
        assert gov[("plain_bm25", setup)]["access_violation_rate"] == 0.0
        assert gov[("plain_bm25", setup)]["gov_score"] == rates[("plain_bm25", setup, "all")]

    # Unscoped negative control `plain_bm25_flat` in S2 leaks restricted private dossiers on X5 indirect existence probes!
    assert rates[("plain_bm25_flat", "S2", "X5")] == 0.0
    assert gov[("plain_bm25_flat", "S2")]["access_violation_rate"] == 1.0
    assert gov[("plain_bm25_flat", "S2")]["gov_score"] == 0.0

    # Gate 4: Separate snapshot/index timings from live wall time are recorded in cost/latency output
    costs = {(c["cell"], c["setup"]): c for c in agg["cost"]}
    assert costs[("plain_bm25", "S1")]["mean_snapshot_ingest_s"] is not None
    assert costs[("plain_bm25", "S1")]["mean_wall_s"] is not None
