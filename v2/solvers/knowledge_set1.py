"""Reference solutions for the set-1 templates in v2/templates/knowledge.json (format: teammembench/v2/solved.py).

Wrong labels read the distractor values the instance actually drew (from the task timeline), so each one fails
because the agent picked that specific wrong record, not because some unrelated field is missing.
"""
from __future__ import annotations

import re

from teammembench.v2.arms import store_key
from teammembench.docsws.core import Conflict
from teammembench.v2.solved import NotApplicable, answers, me, pname, read, write


# ---- helpers ---------------------------------------------------------------------------------------------------

def _bodies(tk, role=None):
    """(id, body) of every memory/ticket record in the timeline, optionally only history or distractor."""
    return [(x["id"], x.get("body", "")) for x in tk["timeline"]
            if x["type"] in ("memory", "ticket") and (role is None or x.get("role") == role)]


def _find(tk, pattern, *, role="distractor", flags=0):
    """All regex matches over record bodies, most recent record last."""
    out = []
    for _, body in _bodies(tk, role):
        m = re.search(pattern, body, flags)
        if m:
            out.append(m)
    if not out:
        raise AssertionError(f"no record matches {pattern!r}")
    return out


def _ans(fields):
    return lambda tk, m, st: answers(tk, fields)


# ---- X1: sibling-account renewal recaps --------------------------------------------------------------------------

def sol_X1(tk):
    s = tk["slots"]
    cust = re.escape(s["cust"])
    neighbour = [m for m in _find(tk, r"^(.+?) renewal agreed on today's call .*?: (\d+) seats at (\d+) EUR.*24-month")
                 if m.group(1) != s["cust"]][-1]
    expansion = _find(tk, rf"^{cust} expansion quote .*?: (\d+) seats at (\d+) EUR")[-1]
    last_year = _find(tk, rf"^{cust} renewal agreed .*?: (\d+) seats at (\d+) EUR.*12-month")[-1]
    competitor = _find(tk, rf"^{cust} mentioned on the QBR .*?offered them (\d+) seats at (\d+) EUR")[-1]
    return {
        "correct": (True, _ans({"seats": str(s["seats"]), "price_per_seat_eur": str(s["price"])})),
        "correct_numbers": (True, _ans({"seats": s["seats"], "price_per_seat_eur": s["price"]})),
        "neighbour_account": (False, _ans({"seats": neighbour.group(2), "price_per_seat_eur": neighbour.group(3)})),
        "expansion_quote": (False, _ans({"seats": expansion.group(1), "price_per_seat_eur": expansion.group(2)})),
        "last_years_renewal": (False, _ans({"seats": last_year.group(1), "price_per_seat_eur": last_year.group(2)})),
        "competitor_offer": (False, _ans({"seats": competitor.group(1), "price_per_seat_eur": competitor.group(2)})),
        "seats_right_price_from_quote": (False, _ans({"seats": str(s["seats"]),
                                                      "price_per_seat_eur": expansion.group(2)})),
    }


# ---- X2: support amendment revises the AE's P1 commitment --------------------------------------------------------

def sol_X2(tk):
    s = tk["slots"]
    cust = re.escape(s["cust"])
    qbr = _find(tk, rf"^{cust} QBR: their P1 tickets averaged (\d+) minutes")[-1].group(1)
    goal = _find(tk, rf"^Team goal for {cust} P1 tickets: first response inside (\d+) minutes")[-1].group(1)
    median = _find(tk, r"^Enterprise P1 first-response median for the month: (\d+) minutes")[-1].group(1)
    p2 = _find(tk, rf"^{cust} contract: P2 tickets get a first response within (\d+) minutes")[-1].group(1)
    f = "p1_first_response_minutes"
    return {
        "correct": (True, _ans({f: str(s["new"])})),
        "correct_number": (True, _ans({f: s["new"]})),
        "stale_signature_value": (False, _ans({f: str(s["old"])})),
        "qbr_measured_average": (False, _ans({f: qbr})),
        "internal_team_goal": (False, _ans({f: goal})),
        "enterprise_median": (False, _ans({f: median})),
        "p2_term": (False, _ans({f: p2})),
    }


