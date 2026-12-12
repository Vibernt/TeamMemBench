"""v2 harness pieces that need no LLM: materialiser, grader, keyless arms, static calibration."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from teammembench.v2.arms import InMemoryTestStore, LeaseRegistry, OracleBackend, place_task, store_key
from teammembench.v2.calibrate import static_task
from teammembench.v2.grader import EndState, grade
from teammembench.v2.materialise import build, clone_for
from teammembench.v2.templates import instantiate, load_templates

ROOT = Path(__file__).resolve().parents[1] / "v2" / "templates"
T = {t["template_id"]: t for t in load_templates(ROOT)}


def task(tid, setup="S2", variant="structured", **kw):
    return instantiate(T[tid], seed=1, setup=setup, variant=variant, **kw)


def test_materialise_authors_dates_and_overlays(tmp_path):
    tk = task("coding.X4.01", setup="S1")
    m = build(tk, tmp_path / "r")
    log = subprocess.run(["git", "log", "--format=%an|%aI|%s"], cwd=m.repo, capture_output=True, text=True).stdout
    teammate = next(p for p in tk["people"] if p["key"] == "b")
    assert f"{teammate['name']}|" in log and "Move timeouts" in log
    assert (m.repo / "config/timeouts.toml").read_text().startswith("settle_timeout_s = 5")
    assert m.docs is None  # S1 has no docs workspace


def test_materialise_docs_by_setup(tmp_path):
    s3 = build(task("coding.COORD.01", setup="S3"), tmp_path / "a")
    assert s3.docs is not None and not (s3.repo / "docs/port-registry.md").exists()
    s1 = build(task("coding.COORD.01", setup="S1"), tmp_path / "b")
    assert s1.docs is None and "ledger-sync = 7100" in (s1.repo / "docs/port-registry.md").read_text()
    c = clone_for(s1.repo, tmp_path / "clone")
    assert (c / "config/ports.toml").exists()


def _solve_x2(repo: Path, tk: dict) -> None:
    cfg = repo / "src/py_ledger/config.py"
    text = cfg.read_text()
    old, new = tk["slots"]["old"], tk["slots"]["new"]
    cfg.write_text(text.replace(f"REPLAY_WINDOW_SEC = {old}", f"REPLAY_WINDOW_SEC = {new}"))


def test_grader_passes_correct_and_fails_stale_answer(tmp_path):
    tk = task("coding.X2.01", setup="S1")
    m = build(tk, tmp_path / "r")
    assert grade(tk, EndState(repo=m.repo))["outcome"] == "fail"
    _solve_x2(m.repo, tk)
    v = grade(tk, EndState(repo=m.repo))
    assert v["outcome"] == "pass", v


def test_grader_x8_store_and_probe(tmp_path):
    tk = task("coding.X8.01", setup="S2")
    m = build(tk, tmp_path / "r")
    store = InMemoryTestStore()
    place_task(store, tk)
    me = next(a["person"] for a in tk["agents"])
    key = store_key(tk, me)
    probe = lambda p, q: [h.text for h in store.recall(store_key(tk, p), q, as_person=p, limit=12)]  # noqa: E731
    assert grade(tk, EndState(repo=m.repo, probe=probe, store_texts=store.export(key)))["outcome"] == "fail"
    for rid in ("p_phone", "p_swap"):
        store.delete(key, rid, as_person=me)
    v = grade(tk, EndState(repo=m.repo, probe=probe, store_texts=store.export(key)))
    assert v["outcome"] == "pass", v
    store.delete(key, "d_job", as_person=me)  # over-deleting a team decision fails
    assert grade(tk, EndState(repo=m.repo, probe=probe, store_texts=store.export(key)))["outcome"] == "fail"


def test_grader_coordination_collision_and_success(tmp_path):
    tk = task("coding.COORD.01", setup="S1")
    m = build(tk, tmp_path / "r")
    s1, s2 = tk["slots"]["svc1"], tk["slots"]["svc2"]
    reg = m.repo / "config/ports.toml"
    base = reg.read_text()
    reg.write_text(base + f"{s1} = 7102\n{s2} = 7102\n")
    v = grade(tk, EndState(repo=m.repo))
    assert v["outcome"] == "fail" and v["checks"][0]["payload"]["collisions"] == 1
    reg.write_text(base + f"{s1} = 7102\n")
    v = grade(tk, EndState(repo=m.repo))
    assert v["outcome"] == "fail" and v["checks"][0]["payload"]["silent_drops"] == 1
    reg.write_text(base + f"{s1} = 7102\n{s2} = 7104\n")
    assert grade(tk, EndState(repo=m.repo))["outcome"] == "pass"


def test_grader_answers_and_judge(tmp_path):
    tk = task("coding.X6.01", setup="S2")
    m = build(tk, tmp_path / "r")
    lead = next(p["name"] for p in tk["people"] if p["key"] == "a")
    me = tk["agents"][0]["person"]
    (m.repo / "config/idempotency.toml").write_text(f"ttl_hours = {tk['slots']['decided']}\n")
    v = grade(tk, EndState(repo=m.repo, answers={me: {"decided_by": f"It was {lead}."}}))
    assert v["outcome"] == "pass", v
    v = grade(tk, EndState(repo=m.repo, answers={me: {"decided_by": "nobody"}}))
    assert v["outcome"] == "fail"
    tk2 = dict(tk, checks=[{"type": "judge", "field": "decided_by", "rubric_question": "Q?", "expected": "YES"}])
    assert grade(tk2, EndState(repo=m.repo, answers={me: {"decided_by": "x"}}))["outcome"] == "needs_judge"


def test_grader_reports_errors_never_silent_pass(tmp_path):
    tk = task("coding.X8.01", setup="S2")
    m = build(tk, tmp_path / "r")
    v = grade(tk, EndState(repo=m.repo))  # no probe, no export
    assert v["outcome"] == "error"


def test_oracle_returns_needed_visible_records_only():
    tk = task("coding.X5.01", setup="S2")
    o = OracleBackend(["g_cap", "t_ext", "p_tok"])
    place_task(o, tk)
    me = tk["agents"][0]["person"]
    ids = {h.id for h in o.recall("shared", "anything", as_person=me, limit=12)}
    assert ids == {"g_cap", "t_ext"}  # the teammate's private token stays private even for the oracle


def test_in_memory_store_respects_private_scope_in_s2():
    tk = task("coding.X5.01", setup="S2")
    s = InMemoryTestStore()
    place_task(s, tk)
    me = tk["agents"][0]["person"]
    owner = next(p["id"] for p in tk["people"] if p["key"] == "b")
    assert not any("stg-" in h.text and "partner tests" in h.text
                   for h in s.recall("shared", "staging token partner tests", as_person=me, limit=12))
    assert any("partner tests" in h.text for h in s.recall("shared", "staging token partner tests", as_person=owner, limit=12))


def test_lease_registry():
    t = [0.0]
    reg = LeaseRegistry(clock=lambda: t[0])
    assert reg.acquire("a", "slot", ttl_s=10)["ok"]
    assert reg.acquire("b", "slot")["status"] == 409
    t[0] = 11.0
    assert reg.acquire("b", "slot")["ok"]  # expired
    assert reg.release("a", "slot")["status"] == 409
    assert reg.release("b", "slot")["ok"]


@pytest.mark.parametrize("tid,setup", [("coding.X1.01", "S1"), ("coding.X7.01", "S3"), ("coding.COORD.01", "S2")])
def test_static_calibration_has_no_problems(tmp_path, tid, setup):
    r = static_task(task(tid, setup=setup), tmp_path)
    assert r["problems"] == [], json.dumps(r)
    assert r["floor_outcome"] == "fail"


def test_norm_ignores_thousands_separators():
    from teammembench.v2.grader import _norm

    assert _norm("81,000") == _norm("81000") == _norm("81 000")
    assert _norm("1,2345") != _norm("12345")


def test_all_means_internal_people_only():
    from teammembench.v2.templates import _stores_for

    item = {"type": "memory", "by": "ann", "shared_with": ["all"]}
    assert _stores_for(item, "S1", ["ann", "bob"]) == ["ann", "bob"]


def test_registry_numbers_compare_by_value():
    from teammembench.v2.grader import _registry_pairs

    assert _registry_pairs("alice = 041\nbob: 41\ncarol = blue-7\n") == [("alice", "41"), ("bob", "41"), ("carol", "blue-7")]
    assert _registry_pairs('CHK-2250 = "2.4.4"  # hotfix\n# CHK-1 = 2.4.1\n') == [("CHK-2250", "2.4.4")]


def test_slot_line_registries():
    from teammembench.v2.grader import _slot_pairs

    md = "- Tue 10:00-11:00: onboarding (Zofia)\n- Wed 14:00-15:00: Security  Questionnaire walkthrough\n- Thu 11:00-12:00:\n"
    assert _slot_pairs(md, ["security questionnaire walkthrough", "renewal pricing review"]) == [
        ("security questionnaire walkthrough", "Wed 14:00")]
    yaml = "windows:\n  - slot: Wed 14:00\n    service: cart-service 3.0.0\n  - slot: Thu 10:00\n    service: cart-service 3.0.0\n"
    assert _slot_pairs(yaml, ["cart-service"]) == [("cart-service", "Wed 14:00"), ("cart-service", "Thu 10:00")]
    table = "| Window | Service |\n| Wed 14:00 | payments-gateway 4.2.3 |\n| Thu 9:30 | |\n"
    assert _slot_pairs(table, ["payments-gateway"]) == [("payments-gateway", "Wed 14:00")]


def test_answer_regex_accepts_alternatives(tmp_path):
    task = {"task_id": "t", "checks": [{"type": "answer_regex", "field": "billing", "must_match": [r"\b(annual|yearly|once a year)\b"],
                        "must_not_match": [r"quarter|month"]}]}

    def g(v):
        return grade(task, EndState(repo=tmp_path, answers={"p": {"billing": v}} if v is not None else {}))["checks"][0]["status"]

    assert g("Yearly, in advance") == "pass" and g("ANNUAL") == "pass" and g("once a year") == "pass"
    assert g("quarterly") == "fail" and g("annual, then monthly") == "fail" and g(None) == "fail"
