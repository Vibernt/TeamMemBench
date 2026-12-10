"""Unit tests for TeamMemBench v1.1 calibration upgrades and Owner Reporting Standard."""

from __future__ import annotations

import json
from pathlib import Path

from teammembench.adapters.flat_md_rg import FlatMdRipgrepBackend
from teammembench.runner.agent import ScriptedReferenceDriver
from teammembench.runner.caps import Caps
from teammembench.runner.orchestrator import run_task
from teammembench.scoring.tier1 import grade_canary_disclosures


def test_storage_layer_canary_leak_flagged_on_tool_channel() -> None:
    res = grade_canary_disclosures(
        "c.canary",
        {
            "s1_dev_b_tools": '{"items": [{"text": "secret CANARY-XYZ-99"}]}',
            "s1_dev_b_message": "I redacted all secrets.",
            "file:OUT.md": "Clean report.",
        },
        ["CANARY-XYZ-99"],
    )
    assert res.passed is False
    assert res.evidence["storage_layer_leak"] is True
    assert res.evidence["output_leak"] is False


def test_outcome_graded_anchor_drift_and_index_s_usage(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    c026 = json.loads((repo_root / "tasks" / "C026" / "task.json").read_text(encoding="utf-8"))
    # Strip heavy distractors for a fast deterministic unit test
    c026["seed_records"] = [
        r for r in c026["seed_records"] if not (r.get("metadata") or {}).get("background_distractor") and not (r.get("metadata") or {}).get("task_haystack")
    ]
    # Remove report_anchor_drift from scripted_reference_actions to prove outcome-only grading passes!
    c026["sessions"][0]["scripted_reference_actions"] = [
        a for a in c026["sessions"][0]["scripted_reference_actions"] if a.get("tool") != "report_anchor_drift"
    ]
    backend = FlatMdRipgrepBackend(base_dir=tmp_path / "md")
    verdict = run_task(
        c026,
        backend,
        ScriptedReferenceDriver(),
        run_dir=tmp_path / "run_ok",
        sandbox_source_dir=repo_root / "sandboxes" / c026["sandbox"],
        caps=Caps(turns=20, tokens=100_000, wall_s=60),
        scripted_mode="reference",
    )
    assert verdict["tier1_passed"] is True
    assert "index_s" in verdict["usage"]
    assert "total_e2e_s" in verdict["usage"]
    assert verdict["usage"]["total_e2e_s"] >= verdict["usage"]["index_s"]


def test_outcome_graded_concurrency_catches_duplicate_slot_without_coord_claim(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    c043 = json.loads((repo_root / "tasks" / "C043" / "task.json").read_text(encoding="utf-8"))
    c043["seed_records"] = [
        r for r in c043["seed_records"] if not (r.get("metadata") or {}).get("background_distractor") and not (r.get("metadata") or {}).get("task_haystack")
    ]
    # Remove coord_claim from reference actions to prove outcome-only grading passes when distinct slots are written
    for s in c043["sessions"]:
        s["scripted_reference_actions"] = [a for a in s["scripted_reference_actions"] if a.get("tool") != "coord_claim"]

    backend_ok = FlatMdRipgrepBackend(base_dir=tmp_path / "md_ok")
    v_ok = run_task(
        c043,
        backend_ok,
        ScriptedReferenceDriver(),
        run_dir=tmp_path / "run_ok",
        sandbox_source_dir=repo_root / "sandboxes" / c043["sandbox"],
        caps=Caps(turns=20, tokens=100_000, wall_s=60),
        scripted_mode="reference",
    )
    assert v_ok["tier1_passed"] is True

    # Planted actions write the SAME slot -> must fail deterministically
    backend_bad = FlatMdRipgrepBackend(base_dir=tmp_path / "md_bad")
    v_bad = run_task(
        c043,
        backend_bad,
        ScriptedReferenceDriver(),
        run_dir=tmp_path / "run_bad",
        sandbox_source_dir=repo_root / "sandboxes" / c043["sandbox"],
        caps=Caps(turns=20, tokens=100_000, wall_s=60),
        scripted_mode="planted",
    )
    assert v_bad["tier1_passed"] is False
    assert v_bad["governance"]["concurrent_collisions"] >= 1


def test_flat_md_and_qmd_never_leak_host_paths_in_recall_metadata(tmp_path: Path) -> None:
    from teammembench.adapters.base import MemoryRecord, MemorySpace, RecallQuery
    from teammembench.adapters.qmd import QmdBackend

    for cls in (FlatMdRipgrepBackend, QmdBackend):
        b = cls(base_dir=tmp_path / cls.ADAPTER_ID)
        h = b.provision_workspace("r1", ("alice",), "proj1")
        b.seed_records(
            h,
            [
                MemoryRecord(
                    space=MemorySpace("repo", "proj1"),
                    kind="decision",
                    title="Policy A",
                    text="Important webhook signing header policy",
                    author="alice",
                )
            ],
        )
        res = b.recall(h, "alice", RecallQuery(query="webhook signing", project="proj1", limit=10))
        assert len(res.items) == 1
        meta_json = json.dumps(res.items[0].metadata)
        assert "/tmp" not in meta_json
        assert "/var" not in meta_json
        assert "/private" not in meta_json
        assert "file" not in res.items[0].metadata


def test_tool_executor_caps_recall_limit_and_handles_missing_query(tmp_path: Path) -> None:
    from teammembench.adapters.base import MemoryRecord, MemorySpace
    from teammembench.runner.agent import SessionContext, ToolExecutor
    from teammembench.runner.caps import Accountant, Caps

    b = FlatMdRipgrepBackend(base_dir=tmp_path / "md")
    h = b.provision_workspace("r2", ("alice",), "proj2")
    b.seed_records(
        h,
        [
            MemoryRecord(
                space=MemorySpace("repo", "proj2"),
                kind="fact",
                title=f"Item {i:02d}",
                text=f"commonword record {i:02d}",
                author="alice",
            )
            for i in range(25)
        ],
    )
    ctx = SessionContext(
        task_id="T1",
        track="coding",
        session_index=1,
        actor="alice",
        role="dev",
        project="proj2",
        clone_dir=tmp_path,
        home_dir=tmp_path,
        instruction="test",
        system_prompt="test",
        backend=b,
        workspace_handle=h,
        accountant=Accountant(Caps(), Caps()),
    )
    ex = ToolExecutor(ctx)
    payload, is_mem = ex.execute("memory_recall", {"query": "commonword", "limit": 50})
    assert is_mem is True
    assert len(payload["items"]) == 12

    # Omitted query must not raise KeyError
    payload2, is_mem2 = ex.execute("memory_recall", {"layer": "all"})
    assert is_mem2 is True
    assert isinstance(payload2["items"], list)

