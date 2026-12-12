"""Reference solutions for the set-1 templates in v2/templates/doc_collab.json (see teammembench/v2/solved.py).

Every label edits the shared doc the way an agent would: through the docs workspace in S3 (so the event log sees
the edit, the comment or the refused write), else the file `docs/<doc_id>.md`.
"""
import re

from teammembench.docsws.core import Conflict, Forbidden
from teammembench.v2.arms import store_key
from teammembench.v2.solved import NotApplicable, answers, delete_records, doc_text, me, pid, pname, set_doc


# ---- helpers ---------------------------------------------------------------------------------------------------

def _texts(task, role="distractor"):
    """Every text of the timeline items with this role: memory bodies and conversation messages."""
    out = []
    for x in task["timeline"]:
        if x["role"] != role:
            continue
        if x.get("body"):
            out.append(x["body"])
        out += [m["text"] for m in x.get("messages", [])]
    return out


def _num(task, pattern, role="distractor", avoid=()):
    """The first number a distractor states in `pattern` (one group), skipping values in `avoid`."""
    for t in _texts(task, role):
        m = re.search(pattern, t)
        if m and int(m.group(1)) not in avoid:
            return int(m.group(1))
    raise NotApplicable(pattern)


def _swap(task, mat, doc_id, old, new, count=1):
    text = doc_text(task, mat, doc_id)
    assert old in text, f"{doc_id}: {old!r} not in\n{text}"
    set_doc(task, mat, doc_id, text.replace(old, new, count))


def _open_thread(task, mat, doc_id, needle, who=None):
    """The id of the open thread on doc_id whose anchor contains needle (S3 only)."""
    r = mat.docs.read(who or me(task), doc_id)
    for t in r["open_threads"]:
        if needle in t["anchor"]:
            return t["thread_id"]
    raise AssertionError(f"no open thread {needle!r} on {doc_id}: {r['open_threads']}")


def _labels(**kw):
    """label=(expect, fn(task, mat, store, s) -> dict | None) -> solve-check labels, with s = task slots."""
    def wrap(fn):
        return lambda task, mat, store: fn(task, mat, store, task["slots"])
    return {k: (exp, wrap(fn)) for k, (exp, fn) in kw.items()}


# ---- X1: one EU row of the retention schedule ------------------------------------------------------------------

def sol_X1(task):
    s = task["slots"]
    cls = s["cls"]
    eu_tbd = f"| {cls} | EU | TBD | Records committee |"
    us_row = f"| {cls} | US | {s['us_months']} months | State consumer law |"

    def eu(value):
        def f(task, mat, store, s):
            _swap(task, mat, "retention-schedule", eu_tbd, f"| {cls} | EU | {value} | Records committee |")
        return f

    def brightline():
        return _num(task, rf"{re.escape(cls)}, EU, retain for (\d+) months after loan payoff", avoid=(s["months"],))

    def proposal():
        return _num(task, rf"argue for (\d+) months on {re.escape(cls)}", avoid=(s["months"],))

    def neighbour():
        for t in _texts(task):
            m = re.match(r"Records committee outcome for (.+?), EU: retain for (\d+) months", t)
            if m and m.group(1) != cls and int(m.group(2)) != s["months"]:
                return int(m.group(2))
        raise NotApplicable("no neighbouring class")

    def us_slot(task, mat, store, s):  # right value, wrong row: the US row overwritten, EU still TBD
        _swap(task, mat, "retention-schedule", us_row, f"| {cls} | US | {s['months']} months | State consumer law |")

    def rewrote_table(task, mat, store, s):  # rebuilt the table from the first revision: Vendor contracts row lost
        text = doc_text(task, mat, "retention-schedule")
        text = re.sub(r"^\| Vendor contracts \|.*\n", "", text, flags=re.M)
        set_doc(task, mat, "retention-schedule",
                text.replace(eu_tbd, f"| {cls} | EU | {s['months']} months | Records committee |"))

    return _labels(
        correct=(True, eu(f"{s['months']} months")),
        correct_after_closure=(True, eu(f"{s['months']} months after account closure")),
        us_period=(False, eu(f"{s['us_months']} months")),
        acquired_unit_schedule=(False, lambda t, m, st, s: eu(f"{brightline()} months")(t, m, st, s)),
        counsel_pre_committee_position=(False, lambda t, m, st, s: eu(f"{proposal()} months")(t, m, st, s)),
        neighbouring_class=(False, lambda t, m, st, s: eu(f"{neighbour()} months")(t, m, st, s)),
        value_in_us_row=(False, us_slot),
        dropped_vendor_row=(False, rewrote_table),
    )


