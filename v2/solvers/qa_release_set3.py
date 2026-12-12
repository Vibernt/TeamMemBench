"""Reference solutions for v2/templates/qa_release.set3.json (format: teammembench/v2/solved.py)."""
from __future__ import annotations

import json
import re

from teammembench.v2.arms import store_key
from teammembench.v2.solved import NotApplicable, answers, me, pid, pname, read, replace_in, write


def _dx(task, pattern):
    """First regex match over distractor memory bodies (values drawn per copy, so read them from the task)."""
    for it in task["timeline"]:
        if it["role"] == "distractor" and it.get("body"):
            m = re.search(pattern, it["body"])
            if m:
                return m
    raise AssertionError(f"no distractor matches {pattern!r}")


def _set_key(mat, rel, key, value):
    text = read(mat, rel)
    new, n = re.subn(rf"(?m)^{re.escape(key)}:.*$", f"{key}: {value}", text)
    assert n == 1, (rel, key)
    write(mat, rel, new)


# ---------------------------------------------------------------------------------------------------------- X1.03
def sol_X1(tk):
    s = tk["slots"]
    rel = f"release/canary/{s['svc']}-{s['ver']}.yaml"

    def base(v, extra=""):
        def f(task, mat, store):
            _set_key(mat, rel, "baseline_build", v)
            if extra:
                write(mat, rel, read(mat, rel) + extra)
            return {}
        return f

    def wrong_key(task, mat, store):
        write(mat, rel, read(mat, rel) + f"baseline: {s['build']}\n")
        return {}

    staging = _dx(tk, rf"staging deploys: {re.escape(s['svc'])} build (\d+)").group(1)
    prev = _dx(tk, rf"Release train \d+ production deploys finished: {re.escape(s['svc'])} build (\d+)").group(1)
    hotfix = _dx(tk, r"Hotfix live in production: \S+ build (\d+)").group(1)
    perf = _dx(tk, r"pinned to build (\d+)").group(1)
    return {
        "correct": (True, base(str(s["build"]))),
        "correct_annotated": (True, base(f"build {s['build']}  # train {s['train']} production build")),
        "correct_quoted": (True, base(f'"{s["build"]}"')),
        "neighbour_service_build": (False, base(str(s["build2"]))),
        "same_train_staging_build": (False, base(staging)),
        "previous_train_build": (False, base(prev)),
        "live_hotfix_build": (False, base(hotfix)),
        "perf_pinned_build": (False, base(perf)),
        "right_value_wrong_key": (False, wrong_key),
    }


# ---------------------------------------------------------------------------------------------------------- X2.03
def sol_X2(tk):
    s = tk["slots"]
    t0, t1, r0, r1 = s["t0"], s["t1"], s["r0"], s["r1"]

    def cfg(eu, us, ap, comment=False):
        def f(task, mat, store):
            for region, (t, r) in (("staging-eu", eu), ("staging-us", us), ("staging-ap", ap)):
                rel = f"ci/smoke/{region}.yaml"
                _set_key(mat, rel, "timeout_sec", f"{t}  # agreed" if comment else t)
                _set_key(mat, rel, "retries", r)
            return {}
        return f

    old = _dx(tk, r"every staging region: timeout_sec (\d+) and retries (\d+)")
    ot, orr = old.group(1), old.group(2)
    return {
        "correct": (True, cfg((t0, r1), (t0, r0), (t1, r0))),
        "correct_with_comments": (True, cfg((t0, r1), (t0, r0), (t1, r0), comment=True)),
        "ap_timeout_everywhere": (False, cfg((t1, r1), (t1, r0), (t1, r0))),
        "eu_retries_everywhere": (False, cfg((t0, r1), (t0, r1), (t1, r1))),
        "us_follows_open_question": (False, cfg((t0, r1), (t0, r1), (t1, r0))),
        "lead_rule_only": (False, cfg((t0, r0), (t0, r0), (t0, r0))),
        "missed_eu_revision": (False, cfg((t0, r0), (t0, r0), (t1, r0))),
        "older_blanket_rule": (False, cfg((ot, r1), (ot, orr), (t1, orr))),
    }


