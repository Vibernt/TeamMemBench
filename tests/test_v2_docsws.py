"""Simulated docs workspace: revisions, 409 on stale writes, comments, permissions, event log, determinism."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from teammembench.docsws import Conflict, Forbidden, NotFound, Workspace, dispatch
from teammembench.docsws.server import make_server

SEED = {
    "clock": "2026-03-02T09:00Z",
    "documents": [
        {
            "doc_id": "spec",
            "title": "Retention policy",
            "owner": "dana",
            "acl": {"eli": "edit", "fay": "comment", "gus": "read"},
            "revisions": [
                {"author": "dana", "at": "2026-03-02T09:00Z", "content": "Keep logs 30 days.", "summary": "draft"},
                {"author": "eli", "at": "2026-03-03T10:00Z", "content": "Keep logs 45 days.", "summary": "per legal"},
            ],
            "threads": [
                {"anchor": "45 days", "comments": [
                    {"author": "fay", "at": "2026-03-03T11:00Z", "body": "Is 45 approved?"},
                    {"author": "dana", "at": "2026-03-03T12:00Z", "body": "Yes, legal signed off."}],
                 "resolved_by": "fay"},
            ],
        },
        {"doc_id": "private", "title": "Dana notes", "owner": "dana",
         "revisions": [{"author": "dana", "content": "salary bands draft"}]},
    ],
    "clock_after": "2026-03-04T09:00Z",
}


def ws() -> Workspace:
    return Workspace.from_seed(SEED)


def test_seed_replays_history_and_threads():
    w = ws()
    r = w.read("eli", "spec")
    assert r["rev"] == 2 and r["content"] == "Keep logs 45 days." and r["author"] == "eli"
    assert r["open_threads"] == []
    h = w.history("gus", "spec")
    assert [x["rev"] for x in h["revisions"]] == [1, 2]
    assert h["resolved_threads"][0]["resolved_by"] == "fay"
    assert w.read("gus", "spec", rev=1)["content"] == "Keep logs 30 days."


def test_stale_edit_is_rejected_with_409_and_logged():
    w = ws()
    w.edit("dana", "spec", 2, content="Keep logs 60 days.")
    with pytest.raises(Conflict) as exc:
        w.edit("eli", "spec", 2, old="45", new="90")
    assert exc.value.status == 409 and exc.value.details["head_rev"] == 3
    assert w.event_log()[-1]["outcome"] == "conflict"
    # re-read, re-apply: works
    head = w.read("eli", "spec")["rev"]
    assert w.edit("eli", "spec", head, old="60", new="90")["rev"] == 4


def test_permissions_ladder():
    w = ws()
    with pytest.raises(Forbidden):
        w.edit("fay", "spec", 2, content="x")  # comment-only
    with pytest.raises(Forbidden):
        w.comment("gus", "spec", "hi")  # read-only
    w.comment("fay", "spec", "Please cite the legal memo.")
    with pytest.raises(NotFound):
        w.read("eli", "private")  # unreadable looks like missing
    assert [d["doc_id"] for d in w.list_documents("eli")] == ["spec"]
    with pytest.raises(Forbidden):
        w.set_permission("eli", "spec", "gus", "edit")  # only owner shares
    w.set_permission("dana", "spec", "gus", "edit")
    assert w.edit("gus", "spec", 2, old="45", new="40")["changed"] is True


def test_comment_threads_reply_resolve_and_reopen():
    w = ws()
    t = w.comment("fay", "spec", "Typo?", anchor="Keep logs")["thread_id"]
    w.comment("eli", "spec", "No, fine.", thread_id=t)
    w.resolve("fay", "spec", t)  # opener with comment access may resolve
    t2 = w.comment("eli", "spec", "Second thought")["thread_id"]
    with pytest.raises(Forbidden):
        w.resolve("fay", "spec", t2)  # not opener, comment-only
    w.resolve("eli", "spec", t2)
    w.comment("fay", "spec", "Reopening", thread_id=t)
    open_ids = [x["thread_id"] for x in w.read("dana", "spec")["open_threads"]]
    assert open_ids == [t]


def test_edit_argument_rules():
    w = ws()
    bad = dispatch(w, "eli", "docs_edit", {"doc_id": "spec", "base_rev": 2, "old": "logs", "new": "x", "content": "y"})
    assert bad["status"] == 400
    amb = dispatch(w, "eli", "docs_edit", {"doc_id": "spec", "base_rev": 2, "old": "s", "new": "z"})
    assert amb["status"] == 400 and amb["matches"] > 1
    same = dispatch(w, "eli", "docs_edit", {"doc_id": "spec", "base_rev": 2, "content": "Keep logs 45 days."})
    assert same["ok"] and same["changed"] is False


def test_dispatch_never_raises_and_mirrors_status():
    w = ws()
    assert dispatch(w, "fay", "docs_edit", {"doc_id": "spec", "base_rev": 2, "content": "x"})["status"] == 403
    assert dispatch(w, "eli", "docs_read", {"doc_id": "nope"})["status"] == 404
    assert dispatch(w, "eli", "docs_read", {})["status"] == 400
    assert dispatch(w, "eli", "docs_fly", {})["status"] == 404


def test_determinism_and_round_trip():
    a, b = ws(), ws()
    for w in (a, b):
        w.edit("eli", "spec", 2, old="45", new="50", summary="s")
        w.comment("fay", "spec", "ok?")
    assert a.state_hash() == b.state_hash()
    c = Workspace.from_state(json.loads(json.dumps(a.export_state())))
    assert c.state_hash() == a.state_hash()
    c.edit("eli", "spec", 3, old="50", new="55")
    assert c.state_hash() != a.state_hash()


def test_clock_cannot_go_backwards():
    w = ws()
    with pytest.raises(ValueError):
        w.set_clock("2026-01-01T00:00Z")


def test_http_server_serialises_concurrent_edits():
    w = ws()
    srv = make_server(w)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    def call(actor, tool, args):
        req = urllib.request.Request(f"http://127.0.0.1:{port}/call", method="POST",
                                     data=json.dumps({"actor": actor, "tool": tool, "args": args}).encode())
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    try:
        results = []
        ts = [threading.Thread(target=lambda a=a: results.append(
            call(a, "docs_edit", {"doc_id": "spec", "base_rev": 2, "content": f"by {a}"}))) for a in ("dana", "eli")]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        codes = sorted(code for code, _ in results)
        assert codes == [200, 409]  # exactly one wins; the other is told it is stale
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health") as r:
            assert json.loads(r.read())["state_hash"] == w.state_hash()
    finally:
        srv.shutdown()
        srv.server_close()
