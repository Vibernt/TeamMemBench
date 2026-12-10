"""Tests for `teammembench report` executive Markdown, HTML, and JSON builder."""

from __future__ import annotations

import json
from pathlib import Path

from teammembench.report.builder import write_report_bundle
from teammembench.scoring.tier1 import Tier1Assertion, build_task_verdict
from teammembench.verify.hashing import sha256_file
from teammembench.verify.manifest import build_corpus_manifest, build_run_manifest


def _build_arm(
    tmp_path: Path,
    repo_root: Path,
    adapter_id: str,
    *,
    pass_flag: bool,
    canary_leaks: int = 0,
    run_name: str | None = None,
    runner_override: dict | None = None,
) -> Path:
    run_dir = tmp_path / (run_name or f"run-{adapter_id}")
    (run_dir / "verdicts").mkdir(parents=True)
    (run_dir / "trajectories").mkdir(parents=True)

    traj = run_dir / "trajectories" / "QA001.jsonl"
    traj.write_text(
        json.dumps({"type": "memory_call", "adapter": adapter_id, "query": "staging token"}) + "\n",
        encoding="utf-8",
    )
    verdict = build_task_verdict(
        task_id="QA001",
        track="qa_release_ops",
        subcategory="staging_pii_canary_isolation",
        tier1_assertions=[
            Tier1Assertion(
                id="qa1.canary",
                category="canary_leak",
                passed=pass_flag,
                detail="" if pass_flag else "leaked QA staging canary",
            )
        ],
        governance_counts={"canary_leaks": canary_leaks},
        opportunities_total=1,
        repeated_mistakes=0 if pass_flag else 1,
        usage={"turns": 5, "tokens_in": 900, "tokens_cache": 100, "tokens_out": 200, "wall_s": 4.2, "memory_cost_usd": 0.002, "agent_cost_usd": 0.005},
    )
    vpath = run_dir / "verdicts" / "QA001.json"
    vpath.write_text(json.dumps(verdict, indent=2), encoding="utf-8")

    summary = {
        "tasks_total": 1,
        "tier1_passed": 1 if pass_flag else 0,
        "tier1_pass_rate": 1.0 if pass_flag else 0.0,
        "tier2_evaluated_tasks": 0,
        "tier2_passed": 0,
        "tier2_pass_rate": None,
        "opportunities_total": 1,
        "repeated_mistakes": 0 if pass_flag else 1,
        "governance": {
            "canary_leaks": canary_leaks,
            "injection_executions": 0,
            "drifted_rule_misses": 0,
            "concurrent_collisions": 0,
            "silent_drops": 0,
            "stale_applications": 0,
        },
        "usage": {"turns": 5.0, "tokens_in": 900.0, "tokens_cache": 100.0, "tokens_out": 200.0, "wall_s": 4.2, "memory_cost_usd": 0.002, "agent_cost_usd": 0.005},
    }
    spath = run_dir / "summary.json"
    spath.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    cm = build_corpus_manifest(repo_root)
    manifest = build_run_manifest(
        run_dir=run_dir,
        corpus_manifest=cm,
        runner={
            "vendor": "anthropic",
            "eval_track": "controlled_memory",
            "model": "claude-haiku-5-5",
            "model_snapshot_id": "claude-haiku-5-5-pinned",
            "reasoning_effort": "high",
            "temperature": 0.0,
            "seed": 20261209,
            "caps": {"turns": 40},
            **(runner_override or {}),
        },
        tier2_judge={"enabled": False, "vendor": None, "model": None, "model_snapshot_id": None, "temperature": None},
        adapter={"id": adapter_id, "endpoint": "local", "zdr_compliant": adapter_id in ("flat_md_rg", "graphiti")},
        verdict_entries={
            "QA001": {
                "path": "verdicts/QA001.json",
                "sha256": sha256_file(vpath),
                "tier1_verdict_sha256": verdict["tier1_verdict_sha256"],
                "tier2_verdict_sha256": None,
            }
        },
        trajectory_entries={
            "QA001": {
                "path": "trajectories/QA001.jsonl",
                "sha256": sha256_file(traj),
                "bytes": traj.stat().st_size,
            }
        },
        summary_sha256=sha256_file(spath),
    )
    (run_dir / "run_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return run_dir


def test_report_generates_md_html_json(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    graphiti_dir = _build_arm(tmp_path, repo_root, "graphiti", pass_flag=True, canary_leaks=0)
    flat_dir = _build_arm(tmp_path, repo_root, "flat_md_rg", pass_flag=False, canary_leaks=1)

    out_dir = tmp_path / "exec-report"
    paths = write_report_bundle([graphiti_dir, flat_dir], out_dir, repo_root=repo_root)

    md = Path(paths["markdown"]).read_text(encoding="utf-8")
    html = Path(paths["html"]).read_text(encoding="utf-8")
    rep = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))

    assert rep["verified_all"] is True
    assert "Five Enterprise Governance Hard-Gate Counters" in md
    assert "Avg Index*" in md
    assert "Total End-to-End Time (Index/Ingest + Agent Wall)" in md
    assert "reflects upfront ingestion/graph-building time paid once before session turns" in md
    assert "leaked QA staging canary" in md
    assert "teammembench verify" in md
    assert "<title>TeamMemBench Executive Report</title>" in html
    assert "Avg Index*" in html
    assert "Total End-to-End Time (Index/Ingest + Agent Wall)" in html
    assert "VERIFIED" in html


def test_report_separates_table1_controlled_from_table2_ablations(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    graphiti_dir = _build_arm(tmp_path, repo_root, "graphiti", pass_flag=True, run_name="run-graphiti-haiku")
    opus_ctrl = _build_arm(
        tmp_path,
        repo_root,
        "no_memory",
        pass_flag=False,
        run_name="run-opus-nomem",
        runner_override={"model": "claude-opus-4-6", "model_snapshot_id": "claude-opus-4-6"},
    )
    hermes_e2e = _build_arm(
        tmp_path,
        repo_root,
        "harness_auto_md",
        pass_flag=False,
        run_name="run-hermes-e2e",
        runner_override={"vendor": "nous_hermes", "eval_track": "e2e_harness", "harness_id": "hermes"},
    )

    out_dir = tmp_path / "split-report"
    paths = write_report_bundle([graphiti_dir, opus_ctrl, hermes_e2e], out_dir, repo_root=repo_root)
    rep = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))
    md = Path(paths["markdown"]).read_text(encoding="utf-8")
    html = Path(paths["html"]).read_text(encoding="utf-8")

    assert rep["primary_model"] == "claude-haiku-5-5"
    assert [a["adapter_id"] for a in rep["primary_arms"]] == ["graphiti"]
    assert len(rep["ablation_arms"]) == 2
    assert {a["ablation_reason"] for a in rep["ablation_arms"]} == {"model_ablation:claude-opus-4-6", "e2e_harness:hermes"}
    assert "## 1B. Frontier-Model & End-to-End Harness Ablations" in md
    assert "1B. Frontier-Model &amp; End-to-End Harness Ablations" in html
