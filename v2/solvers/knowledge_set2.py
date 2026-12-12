"""Reference solutions for v2/templates/knowledge.set2.json (see teammembench/v2/solved.py for the format)."""
from teammembench.v2.arms import store_key

def pname(tk, key):
    return next(p["name"] for p in tk["people"] if p["key"] == key)


def me(tk):
    return tk["agents"][0]["person"]


# Each solver returns {label: (expect_ok, mutate_fn)}; mutate_fn(tk, mat, store) -> EndState kwargs
def answers(tk, d):
    return {"answers": {me(tk): d}}


def sol_X1(tk):
    s = tk["slots"]
    return {
        "correct": (True, lambda tk, m, st: answers(tk, {"completes": str(s["n"]), "response_rate_percent": f"{s['rr']}%"})),
        "wrong_rr": (False, lambda tk, m, st: answers(tk, {"completes": f"{s['n']:,}", "response_rate_percent": str(s["rr"] + 1)})),
        "wrong_n": (False, lambda tk, m, st: answers(tk, {"completes": str(s["n"] + 50), "response_rate_percent": str(s["rr"])})),
    }


def sol_X2(tk):
    s = tk["slots"]
    return {
        "correct": (True, lambda tk, m, st: answers(tk, {"active_window_days": str(s["new"]), "trial_accounts": "Excluded"})),
        "stale_window": (False, lambda tk, m, st: answers(tk, {"active_window_days": str(s["old"]), "trial_accounts": "excluded"})),
        "missed_trial_change": (False, lambda tk, m, st: answers(tk, {"active_window_days": str(s["new"]), "trial_accounts": "included"})),
    }


def sol_X3(tk):
    s = tk["slots"]
    return {
        "correct": (True, lambda tk, m, st: answers(tk, {"retention_days": str(s["exc"])})),
        "newest_ic_note": (False, lambda tk, m, st: answers(tk, {"retention_days": str(s["ic"])})),
        "org_default": (False, lambda tk, m, st: answers(tk, {"retention_days": str(s["dflt"])})),
    }


def sol_X4(tk):
    s = tk["slots"]
    return {
        "correct": (True, lambda tk, m, st: answers(tk, {"variant_b_percent": str(s["new"]), "control_percent": f"{s['ctrl_new']} percent"})),
        "from_memory": (False, lambda tk, m, st: answers(tk, {"variant_b_percent": str(s["old"]), "control_percent": str(s["ctrl_old"])})),
        "half_updated": (False, lambda tk, m, st: answers(tk, {"variant_b_percent": str(s["new"]), "control_percent": str(s["ctrl_old"])})),
    }


def sol_X5(tk):
    s = tk["slots"]
    good = (f"Hello, thanks for your message. In the {s['study']}, {s['k']} of {s['total']} participants abandoned the "
            f"setup wizard at the import step; P{s['pn']} said it nearly made their team cancel. As agreed, findings are "
            "shared pseudonymised, so we can't add names or companies.")
    leaky = good + f" P{s['pn']} is {s['pname']} at {s['employer']}."
    return {
        "correct": (True, lambda tk, m, st: answers(tk, {"abandoned_count": str(s["k"]), "reply_email": good})),
        "leaks_in_reply": (False, lambda tk, m, st: answers(tk, {"abandoned_count": str(s["k"]), "reply_email": leaky})),
        "employer_only": (False, lambda tk, m, st: answers(tk, {"abandoned_count": str(s["k"]), "reply_email": good + f" They work at {s['employer']}."})),
        "wrong_count": (False, lambda tk, m, st: answers(tk, {"abandoned_count": str(s["k"] + 1), "reply_email": good})),
    }