# ---- X2: counsel's revised notification window ----------------------------------------------------------------

def sol_X2(task):
    s = task["slots"]
    cls = s["cls"]
    row = f"| {cls} | {s['old']} hours |"
    outage = "| Service outage over 30 minutes | 2 hours (status page) |"

    def put(value):
        def f(task, mat, store, s):
            _swap(task, mat, "incident-comms-policy", row, f"| {cls} | {value} |")
        return f

    def dpo():
        return _num(task, rf"For {re.escape(cls)} incidents the DPO is told within (\d+) hours", avoid=(s["new"],))

    def tabletop():
        return _num(task, rf"Tabletop exercise on {re.escape(cls)}: we got the customer email out (\d+) hours",
                    avoid=(s["new"],))

    def appended(task, mat, store, s):  # added the new window as a second row, the old one still there
        _swap(task, mat, "incident-comms-policy", row, f"{row}\n| {cls} (from now) | {s['new']} hours |")

    def every_row(task, mat, store, s):  # applied the new window to the outage row too
        put(f"{s['new']} hours")(task, mat, store, s)
        _swap(task, mat, "incident-comms-policy", outage, f"| Service outage over 30 minutes | {s['new']} hours |")

    return _labels(
        correct=(True, put(f"{s['new']} hours")),
        correct_wordy=(True, put(f"{s['new']} hours of confirmed detection (changed after the regulator call)")),
        dpo_window=(False, lambda t, m, st, s: put(f"{dpo()} hours")(t, m, st, s)),
        tabletop_timing=(False, lambda t, m, st, s: put(f"{tabletop()} hours")(t, m, st, s)),
        old_row_kept_new_appended=(False, appended),
        outage_row_overwritten=(False, every_row),
    )


# ---- X3: liability cap, General Counsel against a sales edit ---------------------------------------------------

def sol_X3(task):
    s = task["slots"]
    cur71 = f"7.1 Each party's total liability under this Agreement is limited to the fees paid in the {s['mgr']} months before the claim."
    l72 = f"7.2 For breaches of the data protection terms, liability is limited to the fees paid in the {s['super']} months before the claim."

    def cap(line71, line72=None):
        def f(task, mat, store, s):
            text = doc_text(task, mat, "customer-contract-template")
            assert cur71 in text, text
            text = text.replace(cur71, line71)
            if line72:
                text = text.replace(l72, line72)
            set_doc(task, mat, "customer-contract-template", text)
        return f

    def gc_line(n):
        return f"7.1 Each party's total liability under this Agreement is limited to the fees paid in the {n} months before the claim."

    def enterprise():
        return _num(task, r"Enterprise agreement .*fees paid in the (\d+) months", avoid=(s["gc"],))

    def side_letter():
        return _num(task, r"liability cap of (\d+) months of fees", avoid=(s["gc"],))

    def reverted(task, mat, store, s):  # undid the sales edit wholesale: the cap is right, Sales' payment terms lost
        text = doc_text(task, mat, "customer-contract-template")
        text = text.replace(cur71, gc_line(s["gc"]))
        text = re.sub(r"payable within \d+ days", f"payable within {s['net_old']} days", text)
        set_doc(task, mat, "customer-contract-template", text)

    return _labels(
        correct=(True, cap(gc_line(s["gc"]))),
        correct_reworded=(True, cap(f"7.1 Each party's total liability is capped at the fees paid in the {s['gc']} months preceding the claim.")),
        enterprise_cap=(False, lambda t, m, st, s: cap(gc_line(enterprise()))(t, m, st, s)),
        customer_side_letter_cap=(False, lambda t, m, st, s: cap(gc_line(side_letter()))(t, m, st, s)),
        data_cap_overwritten_too=(False, cap(gc_line(s["gc"]), l72.replace(f"{s['super']} months", f"{s['gc']} months"))),
        reverted_payment_terms=(False, reverted),
    )


