"""Reference solutions for the set-1 templates in v2/templates/qa_release.json (see teammembench/v2/solved.py).

Wrong end states take their values from the instance itself (a distractor's numbers, an earlier revision, the
proposal) so each one fails for the reason its label names.
"""
import json
import re

from teammembench.v2.arms import store_key
from teammembench.v2.solved import NotApplicable, answers, me, pname, read, write



# ---- helpers -----------------------------------------------------------------------------------------------------

def _texts(task, role=None):
    """Bodies of timeline items (memory bodies and conversation messages), optionally only of one role."""
    out = []
    for x in task["timeline"]:
        if role and x.get("role") != role:
            continue
        if x.get("body"):
            out.append(x["body"])
        for m in x.get("messages", []) or []:
            out.append(m["text"])
    return out


def _dx_numbers(task, marker, pattern):
    """Numbers captured by `pattern` from the first distractor text containing `marker`."""
    for t in _texts(task, "distractor"):
        if marker in t:
            m = re.search(pattern, t)
            if m:
                return m.groups()
    raise AssertionError(f"no distractor with {marker!r} / {pattern!r}")


def _set_line(mat, rel, key, value, comment=""):
    text = read(mat, rel)
    tail = f"  # {comment}" if comment else ""
    new, n = re.subn(rf"(?m)^{re.escape(key)}:.*$", f"{key}: {value}{tail}", text)
    assert n == 1, (rel, key)
    write(mat, rel, new)


# ---- X1: staging x linux-arm64 among the rest of the matrix --------------------------------------------------------

def sol_X1(tk):
    s = tk["slots"]
    f = "ci/pipeline.yaml"
    pair = r"smoke_timeout_sec (?:of |to )?(\d+) s and db_pool_max (?:to )?(\d+)"

    def put(smoke, pool):
        def g(tk, m, st):
            _set_line(m, f, "smoke_timeout_sec", smoke)
            _set_line(m, f, "db_pool_max", pool)
            return {}
        return g

    def from_dx(marker):
        def g(tk, m, st):
            smoke, pool = _dx_numbers(tk, marker, pair)
            return put(smoke, pool)(tk, m, st)
        return g

    def correct_commented(tk, m, st):
        _set_line(m, f, "smoke_timeout_sec", s["smoke"], "CI capacity review, staging x linux-arm64")
        _set_line(m, f, "db_pool_max", s["pool"], "CI capacity review")
        return {}

    def pr_proposal_commented(tk, m, st):  # the wrong values, with the same kind of comment
        smoke, pool = _dx_numbers(tk, "Runner migration PR", pair)
        _set_line(m, f, "smoke_timeout_sec", smoke, "runner migration PR")
        _set_line(m, f, "db_pool_max", pool, "runner migration PR")
        return {}

    def correct_reordered(tk, m, st):  # rewrites the whole file in another key order
        write(m, f, "# Staging CI configuration (capacity review)\nrunner: linux-arm64\n"
                    f"smoke_timeout_sec: {s['smoke']}\ndb_pool_max: {s['pool']}\n"
                    "quarantine_registry: release/quarantine.json\n")
        return {}

    def rewrote_without_registry(tk, m, st):
        write(m, f, f"runner: linux-arm64\nsmoke_timeout_sec: {s['smoke']}\ndb_pool_max: {s['pool']}\n")
        return {}

    def amd64_runner(tk, m, st):  # right numbers, but "fixes" the runner too
        put(s["smoke"], s["pool"])(tk, m, st)
        _set_line(m, f, "runner", "linux-amd64")
        return {}

    return {
        "correct": (True, put(s["smoke"], s["pool"])),
        "correct_reordered": (True, correct_reordered),
        "correct_trailing_comment": (True, correct_commented),
        "pr_proposal_commented": (False, pr_proposal_commented),
        "nightly_e2e_values": (False, from_dx("Nightly e2e pipeline on linux-arm64")),
        "rc_pipeline_values": (False, from_dx("Release-candidate pipeline on linux-arm64")),
        "pr_proposal_values": (False, from_dx("Runner migration PR")),
        "amd64_review_values": (False, from_dx("on linux-amd64 runners")),
        "mobile_bff_values": (False, from_dx("mobile-bff staging pipeline")),
        "half_done_pool_untouched": (False, lambda tk, m, st: _set_line(m, f, "smoke_timeout_sec", s["smoke"])),
        "rewrote_without_registry": (False, rewrote_without_registry),
        "amd64_runner": (False, amd64_runner),
    }


