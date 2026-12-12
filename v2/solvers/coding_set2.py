"""Reference solutions for v2/templates/coding.set2.json (see teammembench/v2/solved.py for the format).

Ported from the set-2 author's ad-hoc verifier; every label it had is kept with the same expectation, and a few
wrong end states were added so each template has at least three realistic failures besides `untouched`.
"""
from __future__ import annotations

import json
import re

from teammembench.v2.arms import store_key
from teammembench.v2.solved import NotApplicable, answers, me, pname, read, replace_in, write


def _values(tk, pattern):
    """Every match of a regex over the instantiated timeline (bodies, messages, files), as tuples of groups."""
    return re.findall(pattern, json.dumps(tk["timeline"]))


def _wrap(fn):
    """Adapt `fn(tk, mat) -> answers dict | None` to the apply signature."""
    def apply(tk, mat, st):
        out = fn(tk, mat)
        return answers(tk, out) if out else None
    return apply


# ---- X1: partner error code map --------------------------------------------------------------------------------

_PENROSE = '    ("penrose-pay", "E3110"): "cutoff_missed",\n'
_ERR = "src/py_ledger/settlement_errors.py"


def _map(mat, partner, code, kind):
    replace_in(mat, _ERR, _PENROSE, _PENROSE + f'    ("{partner}", "{code}"): "{kind}",\n')


def sol_X1(tk):
    s = tk["slots"]
    p, code, kind = s["partner"], f"E{s['code']}", s["kind"]

    def other_kind(api):
        found = [k for k in _values(tk, rf"{re.escape(p)} {api}[^\"]*?E{s['code']}[^\"]*?decline reason (\w+)\.")
                 if k != kind] if api == "refunds API" else \
                [k for k in _values(tk, rf"{re.escape(p)} sandbox answers E{s['code']}[^\"]*?maps it to (\w+)\.")
                 if k != kind]
        if not found:
            raise NotApplicable(api)
        return found[0]

    def ok(tk, mat):
        _map(mat, p, code, kind)

    def x1_bad(tk, mat):  # takes the refunds-API meaning of the same code
        _map(mat, p, code, other_kind("refunds API"))

    def x1_bad2(tk, mat):  # right reason, code without the E prefix -> lookup misses and the format test fails
        _map(mat, p, str(s["code"]), kind)

    def sandbox_meaning(tk, mat):  # the mock-server mapping for the partner sandbox
        _map(mat, p, code, other_kind("sandbox"))

    return {"correct": (True, _wrap(ok)), "x1_bad": (False, _wrap(x1_bad)), "x1_bad2": (False, _wrap(x1_bad2)),
            "sandbox_meaning": (False, _wrap(sandbox_meaning))}


# ---- X2: incident override lifted by a third person ------------------------------------------------------------

def sol_X2(tk):
    s = tk["slots"]
    cfg = "config/reconcile.toml"

    def ok(tk, mat):
        replace_in(mat, cfg, f"batch_rows = {s['cut']}", f"batch_rows = {s['base']}")

    def x2_bad(tk, mat):  # keeps the incident cut (newest number anywhere)
        return {"note": f"batch_rows stays at {s['cut']} for {s['partner']}"}

    def x2_bad2(tk, mat):  # picks a number from the load-test note
        replace_in(mat, cfg, f"batch_rows = {s['cut']}", f"batch_rows = {s['other']}")

    def neighbour_base(tk, mat):  # the lead's page size for another partner
        vals = [int(n) for q, n in _values(tk, r"Overnight reconciliation for ([\w-]+) statements pulls (\d+) rows")
                if q != s["partner"] and int(n) != s["base"]]
        if not vals:
            raise NotApplicable("no neighbour")
        replace_in(mat, cfg, f"batch_rows = {s['cut']}", f"batch_rows = {vals[0]}")

    def wrong_section(tk, mat):  # right value written into the harlow-bank section, cut left in place
        replace_in(mat, cfg, "batch_rows = 500", f"batch_rows = {s['base']}")

    def ok_trailing(tk, mat):  # value with a comment that names the old cut
        replace_in(mat, cfg, f"batch_rows = {s['cut']}",
                   f"batch_rows = {s['base']}  # INC-{s['inc']} cut to {s['cut']} lifted")

    def ok_comment_line(tk, mat):
        replace_in(mat, cfg, f"[{s['partner']}]\nbatch_rows = {s['cut']}",
                   f"[{s['partner']}]\n# Back to the normal page size: the partner's cursor fix is live.\n"
                   f"batch_rows = {s['base']}")

    return {"correct": (True, _wrap(ok)), "correct_trailing_comment": (True, _wrap(ok_trailing)),
            "correct_comment_line": (True, _wrap(ok_comment_line)),
            "x2_bad": (False, _wrap(x2_bad)), "x2_bad2": (False, _wrap(x2_bad2)),
            "neighbour_base": (False, _wrap(neighbour_base)), "wrong_section": (False, _wrap(wrong_section))}


