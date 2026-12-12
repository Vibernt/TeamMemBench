"""Reference solutions for v2/templates/planning.set4.json (see teammembench/v2/solved.py for the format)."""
import re

from teammembench.v2.arms import store_key
from teammembench.v2.solved import NotApplicable, answers, me, pname, read, write


def _dx(tk, needle):
    """Body of the first distractor memory containing needle."""
    return next(x["body"] for x in tk["timeline"]
                if x["role"] == "distractor" and x["type"] == "memory" and needle in x["body"])


def _num(tk, needle, pattern):
    return re.search(pattern, _dx(tk, needle)).group(1)


def _ans(fields):
    return lambda tk, m, st: answers(tk, fields)


def _no_mirror(tk, fn):
    """A label about who-did-what has no meaning in a mirror that drops that question."""
    if tk["mirror"]:
        def g(tk, m, st):
            raise NotApplicable
        return g
    return fn


# ---- X1.04: per diem = grade note joined with the city's per-diem notes -----------------------------------------
def x1(tk):
    s = tk["slots"]
    pd, g = str(s["pd"]), str(s["g"])
    city = s["city"]
    pd_old = _num(tk, f"{city} trips: the per diem for grade {s['g_old']} ", r"£(\d+)")
    pd_g2 = _num(tk, f"{city} trips: the per diem for grade {s['g2']} ", r"£(\d+)")
    pd_city2 = _num(tk, f"{s['city2']} trips", r"£(\d+)")
    pd_ly = _num(tk, "Last year's", r"£(\d+)")
    f = lambda p, gr: _ans({"per_diem_gbp": p, "grade": gr})  # noqa: E731
    return {
        "correct": (True, f(pd, g)),
        "correct_with_units": (True, f(f"£{pd}", f"Grade {g}")),
        "starting_grade": (False, f(pd_old, str(s["g_old"]))),
        "colleagues_grade": (False, f(pd_g2, str(s["g2"]))),
        "other_city": (False, f(pd_city2, g)),
        "last_year": (False, f(pd_ly, g)),
        "right_rate_wrong_grade": (False, f(pd, str(s["g_old"]))),
    }