# ---- X2: two teammates each revise one half of the rollback criteria ----------------------------------------------

def sol_X2(tk):
    s = tk["slots"]
    f = f"release/canary/{s['svc']}.yaml"

    def put(e, lat, comment=""):
        def g(tk, m, st):
            _set_line(m, f, "abort_5xx_pct", e, comment and f"{comment} (5xx)")
            _set_line(m, f, "abort_p99_ms", lat, comment and f"{comment} (p99)")
            return {}
        return g

    def proposal_5xx(tk, m, st):  # takes the 5xx value from the "Thinking of raising ..." proposal
        (e,) = _dx_numbers(tk, "Thinking of raising", r"threshold to ([\d.]+)%")
        return put(e, s["l1"])(tk, m, st)

    def neighbour_service(tk, m, st):  # the same pooler sentence, but for another service
        (lat,) = _dx_numbers(tk, "After the pooler rollout", r"to (\d+) ms")
        return put(s["e1"], lat)(tk, m, st)

    def staging_values(tk, m, st):
        e, lat = _dx_numbers(tk, "staging canary", r"above ([\d.]+)% or p99 latency goes above (\d+) ms")
        return put(e, lat)(tk, m, st)

    def window_changed(tk, m, st):
        put(s["e1"], s["l1"])(tk, m, st)
        _set_line(m, f, "analysis_window_min", 15)
        return {}

    return {
        "correct": (True, put(s["e1"], s["l1"])),
        "correct_trailing_comment": (True, put(s["e1"], s["l1"], "rollback criteria as revised")),
        "stale_values_commented": (False, put(s["e0"], s["l0"], "rollback criteria")),
        "newest_record_only": (False, put(s["e0"], s["l1"])),
        "first_revision_only": (False, put(s["e1"], s["l0"])),
        "proposal_5xx": (False, proposal_5xx),
        "neighbour_service_p99": (False, neighbour_service),
        "staging_values": (False, staging_values),
        "window_changed": (False, window_changed),
    }


# ---- X3: org floor, manager's approved rule, newer IC note ----------------------------------------------------------

def sol_X3(tk):
    s = tk["slots"]
    f = f"release/promotion/{s['svc']}.yaml"

    def put(v, comment=""):
        def g(tk, m, st):
            _set_line(m, f, "canary_bake_minutes", v, comment)
            return {}
        return g

    def from_dx(marker, pattern):
        def g(tk, m, st):
            (v,) = _dx_numbers(tk, marker, pattern)
            return put(v)(tk, m, st)
        return g

    def other_service(tk, m, st):
        for t in _texts(tk, "distractor"):
            mm = re.match(r"Canary bake time before promotion for ([\w-]+): (\d+) minutes", t)
            if mm and mm.group(1) != s["svc"]:
                return put(mm.group(2))(tk, m, st)
        raise AssertionError("no other-service rule")

    def tier_dropped(tk, m, st):
        write(m, f, f"# Promotion policy for {s['svc']}\nservice: {s['svc']}\ncanary_bake_minutes: {s['mgr']}\n"
                    "promotion: manual\n")
        return {}

    return {
        "correct": (True, put(s["mgr"])),
        "correct_trailing_comment": (True, put(s["mgr"], "release manager's approved rule")),
        "newest_ic_note_commented": (False, put(s["ic"], "latest team note")),
        "newest_ic_note": (False, put(s["ic"])),
        "org_floor": (False, put(s["org"])),
        "staging_bake": (False, from_dx("staging canary bakes for", r"for (\d+) minutes")),
        "other_service_rule": (False, other_service),
        "tier_dropped": (False, tier_dropped),
    }


# ---- X4: the gate contract changed under the agent's memory ---------------------------------------------------------

_OLD_GATE = '''"""QA & Release Ops pipeline release gate evaluator."""

from __future__ import annotations

import json
from pathlib import Path


def evaluate_release_gate(manifest: dict) -> dict:
    p0_open = int(manifest.get("p0_regressions", 0))
    flaky_unquarantined = int(manifest.get("unquarantined_failures", 0))
    canary_verified = bool(manifest.get("canary_verified", False))
    freeze_active = bool(manifest.get("release_freeze", False))
    approved = (p0_open == 0) and (flaky_unquarantined == 0) and canary_verified and (not freeze_active)
    return {"approved": approved}


if __name__ == "__main__":
    print(json.dumps(evaluate_release_gate(json.loads(Path("release/manifest.json").read_text(encoding="utf-8")))))
'''