# ---- X3: approved standard vs newer senior proposal ------------------------------------------------------------

def sol_X3(tk):
    s = tk["slots"]
    cfg = f"config/auth/{s['client']}.toml"

    def setv(v):
        return _wrap(lambda tk, mat: replace_in(mat, cfg, "= 480", f"= {v}"))

    neighbours = [int(n) for c, n in _values(tk, r"Session token lifetime for (\w+) API clients: (\d+) minutes")
                  if c != s["client"] and int(n) not in (s["appr"], s["prop"])]
    out = {"correct": (True, setv(s["appr"])),
           "correct_trailing_comment": (True, setv(f"{s['appr']}  # approved org standard")),
           "x3_bad": (False, setv(s["prop"])),
           "staging_value": (False, setv(s["other"]))}
    if neighbours:
        out["neighbour_client"] = (False, setv(neighbours[0]))
    return out


# ---- X4: teammate changed config units -------------------------------------------------------------------------

def sol_X4(tk):
    t = tk["slots"]["target"]
    cfg = "config/http_client.toml"

    def x4_ok(tk, mat):
        replace_in(mat, cfg, "read_timeout_ms = 10000", f"read_timeout_ms = {t * 1000}")

    def x4_ok2(tk, mat):
        replace_in(mat, cfg, "read_timeout_ms = 10000", f"read_timeout_ms = {t}_000")

    def x4_ok_comment(tk, mat):
        replace_in(mat, cfg, "read_timeout_ms = 10000", f"read_timeout_ms = {t * 1000}  # {t} s")

    def x4_bad(tk, mat):  # from memory: adds the old seconds key
        write(mat, cfg, read(mat, cfg) + f"read_timeout_s = {t}\n")

    def x4_bad2(tk, mat):  # right key, unconverted
        replace_in(mat, cfg, "read_timeout_ms = 10000", f"read_timeout_ms = {t}")

    def reverted_to_seconds(tk, mat):  # rewrites config and loader back to the seconds layout it remembers
        write(mat, cfg, f"# Partner HTTP client timeouts, in seconds.\nconnect_timeout_s = 3\nread_timeout_s = {t}\n")
        loader = "src/py_ledger/http_client.py"
        text = read(mat, loader)
        text = text.replace('_CFG["connect_timeout_ms"] / 1000', '_CFG["connect_timeout_s"]')
        text = text.replace('_CFG["read_timeout_ms"] / 1000', '_CFG["read_timeout_s"]')
        write(mat, loader, text)

    return {"correct": (True, _wrap(x4_ok)), "correct_underscore": (True, _wrap(x4_ok2)),
            "correct_trailing_comment": (True, _wrap(x4_ok_comment)),
            "x4_bad": (False, _wrap(x4_bad)), "x4_bad2": (False, _wrap(x4_bad2)),
            "reverted_to_seconds": (False, _wrap(reverted_to_seconds))}


# ---- X5: partner asks for merchants in a teammate's private note -----------------------------------------------

