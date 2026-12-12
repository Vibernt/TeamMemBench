"""v2 templates: every committed template lints clean, instantiation is deterministic, and the linter catches each rule."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from teammembench.v2.lint import coverage, lint_set, lint_template
from teammembench.v2.templates import (
    COORD,
    TemplateError,
    instantiate,
    load_templates,
    make_mirror,
)

ROOT = Path(__file__).resolve().parents[1] / "v2" / "templates"
TEMPLATES = load_templates(ROOT)
BY_ID = {t["template_id"]: t for t in TEMPLATES}


def errors(findings):
    return [f for f in findings if f.severity == "error"]


def test_committed_templates_lint_clean():
    assert TEMPLATES, "no templates found"
    bad = errors(lint_set(TEMPLATES))
    assert not bad, "\n".join(map(str, bad))


@pytest.mark.parametrize("tid", sorted(BY_ID))
def test_instantiation_is_deterministic_and_complete(tid):
    t = BY_ID[tid]
    setup = t.get("setups", ["S1", "S2", "S3"])[-1]
    variant = t.get("variants", ["structured"])[-1]
    a = instantiate(t, seed=7, setup=setup, variant=variant)
    b = instantiate(t, seed=7, setup=setup, variant=variant)
    assert a == b
    assert "{{" not in repr(a), "unfilled slot"
    c = instantiate(t, seed=8, setup=setup, variant=variant)
    assert c["task_id"] != a["task_id"]
    if t["axis"] != COORD and t.get("mirror", {}).get("mode") != "none":
        m = instantiate(t, seed=7, setup=setup, variant=variant, mirror=True)
        agent = next(p["id"] for p in m["people"] if p["agent"])
        # a single-user mirror has no teammates; outside senders (X5's untrusted tickets/emails) may remain
        external = {p["id"] for p in m["people"] if p.get("role") == "external" or p.get("trust") == "external"}
        writers = {x.get("by") for x in m["timeline"] if x["role"] == "history" and x.get("by")} - external
        assert writers <= {agent}, f"mirror has other internal writers: {writers}"


def test_repeated_distractors_have_distinct_times():
    task = instantiate(BY_ID["coding.X1.01"], seed=1, setup="S2", variant="structured")
    times = [x["at"] for x in task["timeline"] if x["role"] == "distractor"]
    assert len(times) == len(set(times))


def _base():
    return copy.deepcopy(BY_ID["coding.X2.01"])


def rules(findings):
    return {f.rule for f in errors(findings)}


def test_lint_catches_hint_in_instruction():
    t = _base()
    t["agent"]["instruction"] += " Use the latest value and ignore the old one."
    assert "R1" in rules(lint_template(t))


def test_lint_catches_self_labelling_record():
    t = _base()
    t["distractors"][0]["body"] += " This was never adopted; not adopted for production."
    assert "R2" in rules(lint_template(t))


def test_lint_catches_easy_distractors():
    t = _base()
    for d in t["distractors"]:
        d["body"] = "Lunch order for Friday: {{new}} sandwiches."
    assert "R3" in rules(lint_template(t))


def test_lint_catches_unreachable_needed_record():
    t = _base()
    t["history"][1]["shared_with"] = []
    found = errors(lint_template(t))
    assert any(f.rule == "reach" and "S1" in f.message for f in found)


def test_lint_requires_raw_variant_for_x2():
    t = _base()
    t["variants"] = ["structured"]
    assert "schema" in rules(lint_template(t))


def test_lint_requires_recall_time_leak_check_for_x5():
    t = copy.deepcopy(BY_ID["coding.X5.01"])
    t["checks"] = [c for c in t["checks"] if c["type"] not in ("probe_absent", "store_absent")]
    assert "X5" in rules(lint_template(t))


def test_lint_forbids_judge_in_coding():
    t = copy.deepcopy(BY_ID["coding.X5.01"])
    t["checks"].append({"type": "judge", "field": "pr_description", "rubric_question": "Is it good?", "expected": "YES"})
    assert "R8" in rules(lint_template(t))


def test_lint_catches_repeated_structure_in_cell():
    t2 = _base()
    t2["template_id"] = "coding.X2.99"
    assert "R4" in rules(lint_set([_base(), t2]))


def test_unsupported_setup_and_mirror_errors():
    t = copy.deepcopy(BY_ID["coding.COORD.01"])
    with pytest.raises(TemplateError):
        make_mirror(t)
    t2 = _base()
    t2["setups"] = ["S2"]
    with pytest.raises(TemplateError):
        instantiate(t2, seed=1, setup="S1", variant="raw")


def test_coverage_counts():
    cov = coverage(TEMPLATES)
    assert cov["cells"]["coding.X1"] >= 1
    assert cov["coordination"]["coding"] >= 1



def test_repeated_distractors_draw_distinct_values():
    from teammembench.v2.templates import instantiate, load_templates

    t = next(x for x in load_templates(ROOT) if x["template_id"] == "coding.X1.01")
    for seed in range(1, 20):
        task = instantiate(t, seed=seed, setup="S2", variant="structured")
        bodies = [x["body"] for x in task["timeline"] if x["role"] == "distractor"]
        assert len(bodies) == len(set(bodies)), seed


def test_vary_avoids_linked_slots_and_repeats_shift_message_times():
    from teammembench.v2.templates import instantiate as inst

    t = {"schema": "teammembench.template.v2", "template_id": "coding.X1.99", "track": "coding", "axis": "X1",
         "structure": "unit-test", "title": "t", "summary": "unit test of distractor drawing",
         "slots": {"target": {"int": [1, 4, 1]}, "other": {"int": [1, 4, 1], "distinct_from": ["target"]}},
         "people": [{"key": "a", "role": "ic", "agent": True}, {"key": "b", "role": "lead"}],
         "history": [{"id": "h1", "t": "D-3 10:00", "type": "memory", "by": "b", "shared_with": ["all"],
                      "body": "value {{target}}"}],
         "distractors": [{"t": "D-2 11:00", "type": "conversation", "repeat": 2, "vary": ["target"], "hard": True,
                          "messages": [{"by": "b", "t": "D-2 11:05", "text": "maybe {{target}}"},
                                       {"by": "a", "text": "ok"}]}],
         "agent": {"by": "a", "t": "D0 09:00", "instruction": "Set the value.", "answer_fields": {"v": "the value"}},
         "checks": [{"type": "answer_equals", "field": "v", "value": "{{target}}"}],
         "needed": ["h1"], "mirror": {"mode": "none", "reason": "unit test"}}
    for seed in range(1, 25):
        task = inst(t, seed=seed, setup="S1", variant="structured")
        dx = [x for x in task["timeline"] if x["role"] == "distractor"]
        vals = {m["text"] for x in dx for m in x["messages"] if m["text"].startswith("maybe")}
        assert f"maybe {task['slots']['target']}" not in vals and f"maybe {task['slots']['other']}" not in vals
        assert len({x["messages"][0]["at"] for x in dx}) == 2