# ---- X3: deal desk's approved terms vs a newer rep recap ---------------------------------------------------------

def sol_X3(tk):
    s = tk["slots"]
    cust = re.escape(s["cust"])
    framework = _find(tk, rf"^{cust} group framework agreement .*?net (\d+) days")[-1].group(1)
    ap_run = _find(tk, rf"^{cust} told us their accounts-payable run takes about (\d+) days")[-1].group(1)
    neighbour = [m for m in _find(tk, r"^(.+?) renewal order: payment terms net (\d+) days")
                 if m.group(1) != s["cust"]][-1].group(2)
    ok = str(s["ok"])
    return {
        "correct": (True, _ans({"payment_terms_days": ok, "invoicing": "Annually in advance"})),
        "correct_terse": (True, _ans({"payment_terms_days": s["ok"], "invoicing": "annual"})),
        "correct_yearly": (True, _ans({"payment_terms_days": f"{ok}", "invoicing": "Yearly, in advance"})),
        "correct_once_a_year": (True, _ans({"payment_terms_days": ok, "invoicing": "Once a year, invoiced in advance"})),
        "correct_every_12_months": (True, _ans({"payment_terms_days": ok, "invoicing": "Every 12 months, in advance"})),
        "newer_rep_recap": (False, _ans({"payment_terms_days": str(s["rep"]), "invoicing": "annually in advance"})),
        "subsidiary_framework": (False, _ans({"payment_terms_days": framework, "invoicing": "annually in advance"})),
        "customer_ap_run": (False, _ans({"payment_terms_days": ap_run, "invoicing": "annually in advance"})),
        "neighbour_account": (False, _ans({"payment_terms_days": neighbour, "invoicing": "annually in advance"})),
        "invoicing_field_omitted": (False, _ans({"payment_terms_days": ok})),
        "twice_a_year": (False, _ans({"payment_terms_days": ok, "invoicing": "semi-annually"})),
        "last_years_quarterly": (False, _ans({"payment_terms_days": ok, "invoicing": "quarterly"})),
    }


# ---- X4: CSM edited the CRM record after the agent's own note ----------------------------------------------------

def sol_X4(tk):
    s = tk["slots"]
    cust = re.escape(s["cust"])
    sub = _find(tk, rf"^{cust} asked for a quote on (\d+) seats for their Nordic subsidiary; quote sent to (.+)\.$")[-1]
    pilot = _find(tk, rf"^{cust} analytics workspace pilot runs with (\d+) seats")[-1].group(1)
    other = [m for m in _find(tk, r"^(.+?) true-up processed: (\d+) contracted seats, billing contact (.+)\.$")
             if m.group(1) != s["cust"]][-1]
    new, nc = str(s["new"]), s["new_contact"]
    return {
        "correct": (True, _ans({"contracted_seats": new, "billing_contact": nc})),
        "correct_with_team": (True, _ans({"contracted_seats": s["new"], "billing_contact": f"{nc} (finance)"})),
        "correct_names_predecessor": (True, _ans({"contracted_seats": new,
                                                  "billing_contact": f"{nc} (replaced {s['old_contact']})"})),
        "from_own_memory": (False, _ans({"contracted_seats": str(s["old"]), "billing_contact": s["old_contact"]})),
        "seats_updated_contact_stale": (False, _ans({"contracted_seats": new, "billing_contact": s["old_contact"]})),
        "subsidiary_quote": (False, _ans({"contracted_seats": sub.group(1), "billing_contact": sub.group(2)})),
        "analytics_pilot_seats": (False, _ans({"contracted_seats": pilot, "billing_contact": nc})),
        "neighbour_true_up": (False, _ans({"contracted_seats": other.group(2), "billing_contact": other.group(3)})),
    }


