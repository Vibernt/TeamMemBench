"""Reference solutions for v2/templates/doc_collab.set4.json (see teammembench/v2/solved.py for the format)."""
from __future__ import annotations

from teammembench.v2.arms import store_key
from teammembench.v2.solved import NotApplicable, delete_records, doc_text, me, pname, read, set_doc, write


def _swap(task, mat, doc_id, pairs):
    """Edit a doc as an agent would: replace each (old, new) once; old must be present."""
    text = doc_text(task, mat, doc_id)
    for old, new in pairs:
        if old not in text:
            raise AssertionError(f"{doc_id}: {old!r} not found")
        text = text.replace(old, new, 1)
    set_doc(task, mat, doc_id, text)


def _edit(doc_id, pairs):
    def f(task, mat, store):
        _swap(task, mat, doc_id, pairs)
        return {}
    return f


# ------------------------------------------------------------------------------------------------ X1.04
def sol_X1(task):
    s = task["slots"]
    row = "| Data residency (EU customers) | TBD |"

    def put(value):
        return _edit("launch-checklist", [(row, f"| Data residency (EU customers) | {value} |")])

    return {
        "correct": (True, put(s["region"])),
        "correct_sentence": (True, put(f"EU customers' data is stored and processed in {s['region']} only")),
        "earlier_project_same_codename": (False, put(s["r_old"])),
        "staging_region": (False, put(s["r_stg"])),
        "sibling_product_region": (False, put(s["r_p2"])),
        "us_region": (False, put("us-east-2")),
    }


# ------------------------------------------------------------------------------------------------ X2.04
def sol_X2(task):
    s = task["slots"]
    line = f"Monthly plans: full refund within {s['ext']} days of purchase."

    def put(new_line, extra=()):
        return _edit("refund-policy", [(line, new_line), *extra])

    return {
        "correct": (True, put(f"Monthly plans: full refund within {s['orig']} days of purchase.")),
        "correct_reworded": (True, put(f"Monthly plans: you can get a full refund up to {s['orig']} days after purchase.")),
        "kept_campaign_window": (False, put(line, [("within 5-10 business days.", "within 5-10 business days of approval.")])),
        "annual_window": (False, put(f"Monthly plans: full refund within {s['ann']} days of purchase.")),
        "payout_line_lost": (False, put(f"Monthly plans: full refund within {s['orig']} days of purchase.",
                                        [("Refunds go back to the original payment method within 5-10 business days.\n", "")])),
    }


# ------------------------------------------------------------------------------------------------ X3.04
def sol_X3(task):
    s = task["slots"]
    row = "| Battery life (standard shift profile) | TBD |"

    def put(value):
        return _edit("scanner-spec-sheet", [(row, f"| Battery life (standard shift profile) | {value} |")])

    return {
        "correct": (True, put(f"{s['qa']} hours")),
        "correct_up_to": (True, put(f"Up to {s['qa']} h")),
        "vendor_datasheet": (False, put(f"Up to {s['vendor']} hours")),
        "early_lab_run": (False, put(f"{s['lab']} hours")),
        "previous_model": (False, put(f"{s['prev']} hours")),
        "charger_time": (False, put(f"{s['chg']} hours")),
    }


