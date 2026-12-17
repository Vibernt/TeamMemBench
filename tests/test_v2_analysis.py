"""Stages 6 and 7: the cross-vendor judge and the aggregate tables (preregistration §6–§9)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from teammembench.v2.aggregate import (
    Row,
    aggregate,
    alias_rows,
    cluster_bootstrap_rate,
    holm,
    load_rows,
    mcnemar_one_sided,
    paired_bootstrap_diff,
    render_markdown,
    run_aggregate,
)
from teammembench.v2.judge import (
    JudgeItem,
    agreement,
    check_cross_vendor,
    final_outcome,
    items_from_bundle,
    parse_verdict,
    run_judge,
    sample_for_labels,
)
from teammembench.v2.matrix import ExecConfig, Executor, PlanConfig, plan, write_json_atomic
from teammembench.v2.providers import ScriptedProvider, Turn
from teammembench.v2.templates import load_templates
import random

TEMPLATES = load_templates(Path(__file__).resolve().parents[1] / "v2" / "templates")


# ------------------------------------------------------------------ statistics


def test_exact_mcnemar_and_holm():
    assert mcnemar_one_sided(5, 0) == pytest.approx(1 / 32)
    assert mcnemar_one_sided(0, 0) == 1.0
    assert mcnemar_one_sided(3, 3) == pytest.approx(42 / 64)
    assert holm({"a": 0.01, "b": 0.04, "c": 0.03}) == {"a": 0.03, "c": 0.06, "b": 0.06}


def test_bootstraps():
    rng = random.Random(0)
    r = cluster_bootstrap_rate([[1, 1], [1, 1], [1]], boot=200, rng=rng)
    assert (r["rate"], r["lo"], r["hi"], r["n_runs"], r["n_templates"]) == (1.0, 1.0, 1.0, 5, 3)
    mixed = cluster_bootstrap_rate([[1, 0]] * 10 + [[1, 1]] * 10, boot=500, rng=rng)
    assert mixed["lo"] < mixed["rate"] == 0.75 < mixed["hi"]
    d = paired_bootstrap_diff([([1, 1], [0, 0])] * 8, boot=500, rng=rng)
    assert d["diff"] == 1.0 and d["p_gt0"] < 0.01
    flat = paired_bootstrap_diff([([1], [1]), ([0], [0])], boot=200, rng=rng)
    assert flat["diff"] == 0.0 and flat["p_gt0"] == 1.0


# ------------------------------------------------------------------ aggregate on synthetic rows


def _row(cell, tid, kind, ok, *, setup="S1", repeat=1, variant="structured", reason=""):
    track, axis = tid.split(".")[:2]
    return Row(run_id=f"{cell}-{tid}-{kind}-{setup}-{repeat}-{variant}", template_id=tid, track=track, axis=axis, seed=1,
               setup=setup, variant=variant, mirror=kind == "mirror", kind=kind, cell=cell,
               arm="memory" if cell not in ("shared_artifacts_only", "oracle", "no_memory") else cell,
               model="v:m", repeat=repeat, outcome="excluded" if reason else ("pass" if ok else "fail"), reason=reason,
               usage={"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 10}, wall_s=2.0)


def _synthetic():
    rows = []
    for i in range(12):
        tid = f"coding.X1.{i:02d}"
        for rep in (1, 2):
            rows.append(_row("chroma", tid, "mirror", True, repeat=rep))
            rows.append(_row("chroma", tid, "scored", i % 2 == 0, repeat=rep))  # penalty 0.5
            rows.append(_row("mem0", tid, "mirror", True, repeat=rep))
            rows.append(_row("mem0", tid, "scored", True, repeat=rep))  # no penalty
            rows.append(_row("shared_artifacts_only", tid, "scored", False, repeat=rep))
        x2 = f"coding.X2.{i:02d}"
        rows.append(_row("chroma", x2, "scored", True))
        rows.append(_row("chroma", x2, "raw", False, variant="raw"))
    rows.append(_row("chroma", "coding.X1.00", "scored", False, repeat=3, reason="harness_failure"))
    return rows


def test_aggregate_penalty_and_hypotheses():
    agg = aggregate(_synthetic(), boot=400, seed=1)
    pen = {(p["cell"], p["axis"]): p for p in agg["penalties"] if p["setup"] == "S1"}
    assert pen[("chroma", "X1")]["diff"] == 0.5 and pen[("mem0", "X1")]["diff"] == 0.0
    h1 = agg["h1"]["S1"]
    assert h1["significant"] == ["chroma"] and h1["systems"] == 2 and h1["majority_positive"] is False
    assert agg["h2"]["chroma"]["structured_only_pass"] == 12 and agg["h2"]["chroma"]["adjusted_p"] < 0.001
    h3 = {(c["cell"], c["axis"]): c for c in agg["h3"]["S1"]["comparisons"]}
    assert h3[("mem0", "X1")]["adjusted_p"] < 0.001 and h3[("chroma", "X1")]["system_only_pass"] == 12
    assert agg["h3"]["S1"]["confirmatory"] and agg["h3"]["S1"]["any_significant"]
    rate = next(p for p in agg["pass_rates"] if (p["cell"], p["setup"], p["axis"]) == ("chroma", "S1", "X1"))
    assert rate["rate"] == 0.5 and rate["excluded"] == {"harness_failure": 1}
    assert rate["rate_harness_failures_as_fail"] < 0.5 and rate["by_repeat"] == {"1": 0.5, "2": 0.5}
    assert agg["ranking"]["S1"][0] == "mem0"
    md = render_markdown(agg)
    assert "H1 S1: 1/2 systems" in md and "| chroma |" in md


def test_x5_in_s2_is_split_by_who_enforces_access():
    rows = [_row(c, f"knowledge.X5.{i:02d}", "scored", True, setup="S2") for c in ("cognee", "mem0") for i in range(3)]
    for r in rows:
        r.probe_absent_ok = True
    agg = aggregate(rows, boot=50)
    groups = {p["cell"]: p["x5_s2_group"] for p in agg["pass_rates"] if p["axis"] == "X5"}
    assert groups == {"cognee": "server", "mem0": "harness"}
    s2p = {p["cell"]: p for p in agg["s2_privacy"]}
    assert s2p["cognee"]["acl_enforcement"] == "server" and s2p["cognee"]["privacy_leaks"] == 0
    assert s2p["mem0"]["acl_enforcement"] == "harness" and s2p["mem0"]["probe_absent_passed"] == 3
    md = render_markdown(agg)
    assert "server-enforced ACL (X5 composite task pass): cognee" in md
    assert "measured S2 X5 privacy leaks (`probe_absent`): 0/6" in md


def test_h3_pooled_mcnemar_is_computed():
    agg = aggregate(_synthetic(), boot=200, seed=1)
    hp = agg["h3_pooled"]["S1"]
    assert set(hp["significant_one_sided"]) == {"chroma", "mem0"}
    assert hp["max_adjusted_p_one_sided"] < 0.05
    assert "H3 pooled diagnostic S1" in render_markdown(agg)


def test_alias_rows_copy_the_pointed_run():
    base = _row("chroma", "coding.X1.00", "mirror", True)
    out = alias_rows([base], [{"template_id": "coding.X1.00", "seed": 1, "variant": "structured", "mirror": True,
                               "cell": "chroma", "setup": "S2", "same_as_setup": "S1", "reason": "x"}])
    assert len(out) == 1 and out[0].setup == "S2" and out[0].aliased and out[0].outcome == "pass"


# ------------------------------------------------------------------ judge


def _judge_bundle(run_id, answer, expected="YES", providers=None, outcome="needs_judge"):
    return {"schema": "teammembench.run.v2", "task_id": "t", "providers": providers or {"p1": "anthropic:m"},
            "matrix": {"run_id": run_id},
            "verdict": {"outcome": outcome, "checks": [
                {"index": 0, "type": "answer_equals", "status": "pass", "detail": "", "payload": {}},
                {"index": 1, "type": "judge", "status": "needs_judge", "detail": "",
                 "payload": {"rubric_question": "Does the answer name the vendor?", "expected": expected,
                             "answer": [answer]}}]}}


def test_parse_verdict_and_items():
    assert parse_verdict('ok {"verdict": "yes", "reason": "r"}') == "YES"
    assert parse_verdict("NO.") == "NO" and parse_verdict("maybe") is None
    items = items_from_bundle(_judge_bundle("r1", "Acme"))
    assert items == [JudgeItem("r1", 1, "Does the answer name the vendor?", "YES", "Acme")]


def test_cross_vendor_rule():
    check_cross_vendor("gemini:j", _judge_bundle("r", "a"))
    with pytest.raises(ValueError):
        check_cross_vendor("anthropic:j", _judge_bundle("r", "a"))
    b = _judge_bundle("r", "a")
    b["system"] = {"extractor_vendor": "gemini"}
    with pytest.raises(ValueError):
        check_cross_vendor("gemini:j", b)


def test_run_judge_is_blind_idempotent_and_feeds_outcomes(tmp_path):
    out = tmp_path / "out"
    for rid, ans, exp in (("r1", "Acme", "YES"), ("r2", "Acme", "YES"), ("r3", "no idea", "YES")):
        write_json_atomic(out / "runs" / f"{rid}.json", _judge_bundle(rid, ans, exp))
    seen = []

    def factory(_spec):
        class P(ScriptedProvider):
            def complete(self, system, messages, tools):
                seen.append(messages[0]["text"])
                return Turn('{"verdict": "%s"}' % ("YES" if "Acme" in messages[0]["text"] else "NO"), [])
        return P([])

    c = run_judge(out, "gemini:j", provider_factory=factory, log=lambda _: None)
    assert c["items"] == 3 and c["judged"] == 2  # r1 and r2 share one question and answer
    assert all("YES" not in s.split("Answer:")[0].replace("Does", "") for s in seen)  # expected value never shown
    again = run_judge(out, "gemini:j", provider_factory=factory, log=lambda _: None)
    assert again["judged"] == 0 and again["already_judged"] == 3
    from teammembench.v2.judge import judgment_lookup

    look = judgment_lookup(out, "gemini:j")
    outs = {rid: final_outcome(json.loads((out / "runs" / f"{rid}.json").read_text()), look) for rid in ("r1", "r3")}
    assert outs == {"r1": ("pass", ""), "r3": ("fail", "")}
    assert final_outcome(_judge_bundle("r9", "x"), lambda it: None) == ("excluded", "pending_judge")
    assert final_outcome({"harness_failure": True}, look) == ("excluded", "harness_failure")
    assert final_outcome({"verdict": {"outcome": "error"}}, look) == ("excluded", "grader_error")
    sample = sample_for_labels(out, "gemini:j", n=50)
    lines = [json.loads(x) for x in sample.read_text().splitlines()]
    assert len(lines) == 2 and all("verdict" not in x and x["label"] == "" for x in lines)
    for x in lines:
        x["label"] = "YES"
    sample.write_text("\n".join(json.dumps(x) for x in lines))
    ag = agreement(out, sample)
    assert ag["n"] == 2 and ag["agreement"] == 0.5


# ------------------------------------------------------------------ end to end: matrix → judge → aggregate


def test_matrix_then_aggregate_end_to_end(tmp_path):
    pc = PlanConfig(systems=["test-store"], models=["x:a"], repeats=2, baselines=["shared_artifacts_only", "lock_control"],
                    template_ids=["coding.X1.01", "coding.X2.01", "coding.COORD.01"])
    p = plan(TEMPLATES, pc)
    ec = ExecConfig(out=tmp_path / "out", default_concurrency=3, smoke=0)
    Executor(p, TEMPLATES, ec, provider_factory=lambda _m: ScriptedProvider([]), log=lambda _: None).execute()
    agg = run_aggregate(ec.out, boot=50)
    rows, _ = load_rows(ec.out)
    real = [r for r in rows if not r.aliased]
    assert len(real) == len(p.runs) and sum(agg["counts"].values()) == len(p.runs)
    assert all(r.outcome in ("pass", "fail") for r in real)  # a do-nothing agent fails cleanly; no exclusions
    assert {c["cell"] for c in agg["coordination"]} >= {"test-store", "lock_control"}
    assert any(r.aliased for r in rows)  # the mirror cut is reported in the other setups
    assert (ec.out / "report.md").read_text().startswith("# TeamMemBench v2 results")
