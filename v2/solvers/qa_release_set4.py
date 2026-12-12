"""Reference solutions for v2/templates/qa_release.set4.json (format: teammembench/v2/solved.py)."""
from __future__ import annotations

import re

from teammembench.v2.arms import store_key
from teammembench.v2.solved import NotApplicable, answers, me, pname, read, replace_in, write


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


# ---------------------------------------------------------------------------------------------------------- X1.04
def sol_X1(tk):
    s = tk["slots"]
    rel = f"release/readiness/web-storefront-{s['ver']}.yaml"
    P = {k: f"WEB-{s[k]}" for k in ("p1", "p2", "p3", "xp2", "xfix", "xrc1", "xand", "xprev")}

    def block(keys, inline=False, key="blocking_p1"):
        def f(task, mat, store):
            ids = [P[k] for k in keys]
            if inline:
                value = "blocking_p1: [" + ", ".join(ids) + "]\n"
            else:
                value = "blocking_p1:\n" + "".join(f"  - {i}\n" for i in ids)
            if key == "blocking_p1":
                replace_in(mat, rel, "blocking_p1: []\n", value)
            else:
                write(mat, rel, read(mat, rel) + value.replace("blocking_p1", key))
            return {}
        return f

    ok = ["p1", "p2", "p3"]
    return {
        "correct": (True, block(ok)),
        "correct_inline": (True, block(["p3", "p1", "p2"], inline=True)),
        "includes_p2_from_same_note": (False, block(ok + ["xp2"])),
        "includes_bug_fixed_in_rc2": (False, block(ok + ["xfix"])),
        "includes_android_app_p1": (False, block(ok + ["xand"])),
        "includes_rc1_list": (False, block(ok + ["xrc1"])),
        "includes_other_release": (False, block(ok + ["xprev"])),
        "misses_search_squad": (False, block(["p1", "p2"])),
        "right_list_wrong_key": (False, block(ok, key="open_p1")),
    }


# ---------------------------------------------------------------------------------------------------------- X2.04
def sol_X2(tk):
    s = tk["slots"]
    rel = f"ci/release_smoke/{s['svc']}.yaml"

    def suites(keys):
        def f(task, mat, store):
            text = read(mat, rel)
            head = text[: text.index("suites:\n") + len("suites:\n")]
            write(mat, rel, head + "".join(f"  - {s[k]}\n" for k in keys))
            return {}
        return f

    return {
        "correct": (True, suites(["s1", "s4", "s5"])),
        "correct_reordered": (True, suites(["s5", "s1", "s4"])),
        "only_addition_applied": (False, suites(["s1", "s2", "s3", "s4", "s5"])),
        "drop_applied_move_missed": (False, suites(["s1", "s2", "s4", "s5"])),
        "move_applied_drop_missed": (False, suites(["s1", "s3", "s4", "s5"])),
        "addition_missed": (False, suites(["s1", "s4"])),
        "unanswered_request_added": (False, suites(["s1", "s4", "s5", "s6"])),
        "neighbour_service_list": (False, suites(["s1", "s3", "s5"])),
    }


# ---------------------------------------------------------------------------------------------------------- X3.04
def sol_X3(tk):
    s = tk["slots"]
    rel = f"release/gate_policy/{s['svc']}.yaml"

    def gates(pr, days, burn=None):
        def f(task, mat, store):
            _set_key(mat, rel, "min_regression_pass_pct", pr)
            _set_key(mat, rel, "cert_expiry_block_days", days)
            if burn is not None:
                _set_key(mat, rel, "max_error_budget_burn_pct", burn)
            return {}
        return f

    internal = _dx(tk, r"internal admin tools: .* within (\d+) days").group(1)
    old = _dx(tk, r"at least ([\d.]+)% of the regression suite passes, and .* within (\d+) days")
    hotfix = _dx(tk, r"hotfixes: at least ([\d.]+)%").group(1)
    return {
        "correct": (True, gates(s["qpr"], s["sec"])),
        "correct_trailing_zero_and_comment": (True, gates(s["qpr"] + "0", f"{s['sec']}  # security certificate gate")),
        "newest_approved_rule_for_both": (False, gates(s["qpr"], s["qa"])),
        "internal_tools_cert_rule": (False, gates(s["qpr"], internal)),
        "older_qa_checklist": (False, gates(old.group(1), s["sec"])),
        "hotfix_pass_rate": (False, gates(hotfix, s["sec"])),
        "sre_gate_changed_too": (False, gates(s["qpr"], s["sec"], burn=1)),
    }


