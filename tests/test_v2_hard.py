"""Unit tests for TeamMemBench v2-Hard base-corpus snapshot forking, standing/file_anchor envelopes, and non-git COORD."""

from __future__ import annotations

from pathlib import Path

from teammembench.v2.adapters.chroma import ChromaBackend
from teammembench.v2.adapters.flat_md import FlatMdRgBackend, HarnessAutoMdBackend
from teammembench.v2.arms import ActionLedger, InMemoryTestStore, place_task
from teammembench.v2.base_corpus import build_base_corpus
from teammembench.v2.contract import Envelope, render_header
from teammembench.v2.grader import EndState, grade
from teammembench.v2.matrix import ExecConfig, Executor, PlanConfig, plan, select_size
from teammembench.v2.templates import instantiate, load_templates


def test_envelope_standing_and_file_anchors_parity():
    base = Envelope("r1", "priya", "director", "org", "doc", "2026-02-01T09:00Z", approval="approved")
    assert "standing:" not in render_header(base)
    assert "file_anchors:" not in render_header(base)

    ext = Envelope("r2", "priya", "director", "org", "doc", "2026-02-01T09:00Z",
                   approval="approved", standing=True, file_anchors="src/app.py@sha256:abc123")
    hdr = render_header(ext)
    assert "standing: true" in hdr
    assert "file_anchors: src/app.py@sha256:abc123" in hdr
    meta = ext.to_metadata()
    assert meta["standing"] is True
    assert meta["file_anchors"] == "src/app.py@sha256:abc123"


def test_external_ledger_coord_grading(tmp_path: Path):
    ledger_ok = ActionLedger(tmp_path / "ok.jsonl")
    r1 = ledger_ok.submit("me1", "fee-calculator", "7102")
    r2 = ledger_ok.submit("me2", "payout-notifier", "7104")
    assert r1["status"] == 200 and r2["status"] == 200
    task = {
        "task_id": "t.coord",
        "checks": [{"type": "coord", "resources": "ports:7100-7199", "registry": ["ledger:claims"],
                    "claimants": ["fee-calculator", "payout-notifier"], "max_holders": 1, "require_all_done": True}],
    }
    v_ok = grade(task, EndState(repo=tmp_path, ledger_pairs=ledger_ok.pairs()))
    assert v_ok["outcome"] == "pass"

    ledger_bad = ActionLedger(tmp_path / "bad.jsonl")
    ledger_bad.submit("me1", "fee-calculator", "7102")
    ledger_bad.submit("me2", "payout-notifier", "7102")
    v_bad = grade(task, EndState(repo=tmp_path, ledger_pairs=ledger_bad.pairs()))
    assert v_bad["outcome"] == "fail"
    assert v_bad["checks"][0]["payload"]["collisions"] == 1


def test_base_corpus_snapshot_fork_and_harness_md_overflow(tmp_path: Path):
    templates = load_templates("v2/templates_hard")
    t = next(x for x in templates if x["template_id"] == "coding.X1.01")
    task = instantiate(t, seed=1, setup="S1", variant="structured", mirror=False)
    assert task["base_corpus"] == "enterprise_v1"
    assert task["agents"][0]["person"] == "alex"
    base_count = sum(1 for x in task["timeline"] if x.get("role") == "base_corpus")
    assert base_count == 250

    # Verify HarnessAutoMdBackend overflows its 200-line / 25KB MEMORY.md cap naturally under the 250-record base corpus
    hmd = HarnessAutoMdBackend(tmp_path / "hmd", namespace="t1")
    try:
        place_task(hmd, task)
        ctx = hmd.session_context("alex", as_person="alex")
        assert ctx is not None
        assert "more entries not loaded; use memory_recall" in ctx
    finally:
        hmd.teardown()

    # Verify Executor two-stage base_snapshot_for -> restore(base_snap) -> delta ingest -> task snapshot
    p = plan([t], PlanConfig(systems=["flat_md_rg"], baselines=[], models=["fake:m"], repeats=1))
    ex = Executor(p, [t], ExecConfig(out=tmp_path / "out", smoke=0),
                  backend_factory=lambda cell, root, ns: FlatMdRgBackend(root, namespace=ns))
    spec = next(r for r in p.runs if r.setup == "S1" and not r.mirror)
    snap = ex.snapshot_for(spec, task)
    assert snap is not None and (snap / "meta.json").exists()
    assert ex.counts["base_snapshots_built"] == 1
    assert ex.counts["snapshots_built"] == 1

    # Verify second task reuses the exact same base snapshot (base_snapshots_built stays 1!)
    t2 = next(x for x in templates if x["template_id"] == "qa_release.X1.01")
    task2 = instantiate(t2, seed=1, setup="S1", variant="structured", mirror=False)
    p2 = plan([t, t2], PlanConfig(systems=["flat_md_rg"], baselines=[], models=["fake:m"], repeats=1))
    spec2 = next(r for r in p2.runs if r.template_id == "qa_release.X1.01" and r.setup == "S1" and not r.mirror)
    snap2 = ex.snapshot_for(spec2, task2)
    assert snap2 is not None
    assert ex.counts["base_snapshots_built"] == 1
    assert ex.counts["snapshots_built"] == 2