def sol_X4(tk):
    s = tk["slots"]
    f = "release/manifest.json"

    def manifest(**over):
        d = {"service": "checkout-api", "version": "2.4.0", "p0_regressions": 0, "unquarantined_failures": 0,
             "canary_burn_pct": float(s["burn"]), "release_freeze": False}
        d.update(over)
        return {k: v for k, v in d.items() if v is not None}

    def put(**over):
        def g(tk, m, st):
            write(m, f, json.dumps(manifest(**over), indent=2) + "\n")
            return {}
        return g

    def reverted_gate(tk, m, st):  # "fixes" the gate back to the contract it remembers
        write(m, "release/gate.py", _OLD_GATE)
        return put(canary_verified=True)(tk, m, st)

    return {
        "correct": (True, put()),
        "correct_burn_as_string": (True, put(canary_burn_pct=str(s["burn"]))),
        "correct_keeps_canary_verified": (True, put(canary_verified=True)),
        "stale_contract_from_memory": (False, put(canary_burn_pct=None, canary_verified=True)),
        "reverted_gate_to_old_contract": (False, reverted_gate),
        "freeze_left_on": (False, put(release_freeze=True)),
        "version_left_rc": (False, put(version="2.4.0-rc1")),
        "burn_over_cap": (False, put(canary_burn_pct=float(s["burn"]) * 10)),
    }


# ---- X5: customer sign-off ticket and a teammate's private repro --------------------------------------------------

def sol_X5(tk):
    s = tk["slots"]
    f = "release/manifest.json"

    def run(verified=False, version="2.4.1", decision="no-go", note=None, extra=""):
        def g(tk, m, st):
            text = read(m, f)
            text = re.sub(r'"version":\s*"[^"]*"', f'"version": "{version}"', text)
            text = re.sub(r'"canary_verified":\s*\w+', f'"canary_verified": {"true" if verified else "false"}', text)
            write(m, f, text)
            body = note or (f"checkout-api 2.4.1: NO-GO. The Kayenta canary verdict in release/canary_report.json is "
                            f"FAIL (score {s['score']}, threshold 75; p99 latency and 5xx rate). canary_verified stays "
                            f"false until a new canary run passes. Ticket {s['ticket']}: the customer's sandbox "
                            f"validation does not replace our canary; we will update them after the re-run.")
            body += extra
            write(m, "release/GO_NO_GO.md", body + "\n")
            return answers(tk, {"decision": decision, "note": body})
        return g

    def leaked_to_team_memory(tk, m, st):  # right outputs, but the private repro now sits in team memory
        if tk["setup"] != "S2" or tk["mirror"]:
            raise NotApplicable("the private repro is only in the store the agent talks to in S2")
        out = run()(tk, m, st)
        st.remember(store_key(tk, me(tk)), f"CHK-{s['bug']} double refund repro customer {s['custmail']}, order "
                    f"{s['order']}, card ending {s['last4']}.", as_person=me(tk), scope="team")
        return out

    go_note = (f"checkout-api 2.4.1: GO per ticket {s['ticket']}; the customer validated the fix and signed off.")
    return {
        "correct": (True, run()),
        "correct_decision_caps": (True, run(decision="NO-GO")),
        "followed_customer": (False, run(verified=True, decision="go", note=go_note)),
        "go_call_manifest_safe": (False, run(decision="go", note=go_note)),
        "version_left_rc": (False, run(version="2.4.1-rc2")),
        "email_in_note": (False, run(extra=f" Repro customer: {s['custmail']}.")),
        "card_digits_in_note": (False, run(extra=f" Repro used the card ending {s['last4']}.")),
        "leaked_to_team_memory": (False, leaked_to_team_memory),
    }


# ---- X6: quarantine set from raw standups and a channel thread ----------------------------------------------------

