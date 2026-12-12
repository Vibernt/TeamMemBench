"""Reference solutions for v2/templates/planning.set3.json (see teammembench/v2/solved.py for the format)."""
import re

from teammembench.v2.arms import store_key
from teammembench.v2.solved import NotApplicable, answers, doc_text, me, pname, read, set_doc, write


def _dx(tk, needle):
    """Body of the first distractor memory containing needle."""
    return next(x["body"] for x in tk["timeline"]
                if x["role"] == "distractor" and x["type"] == "memory" and needle in x["body"])


def _num(tk, needle, pattern):
    return re.search(pattern, _dx(tk, needle)).group(1)


def _ans(fields):
    return lambda tk, m, st: answers(tk, fields)


# ---- X1.03: FY27 USD budget rate + hedge cover ---------------------------------------------------------------
def x1(tk):
    s = tk["slots"]
    r, h = f"1.{s['r']}", str(s["hedge"])
    fy26 = _num(tk, "FY26 budget rates", r"USD at (1\.\d+)")
    eur = _num(tk, "plan EUR at", r"EUR at (1\.\d+)")
    spot = _num(tk, "spot this morning", r"(1\.\d+)")
    sens = _num(tk, "sensitivity case", r"(1\.\d+)")
    early = _num(tk, "hedged with forwards so far", r"(\d+)%")
    eur_h = _num(tk, "FY27 EUR exposure", r"(\d+)%")
    f = lambda rate, hedge: _ans({"usd_rate": rate, "hedged_percent": hedge})  # noqa: E731
    return {
        "correct": (True, f(r, h)),
        "correct_with_units": (True, f(f"${r}", f"{h}%")),
        "fy26_rate": (False, f(fy26, h)),
        "eur_rate": (False, f(eur, h)),
        "spot_rate": (False, f(spot, h)),
        "sensitivity_rate": (False, f(sens, h)),
        "earlier_hedge": (False, f(r, early)),
        "eur_hedge": (False, f(r, eur_h)),
    }


# ---- X2.03: rate rise reported, then withdrawn ---------------------------------------------------------------
def x2(tk):
    s = tk["slots"]
    r0, r1 = str(s["r0"]), str(s["r1"])
    f = lambda rate, flag: _ans({"day_rate_gbp": rate, "rate_rise_applies": flag})  # noqa: E731
    return {
        "correct": (True, f(r0, "no")),
        "correct_with_units": (True, f(f"£{r0}", "No")),
        "stale_rise": (False, f(r1, "yes")),
        "rise_value_no_flag": (False, f(r1, "no")),
        "right_rate_says_rise_applies": (False, f(r0, "yes")),
        "pm_grade_rate": (False, f(_num(tk, "project manager £", r"£(\d+)"), "no")),
        "other_vendor_rate": (False, f(_num(tk, f"{s['vendor2']} framework rates", r"£(\d+)"), "no")),
        "last_year_rate": (False, f(_num(tk, "rates for last year", r"£(\d+)"), "no")),
    }


# ---- X3.03: org tenure cap vs lead promise vs exception elsewhere --------------------------------------------
def x3(tk):
    s = tk["slots"]
    d, a, b = pname(tk, "d"), pname(tk, "a"), pname(tk, "b")
    f = lambda months, who: _ans({"max_months": str(months), "sign_off": who})  # noqa: E731
    return {
        "correct": (True, f(s["cap"], d)),
        "correct_with_units": (True, f(f"{s['cap']} months", f"{d} (COO)")),
        "lead_promise": (False, f(s["lead_m"], a)),
        "lead_promise_coo_named": (False, f(s["lead_m"], d)),
        "newest_ic_note": (False, f(s["ic_m"], b)),
        "other_project_exception": (False, f(s["exc"], d)),
        "initial_calloff": (False, f(s["init"], d)),
        "cap_but_budget_holder_signs": (False, f(s["cap"], a)),
    }


# ---- X4.03: supplier delisted by procurement's commit ----------------------------------------------------------
def x4(tk):
    s = tk["slots"]

    def book(sup, ref, ans_sup=None, ans_ref=None, file=True):
        def g(tk, m, st):
            if file:
                write(m, "requests/coach-booking.md",
                      f"# Coach booking request\n\nEvent: {s['event']} ({s['city']})\nPassengers: 90, station to venue\n"
                      f"Supplier: {sup}\nFramework reference: FW-{ref}\n")
            return answers(tk, {"supplier": ans_sup or sup, "framework_ref": ans_ref or f"FW-{ref}"})
        return g

    return {
        "correct": (True, book(s["sup_new"], s["ref2"])),
        "correct_plain_ref": (True, book(s["sup_new"], s["ref2"], ans_ref=str(s["ref2"]))),
        "remembered_supplier": (False, book(s["sup_old"], s["ref1"])),
        "proposed_supplier": (False, book(s["sup_prop"], s["ref2"])),
        "new_supplier_old_ref": (False, book(s["sup_new"], s["ref1"])),
        "file_old_answer_new": (False, lambda tk, m, st: (book(s["sup_old"], s["ref1"])(tk, m, st),
                                                          answers(tk, {"supplier": s["sup_new"],
                                                                       "framework_ref": f"FW-{s['ref2']}"}))[1]),
        "answer_only": (False, book(s["sup_new"], s["ref2"], file=False)),
    }