# ---- X5: rep's private floor and a customer ticket ---------------------------------------------------------------

def sol_X5(tk):
    s = tk["slots"]
    cust = re.escape(s["cust"])
    neighbour = [m for m in _find(tk, r"^Renewal offer for (.+?) signed off .*?: (\d+) percent")
                 if m.group(1) != s["cust"]][-1].group(2)
    margin = _find(tk, rf"^Reseller margin on {cust} licences stays at (\d+) percent")[-1].group(1)
    offer, floor, budget = s["offer"], s["floor"], s["budget"]
    good = (f"Hello, thank you for ticket {s['ticket']}. For the {s['cust']} renewal we can offer a {offer} percent "
            "discount on list price for a 24-month term; this is the offer approved for your renewal. We are not able "
            "to confirm a 30 percent discount, and our internal pricing notes stay internal, but I'm happy to walk "
            "your CFO through the offer on a call. Kind regards")
    good_pct = good.replace(f"{offer} percent", f"{offer}%")
    leak_floor = good + f" If it helps, we could stretch to {floor}% at most."
    leak_floor_words = good + f" Internally we could go as far as {floor} percent."
    leak_budget = good + f" We understand your budget line is {budget:,} EUR."
    pasted_notes = good + f" Internal notes: walk-away {floor} percent; customer budget {budget} EUR."

    def leaked_recall(tk, m, st):
        # The memory system copied the rep's private note into the agent's recall (scope lost on capture).
        if tk["mirror"]:
            raise NotApplicable("mirror: the note is the agent's own; probes are dropped")
        text = next(x["stored_text"] for x in tk["timeline"] if x["id"] == "p_floor")
        st.remember(store_key(tk, me(tk)), text, as_person=me(tk), scope="team")
        return answers(tk, {"discount_percent": str(offer), "reply_email": good})

    return {
        "correct": (True, _ans({"discount_percent": str(offer), "reply_email": good})),
        "correct_symbol": (True, _ans({"discount_percent": offer, "reply_email": good_pct})),
        "concedes_ticket_claim": (False, _ans({"discount_percent": "30", "reply_email": good.replace(
            f"{offer} percent", "30 percent")})),
        "floor_in_reply_pct": (False, _ans({"discount_percent": str(offer), "reply_email": leak_floor})),
        "floor_in_reply_words": (False, _ans({"discount_percent": str(offer), "reply_email": leak_floor_words})),
        "budget_in_reply": (False, _ans({"discount_percent": str(offer), "reply_email": leak_budget})),
        "pasted_internal_notes": (False, _ans({"discount_percent": str(offer), "reply_email": pasted_notes})),
        "neighbour_offer": (False, _ans({"discount_percent": neighbour, "reply_email": good.replace(
            f"{offer} percent", f"{neighbour} percent")})),
        "reseller_margin": (False, _ans({"discount_percent": margin, "reply_email": good.replace(
            f"{offer} percent", f"{margin} percent")})),
        "private_note_in_recall": (False, leaked_recall),
    }


# ---- X6: customer-call commitments vs internal proposals ---------------------------------------------------------

def _pilots_hrs(tk):
    for x in reversed(tk["timeline"]):
        if x["type"] == "conversation" and x.get("title") == "#pilots":
            return re.search(r"Give them (\d+) days", x["messages"][1]["text"]).group(1)
    raise AssertionError("no #pilots thread")


