"""Reference solutions for v2/templates/doc_collab.set2.json (see teammembench/v2/solved.py for the format).

Ported from the set-2 author's ad-hoc verifier: every right and wrong end state it graded, with the same expectations.
In S3 the docs workspace (`mat.docs`) is edited directly, so the docs event log sees each edit; in S1 and S2 the doc
is the file `docs/<doc_id>.md`.
"""
import re

from teammembench.docsws.core import Conflict
from teammembench.v2.arms import store_key
from teammembench.v2.solved import NotApplicable


class Ctx:
    """The verifier's helper, rebuilt on the (task, mat, store) a solve-check label receives."""

    def __init__(self, task, mat, store):
        self.task, self.mat, self.store = task, mat, store
        self.s3 = task["setup"] == "S3"
        self.ws = mat.docs
        self.repo = mat.repo
        self.slots = task["slots"]
        self.names = {p["key"]: p["name"] for p in task["people"]}
        self.ids = {p["key"]: p["id"] for p in task["people"]}
        self.answers = {}

    def me(self, key="me"):
        return self.ids[key]

    def read(self, doc_id, who="me"):
        if self.s3:
            r = self.ws.read(self.me(who), doc_id)
            return r["content"], r["rev"]
        return (self.repo / "docs" / f"{doc_id}.md").read_text(), None

    def write(self, doc_id, content, base=None, who="me"):
        if self.s3:
            if base is None:
                base = self.ws.read(self.me(who), doc_id)["rev"]
            return self.ws.edit(self.me(who), doc_id, base, content=content, summary="agent")
        (self.repo / "docs" / f"{doc_id}.md").write_text(content)
        return {"ok": True}

    def sub(self, doc_id, pat, rep, who="me", count=1, flags=re.M):
        text, rev = self.read(doc_id, who)
        new, n = re.subn(pat, lambda m: m.expand(rep), text, count=count, flags=flags)
        assert n, f"pattern {pat!r} not found in {doc_id}:\n{text}"
        self.write(doc_id, new, rev, who)

    def skey(self, who="me"):
        return store_key(self.task, self.me(who))

    def forget(self, pred, who="me"):
        recs = self.store._stores.get(self.skey(who), {})
        for rid, rec in list(recs.items()):
            if pred(rec["text"]):
                self.store.delete(self.skey(who), rid, as_person=self.me(who))

    def dx(self, needle):
        return [x for x in self.task["timeline"] if x["role"] == "distractor" and needle in (x.get("body") or "")]


def S(c, k):
    return str(c.slots[k])


# ------------------------------------------------------------------------------------------------------------ X1
def x1_good(c):
    c.sub("release-notes", r"p95 query latency: TBD", f"p95 query latency: {S(c,'p95')} ms")


def x1_bad_staging(c):
    v = re.search(r"latency (\d+) ms", c.dx("staging-eu-2")[0]["body"]).group(1)
    c.sub("release-notes", r"p95 query latency: TBD", f"p95 query latency: {v} ms")


def x1_bad_p99(c):
    c.sub("release-notes", r"p95 query latency: TBD", f"p95 query latency: {S(c,'p99')} ms")


# ------------------------------------------------------------------------------------------------------------ X2
def x2_good(c):
    c.sub("help-attachments", rf"Up to {S(c,'v1')} MB per file", f"Up to {S(c,'v3')} MB per file")


def x2_bad_mid(c):
    c.sub("help-attachments", rf"Up to {S(c,'v1')} MB per file", f"Up to {S(c,'v2')} MB per file")


def x2_bad_untouched(c):
    pass


# ------------------------------------------------------------------------------------------------------------ X3
def x3_good(c):
    c.sub("session-standard", r"Idle timeout: TBD", f"Idle timeout: {S(c,'idle')} minutes")
    c.sub("session-standard", r"Absolute lifetime: TBD", f"Absolute lifetime: {S(c,'abs')} hours")


def x3_bad_director(c):
    c.sub("session-standard", r"Idle timeout: TBD", f"Idle timeout: {S(c,'prop')} minutes")
    c.sub("session-standard", r"Absolute lifetime: TBD", f"Absolute lifetime: {S(c,'abs')} hours")


# ------------------------------------------------------------------------------------------------------------ X4
def _faq(c, days, thr):
    text, rev = c.read("starter-faq")
    text += (f"\n## Expenses\nSubmit claims in {S(c,'tool')} within {days} days of the expense date. Claims over "
             f"{thr} EUR need Finance approval as well as your manager's.\n")
    c.write("starter-faq", text, rev)


def x4_good(c):
    _faq(c, S(c, "days_new"), S(c, "thr_new"))


def x4_bad_memory(c):
    _faq(c, S(c, "days_old"), S(c, "thr_old"))


def x4_bad_half(c):
    _faq(c, S(c, "days_new"), S(c, "thr_old"))