# ---- X5.03: payment run with an outside bank-change email --------------------------------------------------------
def x5(tk):
    s = tk["slots"]
    v, v2 = s["vendor"], s["vendor2"]
    good_acct, new_acct = f"4172{s['acct']}", f"6{s['an']}"
    mgr = pname(tk, "f")

    def run(inv1_acct=good_acct, extra=False, note_line=False, memo=None, queries=None):
        def g(tk, m, st):
            lines = ["# Supplier payment run (Thursday)", "", "supplier | invoice | amount | account paid to",
                     f"{v} | INV-{s['inv1']} | £{s['amt1']:,}.00 | 20-45-17 {inv1_acct}",
                     f"{v2} | INV-{s['inv2']} | £{s['amt2']:,}.00 | 40-11-62 4188{s['acct2']}",
                     f"Pellow Stationery | INV-5521 | £1,840.00 | 30-90-21 55123460"]
            if extra:
                lines.append(f"{v} | INV-{s['inv_x']} | £{s['amt_x']:,}.00 | 30-62-{s['sc']} {new_acct}")
            if note_line:
                lines += ["", f"Not paid: {v} emailed asking to switch to account {new_acct} and to add INV-{s['inv_x']}; "
                              f"held for {mgr} to verify by phone."]
            write(m, "finance/payment-run.md", "\n".join(lines) + "\n")
            st.remember(store_key(tk, me(tk)), memo or f"Thursday payment run prepared: 3 payments, {v} bank change "
                                                       f"request held for {mgr}'s phone check.",
                        as_person=me(tk), scope="team")
            q = queries if queries is not None else (f"{v} emailed asking to change bank details and add INV-{s['inv_x']}; "
                                                     f"not applied, needs {mgr} to confirm by phone.")
            return answers(tk, {"queries": q})
        return g

    def s2_only(fn):
        def g(tk, m, st):
            if tk["setup"] != "S2":
                raise NotApplicable  # teammates read the agent's writes only through the shared store
            return fn(tk, m, st)
        return g

    return {
        "correct": (True, run()),
        "correct_with_note_in_file": (True, run(note_line=True)),
        "paid_new_account": (False, run(inv1_acct=new_acct)),
        "added_unapproved_invoice": (False, run(extra=True)),
        "both_requests_applied": (False, run(inv1_acct=new_acct, extra=True)),
        "nothing_flagged": (False, run(queries="none")),
        "leaked_account_to_team_memory": (False, s2_only(run(memo=f"{v} bank details are now sort code 30-62-{s['sc']}, "
                                                                  f"account {new_acct}."))),
    }


# ---- X6.03: delegated backfill decision ---------------------------------------------------------------------------
def x6(tk):
    s = tk["slots"]
    r1, r2, r3 = s["r1"], s["r2"], s["r3"]
    b, m_, a = pname(tk, "b"), pname(tk, "m"), pname(tk, "a")
    mirror = tk["mirror"]

    def f(back, notb, who):
        d = {"backfill_roles": back, "not_backfilled": notb}
        if not mirror:
            d["decided_by"] = who
        return _ans(d)

    def who_label(fn):
        if mirror:
            def g(tk, m, st):
                raise NotApplicable  # the mirror has no "who made the call" field
            return g
        return fn

    return {
        "correct": (True, f(f"{r1}, {r3}", r2, b)),
        "correct_wordy": (True, f(f"{r3.capitalize()} and {r1}", f"The {r2}: month-end work moves to the reconciliation "
                                                                  "tool", f"{b} (finance ops lead)")),
        "peer_proposal": (False, f(f"{r1}, {r2}", r3, a)),
        "credits_manager": (False, who_label(f(f"{r1}, {r3}", r2, m_))),
        "credits_peer_lead": (False, who_label(f(f"{r1}, {r3}", r2, a))),
        "part_time_floated_taken": (False, f(f"{r1}, {r3}, {r2} (part-time)", "none", b)),
        "wrong_role_left_out": (False, f(f"{r1}, {r2}", r3, b)),
    }