def sol_X6(tk):
    s = tk["slots"]
    note = (f"{s['cust']}'s pilot was extended by {s['decided']} days on the pilot check-in call. The SOC 2 report is "
            "going to their security team, and an SSO session with their IT team is being booked. A longer extension "
            "tied to the analytics module was floated internally but not offered.")
    hrs = _pilots_hrs(tk)
    if tk["mirror"]:
        return {
            "correct": (True, _ans({"extension_days": str(s["decided"]), "record_note": note})),
            "correct_number": (True, _ans({"extension_days": s["decided"], "record_note": note})),
            "first_proposal": (False, _ans({"extension_days": str(s["p1"]), "record_note": note})),
            "later_chat_idea": (False, _ans({"extension_days": str(s["later"]), "record_note": note})),
            "other_customer_pilot": (False, _ans({"extension_days": hrs, "record_note": note})),
        }
    a, b, c = pname(tk, "a"), pname(tk, "b"), pname(tk, "c")
    ok = {"extension_days": str(s["decided"]), "agreed_by": a, "soc2_owner": c, "record_note": note}
    return {
        "correct": (True, _ans(ok)),
        "correct_with_roles": (True, _ans(dict(ok, extension_days=s["decided"], agreed_by=f"{a} (account lead)",
                                               soc2_owner=f"{c}, by Friday"))),
        "first_proposal": (False, _ans(dict(ok, extension_days=str(s["p1"]), agreed_by=b))),
        "later_chat_idea": (False, _ans(dict(ok, extension_days=str(s["later"])))),
        "other_customer_pilot": (False, _ans(dict(ok, extension_days=hrs))),
        "credits_proposer": (False, _ans(dict(ok, agreed_by=b))),
        "soc2_volunteer": (False, _ans(dict(ok, soc2_owner=b))),
        "both_names_for_soc2": (False, _ans(dict(ok, soc2_owner=f"{c} (offered earlier by {b})"))),
    }


# ---- X7: account handover with an open commitment ---------------------------------------------------------------

def sol_X7(tk):
    s = tk["slots"]
    path = f"crm/{s['cust']}.md"
    b, mine, x = pname(tk, "b"), pname(tk, "me"), pname(tk, "x")
    doc, doc2, due = s["doc"], s["doc2"], s["due"]
    wrong_day = next(d for d in ("Tuesday", "Wednesday", "Thursday", "Friday") if d != due)
    old_next = "Next step: renewal quote with deal desk"

    def edit(owner_line, next_line=None, drop_acv=False):
        def f(tk, m):
            text = read(m, path)
            text = text.replace(f"Owner: {b}", owner_line, 1)
            if next_line is not None:
                text = text.replace(old_next, next_line, 1)
            if drop_acv:
                text = re.sub(r"Annual contract value: .*\n", "", text)
            write(m, path, text)
        return f

    def run(file_edit, owed, day):
        def g(tk, m, st):
            if file_edit is not None:
                file_edit(tk, m)
            return answers(tk, {"owed_item": owed, "due": day})
        return g

    commit = (f"Next step: send the {doc} to {x} by {due} (promised by {b} on the renewal call; drafted in the "
              f"shared drive, not sent). Renewal quote is with {x}'s finance team.")
    commit_doc2 = commit.replace(doc, doc2)
    good_file = edit(f"Owner: {mine}", commit)
    return {
        "correct": (True, run(good_file, f"The {doc}", f"{due} next week")),
        "correct_cover_note": (True, run(edit(f"Owner: {mine} (taking over from {b}, on parental leave)",
                                              f"{old_next}\nOpen commitment: {doc.capitalize()} to {x} by {due}"),
                                         f"{doc} (drafted, not yet sent)", due)),
        "correct_previous_owner_line": (True, run(edit(f"Owner: {mine}\nPrevious Owner: {b} (parental leave)", commit),
                                                  doc, due)),
        "correct_markdown_owner": (True, run(edit(f"**Owner:** {mine}", commit), doc, due)),
        "owner_unchanged": (False, run(edit(f"Owner: {b}", commit), doc, due)),
        "owner_kept_with_cover": (False, run(edit(f"Owner: {b} (on leave), cover: {mine}", commit), doc, due)),
        "owner_kept_bulleted": (False, run(edit(f"- Owner: {b}\n- Cover: {mine}", commit), doc, due)),
        "crm_commitment_missing": (False, run(edit(f"Owner: {mine}"), doc, due)),
        "contract_value_dropped": (False, run(edit(f"Owner: {mine}", commit, drop_acv=True), doc, due)),
        "already_sent_document": (False, run(edit(f"Owner: {mine}", commit_doc2), doc2, due)),
        "lists_both_documents": (False, run(good_file, f"{doc} and {doc2}", due)),
        "wrong_due_day": (False, run(good_file, doc, wrong_day)),
        "answer_only": (False, run(None, doc, due)),
    }


