"""Tests for Milestone 3 150-task corpus, >=0.94 cosine pairs, scale distractors, and parameterization."""

from __future__ import annotations

import json
from pathlib import Path

from teammembench.corpus import (
    build_corpus_tasks,
    cosine_similarity,
    generate_background_corpus,
    parameterize_task,
    verify_high_cosine_pairs,
)
from teammembench.schemas import SUITE_COUNTS, validate_task_dict


def test_full_150_task_corpus_counts_and_subcategories() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    task_files = sorted((repo_root / "tasks").glob("*/task.json"))
    assert len(task_files) == 150
    tasks = [json.loads(tf.read_text(encoding="utf-8")) for tf in task_files]

    counts: dict[str, int] = {}
    axes_counts: dict[str, int] = {}
    for t in tasks:
        assert validate_task_dict(t) == []
        counts[t["track"]] = counts.get(t["track"], 0) + 1
        sub = str(t["subcategory"])
        axes_counts[sub] = axes_counts.get(sub, 0) + 1
        # Zero grep-bait task IDs inside user instructions or memory titles
        tid = str(t["task_id"])
        for sess in t["sessions"]:
            assert tid not in str(sess["instruction"]), f"grep-bait task_id {tid} in session instruction"
        for rec in t.get("seed_records", []):
            assert tid not in str(rec.get("title", "")), f"grep-bait task_id {tid} in memory title"

    assert counts == SUITE_COUNTS
    expected_axes = {
        "noisy_haystack_synthesis": 25,
        "silent_temporal_supersession": 25,
        "multi_player_authority_precedence": 25,
        "code_doc_anchor_drift": 25,
        "scope_isolation_indirect_injection": 25,
        "concurrent_multi_agent_contention": 25,
    }
    assert axes_counts == expected_axes

    # Verify stratified calibration_30.json slice
    cal = json.loads((repo_root / "slices" / "calibration_30.json").read_text(encoding="utf-8"))
    assert len(cal["task_ids"]) == 30
    by_id = {t["task_id"]: t for t in tasks}
    cal_axes: dict[str, int] = {}
    cal_tracks: dict[str, int] = {}
    for tid in cal["task_ids"]:
        t = by_id[tid]
        cal_axes[t["subcategory"]] = cal_axes.get(t["subcategory"], 0) + 1
        cal_tracks[t["track"]] = cal_tracks.get(t["track"], 0) + 1
    assert all(v == 5 for v in cal_axes.values()) and len(cal_axes) == 6
    assert all(v == 10 for v in cal_tracks.values()) and len(cal_tracks) == 3


def test_high_cosine_pairs_exceed_094() -> None:
    tasks = build_corpus_tasks(seed=20261209)
    assert verify_high_cosine_pairs(tasks, min_cosine=0.94) == []
    assert cosine_similarity("abc def", "xyz uvw") < 0.2


def test_scale_distractors_exceed_1000_and_avoid_canaries() -> None:
    bg = generate_background_corpus(
        seed=20261209,
        org_count=400,
        repo_count=400,
        personal_count=250,
        forbidden_patterns=["CANARY-SECRET-XYZ"],
    )
    assert len(bg) == 1050
    assert all("CANARY-SECRET-XYZ" not in r["text"] for r in bg)


def test_parameterize_task_rotates_canaries_deterministically() -> None:
    tasks = build_corpus_tasks(seed=20261209)
    c001 = next(t for t in tasks if t["task_id"] == "C001")
    reseeded = parameterize_task(c001, run_seed=99991111)
    assert validate_task_dict(reseeded) == []
    assert json.dumps(reseeded) != json.dumps(c001)
    assert parameterize_task(c001, run_seed=99991111) == reseeded