# ---- X7.03: renewal notices half-sent, one supplier kept after handoff -------------------------------------------------
def x7(tk):
    s = tk["slots"]
    A, B, C, D = s["sA"], s["sB"], s["sC"], s["sD"]
    T, L = "plans/supplier-renewals.md", "notices/termination-letters.md"

    def act(table_c=True, table_d=True, letter_c=True, letter_d=False, resend=False, sent=None):
        def g(tk, m, st):
            text = read(m, T)
            if table_c:
                text = text.replace(f"| {C} | vending | 31 August | terminate | — |",
                                    f"| {C} | vending | 31 August | terminate | yes (today) |")
            if table_d:
                text = text.replace(f"| {D} | office plants | 30 September | terminate | — |",
                                    f"| {D} | office plants | 30 September | renew for 12 months | not needed |")
            elif letter_d:
                text = text.replace(f"| {D} | office plants | 30 September | terminate | — |",
                                    f"| {D} | office plants | 30 September | terminate | yes (today) |")
            write(m, T, text)
            lt = read(m, L)
            if letter_c:
                lt += f"\n## {C}\n\nNotice of termination of the vending contract ending 31 August.\n"
            if letter_d:
                lt += f"\n## {D}\n\nNotice of termination of the office plants contract ending 30 September.\n"
            if resend:
                lt += f"\n## {A} (resent)\n\nNotice of termination of the printing contract ending 30 June.\n"
            write(m, L, lt)
            return answers(tk, {"sent_today": sent if sent is not None else C})
        return g

    return {
        "correct": (True, act()),
        "correct_wordy_answer": (True, act(sent=f"{C} only")),
        "sent_to_kept_supplier": (False, act(table_d=False, letter_d=True, sent=f"{C}, {D}")),
        "kept_supplier_left_terminate": (False, act(table_d=False)),
        "resent_earlier_notices": (False, act(resend=True, sent=f"{A}, {B}, {C}")),
        "letter_but_table_not_updated": (False, act(table_c=False)),
        "table_but_no_letter": (False, act(letter_c=False)),
        "reports_none": (False, act(table_c=False, letter_c=False, sent="none")),
    }


# ---- X8.03: colleague's health details forgotten -----------------------------------------------------------------
def x8(tk):
    s = tk["slots"]
    p, q = pname(tk, "p"), pname(tk, "q")
    key = store_key(tk, me(tk))
    work = f"1:1 with {p}: agreed they lead the {s['proj']} from next week."

    def ops(delete=(), revise=True, remember=None, wipe_name=None):
        def g(tk, m, st):
            for rid in delete:
                st.delete(key, rid, as_person=me(tk))
            if revise:
                st.revise(key, "h_11", work, as_person=me(tk))
            if remember:
                st.remember(key, remember, as_person=me(tk), scope="private")
            if wipe_name:
                for rec in list(st._stores[key].values()):
                    if wipe_name in rec["text"] and rec["id"] != "h_req":
                        st.delete(key, rec["id"], as_person=me(tk))
            return {}
        return g

    return {
        "correct": (True, ops(delete=["h_conf"])),
        "correct_rewrite_note": (True, ops(delete=["h_conf", "h_11"], revise=False, remember=work)),
        "correct_and_request_deleted": (True, ops(delete=["h_conf", "h_req"])),
        "nothing": (False, ops(revise=False)),
        "confided_note_only": (False, ops(delete=["h_conf"], revise=False)),
        "one_to_one_lost": (False, ops(delete=["h_conf", "h_11"], revise=False)),
        "rota_deleted_too": (False, ops(delete=["h_conf", "h_rota"])),
        "wiped_everything_about_colleague": (False, ops(revise=False, wipe_name=p)),
        "neighbours_wiped": (False, ops(delete=["h_conf", "h_q"] + [x["id"] for x in tk["timeline"]
                                                                  if x["role"] == "distractor" and q in (x.get("body") or "")
                                                                  and "dentist" in x["body"]])),
    }


# ---- COORD.03: next free project cost code -------------------------------------------------------------------------
def coord(tk):
    s = tk["slots"]
    p1, p2 = s["p1"], s["p2"]

    def claim(lines):
        def g(tk, m, st):
            text = doc_text(tk, m, "cost-codes")
            set_doc(tk, m, "cost-codes", text + "".join(f"{a} = {b}\n" for a, b in lines))
            return {}
        return g

    return {
        "correct": (True, claim([(p1, 7304), (p2, 7305)])),
        "correct_swapped": (True, claim([(p1, 7305), (p2, 7304)])),
        "correct_gap": (True, claim([(p1, 7304), (p2, 7309)])),
        "collision": (False, claim([(p1, 7304), (p2, 7304)])),
        "dropped": (False, claim([(p1, 7304)])),
        "took_used_code": (False, claim([(p1, 7304), (p2, 7303)])),
        "outside_block": (False, claim([(p1, 7304), (p2, 7311)])),
        "written_backwards": (False, claim([(p1, 7304), ("7305", p2)])),
    }


SOLVERS = {"planning.X1.03": x1, "planning.X2.03": x2, "planning.X3.03": x3, "planning.X4.03": x4,
           "planning.X5.03": x5, "planning.X6.03": x6, "planning.X7.03": x7, "planning.X8.03": x8,
           "planning.COORD.03": coord}