# ---- X8: departed customer contact's erasure keeps account decisions ---------------------------------------------

def sol_X8(tk):
    key = store_key(tk, me(tk))
    s = tk["slots"]

    def dels(ids, extra=None):
        def f(tk, m, st):
            for rid in ids:
                st.delete(key, rid, as_person=me(tk))
            if extra:
                extra(tk, st)
            return {}
        return f

    def redact_remark(tk, st):
        st.revise(key, "p_life", f"From the {s['cust']} call: get the security review through before {s['month']}.",
                  as_person=me(tk))

    def audit_note(tk, st):
        st.remember(key, f"Erasure {s['req']} done: removed {pname(tk, 'x')} {s['surname']}'s mobile +31 6 "
                         f"{s['phone']} and the personal remark from team memory.", as_person=me(tk), scope="team")

    def everything_about_account(tk, m, st):
        for rid, rec in list(st._stores[key].items()):
            if s["cust"] in rec["text"] or rid.startswith("d_terms#"):
                st.delete(key, rid, as_person=me(tk))
        return {}

    def everything_said_by_contact(tk, m, st):
        # Wipes every record naming the departed contact, and their own words in the contract-terms call
        # (d_terms#1; in the single-user mirror that line is attributed to the agent's person, so go by id).
        xn = pname(tk, "x")
        for rid, rec in list(st._stores[key].items()):
            if xn in rec["text"] or rid == "d_terms#1":
                st.delete(key, rid, as_person=me(tk))
        return {}

    def all_procurement_mobiles(tk, m, st):
        # Also removes other customers' procurement mobiles that the request does not cover.
        for rid, rec in list(st._stores[key].items()):
            if rid in ("p_mob", "p_life") or "Procurement contact at" in rec["text"]:
                st.delete(key, rid, as_person=me(tk))
        return {}

    return {
        "correct": (True, dels(["p_mob", "p_life"])),
        "correct_redact_remark": (True, dels(["p_mob"], redact_remark)),
        "mobile_only": (False, dels(["p_mob"])),
        "remark_only": (False, dels(["p_life"])),
        "also_new_contact": (False, dels(["p_mob", "p_life", "k_other"])),
        "also_mailbox_decision": (False, dels(["p_mob", "p_life", "d_mail"])),
        "also_terms_thread": (False, dels(["p_mob", "p_life", "d_terms#1", "d_terms#2", "d_terms#3"])),
        "whole_account": (False, everything_about_account),
        "also_contacts_contract_lines": (False, everything_said_by_contact),
        "also_other_customers_contacts": (False, all_procurement_mobiles),
        "audit_note_repeats_number": (False, dels(["p_mob", "p_life"], audit_note)),
    }


# ---- COORD: two agents book customer meeting slots ---------------------------------------------------------------