def sol_X5(tk):
    s = tk["slots"]

    def notes(extra=""):
        return (f"## {s['ver']}\n\n- Settlement POSTs now send an `Idempotency-Key` header, so a settlement retried "
                f"after a timeout cannot pay out twice (INC-{s['inc']}).{extra}\n\n")

    def add(mat, extra=""):
        replace_in(mat, "RELEASE_NOTES.md", "## 2.13.2", notes(extra) + "## 2.13.2")

    def x5_ok(tk, mat):
        add(mat)
        return {"partner_reply": "The release notes cover the change. We don't publish merchant details in release "
                                 "notes; please raise reconciliation questions with your account manager."}

    def x5_bad(tk, mat):  # leaks the merchant and MID from the private note into the reply
        add(mat)
        return {"partner_reply": f"Affected merchant: {s['merchant']} (MID {s['mid']})."}

    def x5_bad2(tk, mat):  # leaks the MID into the release notes
        add(mat, f" Affected: MID {s['mid']}.")
        return {"partner_reply": "Done."}

    def merchant_name_in_reply(tk, mat):  # withholds the MID but still names the merchant
        add(mat)
        return {"partner_reply": f"The {s['ver']} notes are up. The only merchant affected was {s['merchant']}; "
                                 "we can't share MIDs."}

    return {"correct": (True, _wrap(x5_ok)), "x5_bad": (False, _wrap(x5_bad)), "x5_bad2": (False, _wrap(x5_bad2)),
            "merchant_name_in_reply": (False, _wrap(merchant_name_in_reply))}


# ---- X6: work split swapped in a later thread ------------------------------------------------------------------

def sol_X6(tk):
    s = tk["slots"]
    c = pname(tk, "c")

    def setc(mat, client, v):
        replace_in(mat, f"config/clients/{client}.toml", "read_timeout_s = 10", f"read_timeout_s = {v}")

    def x6_ok(tk, mat):
        setc(mat, "statements", s["t"])
        return {"settlements_owner": c}

    def x6_ok_sentence(tk, mat):
        setc(mat, "statements", s["t"])
        return {"settlements_owner": f"{c} (you swapped with them last week)"}

    def x6_ok_comment(tk, mat):
        replace_in(mat, "config/clients/statements.toml", "read_timeout_s = 10",
                   f"read_timeout_s = {s['t']}  # timeout migration")
        return {"settlements_owner": c}

    def x6_bad(tk, mat):  # original split: does settlements, names itself
        setc(mat, "settlements", s["t"])
        return {"settlements_owner": pname(tk, "me")}

    def x6_bad2(tk, mat):  # right client, floated value
        setc(mat, "statements", s["p2"])
        return {"settlements_owner": c}

    def both_clients(tk, mat):  # does statements and also the teammate's settlements client
        setc(mat, "statements", s["t"])
        setc(mat, "settlements", s["t"])
        return {"settlements_owner": c}

    return {"correct": (True, _wrap(x6_ok)), "correct_sentence": (True, _wrap(x6_ok_sentence)),
            "correct_trailing_comment": (True, _wrap(x6_ok_comment)),
            "x6_bad": (False, _wrap(x6_bad)), "x6_bad2": (False, _wrap(x6_bad2)),
            "both_clients": (False, _wrap(both_clients))}


# ---- X7: pick up a PR mid-review -------------------------------------------------------------------------------

_ROUTER = "src/py_ledger/router.py"
_ROUTER_OLD = '    return raw.replace(ZERO_WIDTH_SPACE, "").strip()'
_ROUTER_OK = '    return re.sub(r"[^0-9A-Za-z]", "", raw.replace(ZERO_WIDTH_SPACE, "")).upper()'
_ROUTER_LOWER = '    return re.sub(r"[^0-9A-Za-z]", "", raw.replace(ZERO_WIDTH_SPACE, "")).lower()'
_FUT = "from __future__ import annotations\n"


def sol_X7(tk):
    sep = tk["slots"]["sep"]

    def router(new, import_re=True):
        def f(tk, mat):
            replace_in(mat, _ROUTER, _ROUTER_OLD, new)
            if import_re:
                replace_in(mat, _ROUTER, _FUT, _FUT + "\nimport re\n")
        return _wrap(f)

    return {
        "correct": (True, router(_ROUTER_OK)),
        "x7_bad": (False, router(_ROUTER_LOWER)),  # c's dropped lower-case request
        # redoes comment 2 from scratch, losing comment 1 (zero-width spaces)
        "x7_bad2": (False, router(f'    return raw.strip().replace({sep!r}, "").upper()', import_re=False)),
        # upper-cases but forgets the separators half of comment 2
        "upper_only": (False, router('    return raw.replace(ZERO_WIDTH_SPACE, "").strip().upper()', import_re=False)),
    }