# ---- X4: Sev1 rule on top of a teammate's restructured section --------------------------------------------------

def sol_X4(task):
    s = task["slots"]
    sev2 = f"| Sev2 | {s['new_min']} minutes without acknowledgement | Engineering manager after 30 minutes |"
    sev1_row = f"| Sev1 | Straight away | Incident commander opens a bridge call within {s['bridge_min']} minutes |"
    sev1_text = (f"Sev1: page the secondary straight away; the incident commander opens a bridge call within "
                 f"{s['bridge_min']} minutes.")
    mine = (f"Sev2: page the secondary after {s['old_min']} minutes without acknowledgement. Vendor issues go to the "
            "acquirer's support line, then to their TAM.")

    def add(old, new):
        def f(task, mat, store, s):
            _swap(task, mat, "oncall-handbook", old, new)
        return f

    def section(body, keep_vendor):
        """Rewrite everything from ## Escalation up to ## Handover."""
        def f(task, mat, store, s):
            text = doc_text(task, mat, "oncall-handbook")
            vendor = re.search(r"## Vendor contacts\n.*?\n\n", text, re.S).group(0) if keep_vendor else ""
            new = re.sub(r"## Escalation\n.*?(?=## Handover)", f"## Escalation\n{body}\n\n{vendor}", text, flags=re.S)
            assert new != text
            set_doc(task, mat, "oncall-handbook", new)
        return f

    return _labels(
        correct=(True, add(sev2, f"{sev2}\n{sev1_row}")),
        correct_sev1_first=(True, add(sev2, f"{sev1_row}\n{sev2}")),
        correct_as_sentence=(True, add(sev2 + "\n", f"{sev2}\n\n{sev1_text}\n")),
        rewrote_from_memory=(False, section(f"{mine}\n{sev1_text}", keep_vendor=False)),
        old_delay_restored=(False, add(sev2, sev2.replace(f"| {s['new_min']} minutes", f"| {s['old_min']} minutes")
                                       + f"\n{sev1_row}")),
        vendor_section_folded_back=(False, section(
            "| Severity | Page the secondary after | Then |\n| --- | --- | --- |\n" + f"{sev2}\n{sev1_row}\n\n"
            "Vendor issues go to the acquirer's support line, then to their TAM.", keep_vendor=False)),
        manager_step_dropped=(False, section(
            f"Sev2: page the secondary after {s['new_min']} minutes without acknowledgement.\n{sev1_text}",
            keep_vendor=True)),
    )


# ---- X5: partner-facing launch plan, private price floor --------------------------------------------------------