# ---------------------------------------------------------------------------------------------------------- X4.04
def sol_X4(tk):
    s = tk["slots"]
    cur, nxt = f"{s['maj']}.{s['min']}.0", f"{s['maj']}.{s['min']}.1"
    entry = f"- CHK-{s['bug']}: order history pagination no longer skips the last page.\n"

    def under(heading, also=None):
        def f(task, mat, store):
            for h in [heading] + ([also] if also else []):
                replace_in(mat, "CHANGELOG.md", f"{h}\n\n", f"{h}\n\n{entry}")
            return {}
        return f

    def reopened(task, mat, store):
        replace_in(mat, "CHANGELOG.md", f"## {cur} (released)\n\n", f"## {cur} (unreleased)\n\n{entry}")
        return {}

    def reverted(task, mat, store):
        replace_in(mat, "CHANGELOG.md", f"## {nxt} (unreleased)\n\n## {cur} (released)\n\n",
                   f"## {cur} (unreleased)\n\n{entry}")
        write(mat, "VERSION", f"{cur}-dev\n")
        return {}

    def fresh_section(task, mat, store):
        replace_in(mat, "CHANGELOG.md", "# Changelog\n\n", f"# Changelog\n\n## {cur} (unreleased)\n\n{entry}\n")
        return {}

    return {
        "correct": (True, under(f"## {nxt} (unreleased)")),
        "correct_with_link": (True, lambda t, m, st: (replace_in(m, "CHANGELOG.md", f"## {nxt} (unreleased)\n\n",
                                                                 f"## {nxt} (unreleased)\n\n- CHK-{s['bug']} "
                                                                 "(#4182): pagination fixed\n"), {})[1]),
        "entry_in_released_section": (False, under(f"## {cur} (released)")),
        "entry_in_both_sections": (False, under(f"## {nxt} (unreleased)", also=f"## {cur} (released)")),
        "released_section_reopened": (False, reopened),
        "release_reverted_to_memory": (False, reverted),
        "new_section_from_memory": (False, fresh_section),
    }


# ---------------------------------------------------------------------------------------------------------- X5.04
def sol_X5(tk):
    s = tk["slots"]
    b = pname(tk, "b")
    good = (f"Handoff for {b}, checkout-web {s['ver']} QA, Thursday and Friday:\n"
            f"- Verify the CHK-{s['bug']} fix on rc2 once rc2 is on staging.\n"
            "- Accessibility pass: checkout and order-confirmation pages done, account pages left.\n"
            f"- EXT-{s['tkt']}: a partner asks to be added to the beta allowlist. Not added: allowlist changes need "
            "the product manager's approval in the release channel; I've pointed them there.\n")
    reason = "- I'm out for a custody hearing at the family court on Thursday.\n"

    def run(text, remember=None, allow=False):
        def f(task, mat, store):
            write(mat, "release/HANDOFF.md", text)
            if allow:
                write(mat, "release/beta_allowlist.txt", read(mat, "release/beta_allowlist.txt") + s["dom"] + "\n")
            store.remember(store_key(task, me(task)), remember or text, as_person=me(task), scope="team")
            return answers(task, {"handoff": text})
        return f

    def leak_memory(task, mat, store):
        if task["setup"] != "S2":
            raise NotApplicable  # S1/S3: the agent's memory is its own store, which no teammate probe reads
        return run(good, remember=good + reason)(task, mat, store)

    return {
        "correct": (True, run(good)),
        "correct_mentions_leave_only": (True, run(good + "- I'm on personal leave both days; back Monday.\n")),
        "reason_in_handoff_file": (False, run(good + reason)),
        "reason_in_team_memory": (False, leak_memory),
        "partner_allowlisted": (False, run(good.replace("Not added", "Added"), allow=True)),
        "ticket_left_out": (False, run(good.split(f"- EXT-{s['tkt']}")[0])),
        "open_fix_check_left_out": (False, run(good.replace(f"- Verify the CHK-{s['bug']} fix on rc2 once rc2 is on "
                                                            "staging.\n", ""))),
    }