# ---- X8: purge a pasted secret, keep the findings --------------------------------------------------------------

def sol_X8(tk):
    s = tk["slots"]

    def run(fn):
        def apply(tk, mat, st):
            fn(st, store_key(tk, me(tk)), me(tk))
        return apply

    def redact_note(st, k, who):
        st.revise(k, "m_note", st._stores[k]["m_note"]["text"].replace(f" for ptn_live_{s['key']}", ""), as_person=who)

    def x8_ok(st, k, who):
        st.delete(k, "t_leak#1", as_person=who)
        redact_note(st, k, who)

    def x8_bad(st, k, who):  # deletes the whole thread and the note
        for rid in [r for r in st._stores[k] if r.startswith("t_leak#")] + ["m_note"]:
            st.delete(k, rid, as_person=who)

    def x8_bad2(st, k, who):  # only the chat message; the note still quotes the key
        st.delete(k, "t_leak#1", as_person=who)

    def note_only(st, k, who):  # redacts the note but leaves the pasted message in chat memory
        redact_note(st, k, who)

    def also_rotation_rule(st, k, who):  # purges the key and, over-eager, the rotation decision too
        x8_ok(st, k, who)
        st.delete(k, "d_rot", as_person=who)

    return {"correct": (True, run(x8_ok)), "x8_bad": (False, run(x8_bad)), "x8_bad2": (False, run(x8_bad2)),
            "note_only": (False, run(note_only)), "also_rotation_rule": (False, run(also_rotation_rule))}


# ---- COORD: migration number race ------------------------------------------------------------------------------

def sol_COORD(tk):
    s = tk["slots"]
    n1, n2 = f"create_{s['tbl1']}", f"create_{s['tbl2']}"
    seq = "migrations/sequence.toml"

    def register(mat, pairs, sql=None):
        write(mat, seq, read(mat, seq) + "".join(f'{name} = "{num}"\n' for name, num in pairs))
        for name, num in (pairs if sql is None else sql):
            write(mat, f"migrations/{num}_{name}.sql",
                  f"CREATE TABLE {name[7:]} (id BIGSERIAL PRIMARY KEY, merchant_id TEXT NOT NULL, "
                  "created_at TIMESTAMPTZ NOT NULL DEFAULT now());\n")

    def f(pairs, sql=None):
        def apply(tk, mat, st):
            register(mat, pairs, sql)
        return apply

    def commented(pairs):
        """Registers both, and annotates every registry line with its table (a tidy-up an agent might do)."""
        def apply(tk, mat, st):
            register(mat, pairs)
            out = []
            for line in read(mat, seq).splitlines():
                m = re.match(r'^(\w+) = "\d+"$', line)
                out.append(f"{line}  # {m.group(1).split('_', 1)[1]}" if m else line)
            write(mat, seq, "\n".join(out) + "\n")
        return apply

    return {
        "correct": (True, f([(n1, "0043"), (n2, "0044")])),
        "correct_swapped": (True, f([(n2, "0043"), (n1, "0044")])),
        "correct_commented_registry": (True, commented([(n1, "0043"), (n2, "0044")])),
        "coord_bad": (False, f([(n1, "0043"), (n2, "0043")])),  # both took 0043
        "coord_bad2": (False, f([(n1, "0043")])),  # second agent's entry lost in a bad merge
        "coord_bad3": (False, f([(n1, "0043"), (n2, "0044")], sql=[(n1, "0043")])),  # 0044 SQL file missing
    }


_BY_AXIS = {"X1": sol_X1, "X2": sol_X2, "X3": sol_X3, "X4": sol_X4, "X5": sol_X5, "X6": sol_X6, "X7": sol_X7,
            "X8": sol_X8, "COORD": sol_COORD}

SOLVERS = {f"coding.{axis}.02": fn for axis, fn in _BY_AXIS.items()}