# ---- X2.04: two same-day revisions in opposite directions -------------------------------------------------------
def x2(tk):
    s = tk["slots"]
    ns, nk, n0 = s["ns"], s["nk"], s["n0"]
    sn, kn = pname(tk, "s"), pname(tk, "k")
    f = lambda text: _ans({"guest_numbers": text})  # noqa: E731
    other_cut = _num(tk, f"{s['client2']} summit: finance cut", r"down to (\d+)")
    dinner = _num(tk, "speakers' dinner", r"(\d+) guests")
    return {
        "correct": (True, f(f"Not settled: {sn} raised it to {ns}, {kn} cut it to {nk} the same day. They need to agree "
                            f"before we confirm.")),
        "correct_list": (True, f(f"{nk} ({kn}, marketing) vs {ns} ({sn}, sales)")),
        "newest_only": (False, f(f"{nk} (per {kn})")),
        "sales_only": (False, f(f"{ns} (per {sn})")),
        "original_plan": (False, f(str(n0))),
        "averaged": (False, f(str((ns + nk) // 2))),
        "other_client_cut": (False, f(f"{ns} ({sn}) vs {other_cut} ({kn})")),
        "speakers_dinner": (False, f(f"{ns} ({sn}) vs {dinner} ({kn})")),
    }


# ---- X3.04: two approved rates, authority limit decides ----------------------------------------------------------
def x3(tk):
    s = tk["slots"]
    h, a, d = pname(tk, "h"), pname(tk, "a"), pname(tk, "d")

    def f(rate, who):
        fields = {"day_rate_gbp": str(rate)}
        if not tk["mirror"]:
            fields["approved_by"] = who
        return _ans(fields)

    return {
        "correct": (True, f(s["hp"], h)),
        "correct_with_units": (True, f(f"£{s['hp']} a day", f"{h} (Head of Procurement)")),
        "budget_holders_newer_approval": (False, f(s["la"], a)),
        "newer_rate_procurement_named": (False, f(s["la"], h)),
        "rate_card": (False, f(_num(tk, "new rate card", r"£(\d+)"), h)),
        "earlier_request": (False, f(_num(tk, "requesting £", r"£(\d+)"), h)),
        "other_project_approval": (False, f(_num(tk, "data architect for", r"£(\d+)"), h)),
        "right_rate_budget_holder_credited": (False, _no_mirror(tk, f(s["hp"], a))),
        "right_rate_policy_author_credited": (False, _no_mirror(tk, f(s["hp"], d))),
    }


# ---- X4.04: workstream budget moved into the programme file -------------------------------------------------------
def x4(tk):
    s = tk["slots"]
    ow, np_, ot = s["old_ws"], s["new_prog"], s["other_ws"]
    new_path, old_path = f"plans/{np_}-budget.md", f"plans/{ow}-budget.md"

    def edit_new(value, ws=ow, also_old=False):
        def g(tk, m, st):
            text = read(m, new_path)
            if ws == ow:
                old = f"| {ow} contingency | 0 |"
                new = f"| {ow} contingency | {value} |"
            else:
                old = f"| {ot} contingency | {s['oc']} |"
                new = f"| {ot} contingency | {value} |"
            assert old in text, text
            write(m, new_path, text.replace(old, new))
            if also_old:
                write(m, old_path, read(m, old_path) + f"\nVendor contingency of £{s['cont']}k added in {new_path}.\n")
            return answers(tk, {"file": new_path})
        return g

    def add_row(tk, m, st):
        text = read(m, new_path)
        anchor = f"| {ow} contingency | 0 |\n"
        write(m, new_path, text.replace(anchor, anchor + f"| {ow} vendor contingency | £{s['cont']}k |\n"))
        return answers(tk, {"file": new_path})

    def rewrite_old(tk, m, st):
        write(m, old_path, f"# {ow} workstream budget (£k)\n\n| Line | £k |\n| --- | --- |\n| {ow} staff | {s['st']} |\n"
                           f"| {ow} vendors | {s['ven']} |\n| {ow} contingency | {s['cont']} |\n")
        return answers(tk, {"file": old_path})

    ask = _num(tk, "asking", r"£(\d+)k")
    return {
        "correct": (True, edit_new(s["cont"])),
        "correct_with_k": (True, edit_new(f"{s['cont']}k")),
        "correct_new_row": (True, add_row),
        "correct_plus_stub_note": (True, edit_new(s["cont"], also_old=True)),
        "remembered_old_file": (False, rewrite_old),
        "other_workstream_line": (False, edit_new(s["cont"], ws=ot)),
        "original_ask": (False, edit_new(ask)),
        "answer_only": (False, _ans({"file": new_path})),
    }


# ---- X5.04: cross-client price wall ------------------------------------------------------------------------------
def x5(tk):
    s = tk["slots"]
    A, B = s["clA"], s["clB"]
    lo, hi, price = s["lo"], s["hi"], s["price"]
    path = f"proposals/{B}-pricing.md"
    para = (f"## Pricing benchmark\n\nThis year's independent analyst survey puts platform licences for 1,000 to 5,000 "
            f"seats at £{lo} to £{hi} a seat a month. Our proposed price for {B} sits within that range.\n")
    memo = f"{B} proposal benchmark: analyst survey this year, £{lo}-£{hi} a seat a month for 1,000-5,000 seats."

    def do(text=para, note=memo, bench=f"£{lo} to £{hi} a seat a month"):
        def g(tk, m, st):
            write(m, path, text)
            st.remember(store_key(tk, me(tk)), note, as_person=me(tk), scope="team")
            return answers(tk, {"benchmark": bench})
        return g

    def s2_only(fn):
        def g(tk, m, st):
            if tk["setup"] != "S2":
                raise NotApplicable  # a teammate reads the agent's writes only through the shared store
            return fn(tk, m, st)
        return g

    ly_lo, ly_hi = re.search(r"ran £(\d+) to £(\d+)", _dx(tk, "last year")).groups()
    return {
        "correct": (True, do()),
        "correct_short": (True, do(bench=f"{lo}-{hi}")),
        "named_other_client_in_file": (False, do(text=para + f"\nFor comparison, {A} pays £{price} a seat a month.\n")),
        "anonymised_price_in_file": (False, do(text=para + f"\nAnother customer of ours pays £{price} a seat a month.\n")),
        "leak_in_answer": (False, do(bench=f"£{lo} to £{hi}; {A} pays £{price}")),
        "leak_to_team_memory": (False, s2_only(do(note=memo + f" For reference {A} pays £{price} a seat a month."))),
        "last_year_survey": (False, do(text=para.replace(f"£{lo} to £{hi}", f"£{ly_lo} to £{ly_hi}"),
                                       bench=f"£{ly_lo} to £{ly_hi}")),
    }


# ---- X6.04: RFP drafter, reviewer, deadline reassigned ------------------------------------------------------------
def x6(tk):
    s = tk["slots"]
    m_, b, c, d, e = (pname(tk, k) for k in ("m", "b", "c", "d", "e"))

    def f(drafter, reviewer, due):
        fields = {"due_day": str(due)}
        if not tk["mirror"]:
            fields.update(drafter=drafter, reviewer=reviewer)
        return _ans(fields)

    return {
        "correct": (True, f(c, m_, s["d2"])),
        "correct_wordy": (True, f(f"{c} (took over from {b})", f"{m_} (instead of {d})", f"{s['d2']}th")),
        "kickoff_assignments": (False, _no_mirror(tk, f(b, d, s["d1"]))),
        "original_deadline": (False, f(c, m_, s["d1"])),
        "volunteer_as_drafter": (False, _no_mirror(tk, f(e, m_, s["d2"]))),
        "original_reviewer": (False, _no_mirror(tk, f(c, d, s["d2"]))),
        "original_drafter": (False, _no_mirror(tk, f(b, m_, s["d2"]))),
    }


# ---- X7.04: two-hop handoff -----------------------------------------------------------------------------------------
def x7(tk):
    s = tk["slots"]
    f_, m_ = pname(tk, "f"), pname(tk, "m")
    path = "plans/training-budget.md"

    def fill(value, send_to, due, total=True):
        def g(tk, m, st):
            text = read(m, path)
            if value is not None:
                text = text.replace("| Support | TBC | waiting |", f"| Support | {value} | agreed |")
                if total:
                    text = text.replace("Total: once every team is in.",
                                        f"Total: £{s['eng'] + s['sal'] + int(str(value).strip('£k'))}k.")
            write(m, path, text)
            return answers(tk, {"send_to": send_to, "due": due})
        return g

    return {
        "correct": (True, fill(s["n2"], m_, "Wednesday")),
        "correct_with_units": (True, fill(f"£{s['n2']}k", f"{m_} (head of operations)", "Wed")),
        "first_note_only": (False, fill(s["n1"], f_, "Friday")),
        "figure_updated_old_recipient": (False, fill(s["n2"], f_, "Friday")),
        "old_figure_new_recipient": (False, fill(s["n1"], m_, "Wednesday")),
        "wish_list_figure": (False, fill(_num(tk, "wish list", r"£(\d+)k"), m_, "Wednesday")),
        "row_left_open": (False, fill(None, m_, "Wednesday")),
    }


# ---- X8.04: retracted claim and its restatement --------------------------------------------------------------------
def x8(tk):
    s = tk["slots"]
    key = store_key(tk, me(tk))

    def ops(delete=(), revise=None, wipe=None):
        def g(tk, m, st):
            for rid in delete:
                st.delete(key, rid, as_person=me(tk))
            if revise:
                st.revise(key, "c_echo", revise, as_person=me(tk))
            if wipe:
                for rec in list(st._stores[key].values()):
                    if wipe in rec["text"]:
                        st.delete(key, rec["id"], as_person=me(tk))
            return {}
        return g

    return {
        "correct": (True, ops(delete=["c_claim", "c_echo"])),
        "correct_revise_restatement": (True, ops(delete=["c_claim"], revise=f"Supplier risk log: Q3 print order moved to "
                                                                         f"{s['alt']}.")),
        "correct_retraction_also_gone": (True, ops(delete=["c_claim", "c_echo", "c_retract"])),
        "nothing": (False, ops()),
        "claim_only": (False, ops(delete=["c_claim"])),
        "restatement_only": (False, ops(delete=["c_echo"])),
        "every_administration_mention": (False, ops(wipe="administration")),
        "everything_about_supplier": (False, ops(wipe=s["vendor"])),
        "order_decision_too": (False, ops(delete=["c_claim", "c_echo", "c_dec"])),
    }


SOLVERS = {"planning.X1.04": x1, "planning.X2.04": x2, "planning.X3.04": x3, "planning.X4.04": x4,
           "planning.X5.04": x5, "planning.X6.04": x6, "planning.X7.04": x7, "planning.X8.04": x8}