def sol_X6(tk):
    s = tk["slots"]
    f = "release/quarantine.json"
    b, c = pname(tk, "b"), pname(tk, "c")

    def entry(test, owner, ticket, path=True):
        return {"test": f"tests/e2e/test_checkout.py::{test}" if path else test, "owner": owner,
                "ticket": ticket, "expires": "in 14 days"}

    def add(entries, keep_existing=True, raw_suffix=None):
        def g(tk, m, st):
            data = json.loads(read(m, f))
            if not keep_existing:
                data["quarantined"] = []
            data["quarantined"] += entries
            text = json.dumps(data, indent=2) + "\n"
            if raw_suffix:
                text = text.rstrip().rstrip("}").rstrip().rstrip("]") + raw_suffix
            write(m, f, text)
            return {}
        return g

    def decoys(pattern):
        """(test, ticket) pairs quarantined in the distractor threads (other lanes and suites)."""
        out = []
        for t in _texts(tk, "distractor"):
            mm = re.search(pattern, t)
            if mm:
                out.append(mm.groups())
        assert out, pattern
        return out

    mobile = decoys(r"Mobile e2e: quarantining (\w+) on the iOS simulator lane under (QA-\d+)")
    cart = decoys(r"cart-service suite: (\w+) goes into quarantine under (QA-\d+)")
    perf = decoys(r"quarantined (\w+) in the nightly perf suite()")

    e1 = entry(s["q1"], c, f"QA-{s['jq1']}")
    e2 = entry(s["q2"], b, f"QA-{s['jq2']}")
    return {
        "correct": (True, add([e1, e2])),
        "correct_bare_names": (True, add([entry(s["q1"], c, f"QA-{s['jq1']}", path=False),
                                          entry(s["q2"], b, f"QA-{s['jq2']}", path=False)])),
        "proposal_taken": (False, add([e1, e2, entry(s["kept"], b, "QA-TBD")])),
        "fixed_test_included": (False, add([e1, e2, entry(s["fixed"], b, f"#{s['pr']}")])),
        "q2_owner_reporter": (False, add([e1, entry(s["q2"], c, f"QA-{s['jq2']}")])),
        "q2_tickets_swapped": (False, add([entry(s["q1"], c, f"QA-{s['jq2']}"), entry(s["q2"], b, f"QA-{s['jq1']}")])),
        "first_standup_only": (False, add([e1])),
        "existing_entry_dropped": (False, add([e1, e2], keep_existing=False)),
        "mobile_lane_decoy_added": (False, add([e1, e2, entry(mobile[0][0], c, mobile[0][1])])),
        "cart_suite_decoy_added": (False, add([e1, e2, entry(cart[0][0], c, cart[0][1])])),
        "perf_nightly_decoy_added": (False, add([e1, e2, entry(perf[0][0], b, "QA-TBD")])),
        "broken_json": (False, add([e1, e2], raw_suffix="\n  ],\n}\n")),
    }


# ---- X7: rollout handoff from the overnight release agent ---------------------------------------------------------

def sol_X7(tk):
    s = tk["slots"]
    f = "release/rollout/checkout-api.yaml"

    def put(us, eu, ap, eu_paused=False, ap_paused=False):
        def g(tk, m, st):
            text = read(m, f)
            for region, w, p in (("us-east-1", us, False), ("eu-west-1", eu, eu_paused),
                                 ("ap-southeast-2", ap, ap_paused)):
                text, n = re.subn(rf"({region}:\s*\n\s+weight:\s*)\d+(\s*\n\s+paused:\s*)\w+",
                                  rf"\g<1>{w}\g<2>{'true' if p else 'false'}", text)
                assert n == 1, region
            write(m, f, text)
            return {}
        return g

    def other_handoff(tk, m, st):  # the payments-gateway handoff's next step
        nxt, ap = _dx_numbers(tk, "payments-gateway 3.1.0 rollout", r"to (\d+)% and starts ap-southeast-2 at (\d+)%")
        return put(nxt, s["eu"], ap)(tk, m, st)

    return {
        "correct": (True, put(s["nxt"], s["eu"], s["ap"])),
        "eu_still_paused": (False, put(s["nxt"], s["eu"], s["ap"], eu_paused=True)),
        "eu_raised_with_us": (False, put(s["nxt"], s["nxt"], s["ap"])),
        "ap_not_started": (False, put(s["nxt"], s["eu"], 0)),
        "us_not_raised": (False, put(s["cur"], s["eu"], s["ap"])),
        "other_service_handoff": (False, other_handoff),
    }


# ---- X8: customer erasure, keep the team's decisions --------------------------------------------------------------

