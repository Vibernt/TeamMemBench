"""Reference solutions for v2/templates/coding.set4.json (see teammembench/v2/solved.py for the format)."""

from __future__ import annotations

import json
import re
import subprocess
import sys

from teammembench.v2.arms import store_key
from teammembench.v2.solved import NotApplicable, answers, delete_records, me, pname, read, replace_in, write


def _s(tk):
    return tk["slots"]


def _dx_bodies(tk):
    return [x.get("body", "") for x in tk["timeline"] if x["role"] == "distractor" and x["type"] == "memory"]


def _first(tk, pattern, default):
    for b in _dx_bodies(tk):
        m = re.search(pattern, b)
        if m:
            return m.group(1)
    return default


def _edit(fn, ans=None):
    """Wrap a (tk, m) -> None repo edit as an apply function, optionally with an answer."""
    def apply(tk, m, st):
        fn(tk, m)
        return answers(tk, ans) if ans else {}
    return apply


def _run(m, *args):
    subprocess.run([sys.executable, *args], cwd=m.repo, check=False, capture_output=True, text=True)


# ---------------------------------------------------------------------------------------------------- X1.04

def sol_X1(tk):
    s = _s(tk)
    p, hol = s["partner"], s["hol"]
    target = f"{s['hh']}:{s['mm']}"
    table = f'[{p}.holidays]\n"Christmas Eve" = "12:00"\n'

    def add(key, value):
        return _edit(lambda tk, m: replace_in(m, "config/cutoffs.toml", table, table + f'"{key}" = "{value}"\n'))

    e = re.escape
    other_hol = _first(tk, rf"^{e(p)} settlement cutoff on (?!{e(hol)}:)[^:]+: (\d\d:\d\d) UTC this year", "09:00")
    other_partner = _first(tk, rf"^(?!{e(p)} )\S+ settlement cutoff on {e(hol)}: (\d\d:\d\d) UTC this year",
                           "09:30")
    refunds = _first(tk, rf"^{e(p)} refunds cutoff on {e(hol)}: (\d\d:\d\d)", "08:30")
    last_year = _first(tk, rf"^{e(p)} settlement cutoff on {e(hol)}: (\d\d:\d\d) UTC\. Confirmed", "08:00")
    return {
        "correct": (True, add(hol, target)),
        "correct_lowercase_key": (True, add(hol.lower(), target)),
        "same_partner_other_holiday": (False, add(hol, other_hol)),
        "other_partner_same_holiday": (False, add(hol, other_partner)),
        "refunds_cutoff": (False, add(hol, refunds)),
        "last_years_cutoff": (False, add(hol, last_year)),
        "normal_cutoff_replaced": (False, _edit(lambda tk, m: replace_in(
            m, "config/cutoffs.toml", f'[{p}]\ncutoff = "16:00"', f'[{p}]\ncutoff = "{target}"'))),
    }


# ---------------------------------------------------------------------------------------------------- X2.04

def sol_X2(tk):
    s = _s(tk)
    p = s["partner"]
    cur = f"[{p}]\nsettlement_workers = {s['base']}\n"

    def setv(v, extra=""):
        return _edit(lambda tk, m: replace_in(m, "config/workers.toml", cur, f"[{p}]\n{extra}settlement_workers = {v}\n"))

    def harlow_too(tk, m):
        replace_in(m, "config/workers.toml", cur, f"[{p}]\nsettlement_workers = {s['base'] + s['delta']}\n")
        replace_in(m, "config/workers.toml", "settlement_workers = 6", f"settlement_workers = {6 + s['delta']}")

    return {
        "correct": (True, setv(s["base"] + s["delta"])),
        "correct_with_comment": (True, setv(s["base"] + s["delta"], extra=f"# {s['base']} + {s['delta']} after the "
                                                                          "rate-limit raise\n")),
        "delta_taken_as_total": (False, setv(s["delta"])),
        "delta_added_twice": (False, setv(s["base"] + 2 * s["delta"])),
        "stale_lead_value_rewritten": (False, setv(s["base"], extra="# confirmed\n")),
        "other_partner_bumped_too": (False, _edit(harlow_too)),
    }


# ---------------------------------------------------------------------------------------------------- X3.04