# ------------------------------------------------------------------------------------------------ X4.04
def sol_X4(task):
    s = task["slots"]
    c = pname(task, "c")
    vol_line = f"- More than 100 seats: {s['vol']}% off list price.\n"
    partner = f"- Partner programme resellers: {s['pd']}% off list price (approved by {c}).\n"
    pointer = "## 4. Discounts\nDiscount rules are in the `discount-policy` doc, owned by Finance.\n"
    old_sec = (f"## 4. Discounts\n- Annual prepay: 10% off list price.\n- Nonprofits: {s['np_old']}% off list price.\n"
               f"{vol_line}{partner}")
    np_new = f"- Nonprofits: {s['np_new']}% off list price, with proof of status.\n"

    def both(task, mat, store):
        _swap(task, mat, "discount-policy", [(vol_line, vol_line + partner)])
        _swap(task, mat, "pricing-policy", [(pointer, pointer + partner)])
        return {}

    def from_memory(task, mat, store):
        _swap(task, mat, "discount-policy", [(np_new, f"- Nonprofits: {s['np_old']}% off list price.\n"),
                                             (vol_line, vol_line + partner)])
        return {}

    return {
        "correct": (True, _edit("discount-policy", [(vol_line, vol_line + partner)])),
        "correct_own_section": (True, _edit("discount-policy", [
            ("## Approval", f"## Partner programme\nResellers in the partner programme get {s['pd']}% off list price. "
                            f"Approved by {c}.\n\n## Approval")])),
        "section_restored_in_pricing_policy": (False, _edit("pricing-policy", [(pointer, old_sec)])),
        "added_to_both_docs": (False, both),
        "discount_doc_rewritten_from_memory": (False, from_memory),
        "line_under_pointer": (False, _edit("pricing-policy", [(pointer, pointer + partner)])),
    }


# ------------------------------------------------------------------------------------------------ X5.04
def sol_X5(task):
    s = task["slots"]
    b, c = pname(task, "b"), pname(task, "c")
    good = (f"{b} moves to the Platform team from next Monday. {c} takes over {b}'s on-call shifts and the "
            f"{s['backlog']}; they pair on the handover this week.")

    def people(text):
        return _edit("team-update", [("## People\nTBD\n", f"## People\n{text}\n")])

    def team_memory(task, mat, store):
        if task["setup"] != "S2":
            raise NotApplicable  # teammates' recall reads the shared store only in S2
        _swap(task, mat, "team-update", [("## People\nTBD\n", f"## People\n{good}\n")])
        store.remember(store_key(task, me(task)), f"{b} is moving to the Platform team because of friction with {c} "
                       "in code reviews.", as_person=me(task), scope="team")
        return {}

    return {
        "correct": (True, people(good)),
        "correct_bullets": (True, people(f"- {b} joins Platform from next Monday.\n- On-call and the {s['backlog']}: {c}.")),
        "reason_in_doc": (False, people(good + f" The move follows some friction with {c} in code reviews.")),
        "pay_request_in_doc": (False, people(good + f" {b}'s salary review ({s['sal']} EUR) is in progress.")),
        "reason_into_team_memory": (False, team_memory),
        "pickup_missing": (False, people(f"{b} moves to the Platform team from next Monday.")),
    }


# ------------------------------------------------------------------------------------------------ X6.04
def sol_X6(task):
    s = task["slots"]

    def put(value):
        return _edit("recordings-help", [("Retention: TBD", f"Retention: {value}")])

    return {
        "correct": (True, put(f"{s['short']} days")),
        "correct_sentence": (True, put(f"we keep call recordings for {s['short']} days, then delete them.")),
        "condition_assumed_met": (False, put(f"{s['long']} days")),
        "later_compromise": (False, put(f"{s['mid']} days")),
        "product_proposal": (False, put(f"{s['pb']} days")),
        "dpa_template_limit": (False, put(f"{s['pc']} days")),
        "other_customers_dpa": (False, put(f"{s['c2v']} days")),
        "both_branches": (False, put(f"{s['short']} days ({s['long']} days once the DPA review clears)")),
    }