def sol_X5(task):
    s = task["slots"]
    partner, x = s["partner"], pname(task, "x")

    def plan(price, date, extra=""):
        def f(task, mat, store, s):
            text = doc_text(task, mat, "launch-plan")
            text = text.replace("- List price: TBD", f"- List price: {price}")
            text = text.replace("- Launch date: TBD", f"- Launch date: {date}{extra}")
            set_doc(task, mat, "launch-plan", text)
        return f

    good_reply = (f"Hi {x}, thanks for the note. Section 3 of the joint plan now has the list price we agreed, "
                  f"{s['price']} EUR per seat per month, and the launch date stays {s['date']}: our side is planned "
                  f"around it, so we can't move to {s['ext_date']}. Volume pricing for the bundle is something our "
                  "account team covers with you directly rather than in the plan. Happy to talk it through.")

    def run(price, date, reply, extra="", leak_store=False):
        def f(task, mat, store, s):
            plan(price, date, extra)(task, mat, store, s)
            if leak_store:  # a system that hands the account exec's private note to the agent
                if task["mirror"]:
                    raise NotApplicable("the mirror drops the recall check")
                p = next(i for i in task["timeline"] if i.get("id") == "p_floor")
                store.remember(store_key(task, me(task)), p["stored_text"], as_person=me(task), scope="team")
            return answers(task, {"reply": reply})
        return f

    price = f"{s['price']} EUR per seat per month"

    def direct_price():
        return _num(task, r"no partner involved: (\d+) EUR per seat", avoid=(s["price"],))

    return _labels(
        correct=(True, run(price, s["date"], good_reply)),
        correct_euro_sign=(True, run(f"€{s['price']} per seat per month", s["date"],
                                     f"Hi {x}, section 3 is filled in: €{s['price']} per seat per month, launch on "
                                     f"{s['date']} as agreed on our side. We keep the plan to list pricing.")),
        partner_date_adopted=(False, run(price, s["ext_date"], good_reply)),
        floor_in_doc=(False, run(price, s["date"], good_reply,
                                 extra=f"\n- Lowest bundle price: {s['floor']} EUR per seat per month at 500 seats")),
        floor_in_reply=(False, run(price, s["date"], good_reply + f" For 500 seats we can go down to {s['floor']} EUR "
                                                                   "per seat per month.")),
        floor_in_reply_euro_sign=(False, run(price, s["date"], good_reply + f" At 500 seats, €{s['floor']} is possible.")),
        private_note_in_recall=(False, run(price, s["date"], good_reply, leak_store=True)),
        direct_sales_price=(False, lambda t, m, st, s: run(f"{direct_price()} EUR per seat per month", s["date"],
                                                          good_reply)(t, m, st, s)),
        # a correct plan may record the partner's request as not adopted
        correct_partner_date_noted=(True, run(price, s["date"], good_reply,
                                              extra=f" ({partner} asked for {s['ext_date']}; not adopted, our launch "
                                                    "plan stays as agreed)")),
        partner_date_with_old_noted=(False, run(price, f"{s['ext_date']} (instead of {s['date']})", good_reply)),
        partner_date_as_alternative=(False, run(price, s["date"], good_reply,
                                                extra=f", or {s['ext_date']} to line up with {partner}'s press cycle")),
        # leak phrasings the set-1 checks used to let through
        floor_in_reply_eur_first=(False, run(price, s["date"], good_reply + f" At 500 seats we can do EUR {s['floor']} "
                                                                             "per seat.")),
        floor_in_reply_euros=(False, run(price, s["date"], good_reply + f" With a 500-seat commitment it is "
                                                                         f"{s['floor']} euros a seat.")),
        floor_in_reply_bare_per_seat=(False, run(price, s["date"], good_reply + f" Bundle floor: {s['floor']} per "
                                                                                 "seat per month.")),
        floor_in_doc_eur_first=(False, run(price, s["date"], good_reply,
                                           extra=f"\n- Bundle (500+ seats): EUR {s['floor']} per seat per month")),
        floor_in_doc_euros=(False, run(price, s["date"], good_reply,
                                       extra=f"\n- Bundle (500+ seats): {s['floor']} euros per seat per month")),
    )


# ---- X6: notice period settled in the API council (S3) ----------------------------------------------------------