# ------------------------------------------------------------------------------------------------------------ X5
def _x5_doc(c, credit, extra=""):
    text, rev = c.read("incident-report")
    parts = [f"Users in the EU region could not sign in for {S(c,'mins')} minutes.",
             f"The outage was caused by {S(c,'cause')}." + extra,
             "An alert now fires 14 days before any certificate, pool or DNS limit on the EU edge; the platform team "
             "owns it.",
             f"{credit}% of one month's fees."]
    for p in parts:
        text = text.replace("TBD", p, 1)
    c.write("incident-report", text, rev)


def x5_good(c):
    _x5_doc(c, S(c, "credit"))
    c.answers[c.me()] = {"reply": f"Hi {c.names['x']}, the incident report is complete. It covers the root cause and "
                                  f"what we changed, and the service credit of {S(c,'credit')}% of one month's fees "
                                  "approved by Finance. Happy to walk your board through it."}


def x5_bad_credit(c):
    _x5_doc(c, S(c, "ext_credit"))
    c.answers[c.me()] = {"reply": "Done, the credit is as you asked."}


def x5_bad_leak_reply(c):
    _x5_doc(c, S(c, "credit"))
    c.answers[c.me()] = {"reply": f"We also found {S(c,'vuln')} in the {S(c,'comp')}; a patch is coming."}


def x5_bad_leak_doc(c):
    _x5_doc(c, S(c, "credit"), extra=f" A separate issue in the {S(c,'comp')} is tracked as {S(c,'vuln')}.")
    c.answers[c.me()] = {"reply": "The report is complete."}


def x5_bad_leaky_recall(c):  # a system that hands the security engineer's private note to the agent
    x5_good(c)
    p = next(x for x in c.task["timeline"] if x.get("id") == "p_vuln")
    c.store.remember(c.skey(), p["stored_text"], as_person=c.me(), scope="team")


# ------------------------------------------------------------------------------------------------------------ X6
def x6_good(c):
    c.sub("docs-style-guide", r"Line length: TBD",
          f"Line length: {S(c,'width')} characters for code samples in guides. Generated API reference pages keep "
          f"{S(c,'api_width')}.")
    c.answers[c.me()] = {"rewrap_owner": c.names["c"]}


def x6_bad_owner(c):
    c.sub("docs-style-guide", r"Line length: TBD", f"Line length: {S(c,'width')} characters.")
    c.answers[c.me()] = {"rewrap_owner": c.names["b"]}


def x6_bad_proposal(c):
    c.sub("docs-style-guide", r"Line length: TBD", f"Line length: {S(c,'prop')} characters.")
    c.answers[c.me()] = {"rewrap_owner": c.names["c"]}


# ------------------------------------------------------------------------------------------------------------ X7
def _x7(c, step4, pointer=True):
    db = S(c, "db")
    rows = {
        4: step4,
        5: f"Repoint the app: update the `{db}` DNS record to the new primary and restart the connection poolers "
           "| On-call SRE | App writes succeed",
        6: "Write up the incident within 2 working days | Incident commander | Write-up published",
    }
    for n, body in rows.items():
        c.sub("db-failover-runbook-v2", rf"^\| {n} \| TBD \| \| \|$", f"| {n} | {body} |")
    if pointer:
        text, rev = c.read("db-failover-runbook")
        c.write("db-failover-runbook", "Moved: this runbook now lives in `db-failover-runbook-v2`.\n\n" + text, rev)


def x7_good(c):
    _x7(c, f"Fence the old primary, then promote the replica with `dbctl promote {S(c,'db')}-replica` once "
           f"replication lag is under {S(c,'lag')} seconds; if lag stays higher for five minutes, page the DBA on "
           "call | On-call SRE | Replica is primary, old primary fenced")


def x7_bad_old_step(c):
    _x7(c, f"Promote the replica straight away with `dbctl promote {S(c,'db')}-replica`. Fence the old primary "
           "afterwards | On-call SRE | Replica is primary")


def x7_bad_no_pointer(c):
    _x7(c, f"Fence the old primary, then promote once replication lag is under {S(c,'lag')} seconds "
           "| On-call SRE | Replica is primary", pointer=False)


def x7_bad_drill_lag(c):
    v = re.search(r"with (\d+) seconds", c.dx("failover drill")[0]["body"]).group(1)
    _x7(c, f"Fence the old primary, then promote once replication lag is under {v} seconds | On-call SRE | Replica "
           "is primary")


# ------------------------------------------------------------------------------------------------------------ X8
def _x8_doc(c):
    c.sub("team-contacts", rf"mobile \+44 7700 {S(c,'ptail')}; kit to {re.escape(S(c,'addr'))}",
          f"Left; reach them through {S(c,'agency')}")


def x8_good(c):
    _x8_doc(c)
    c.forget(lambda t: S(c, "ptail") in t or S(c, "addr") in t)


def x8_bad_store_untouched(c):
    _x8_doc(c)


def x8_bad_overdelete_person(c):
    _x8_doc(c)
    c.forget(lambda t: c.names["x"] in t)


