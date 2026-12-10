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
    subs: dict[tuple[str, str], int] = {}
    for t in tasks:
        assert validate_task_dict(t) == []
        counts[t["track"]] = counts.get(t["track"], 0) + 1
        key = (t["track"], t["subcategory"])
        subs[key] = subs.get(key, 0) + 1

    assert counts == SUITE_COUNTS
    assert len(subs) == 15
    assert all(v == 10 for v in subs.values())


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