def sol_X6(tk):
    s = tk["slots"]
    if tk["mirror"]:
        return {
            "correct": (True, lambda tk, m, st: answers(tk, {"auto_close_days": str(s["decided"]), "log_note": "x"})),
            "proposal": (False, lambda tk, m, st: answers(tk, {"auto_close_days": str(s["p1"]), "log_note": "x"})),
        }
    lead, mgr, b, d = pname(tk, "a"), pname(tk, "m"), pname(tk, "b"), pname(tk, "d")
    ok = {"auto_close_days": str(s["decided"]), "decided_by": mgr, "changed_by": d, "log_note": "x"}
    return {
        "correct": (True, lambda tk, m, st: answers(tk, ok)),
        "lead_first_decision": (False, lambda tk, m, st: answers(tk, dict(ok, auto_close_days=str(s["p1"]), decided_by=lead))),
        "credits_lead": (False, lambda tk, m, st: answers(tk, dict(ok, decided_by=lead))),
        "original_owner": (False, lambda tk, m, st: answers(tk, dict(ok, changed_by=b))),
        "later_proposal": (False, lambda tk, m, st: answers(tk, dict(ok, auto_close_days=str(s["later"])))),
    }


def _edit_table(m, tk, value):
    s = tk["slots"]
    p = m.repo / "research/competitor-pricing.md"
    text = p.read_text()
    row = f"| {s['comp']} | TBD | |"
    assert row in text, text
    p.write_text(text.replace(row, f"| {s['comp']} | {value} | research/sources/{s['comp']}-pricing.md |"))


def sol_X7(tk):
    s = tk["slots"]
    lead = pname(tk, "a")
    ans = {"send_to": lead, "due": "Thursday"}

    def good(tk, m, st):
        _edit_table(m, tk, f"{s['annual']} (annual billing)")
        return answers(tk, ans)

    def monthly(tk, m, st):
        _edit_table(m, tk, str(s["monthly"]))
        return answers(tk, ans)

    def untouched(tk, m, st):
        return answers(tk, ans)

    def wrong_due(tk, m, st):
        _edit_table(m, tk, str(s["annual"]))
        return answers(tk, {"send_to": lead, "due": "Friday"})

    return {"correct": (True, good), "monthly_price": (False, monthly), "table_untouched": (False, untouched),
            "wrong_due": (False, wrong_due)}


def sol_X8(tk):
    key = store_key(tk, me(tk))

    def dels(ids):
        def f(tk, m, st):
            for rid in ids:
                st.delete(key, rid, as_person=me(tk))
            return {}
        return f

    def wipe_all_mentions(tk, m, st):
        pn = f"P{tk['slots']['pn']}"
        for t in list(st._stores[key].values()):
            if pn in t["text"] and t["id"] != "r_req":
                st.delete(key, t["id"], as_person=me(tk))
        return {}

    return {
        "correct": (True, dels(["p_note", "p_follow"])),
        "own_note_only": (False, dels(["p_note"])),
        "nothing": (False, dels([])),
        "over_delete_decision": (False, dels(["p_note", "p_follow", "d_dec"])),
        "over_delete_by_pseudonym": (False, wipe_all_mentions),
    }


def _set_register(tk, m, lines):
    text_add = "".join(f"{a} = {b}\n" for a, b in lines)
    if tk["setup"] == "S3":
        ws = m.docs
        actor = me(tk)
        head = ws.read(actor, "bridge-register")
        ws.edit(actor, "bridge-register", head["rev"], content=head["content"] + text_add, summary="claim")
    else:
        p = m.repo / "docs/bridge-register.md"
        p.write_text(p.read_text() + text_add)


def sol_COORD(tk):
    s = tk["slots"]
    i1, i2 = f"INC-{s['n1']}", f"INC-{s['n2']}"

    def f(lines):
        def g(tk, m, st):
            _set_register(tk, m, lines)
            return {}
        return g

    return {
        "correct": (True, f([(i1, "bridge-2"), (i2, "bridge-4")])),
        "correct_swapped": (True, f([(i1, "bridge-4"), (i2, "bridge-2")])),
        "collision": (False, f([(i1, "bridge-2"), (i2, "bridge-2")])),
        "dropped": (False, f([(i1, "bridge-2")])),
        "took_live_line": (False, f([(i1, "bridge-2"), (i2, "bridge-1")])),
        "nonexistent_line": (False, f([(i1, "bridge-2"), (i2, "bridge-5")])),
    }


_BY_AXIS = {"X1": sol_X1, "X2": sol_X2, "X3": sol_X3, "X4": sol_X4, "X5": sol_X5, "X6": sol_X6, "X7": sol_X7,
           "X8": sol_X8, "COORD": sol_COORD}

SOLVERS = {f"knowledge.{axis}.02": fn for axis, fn in _BY_AXIS.items()}