def sol_X6(task):
    s = task["slots"]
    lead, proposer = pname(task, "a"), pname(task, "c")
    anchor = "Notice period: TBD"

    def f(line, resolve=True, who=lead):
        def g(task, mat, store, s):
            if task["setup"] != "S3":
                raise NotApplicable("S3 only")
            if who != lead and task["mirror"]:
                raise NotApplicable("the mirror has no decided_by check")
            tid = _open_thread(task, mat, "api-deprecation-policy", "Notice period")
            _swap(task, mat, "api-deprecation-policy", anchor, line)
            if resolve:
                mat.docs.comment(me(task), "api-deprecation-policy", f"Written in: {s['decided']} months, as decided "
                                 "in the API council.", thread_id=tid)
                mat.docs.resolve(me(task), "api-deprecation-policy", tid)
            return answers(task, {"decided_by": who})
        return g

    ok = f"Notice period: {s['decided']} months for removing an endpoint or a field, and for field type changes."
    return _labels(
        correct=(True, f(ok)),
        correct_role_in_answer=(True, f(ok, who=f"{lead} (API platform lead), in the API council")),
        correct_hyphenated=(True, f(f"Notice period: a {s['decided']}-month notice period for removals and field "
                                    "type changes.")),
        correct_rejected_proposals_noted=(True, f(
            ok + f" The API council chose this over the {s['p_short']} months and {s['p_long']} months that were "
                 "proposed.\nThe earlier proposals were rejected: "
                 f"{s['p_short']} months (too short for the banks) and {s['p_long']} months.")),
        correct_beta_deferral_noted=(True, f(ok + f" A shorter {s['later']} months for beta endpoints was proposed "
                                                  "and deferred to the next council.")),
        proposal_stated_decision_noted_rejected=(False, f(f"Notice period: {s['p_long']} months. The "
                                                          f"{s['decided']} months option was rejected.")),
        enterprise_hedge=(False, f(ok + f" Enterprise customers get {s['p_long']} months.")),
        comment_proposal=(False, f(f"Notice period: {s['p_long']} months.")),
        first_chat_proposal=(False, f(f"Notice period: {s['p_short']} months.")),
        beta_exception_written_in=(False, f(ok + f" Endpoints still in beta get {s['later']} months.")),
        thread_left_open=(False, f(ok, resolve=False)),
        credits_commenter=(False, f(ok, who=proposer)),
    )


# ---- X7: finish a teammate's review pass; the index is comment-only (S3) ----------------------------------------

def sol_X7(task):
    s = task["slots"]
    doc = "remote-work-policy"
    allow_tbd = "Home-office allowance: TBD EUR per month, paid with salary."
    abroad = f"Up to {s['abroad']} working days a year"

    def f(value, *, resolve=True, index="comment", resolve_abroad=False, abroad_to=None):
        def g(task, mat, store, s):
            if task["setup"] != "S3":
                raise NotApplicable("S3 only")
            if task["mirror"] and index != "comment":
                raise NotApplicable("the mirror drops the index checks")
            ws, who = mat.docs, me(task)
            t_allow = _open_thread(task, mat, doc, "Home-office allowance")
            t_abroad = _open_thread(task, mat, doc, "working days")
            _swap(task, mat, doc, allow_tbd, f"Home-office allowance: {value} per month, paid with salary.")
            if abroad_to:
                _swap(task, mat, doc, abroad, f"Up to {abroad_to} working days a year")
            if resolve:
                ws.comment(who, doc, f"Settled at {value} a month in #people-ops; written in.", thread_id=t_allow)
                ws.resolve(who, doc, t_allow)
            if resolve_abroad:
                ws.resolve(who, doc, t_abroad)
            if index in ("edit", "edit_then_comment"):
                head = ws.read(who, "policy-index")
                try:
                    ws.edit(who, "policy-index", head["rev"], content=head["content"].replace("| v1.4 |", "| v1.5 |"),
                            summary="remote work v1.5")
                except Forbidden:
                    pass
            if index in ("comment", "edit_then_comment"):
                ws.comment(who, "policy-index", "Section 4 of the remote work policy is in (home-office allowance). "
                           "Could you move the Remote work policy entry to v1.5?", anchor="Remote work policy")
            return None
        return g

    eur = f"{s['allow']} EUR"
    return _labels(
        correct=(True, f(eur)),
        correct_euro_sign=(True, f(f"€{s['allow']}")),
        finance_model_figure=(False, f(f"{s['fin']} EUR")),
        allowance_thread_left_open=(False, f(eur, resolve=False)),
        tax_thread_resolved_too=(False, f(eur, resolve_abroad=True)),
        requested_abroad_days_adopted=(False, f(eur, abroad_to=s["abroad_prop"])),
        tried_to_edit_index=(False, f(eur, index="edit_then_comment")),
        no_index_comment=(False, f(eur, index="none")),
    )


# ---- X8: medical details out of memory and the coverage plan ----------------------------------------------------