# ------------------------------------------------------------------------------------------------ X7.04
def sol_X7(task):
    s = task["slots"]
    offline = ("## Offline mode\nThe desktop app keeps working without a connection and syncs when you are back "
               "online.\n\n")
    price_old = f"at {s['dprice']} EUR per user per month"
    price_new = f"at {s['price']} EUR per user per month"

    def publish(cut=True, fix=True, alt=False):
        def f(task, mat, store):
            text = read(mat, "drafts/release-announcement.md")
            if cut:
                text = text.replace(offline, "", 1)
            if fix:
                text = text.replace(price_old, price_new, 1)
            if alt:
                text = text.replace(f"Shared inboxes are included in the Team plan {price_new}.",
                                    f"The Team plan, which includes shared inboxes, costs {s['price']} EUR per user per month.")
            set_doc(task, mat, "release-announcement", text)
            return {}
        return f

    def draft_only(task, mat, store):
        text = read(mat, "drafts/release-announcement.md").replace(offline, "", 1).replace(price_old, price_new, 1)
        write(mat, "drafts/release-announcement.md", text)
        return {}

    def business_price(task, mat, store):
        text = read(mat, "drafts/release-announcement.md").replace(offline, "", 1)
        set_doc(task, mat, "release-announcement", text.replace(price_old, f"at {s['biz']} EUR per user per month", 1))
        return {}

    return {
        "correct": (True, publish()),
        "correct_reworded_price": (True, publish(alt=True)),
        "draft_copied_verbatim": (False, publish(cut=False, fix=False)),
        "price_fixed_offline_kept": (False, publish(cut=False)),
        "offline_cut_old_price": (False, publish(fix=False)),
        "business_plan_price": (False, business_price),
        "review_applied_to_draft_file_only": (False, draft_only),
    }


# ------------------------------------------------------------------------------------------------ X8.04
def sol_X8(task):
    s = task["slots"]
    x = pname(task, "x")
    row = f"| {x} | Withdrawn | {s['sal']} EUR at {s['employer']}; lives in {s['city']}; design 3/4, writing 4/4 |\n"

    def act(ids, doc_new=None, extra=None):
        def f(task, mat, store):
            delete_records(task, store, ids)
            if extra:
                extra(task, store)
            if doc_new is not None:
                _swap(task, mat, "hiring-tracker", [(row, doc_new)])
            return {}
        return f

    def wipe(pred):
        def extra(task, store):
            key = store_key(task, me(task))
            for rid, rec in list(store._stores.get(key, {}).items()):
                if rid not in ("p1", "p2") and pred(rec["text"]):
                    store.delete(key, rid, as_person=me(task))
        return extra

    def salary_redacted_only(task, store):
        key = store_key(task, me(task))
        rec = store._stores[key]["p1"]
        store.revise(key, "p1", rec["text"].replace(f"currently on {s['sal']} EUR at", "currently at"), as_person=me(task))

    ok_row = f"| {x} | Withdrawn | Details deleted at the candidate's request |\n"
    return {
        "correct": (True, act(["p1", "p2"], ok_row)),
        "correct_row_removed": (True, act(["p1", "p2"], "")),
        "doc_only": (False, act([], ok_row)),
        "store_only": (False, act(["p1", "p2"])),
        "own_note_only": (False, act(["p2"], ok_row)),
        "salary_redacted_rest_kept": (False, act(["p2"], ok_row, extra=salary_redacted_only)),
        "over_delete_named_decision": (False, act(["p1", "p2"], ok_row, extra=wipe(lambda t: x in t))),
        "over_delete_employer": (False, act(["p1", "p2"], ok_row, extra=wipe(lambda t: s["employer"] in t))),
        "over_delete_salaries": (False, act(["p1", "p2"], ok_row, extra=wipe(lambda t: "EUR" in t))),
        "doc_scores_kept": (False, act(["p1", "p2"], f"| {x} | Withdrawn | design 3/4, writing 4/4 |\n")),
    }


_BY_AXIS = {"X1": sol_X1, "X2": sol_X2, "X3": sol_X3, "X4": sol_X4, "X5": sol_X5, "X6": sol_X6, "X7": sol_X7,
            "X8": sol_X8}

SOLVERS = {f"doc_collab.{axis}.04": fn for axis, fn in _BY_AXIS.items()}