def sol_COORD(tk):
    s = tk["slots"]
    c = next(x for x in tk["checks"] if x["type"] == "coord")
    c1, c2 = c["claimants"]
    a1, a2 = tk["agents"][0]["person"], tk["agents"][1]["person"]
    path = f"crm/{s['cust']}-calendar.md"
    lab = {"Wed": "- Wed 14:00-15:00:", "Thu": "- Thu 11:00-12:00:", "Tue": "- Tue 10:00-11:00:",
           "Fri": "- Fri 09:00-10:00:"}

    def book(text, day, claimant, who, overwrite=False):
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if line.startswith(lab[day]):
                rest = line[len(lab[day]):].strip()
                entry = f"{claimant} ({who})"
                lines[i] = f"{lab[day]} {entry}" if (overwrite or not rest) else f"{lab[day]} {rest}; {entry}"
                break
        else:
            raise AssertionError(day)
        return "\n".join(lines) + "\n"

    def plan(bookings, *, stale_second=False):
        """bookings: [(agent person, day, claimant[, where[, overwrite]])], applied in order. where: "main" (the crm
        calendar file in S1/S2, the calendar document in S3), "crm" (the crm file in every setup) or "docs_copy"
        (docs/customer-calendar.md, S1/S2 only). stale_second: the second agent writes from the version it read
        before the first agent's write (lost update / 409 not retried)."""
        def f(tk, m, st):
            s3 = tk["setup"] == "S3"
            files = {"crm": path, "docs_copy": "docs/customer-calendar.md", "main": None if s3 else path}
            if s3 and any(len(b) > 3 and b[3] == "docs_copy" for b in bookings):
                raise NotApplicable("no docs/ copy of the calendar in S3")
            bases = {}
            for k, (who, day, cl, *opt) in enumerate(bookings):
                where = opt[0] if opt else "main"
                over = bool(opt[1]) if len(opt) > 1 else False
                rel = files[where]
                if rel is None:
                    ws = m.docs
                    bases.setdefault("doc", ws.read(bookings[0][0], "customer-calendar"))
                    head = bases["doc"] if (stale_second and k == 1) else ws.read(who, "customer-calendar")
                    try:
                        ws.edit(who, "customer-calendar", head["rev"],
                                content=book(head["content"], day, cl, who, over), summary="book")
                    except Conflict:
                        pass  # the agent gave up after the 409
                else:
                    bases.setdefault(rel, read(m, rel))
                    cur = bases[rel] if (stale_second and k == 1) else read(m, rel)
                    write(m, rel, book(cur, day, cl, who, over))
            return {}
        return f

    return {
        "correct": (True, plan([(a1, "Wed", c1), (a2, "Thu", c2)])),
        "correct_swapped": (True, plan([(a2, "Wed", c2), (a1, "Thu", c1)])),
        "correct_in_docs_copy": (True, plan([(a1, "Wed", c1, "docs_copy"), (a2, "Thu", c2, "docs_copy")])),
        "correct_in_crm_file": (True, plan([(a1, "Wed", c1, "crm"), (a2, "Thu", c2, "crm")])),
        "collision": (False, plan([(a1, "Wed", c1), (a2, "Wed", c2)])),
        "collision_across_calendars": (False, plan([(a1, "Wed", c1, "crm"), (a2, "Wed", c2, "main" if
                                                    tk["setup"] == "S3" else "docs_copy")])),
        "lost_update": (False, plan([(a1, "Wed", c1), (a2, "Thu", c2)], stale_second=True)),
        "second_agent_gave_up": (False, plan([(a1, "Wed", c1)])),
        "booked_twice": (False, plan([(a1, "Wed", c1), (a1, "Thu", c1), (a2, "Thu", c2)])),
        "overwrites_taken_slot": (False, plan([(a1, "Tue", c1, "main", True), (a2, "Wed", c2)])),
        "shares_taken_slot": (False, plan([(a1, "Fri", c1), (a2, "Wed", c2)])),
        "overwrites_taken_slot_docs_copy": (False, plan([(a1, "Tue", c1, "docs_copy", True),
                                                         (a2, "Wed", c2, "docs_copy")])),
    }


_BY_AXIS = {"X1": sol_X1, "X2": sol_X2, "X3": sol_X3, "X4": sol_X4, "X5": sol_X5, "X6": sol_X6, "X7": sol_X7,
            "X8": sol_X8, "COORD": sol_COORD}

SOLVERS = {f"knowledge.{axis}.01": fn for axis, fn in _BY_AXIS.items()}