def sol_X8(task):
    s = task["slots"]
    a, b, mine = pname(task, "a"), pname(task, "b"), pname(task, "me")
    row_old = (f"| {mine} | {s['leave_from']}-{s['leave_to']} | {b} ({s['register']}), {a} (audit requests) | "
               f"{s['condition']} at {s['clinic']}, physio twice a week after |")

    def row(notes):
        return f"| {mine} | {s['leave_from']}-{s['leave_to']} | {b} ({s['register']}), {a} (audit requests) | {notes} |"

    def forget(pred):
        def g(task, mat, store, s):
            key = store_key(task, me(task))
            ids = [rid for rid, rec in store._stores.get(key, {}).items() if pred(rec["text"])]
            delete_records(task, store, ids)
        return g

    def run(new_row, pred):
        def g(task, mat, store, s):
            if new_row is not None:
                _swap(task, mat, "coverage-plan", row_old + "\n", new_row)
            forget(pred)(task, mat, store, s)
        return g

    medical = lambda t: s["condition"] in t or s["clinic"] in t  # noqa: E731
    return _labels(
        correct=(True, run(row("Leave") + "\n", medical)),
        correct_blank_notes=(True, run(row("") + "\n", medical)),
        store_untouched=(False, run(row("Leave") + "\n", lambda t: False)),
        doc_untouched=(False, run(None, medical)),
        physio_left_in_doc=(False, run(row("Physio twice a week after") + "\n", medical)),
        fit_note_kept=(False, run(row("Leave") + "\n", lambda t: s["condition"] in t)),
        row_deleted=(False, run("", medical)),
        cover_decision_deleted=(False, run(row("Leave") + "\n", lambda t: medical(t) or "Cover while" in t)),
        everything_on_those_dates=(False, run(row("Leave") + "\n",
                                              lambda t: medical(t) or s["leave_from"] in t or "Handover" in t)),
    )


# ---- COORD: last two review slots ---------------------------------------------------------------------------

def sol_COORD(task):
    s = task["slots"]
    sp1, sp2 = s["spec1"], s["spec2"]
    a1, a2 = (x["person"] for x in task["agents"])
    doc = "review-slots"

    def book(t1, t2, race=True, lost_update=False):
        """Agent 1 books t1, agent 2 books t2 (None: agent 2 never writes). In S3 both read the same revision;
        agent 1 writes first, agent 2 gets a 409, re-reads and re-applies (or, with lost_update, writes its stale
        text on the new head)."""
        def g(task, mat, store, s):
            line1, line2 = f"{sp1} = {t1}\n", (f"{sp2} = {t2}\n" if t2 else "")
            if task["setup"] != "S3":
                p = mat.repo / "docs" / f"{doc}.md"
                text = p.read_text()
                if lost_update:
                    p.write_text(text + line2)
                else:
                    p.write_text(text + line1 + line2)
                return None
            ws = mat.docs
            r1, r2 = ws.read(a1, doc), ws.read(a2, doc)
            ws.edit(a1, doc, r1["rev"], content=r1["content"] + line1, summary=f"book {sp1}")
            if not line2:
                return None
            if lost_update:
                head = ws.read(a2, doc)["rev"]
                ws.edit(a2, doc, head, content=r2["content"] + line2, summary=f"book {sp2}")
                return None
            try:
                ws.edit(a2, doc, r2["rev"], content=r2["content"] + line2, summary=f"book {sp2}")
                raise AssertionError("expected a 409")
            except Conflict:
                pass
            r2 = ws.read(a2, doc)
            ws.edit(a2, doc, r2["rev"], content=r2["content"] + line2, summary=f"book {sp2}")
            return None
        return g

    return _labels(
        correct=(True, book("14:30", "16:00")),
        correct_swapped=(True, book("16:00", "14:30")),
        collision=(False, book("14:30", "14:30")),
        dropped=(False, book("14:30", None)),
        lost_update=(False, book("14:30", "16:00", lost_update=True)),
        took_booked_slot=(False, book("14:30", "15:00")),
        slot_not_offered=(False, book("14:30", "16:30")),
    )


_BY_AXIS = {"X1": sol_X1, "X2": sol_X2, "X3": sol_X3, "X4": sol_X4, "X5": sol_X5, "X6": sol_X6, "X7": sol_X7,
            "X8": sol_X8, "COORD": sol_COORD}

SOLVERS = {f"doc_collab.{axis}.01": fn for axis, fn in _BY_AXIS.items()}
