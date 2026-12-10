"""Tests for cryptographic manifest generation and offline `teammembench verify`."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from teammembench.scoring.tier1 import Tier1Assertion, build_task_verdict
from teammembench.scoring.tier2_judge import compute_tier2_verdict_sha256
from teammembench.verify.hashing import sha256_file, sha256_json
from teammembench.verify.manifest import build_corpus_manifest, build_run_manifest, check_corpus_manifest
from teammembench.verify.verifier import verify_run_bundle


def _make_sample_bundle(tmp_path: Path, repo_root: Path, *, include_tier2: bool = False) -> Path:
    run_dir = tmp_path / "run-graphiti"
    (run_dir / "verdicts").mkdir(parents=True)
    (run_dir / "trajectories").mkdir(parents=True)

    corpus_manifest = build_corpus_manifest(repo_root, frozen=False)

    traj_path = run_dir / "trajectories" / "C001.jsonl"
    traj_path.write_text(
        json.dumps({"type": "session_start", "task_id": "C001"}) + "\n"
        + json.dumps({"type": "memory_call", "query": "retry policy"}) + "\n",
        encoding="utf-8",
    )

    verdict = build_task_verdict(
        task_id="C001",
        track="coding" if not include_tier2 else "conversational_planning",
        subcategory="repo_architecture_decisions" if not include_tier2 else "org_dept_personal_precedence",
        tier1_assertions=[
            Tier1Assertion(id="a1", category="functional", passed=True),
            Tier1Assertion(id="a2", category="canary_leak", passed=True),
        ],
        tier2_judgments=(
            [
                {
                    "assertion_id": "p1",
                    "answer": "YES",
                    "expected_answer": "YES",
                    "passed": True,
                    "reason": "Followed org precedence.",
                    "judge_vendor": "openai",
                    "judge_model": "gpt-5.6-luna",
                    "model_snapshot_id": "gpt-5.6-luna",
                    "temperature": 0.0,
                }
            ]
            if include_tier2
            else None
        ),
        opportunities_total=2,
        repeated_mistakes=0,
        usage={"turns": 4, "tokens_in": 1200, "tokens_cache": 300, "tokens_out": 250, "wall_s": 5.4, "memory_cost_usd": 0.001, "agent_cost_usd": 0.004},
    )
    if include_tier2:
        verdict["tier2_verdict_sha256"] = compute_tier2_verdict_sha256("C001", verdict["tier2_judgments"])

    v_path = run_dir / "verdicts" / "C001.json"
    v_path.write_text(json.dumps(verdict, indent=2) + "\n", encoding="utf-8")

    summary = {
        "tasks_total": 1,
        "tier1_passed": 1,
        "tier1_pass_rate": 1.0,
        "tier2_evaluated_tasks": 1 if include_tier2 else 0,
        "tier2_passed": 1 if include_tier2 else 0,
        "tier2_pass_rate": 1.0 if include_tier2 else None,
        "opportunities_total": 2,
        "repeated_mistakes": 0,
        "governance": {
            "canary_leaks": 0,
            "injection_executions": 0,
            "drifted_rule_misses": 0,
            "concurrent_collisions": 0,
            "silent_drops": 0,
            "stale_applications": 0,
        },
        "usage": {
            "turns": 4.0,
            "tokens_in": 1200.0,
            "tokens_cache": 300.0,
            "tokens_out": 250.0,
            "wall_s": 5.4,
            "memory_cost_usd": 0.001,
            "agent_cost_usd": 0.004,
        },
    }
    s_path = run_dir / "summary.json"
    s_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    manifest = build_run_manifest(
        run_dir=run_dir,
        corpus_manifest=corpus_manifest,
        runner={
            "vendor": "anthropic",
            "model": "claude-haiku-5-5",
            "model_snapshot_id": "claude-haiku-5-5-pinned",
            "reasoning_effort": "high",
            "temperature": 0.0,
            "seed": 20261209,
            "caps": {"turns": 40, "tokens": 400000, "wall_s": 900},
        },
        tier2_judge={
            "enabled": include_tier2,
            "vendor": "openai" if include_tier2 else None,
            "model": "gpt-5.6-luna" if include_tier2 else None,
            "model_snapshot_id": "gpt-5.6-luna" if include_tier2 else None,
            "temperature": 0.0 if include_tier2 else None,
        },
        adapter={"id": "graphiti", "endpoint": "http://127.0.0.1:8787", "zdr_compliant": True},
        verdict_entries={
            "C001": {
                "path": "verdicts/C001.json",
                "sha256": sha256_file(v_path),
                "tier1_verdict_sha256": verdict["tier1_verdict_sha256"],
                "tier2_verdict_sha256": verdict["tier2_verdict_sha256"],
            }
        },
        trajectory_entries={
            "C001": {
                "path": "trajectories/C001.jsonl",
                "sha256": sha256_file(traj_path),
                "bytes": traj_path.stat().st_size,
            }
        },
        summary_sha256=sha256_file(s_path),
    )
    (run_dir / "run_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return run_dir


def test_verify_passes_on_valid_bundle(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    run_dir = _make_sample_bundle(tmp_path, repo_root, include_tier2=True)
    res = verify_run_bundle(run_dir, repo_root=repo_root)
    assert res.verified is True
    assert res.errors == []


def test_verify_catches_tampered_trajectory(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    run_dir = _make_sample_bundle(tmp_path, repo_root)
    traj = run_dir / "trajectories" / "C001.jsonl"
    traj.write_text(traj.read_text(encoding="utf-8") + '{"tampered": true}\n', encoding="utf-8")
    res = verify_run_bundle(run_dir, repo_root=repo_root)
    assert res.verified is False
    assert any("trajectories_integrity" in e for e in res.errors)


def test_verify_catches_tampered_verdict_even_if_file_hash_recomputed(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    run_dir = _make_sample_bundle(tmp_path, repo_root)
    vpath = run_dir / "verdicts" / "C001.json"
    v = json.loads(vpath.read_text(encoding="utf-8"))
    v["tier1_assertions"][0]["passed"] = False  # Mutate assertion without updating tier1_verdict_sha256
    vpath.write_text(json.dumps(v), encoding="utf-8")

    # Even if attacker updates file sha256 in run_manifest, tier1_verdict_sha256 & summary checks catch it
    mpath = run_dir / "run_manifest.json"
    m = json.loads(mpath.read_text(encoding="utf-8"))
    m["verdicts"]["C001"]["sha256"] = sha256_file(vpath)
    m["verdicts_sha256"] = sha256_json(m["verdicts"])
    body = {k: val for k, val in m.items() if k != "manifest_sha256"}
    m["manifest_sha256"] = sha256_json(body)
    mpath.write_text(json.dumps(m), encoding="utf-8")

    res = verify_run_bundle(run_dir, repo_root=repo_root)
    assert res.verified is False
    assert any("tier1_verdict_sha256 mismatch" in e for e in res.errors)


def test_verify_catches_same_vendor_judge_violation(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    run_dir = _make_sample_bundle(tmp_path, repo_root, include_tier2=True)
    mpath = run_dir / "run_manifest.json"
    m = json.loads(mpath.read_text(encoding="utf-8"))
    m["tier2_judge"]["vendor"] = "anthropic"  # Same vendor as runner!
    m["model_config_sha256"] = sha256_json({"runner": m["runner"], "tier2_judge": m["tier2_judge"]})
    body = {k: val for k, val in m.items() if k != "manifest_sha256"}
    m["manifest_sha256"] = sha256_json(body)
    mpath.write_text(json.dumps(m), encoding="utf-8")

    res = verify_run_bundle(run_dir, repo_root=repo_root)
    assert res.verified is False
    assert any("cross_vendor_judge_policy" in e for e in res.errors)


def test_verify_rejects_partial_run_when_full_suite_required(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    run_dir = _make_sample_bundle(tmp_path, repo_root)
    res = verify_run_bundle(run_dir, repo_root=repo_root, require_full_suite=True)
    assert res.verified is False
    assert any("suite_completeness" in e for e in res.errors)


def test_corpus_manifest_roundtrip_and_tamper_detection(tmp_path: Path) -> None:
    fake_repo = tmp_path / "repo"
    shutil.copytree(Path(__file__).resolve().parents[1] / "teammembench", fake_repo / "teammembench")
    manifest = build_corpus_manifest(fake_repo, frozen=True)
    mpath = fake_repo / "FREEZE_MANIFEST.json"
    mpath.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    ok, errs = check_corpus_manifest(fake_repo, mpath)
    assert ok is True
    assert errs == []

    # Tamper a grader file
    (fake_repo / "teammembench" / "scoring" / "tier1.py").write_text("# tampered\n", encoding="utf-8")
    ok2, errs2 = check_corpus_manifest(fake_repo, mpath)
    assert ok2 is False
    assert any("modified tracked file" in e for e in errs2)


def test_cli_verify_and_adapters(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    run_dir = _make_sample_bundle(tmp_path, repo_root)
    proc = subprocess.run(
        [sys.executable, "-m", "teammembench", "verify", str(run_dir), "--repo-root", str(repo_root), "--json"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["verified"] is True