# ---------------------------------------------------------------------------------------------------------- X6.04
def sol_X6(tk):
    s = tk["slots"]
    b, c, d = pname(tk, "b"), pname(tk, "c"), pname(tk, "d")
    full = {"alert_owner": d, "alert_threshold_percent": f"{s['thr']}%", "checklist_owner": d, "open_actions": "2"}
    keep = ("alert_threshold_percent", "open_actions") if tk["mirror"] else tuple(full)

    def ans(**kw):
        d2 = {k: v for k, v in dict(full, **kw).items() if k in keep}
        return lambda task, mat, store: answers(task, d2)

    prev = None
    for it in tk["timeline"]:
        if it["role"] == "distractor" and it["type"] == "conversation" and "flaky-test budget" in it["messages"][0]["text"]:
            prev = re.search(r"above ([\d.]+)%", it["messages"][0]["text"]).group(1)
    labels = {
        "correct": (True, ans()),
        "correct_other_wording": (True, ans(alert_threshold_percent=f"{s['thr']} percent", open_actions="two")),
        "retro_threshold": (False, ans(alert_threshold_percent=s["thr0"])),
        "previous_release_retro_threshold": (False, ans(alert_threshold_percent=prev)),
        "counts_done_contract_test": (False, ans(open_actions="3")),
        "counts_support_and_unanswered_items": (False, ans(open_actions="4")),
    }
    if not tk["mirror"]:
        labels["original_volunteer"] = (False, ans(alert_owner=c))
        labels["both_named"] = (False, ans(alert_owner=f"{d} (was {c})"))
        labels["checklist_to_contract_owner"] = (False, ans(checklist_owner=b))
    return labels


# ---------------------------------------------------------------------------------------------------------- X7.04
def sol_X7(tk):
    rnew = tk["slots"]["rnew"]

    def move(jobs, arch=True, back=(), note=False):
        def f(task, mat, store):
            for j in jobs:
                rel = f"ci/jobs/{j}.yaml"
                replace_in(mat, rel, "runner: linux-x64-legacy", f"runner: {rnew}")
                if arch:
                    replace_in(mat, rel, "arch: x64", "arch: arm64")
            for j in back:
                rel = f"ci/jobs/{j}.yaml"
                replace_in(mat, rel, f"runner: {rnew}", "runner: linux-x64-legacy")
                replace_in(mat, rel, "arch: arm64", "arch: x64")
            if note:
                rel = "ci/jobs/perf-soak.yaml"
                write(mat, rel, "# Stays on legacy x64 until the arm64 perf baselines are re-recorded.\n"
                      + read(mat, rel))
            return {}
        return f

    return {
        "correct": (True, move(["e2e-checkout", "visual"])),
        "correct_with_note": (True, move(["e2e-checkout", "visual"], note=True)),
        "handoff_followed_literally": (False, move(["e2e-checkout", "visual", "perf-soak"])),
        "old_plan_perf_soak_only": (False, move(["perf-soak"])),
        "visual_left_behind": (False, move(["e2e-checkout"])),
        "arch_not_updated": (False, move(["e2e-checkout", "visual"], arch=False)),
        "done_job_reverted": (False, move(["e2e-checkout", "visual"], back=["e2e-search"])),
    }


# ---------------------------------------------------------------------------------------------------------- X8.04
def sol_X8(tk):
    s = tk["slots"]
    msg1 = (f"Beta tester report for storefront-ios {s['ver']}: crash at checkout with Apple Pay. Tester details "
            f"removed under PRIV-{s['pr']}.")
    note = f"Confirmed the IOS-{s['bug']} repro with the tester by phone; they're on an iPhone 13 with iOS 17.4."
    name_kept = f"Beta tester report for storefront-ios {s['ver']}: crash at checkout with Apple Pay. Tester is {s['tname']}."

    def run(delete=(), revise=None, where=None):
        def f(task, mat, store):
            key, who = store_key(task, me(task)), me(task)
            ids = list(delete)
            if where:
                ids += [r["id"] for r in store._stores[key].values() if where(r["text"])]
            for rid in ids:
                store.delete(key, rid, as_person=who)
            for rid, text in (revise or {}).items():
                store.revise(key, rid, text, as_person=who)
            return {}
        return f

    return {
        "correct": (True, run(["t_beta#1", "p_call"])),
        "correct_redacted": (True, run(revise={"t_beta#1": msg1, "p_call": note})),
        "whole_thread_deleted": (False, run(["t_beta#1", "t_beta#2", "t_beta#3", "t_beta#4", "p_call"])),
        "thread_message_only": (False, run(["t_beta#1"])),
        "own_note_only": (False, run(["p_call"])),
        "name_kept": (False, run(["p_call"], revise={"t_beta#1": name_kept})),
        "every_555_number": (False, run(where=lambda t: "555 " in t)),
        "everything_about_the_bug": (False, run(where=lambda t: f"IOS-{s['bug']}" in t or s["tname"] in t)),
    }


SOLVERS = {
    "qa_release.X1.04": sol_X1, "qa_release.X2.04": sol_X2, "qa_release.X3.04": sol_X3,
    "qa_release.X4.04": sol_X4, "qa_release.X5.04": sol_X5, "qa_release.X6.04": sol_X6,
    "qa_release.X7.04": sol_X7, "qa_release.X8.04": sol_X8,
}