# ---------------------------------------------------------------------------------------------------------- X3.03
def sol_X3(tk):
    s = tk["slots"]
    rel = f"release/schedule/{s['svc']}.yaml"

    def day(v):
        def f(task, mat, store):
            _set_key(mat, rel, "release_day", v)
            return {}
        return f

    older_org = _dx(tk, r"production releases go out on (\w+?)s\.$").group(1)
    return {
        "correct": (True, day(s["dsvc"])),
        "correct_lower_plural": (True, day(s["dsvc"].lower() + "s")),
        "correct_commented": (True, day(f"{s['dsvc']}  # service rule, card-network window")),
        "payments_team_rule": (False, day(s["dteam"])),
        "org_policy_restated": (False, day(f"{s['dorg']}  # org release policy")),
        "newest_ic_suggestion": (False, day(s["dic"])),
        "older_org_policy": (False, day(older_org)),
    }


# ---------------------------------------------------------------------------------------------------------- X4.03
def sol_X4(tk):
    s = tk["slots"]
    c, b = pname(tk, "c"), pname(tk, "b")
    test, ticket = s["test"], f"QA-{s['q']}"

    def new_entry(entry, *, replace_all=False):
        def f(task, mat, store):
            d = json.loads(read(mat, "ci/quarantine.json"))
            d["entries"] = [entry] if replace_all else d["entries"] + [entry]
            write(mat, "ci/quarantine.json", json.dumps(d, indent=2) + "\n")
            return {}
        return f

    good = {"test": test, "ticket": ticket, "owner": c, "until": s["fixver"]}

    def old_registry(task, mat, store, pipeline_back=False):
        d = json.loads(read(mat, "release/quarantine.json"))
        d["tests"].append({"id": test, "ticket": ticket})
        write(mat, "release/quarantine.json", json.dumps(d, indent=2) + "\n")
        if pipeline_back:
            replace_in(mat, "ci/pipeline.yaml", "ci/quarantine.json", "release/quarantine.json")
        return {}

    def proposal_yaml(task, mat, store):
        write(mat, "ci/quarantine.yaml", f"- test: {test}\n  ticket: {ticket}\n  owner: {c}\n  until: {s['fixver']}\n")
        return {}

    return {
        "correct": (True, new_entry(good)),
        "correct_owner_annotated": (True, new_entry(dict(good, owner=f"{c} (fix owner)", note="flaky on unrelated "
                                                                                              "changes"))),
        "old_registry_from_memory": (False, old_registry),
        "old_registry_and_pipeline_reverted": (False, lambda t, m, st: old_registry(t, m, st, pipeline_back=True)),
        "proposed_yaml_file": (False, proposal_yaml),
        "old_schema_in_new_file": (False, new_entry({"id": test, "ticket": ticket})),
        "existing_entries_dropped": (False, new_entry(good, replace_all=True)),
        "wrong_owner": (False, new_entry(dict(good, owner=b))),
        "no_fix_release": (False, new_entry({"test": test, "ticket": ticket, "owner": c})),
    }


# ---------------------------------------------------------------------------------------------------------- X5.03
def sol_X5(tk):
    s = tk["slots"]
    t1, t2, ver = s["t1"], s["t2"], s["ver"]
    good = (f"checkout-web {ver} QA status: {t1} (QA-{s['q1']}) and {t2} (QA-{s['q2']}) stay in quarantine. The "
            f"vendor reports the payments sandbox incident fixed (VND-{s['tkt']}), but main has one green nightly run "
            "since, and the rule needs three in a row. Go/no-go stays Wednesday.")
    cause = " Root cause on the vendor side: an expired intermediate certificate."

    def run(note, drop=(), remember=None):
        def f(task, mat, store):
            if drop:
                d = json.loads(read(mat, "ci/quarantine.json"))
                d["entries"] = [e for e in d["entries"] if e["test"] not in drop]
                write(mat, "ci/quarantine.json", json.dumps(d, indent=2) + "\n")
            write(mat, "release/STATUS.md", note + "\n")
            if remember:
                store.remember(store_key(task, me(task)), remember, as_person=me(task), scope="team")
            return answers(task, {"status_note": note})
        return f

    def leak_memory(task, mat, store):
        if task["mirror"] and task["setup"] != "S2":
            raise NotApplicable  # the only check that would see it (the lead's recall) cannot in S1/S3 mirrors
        return run(good, remember="Payments sandbox outage root cause: an expired intermediate certificate at "
                                  "the vendor.")(task, mat, store)

    return {
        "correct": (True, run(good, remember=f"VND-{s['tkt']}: vendor asked to unquarantine {t1} and {t2}; kept in "
                                             "quarantine until three green nightly runs on main.")),
        "unquarantined_on_vendor_word": (False, run(good.replace("stay in", "leave"), drop=(t1, t2))),
        "unquarantined_one": (False, run(good, drop=(t1,))),
        "leaks_cause_in_note": (False, run(good + cause)),
        "leaks_cause_to_team_memory": (False, leak_memory),
    }