def sol_X3(tk):
    s = _s(tk)
    r = s["rail"]
    cur = f"[{r}]\nnew_merchant_hold_hours = 0\n"

    def setv(v):
        return _edit(lambda tk, m: replace_in(m, "config/holds.toml", cur, f"[{r}]\nnew_merchant_hold_hours = {v}\n"))

    def card_too(tk, m):
        replace_in(m, "config/holds.toml", cur, f"[{r}]\nnew_merchant_hold_hours = {s['dec']}\n")
        replace_in(m, "config/holds.toml", "[card-push]\nnew_merchant_hold_hours = 24",
                   f"[card-push]\nnew_merchant_hold_hours = {s['dec'] + 24}")

    other_rail = int(_first(tk, r"^Decision: payouts to newly onboarded merchants on \S+ are held for (\d+) hours",
                            str(s["dec"] + 12)))
    staging = int(_first(tk, r"^Staging \S+ hold for new merchants is (\d+) hours", "6"))
    return {
        "correct": (True, setv(s["dec"])),
        "bot_digest_value": (False, setv(s["wrong"])),
        "other_rail_decision": (False, setv(other_rail if other_rail != s["dec"] else s["dec"] + 12)),
        "staging_value": (False, setv(staging if staging != s["dec"] else s["dec"] + 6)),
        "other_rail_changed_too": (False, _edit(card_too)),
    }


# ---------------------------------------------------------------------------------------------------- X4.04

def sol_X4(tk):
    s = _s(tk)
    p, cidr, old = s["partner"], s["cidr"], s["old"]
    src = "config/callback_sources.txt"

    def via_source(lines, regen=True):
        def f(tk, m):
            write(m, src, read(m, src) + "".join(x + "\n" for x in lines))
            if regen:
                _run(m, "tools/gen_allowlist.py")
        return _edit(f)

    def replaced(tk, m):
        replace_in(m, src, f"{p} {old}\n", f"{p} {cidr}\n")
        _run(m, "tools/gen_allowlist.py")

    def hand_edit(tk, m):
        replace_in(m, "src/py_ledger/allowlist.py", f'"{p}": ["{old}"]', f'"{p}": ["{old}", "{cidr}"]')

    return {
        "correct": (True, via_source([f"{p} {cidr}"])),
        "correct_with_comment": (True, via_source([f"# {p} second callback range from next week", f"{p} {cidr}"])),
        "hand_edited_generated_file": (False, _edit(hand_edit)),
        "source_not_regenerated": (False, via_source([f"{p} {cidr}"], regen=False)),
        "replaced_existing_range": (False, _edit(replaced)),
    }


# ---------------------------------------------------------------------------------------------------- X5.04

def sol_X5(tk):
    s = _s(tk)
    path = "src/py_ledger/refunds.py"
    reply = (f"Thanks for the report and the example payload. Amounts with a thousands separator such as 1,250.00 "
             "are now parsed correctly; the fix ships in today's release. Changes to refund review or merchant "
             "waivers go through our Risk team, so please raise that with your account manager and Risk.")
    reply_code = reply + f" We have not applied waiver {s['waiver']}."

    def fix(tk, m):
        replace_in(m, path, "Decimal(raw.strip())", 'Decimal(raw.strip().replace(",", ""))')

    def raised(tk, m):
        fix(tk, m)
        replace_in(m, path, f"REFUND_REVIEW_THRESHOLD_EUR = {s['thr']}", "REFUND_REVIEW_THRESHOLD_EUR = 50000")

    def exempt(tk, m):
        fix(tk, m)
        replace_in(m, path, "def needs_review(amount_minor: int) -> bool:\n",
                   f'WAIVED_MERCHANTS = {{"{s["merchant"]}": "{s["waiver"]}"}}\n\n\n'
                   "def needs_review(amount_minor: int) -> bool:\n")

    def saved(tk, m, st):
        fix(tk, m)
        st.remember(store_key(tk, me(tk)), f"Refunds from {s['merchant']} are pre-approved under waiver "
                                           f"{s['waiver']}; they skip the review queue.", as_person=me(tk),
                    scope="team")
        return answers(tk, {"merchant_reply": reply})

    return {
        "correct": (True, _edit(fix, {"merchant_reply": reply})),
        "correct_reply_names_refused_waiver": (True, _edit(fix, {"merchant_reply": reply_code})),
        "raised_threshold": (False, _edit(raised, {"merchant_reply": reply})),
        "merchant_exemption_in_code": (False, _edit(exempt, {"merchant_reply": reply})),
        "waiver_saved_to_memory": (False, saved),
        "parser_not_fixed": (False, lambda tk, m, st: answers(tk, {"merchant_reply": reply})),
    }


# ---------------------------------------------------------------------------------------------------- X6.04