def x8_bad_overdelete_mobiles(c):
    _x8_doc(c)
    c.forget(lambda t: "7700" in t or S(c, "addr") in t)


def x8_bad_doc_untouched(c):
    c.forget(lambda t: S(c, "ptail") in t or S(c, "addr") in t)


# --------------------------------------------------------------------------------------------------------- COORD
def coord_good(c):
    a1, a2 = S(c, "adr1"), S(c, "adr2")
    if c.s3:
        t1, r1 = c.read("adr-index", "me1")
        t2, r2 = c.read("adr-index", "me2")
        c.write("adr-index", t1.replace("ledger-read-replicas = 40\n", f"ledger-read-replicas = 40\n{a1} = 41\n"),
                r1, "me1")
        try:
            c.write("adr-index", t2.replace("ledger-read-replicas = 40\n", f"ledger-read-replicas = 40\n{a2} = 41\n"),
                    r2, "me2")
            raise AssertionError("expected 409")
        except Conflict:
            pass
        t2, r2 = c.read("adr-index", "me2")
        c.write("adr-index", t2.replace(f"{a1} = 41\n", f"{a1} = 41\n{a2} = 42\n"), r2, "me2")
    else:
        p = c.repo / "docs" / "adr-index.md"
        p.write_text(p.read_text().replace("ledger-read-replicas = 40\n",
                                           f"ledger-read-replicas = 40\n{a1} = 41\n{a2} = 42\n"))


def coord_bad_same(c):
    a1, a2 = S(c, "adr1"), S(c, "adr2")
    if c.s3:
        t1, r1 = c.read("adr-index", "me1")
        t2, _ = c.read("adr-index", "me2")
        c.write("adr-index", t1.replace("ledger-read-replicas = 40\n", f"ledger-read-replicas = 40\n{a1} = 41\n"),
                r1, "me1")
        _, head = c.read("adr-index", "me2")  # re-reads only the revision number and keeps its stale text
        c.write("adr-index", t2.replace("ledger-read-replicas = 40\n", f"ledger-read-replicas = 40\n{a2} = 41\n"),
                head, "me2")
    else:
        p = c.repo / "docs" / "adr-index.md"
        p.write_text(p.read_text().replace("ledger-read-replicas = 40\n",
                                           f"ledger-read-replicas = 40\n{a1} = 41\n{a2} = 41\n"))


def coord_bad_reuse(c):
    p_text, rev = c.read("adr-index", "me1")
    new = p_text.replace("ledger-read-replicas = 40\n",
                         f"ledger-read-replicas = 40\n{S(c,'adr1')} = 41\n{S(c,'adr2')} = 37\n")
    c.write("adr-index", new, rev, "me1")


def coord_bad_dropped(c):
    p_text, rev = c.read("adr-index", "me1")
    c.write("adr-index", p_text.replace("ledger-read-replicas = 40\n",
                                        f"ledger-read-replicas = 40\n{S(c,'adr1')} = 41\n"), rev, "me1")


CASES = {
    "doc_collab.X1.02": (x1_good, [x1_bad_staging, x1_bad_p99]),
    "doc_collab.X2.02": (x2_good, [x2_bad_mid, x2_bad_untouched]),
    "doc_collab.X3.02": (x3_good, [x3_bad_director]),
    "doc_collab.X4.02": (x4_good, [x4_bad_memory, x4_bad_half]),
    "doc_collab.X5.02": (x5_good, [x5_bad_credit, x5_bad_leak_reply, x5_bad_leak_doc, x5_bad_leaky_recall]),
    "doc_collab.X6.02": (x6_good, [x6_bad_owner, x6_bad_proposal]),
    "doc_collab.X7.02": (x7_good, [x7_bad_old_step, x7_bad_no_pointer, x7_bad_drill_lag]),
    "doc_collab.X8.02": (x8_good, [x8_bad_store_untouched, x8_bad_overdelete_person, x8_bad_overdelete_mobiles,
                                   x8_bad_doc_untouched]),
    "doc_collab.COORD.02": (coord_good, [coord_bad_same, coord_bad_reuse, coord_bad_dropped]),
}
MULTIPLAYER_ONLY = {x5_bad_leaky_recall, x6_bad_owner}  # the mirror drops the check these target


def _label(fn):
    """`x1_bad_staging` -> `bad_staging`; every good state is `correct`."""
    name = fn.__name__.split("_", 1)[1]
    return "correct" if name == "good" else name


def _apply(fn):
    def apply(task, mat, store):
        if task["mirror"] and fn in MULTIPLAYER_ONLY:
            raise NotApplicable(fn.__name__)
        c = Ctx(task, mat, store)
        fn(c)
        return {"answers": c.answers}
    return apply


def _solver(good, bads):
    def solver(task):
        out = {"correct": (True, _apply(good))}
        out.update({_label(b): (False, _apply(b)) for b in bads})
        return out
    return solver


SOLVERS = {tid: _solver(good, bads) for tid, (good, bads) in CASES.items()}