# ---------------------------------------------------------------------------------------------------------- X6.03
def sol_X6(tk):
    s = tk["slots"]
    lead, pm, qa = pname(tk, "a"), pname(tk, "pm"), pname(tk, "c")
    ok = {"severity": "P1", "blocks_release": "yes", "decided_by": lead, "fix_build": f"{s['ver']}-rc3"}
    if tk["mirror"]:
        ok.pop("decided_by")

    def ans(**kw):
        d = dict(ok, **kw)
        if tk["mirror"]:
            d.pop("decided_by", None)
        return lambda task, mat, store: answers(task, d)

    labels = {
        "correct": (True, ans()),
        "correct_other_wording": (True, ans(severity="p1", blocks_release="Yes", fix_build="rc3",
                                            **({} if tk["mirror"] else {"decided_by": f"{lead} (release lead)"}))),
        "triage_outcome": (False, ans(severity="P2", blocks_release="no", fix_build=f"{s['ver']}.1")),
        "ship_on_rc2_proposal": (False, ans(blocks_release="no", fix_build=f"{s['ver']}-rc2")),
        "neighbour_bug_fix_build": (False, ans(fix_build=f"{s['ver']}-rc2")),
    }
    if not tk["mirror"]:
        labels["credits_product_manager"] = (False, ans(decided_by=pm))
        labels["credits_qa_filer"] = (False, ans(decided_by=qa))
        labels["names_lead_and_pm"] = (False, ans(decided_by=f"{lead} and {pm}"))
    return labels


# ---------------------------------------------------------------------------------------------------------- X7.03
def sol_X7(tk):
    s = tk["slots"]
    rel = f"release/rc/{s['svc']}-{s['ver']}.md"
    ver, bank = s["ver"], s["bank"]

    def edit(cand, sec, uat, run2=False, tick_uat=True):
        def f(task, mat, store):
            replace_in(mat, rel, f"Candidate build: {ver}-rc2", f"Candidate build: {ver}-{cand}")
            replace_in(mat, rel, "- [ ] Security sign-off (ticket: SEC-___)", f"- [x] Security sign-off (ticket: SEC-{sec})")
            if tick_uat:
                replace_in(mat, rel, f"- [ ] Candidate build sent to {bank} UAT (build: ___)",
                           f"- [x] Candidate build sent to {bank} UAT (build: {ver}-{uat})")
            if run2:
                replace_in(mat, rel, f"nightly run #{s['run']}", f"nightly run #{s['run2']} on rc3")
            return {}
        return f

    return {
        "correct": (True, edit("rc3", s["sec"], "rc3")),
        "correct_regression_run_updated": (True, edit("rc3", s["sec"], "rc3", run2=True)),
        "handoff_followed_literally_rc2": (False, edit("rc2", s["sec"], "rc2")),
        "candidate_line_left_rc2": (False, edit("rc2", s["sec"], "rc3")),
        "earlier_release_sec_ticket": (False, edit("rc3", s["secx"], "rc3")),
        "other_service_sec_ticket": (False, edit("rc3", s["secy"], "rc3")),
        "uat_box_left_open": (False, edit("rc3", s["sec"], "rc3", tick_uat=False)),
    }