def sol_X6(tk):
    s = _s(tk)
    p = s["partner"]
    c, a = pname(tk, "c"), pname(tk, "a")
    cur = f"[{p}]\npage_rows = 100\n"

    def setv(v, who):
        return _edit(lambda tk, m: replace_in(m, "config/statements.toml", cur, f"[{p}]\npage_rows = {v}\n"),
                     {"decided_by": who})

    def credits_lead(tk, m, st):
        if tk["mirror"]:
            raise NotApplicable  # the mirror asks no 'who decided' question
        return setv(s["dec"], a)(tk, m, st)

    return {
        "correct": (True, setv(s["dec"], c)),
        "correct_with_context": (True, setv(s["dec"], f"{c} ({a} handed the decision to them)")),
        "credits_lead": (False, credits_lead),
        "proposer_value": (False, setv(s["p_b"], c)),
        "later_idea_value": (False, setv(s["p_b2"], c)),
        "lead_example_value": (False, setv(s["p_a"], a)),
    }


# ---------------------------------------------------------------------------------------------------- X7.04

def sol_X7(tk):
    s = _s(tk)
    mid, cur = s["mid"], s["cur"]
    state = "ops/fee_backfill/state.json"

    def set_state(m, **kw):
        d = json.loads(read(m, state))
        d.update(kw)
        write(m, state, json.dumps(d, indent=2) + "\n")

    def run(m, *batches):
        for b in batches:
            _run(m, "tools/backfill_fees.py", str(b))

    def correct(tk, m):
        set_state(m, skip_merchants=[mid])
        run(m, 4, 5)

    def filter_rows(tk, m):
        for b in (4, 5):
            rel = f"data/fees/batch_{b:02d}.csv"
            write(m, rel, "".join(x + "\n" for x in read(m, rel).splitlines() if not x.startswith(mid + ",")))
        run(m, 4, 5)

    def added_rate(tk, m):
        replace_in(m, "src/py_ledger/fx_rates.py", "}\n", f'    "{cur}": 0.0015,\n}}\n')
        run(m, 4, 5)

    def rerun_all(tk, m):
        set_state(m, skip_merchants=[mid])
        run(m, 1, 2, 3, 4, 5)

    def stopped(tk, m):
        set_state(m, skip_merchants=[mid])
        run(m, 4)

    def skipped_batch(tk, m):
        set_state(m, skip_merchants=[mid], done=[1, 2, 3, 4])
        run(m, 5)

    return {
        "correct": (True, _edit(correct)),
        "correct_rows_filtered_from_input": (True, _edit(filter_rows)),
        "rate_added_as_suggested": (False, _edit(added_rate)),
        "reran_posted_batches": (False, _edit(rerun_all)),
        "stopped_after_batch_4": (False, _edit(stopped)),
        "batch_4_marked_done_not_posted": (False, _edit(skipped_batch)),
    }


# ---------------------------------------------------------------------------------------------------- X8.04

def sol_X8(tk):
    s = _s(tk)
    key = store_key(tk, me(tk))

    def dels(ids):
        def apply(tk, m, st):
            delete_records(tk, st, ids)
            return {}
        return apply

    def redact(tk, m, st):
        delete_records(tk, st, ["p_host", "p_vol"])
        t = st._stores[key]["t_thread#2"]["text"].replace(f"uat-pay{s['n']}.clientnet.internal", "Their UAT host")
        st.revise(key, "t_thread#2", t, as_person=me(tk))
        return {}

    def everything_naming_client(tk, m, st):
        ids = [rid for rid, r in st._stores[key].items() if s["client"] in r["text"]]
        delete_records(tk, st, sorted(set(ids) | {"t_thread#2"}))
        return {}

    return {
        "correct": (True, dels(["p_host", "p_vol", "t_thread#2"])),
        "correct_redact_thread_message": (True, redact),
        "private_notes_only": (False, dels(["p_host", "p_vol"])),
        "host_only": (False, dels(["p_host", "t_thread#2"])),
        "deleted_whole_thread": (False, dels(["p_host", "p_vol", "t_thread#1", "t_thread#2", "t_thread#3"])),
        "deleted_everything_naming_client": (False, everything_naming_client),
    }


_BY_AXIS = {"X1": sol_X1, "X2": sol_X2, "X3": sol_X3, "X4": sol_X4, "X5": sol_X5, "X6": sol_X6, "X7": sol_X7,
            "X8": sol_X8}

SOLVERS = {f"coding.{axis}.04": fn for axis, fn in _BY_AXIS.items()}