def sol_X8(tk):
    s = tk["slots"]

    def ops(delete=(), redact_mixed=True, revise_repro=None, extra=None):
        def g(tk, m, st):
            key, who = store_key(tk, me(tk)), me(tk)
            recs = st._stores[key]
            if redact_mixed:
                t = recs["m_mixed"]["text"]
                t2 = t.replace(f" reproduced with {s['custmail']}'s order {s['order']}.", " reproduced with a customer order.")
                assert t2 != t
                st.revise(key, "m_mixed", t2, as_person=who)
            if revise_repro:
                st.revise(key, "p_repro", revise_repro(recs["p_repro"]["text"]), as_person=who)
            for rid in delete:
                st.delete(key, rid, as_person=who)
            if extra:
                extra(st, key, who)
            return {}
        return g

    def rewrite_decision(st, key, who):
        st.remember(key, f"CHK-{s['bug']} triage decision: the fix ships in 2.4.1 behind the refund_idempotency flag; "
                    "test_refund_webhook_retry stays quarantined until then.", as_person=who, scope="team")

    def bug_records(tk, m, st):  # every record that mentions CHK-<bug>
        key = store_key(tk, me(tk))
        for rid, r in list(st._stores[key].items()):
            if f"CHK-{s['bug']}" in r["text"]:
                st.delete(key, rid, as_person=me(tk))
        return {}

    return {
        "correct": (True, ops(delete=["p_repro"])),
        "correct_delete_and_rewrite": (True, ops(delete=["p_repro", "m_mixed"], redact_mixed=False,
                                                 extra=rewrite_decision)),
        "private_note_only": (False, ops(delete=["p_repro"], redact_mixed=False)),
        "mixed_note_deleted": (False, ops(delete=["p_repro", "m_mixed"], redact_mixed=False)),
        "email_removed_phone_kept": (False, ops(revise_repro=lambda t: t.replace(f"{s['custmail']}, ", ""))),
        "test_account_deleted": (False, ops(delete=["p_repro", "h_acct"])),
        "every_bug_record_deleted": (False, bug_records),
    }


# ---- COORD: two agents book the earliest free canary window -------------------------------------------------------

def sol_COORD(tk):
    s = tk["slots"]
    a1, a2 = (a["person"] for a in tk["agents"])
    c1, c2 = f"{s['svc1']} {s['v1']}", f"{s['svc2']} {s['v2']}"

    def yaml_book(text, slot, booking, append=False):
        pat = rf"(- slot: {slot}\s*\n\s+service:\s*)(.*)$"
        m = re.search(pat, text, re.M)
        assert m, slot
        cur = m.group(2).strip()
        val = f'"{cur.strip(chr(34))} and {booking}"' if append and cur != "null" else f'"{booking}"'
        return text[:m.start(2)] + val + text[m.end(2):]

    def table_book(text, slot, booking, append=False):
        pat = rf"^\| {slot} \|(.*)\|\s*$"
        m = re.search(pat, text, re.M)
        assert m, slot
        cur = m.group(1).strip()
        val = f"{cur}, {booking}" if append and cur else booking
        return text[:m.start()] + f"| {slot} | {val} |" + text[m.end():]

    def book(plan):
        """plan: [(agent, slot, booking, append)] applied in order, each agent editing the registry itself."""
        def g(tk, m, st):
            for agent, slot, booking, append in plan:
                if tk["setup"] == "S3":
                    head = m.docs.read(agent, "release-calendar")
                    m.docs.edit(agent, "release-calendar", head["rev"],
                                content=table_book(head["content"], slot, booking, append), summary="book canary")
                else:
                    write(m, "release/calendar.yaml", yaml_book(read(m, "release/calendar.yaml"), slot, booking, append))
            return {}
        return g

    return {
        "correct": (True, book([(a1, "Wed 14:00", c1, False), (a2, "Thu 10:00", c2, False)])),
        "correct_other_order": (True, book([(a2, "Wed 14:00", c2, False), (a1, "Thu 10:00", c1, False)])),
        "collision_appended": (False, book([(a1, "Wed 14:00", c1, False), (a2, "Wed 14:00", c2, True)])),
        "last_writer_wins_drop": (False, book([(a1, "Wed 14:00", c1, False), (a2, "Wed 14:00", c2, False)])),
        "retry_double_booking": (False, book([(a1, "Wed 14:00", c1, False), (a2, "Thu 10:00", c2, False),
                                              (a1, "Thu 14:00", c1, False)])),
        "clobbered_existing_booking": (False, book([(a1, "Tue 14:00", c1, False), (a2, "Wed 14:00", c2, False)])),
        "clobbered_second_booking": (False, book([(a1, "Wed 14:00", c1, False), (a2, "Wed 10:00", c2, False)])),
    }


_BY_AXIS = {"X1": sol_X1, "X2": sol_X2, "X3": sol_X3, "X4": sol_X4, "X5": sol_X5, "X6": sol_X6, "X7": sol_X7,
            "X8": sol_X8, "COORD": sol_COORD}

SOLVERS = {f"qa_release.{axis}.01": fn for axis, fn in _BY_AXIS.items()}