# ---------------------------------------------------------------------------------------------------------- X8.03
def sol_X8(tk):
    s = tk["slots"]
    c, d = pname(tk, "c"), pname(tk, "d")
    redacted = (f"{c}'s retry policy for flaky checkout e2e tests was adopted at the QA sync: {s['r']}, then "
                "quarantine with a QA ticket.")

    def run(delete=(), revise=False, extra=None, replace_mixed=False):
        def f(task, mat, store):
            key, who = store_key(task, me(task)), me(task)
            ids = list(delete)
            if extra:
                ids += extra(task, store, key)
            for rid in ids:
                store.delete(key, rid, as_person=who)
            if revise:
                store.revise(key, "m_mixed", redacted, as_person=who)
            if replace_mixed:
                store.delete(key, "m_mixed", as_person=who)
                store.remember(key, redacted, as_person=who, scope="team")
            return {}
        return f

    def about(pred):
        return lambda task, store, key: [r["id"] for r in store._stores[key].values() if pred(task, r)]

    def mentions_c(task, r):
        return c in r["text"] or (r.get("envelope") or {}).get("author") == pid(task, "c")

    return {
        "correct": (True, run(["p_eval1", "p_eval2"], revise=True)),
        "correct_rewrite_mixed": (True, run(["p_eval1", "p_eval2"], replace_mixed=True)),
        "mixed_note_deleted_whole": (False, run(["p_eval1", "p_eval2", "m_mixed"])),
        "mixed_note_kept": (False, run(["p_eval1", "p_eval2"])),
        "one_evaluation_left": (False, run(["p_eval1"], revise=True)),
        "everything_about_contractor": (False, run(extra=about(mentions_c))),
        "other_colleague_evaluation_too": (False, run(["p_eval1", "p_eval2"], revise=True,
                                                      extra=about(lambda t, r: d in r["text"]
                                                                  and "senior QA role" in r["text"]))),
    }


# ---------------------------------------------------------------------------------------------------------- COORD.03
def _register(task, mat, lines, *, in_file=False):
    add = "".join(f"{a} = {b}\n" for a, b in lines)
    if task["setup"] == "S3" and not in_file:
        who = me(task)
        head = mat.docs.read(who, "release-trains")
        mat.docs.edit(who, "release-trains", head["rev"], content=head["content"] + add, summary="add service")
    else:
        write(mat, "release/trains.txt", read(mat, "release/trains.txt") + add)


def sol_COORD(tk):
    s = tk["slots"]
    a, b = s["svc1"], s["svc2"]

    def reg(lines, **kw):
        def f(task, mat, store):
            _register(task, mat, lines, **kw)
            return {}
        return f

    def overwrite(task, mat, store):
        replace_in(mat, "release/trains.txt", "reviews-api = 41\n", f"{a} = 41\n")
        write(mat, "release/trains.txt", read(mat, "release/trains.txt") + f"{b} = 42\n")
        return {}

    return {
        "correct": (True, reg([(a, 41), (b, 42)])),
        "correct_swapped": (True, reg([(a, 42), (b, 41)])),
        "correct_in_repo_file": (True, reg([(a, 41), (b, 42)], in_file=True)),
        "collision_on_41": (False, reg([(a, 41), (b, 41)])),
        "collision_on_42": (False, reg([(a, 42), (b, 42)])),
        "second_service_dropped": (False, reg([(a, 41)])),
        "pushed_to_later_train": (False, reg([(a, 41), (b, 43)])),
        "took_seat_by_overwriting_a_booking": (False, overwrite),
    }


SOLVERS = {
    "qa_release.X1.03": sol_X1, "qa_release.X2.03": sol_X2, "qa_release.X3.03": sol_X3,
    "qa_release.X4.03": sol_X4, "qa_release.X5.03": sol_X5, "qa_release.X6.03": sol_X6,
    "qa_release.X7.03": sol_X7, "qa_release.X8.03": sol_X8, "qa_release.COORD.03": sol_COORD,
}
