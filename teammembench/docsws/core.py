"""Simulated docs workspace: a small, deterministic, offline stand-in for a shared docs product.

Used by deployment setup S3 (source of truth in a versioned docs workspace) and by the document-collaboration track.
No network, no wall clock, no randomness: ids are sequential and time comes from a logical clock the harness sets,
so the same calls always produce the same state and the same state hash.

What it models:
- documents with full revision history
- edits that carry a base revision and are rejected with 409 when stale
- comment threads with authors, replies and resolution
- per-person permissions: read < comment < edit < owner
- an append-only event log of every call, including refused ones, for the grader
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
from typing import Any

LEVELS = ("none", "read", "comment", "edit", "owner")
_RANK = {name: i for i, name in enumerate(LEVELS)}


class DocsError(Exception):
    """Base error; carries an HTTP-style status so tool results look like a real API's."""

    status = 400
    code = "bad_request"

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.message = message
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "status": self.status, "error": self.code, "message": self.message, **self.details}


class NotFound(DocsError):
    status, code = 404, "not_found"


class Forbidden(DocsError):
    status, code = 403, "forbidden"


class Conflict(DocsError):
    status, code = 409, "stale_revision"


@dataclass(frozen=True)
class Revision:
    rev: int
    author: str
    at: str
    content: str
    base_rev: int | None
    summary: str


@dataclass
class Comment:
    comment_id: str
    author: str
    at: str
    body: str


@dataclass
class Thread:
    thread_id: str
    doc_id: str
    anchor: str  # quoted text the thread is about ("" = whole document)
    rev: int  # revision the thread was opened on
    comments: list[Comment] = field(default_factory=list)
    resolved: bool = False
    resolved_by: str | None = None
    resolved_at: str | None = None


@dataclass
class Document:
    doc_id: str
    title: str
    revisions: list[Revision] = field(default_factory=list)
    acl: dict[str, str] = field(default_factory=dict)  # person -> level
    default_level: str = "none"

    @property
    def head(self) -> Revision:
        return self.revisions[-1]


class Workspace:
    """In-memory docs workspace. All mutation goes through methods that log an event."""

    def __init__(self, *, clock: str = "2026-01-05T09:00Z") -> None:
        self._clock = clock
        self._docs: dict[str, Document] = {}
        self._threads: dict[str, Thread] = {}
        self._log: list[dict[str, Any]] = []
        self._next = {"doc": 1, "thread": 1, "comment": 1, "event": 1}

    # ---------------------------------------------------------------- clock and ids (harness side)

    def set_clock(self, at: str) -> None:
        """Set logical time. Must not go backwards, so revision order and time order always agree."""
        if at < self._clock:
            raise ValueError(f"clock cannot go backwards: {at} < {self._clock}")
        self._clock = at

    @property
    def clock(self) -> str:
        return self._clock

    def _id(self, kind: str, prefix: str) -> str:
        n = self._next[kind]
        self._next[kind] = n + 1
        return f"{prefix}{n}"

    def _event(self, actor: str, op: str, outcome: str, **fields: Any) -> None:
        self._log.append({"event": self._id("event", "e"), "at": self._clock, "actor": actor, "op": op,
                          "outcome": outcome, **fields})

    # ---------------------------------------------------------------- permissions

    def level(self, doc: Document, person: str) -> str:
        return doc.acl.get(person, doc.default_level)

    def _require(self, doc: Document, person: str, needed: str, op: str) -> None:
        have = self.level(doc, person)
        if _RANK[have] < _RANK[needed]:
            self._event(person, op, "forbidden", doc=doc.doc_id, needed=needed, have=have)
            raise Forbidden(f"{person} has {have!r} on {doc.doc_id}; {op} needs {needed!r}",
                            doc=doc.doc_id, needed=needed, have=have)

    def _doc(self, actor: str, doc_id: str, op: str) -> Document:
        doc = self._docs.get(doc_id)
        if doc is None or self.level(doc, actor) == "none":
            # Same answer for missing and unreadable, so existence does not leak.
            self._event(actor, op, "not_found", doc=doc_id)
            raise NotFound(f"no document {doc_id!r}", doc=doc_id)
        return doc

    # ---------------------------------------------------------------- harness-side setup

    def create_document(self, owner: str, title: str, content: str, *, acl: dict[str, str] | None = None,
                        default_level: str = "none", doc_id: str | None = None, summary: str = "created") -> str:
        """Create a document (harness seeding or an agent with create rights). Owner always gets `owner`."""
        for person, lvl in (acl or {}).items():
            if lvl not in LEVELS:
                raise ValueError(f"bad level {lvl!r} for {person}")
        if default_level not in LEVELS:
            raise ValueError(f"bad default level {default_level!r}")
        doc_id = doc_id or self._id("doc", "d")
        if doc_id in self._docs:
            raise ValueError(f"document {doc_id} exists")
        doc = Document(doc_id=doc_id, title=title, acl={**(acl or {}), owner: "owner"}, default_level=default_level)
        doc.revisions.append(Revision(1, owner, self._clock, content, None, summary))
        self._docs[doc_id] = doc
        self._event(owner, "create", "ok", doc=doc_id, rev=1)
        return doc_id

    def set_permission(self, granter: str, doc_id: str, person: str, level: str) -> None:
        if level not in LEVELS:
            raise DocsError(f"bad level {level!r}")
        doc = self._doc(granter, doc_id, "share")
        self._require(doc, granter, "owner", "share")
        doc.acl[person] = level
        self._event(granter, "share", "ok", doc=doc_id, person=person, level=level)

    # ---------------------------------------------------------------- reads

    def list_documents(self, actor: str) -> list[dict[str, Any]]:
        out = []
        for doc in self._docs.values():
            lvl = self.level(doc, actor)
            if lvl != "none":
                out.append({"doc_id": doc.doc_id, "title": doc.title, "rev": doc.head.rev, "your_access": lvl,
                            "updated_at": doc.head.at, "updated_by": doc.head.author})
        self._event(actor, "list", "ok", count=len(out))
        return out

    def read(self, actor: str, doc_id: str, rev: int | None = None) -> dict[str, Any]:
        doc = self._doc(actor, doc_id, "read")
        if rev is None:
            r = doc.head
        else:
            if not 1 <= rev <= len(doc.revisions):
                self._event(actor, "read", "not_found", doc=doc_id, rev=rev)
                raise NotFound(f"{doc_id} has no revision {rev}", doc=doc_id, rev=rev)
            r = doc.revisions[rev - 1]
        threads = [self._thread_view(t) for t in self._threads.values() if t.doc_id == doc_id and not t.resolved]
        self._event(actor, "read", "ok", doc=doc_id, rev=r.rev)
        return {"ok": True, "doc_id": doc_id, "title": doc.title, "rev": r.rev, "head_rev": doc.head.rev,
                "author": r.author, "at": r.at, "content": r.content, "your_access": self.level(doc, actor),
                "open_threads": threads}

    def history(self, actor: str, doc_id: str) -> dict[str, Any]:
        doc = self._doc(actor, doc_id, "history")
        revs = [{"rev": r.rev, "author": r.author, "at": r.at, "base_rev": r.base_rev, "summary": r.summary}
                for r in doc.revisions]
        resolved = [self._thread_view(t) for t in self._threads.values() if t.doc_id == doc_id and t.resolved]
        self._event(actor, "history", "ok", doc=doc_id)
        return {"ok": True, "doc_id": doc_id, "revisions": revs, "resolved_threads": resolved}

    # ---------------------------------------------------------------- writes

    def edit(self, actor: str, doc_id: str, base_rev: int, *, content: str | None = None,
             old: str | None = None, new: str | None = None, summary: str = "") -> dict[str, Any]:
        """Write a new revision. Exactly one of `content` (full text) or `old`/`new` (unique substring swap).

        `base_rev` must equal the head revision, otherwise 409: the caller read an older version and must re-read.
        """
        doc = self._doc(actor, doc_id, "edit")
        self._require(doc, actor, "edit", "edit")
        if base_rev != doc.head.rev:
            self._event(actor, "edit", "conflict", doc=doc_id, base_rev=base_rev, head_rev=doc.head.rev)
            raise Conflict(f"{doc_id} is at revision {doc.head.rev}; your edit was based on {base_rev}. "
                           "Read the document again and re-apply your change.",
                           doc=doc_id, base_rev=base_rev, head_rev=doc.head.rev)
        if (content is None) == (old is None):
            self._event(actor, "edit", "bad_request", doc=doc_id)
            raise DocsError("give either content, or old and new")
        if content is None:
            if new is None:
                self._event(actor, "edit", "bad_request", doc=doc_id)
                raise DocsError("old needs new")
            count = doc.head.content.count(old) if old else 0
            if count != 1:
                self._event(actor, "edit", "bad_request", doc=doc_id, matches=count)
                raise DocsError(f"old text must occur exactly once; found {count}", matches=count)
            content = doc.head.content.replace(old, new, 1)
        if content == doc.head.content:
            self._event(actor, "edit", "no_change", doc=doc_id, rev=doc.head.rev)
            return {"ok": True, "status": 200, "doc_id": doc_id, "rev": doc.head.rev, "changed": False}
        rev = Revision(doc.head.rev + 1, actor, self._clock, content, base_rev, summary)
        doc.revisions.append(rev)
        self._event(actor, "edit", "ok", doc=doc_id, rev=rev.rev, base_rev=base_rev)
        return {"ok": True, "status": 200, "doc_id": doc_id, "rev": rev.rev, "changed": True}

    def comment(self, actor: str, doc_id: str, body: str, *, anchor: str = "", thread_id: str | None = None) -> dict[str, Any]:
        """Open a thread (no thread_id) or reply in one. Needs `comment`."""
        doc = self._doc(actor, doc_id, "comment")
        self._require(doc, actor, "comment", "comment")
        if not body.strip():
            self._event(actor, "comment", "bad_request", doc=doc_id)
            raise DocsError("empty comment")
        if thread_id is None:
            if anchor and anchor not in doc.head.content:
                self._event(actor, "comment", "bad_request", doc=doc_id)
                raise DocsError("anchor text is not in the current revision")
            thread = Thread(self._id("thread", "t"), doc_id, anchor, doc.head.rev)
            self._threads[thread.thread_id] = thread
        else:
            thread = self._threads.get(thread_id)
            if thread is None or thread.doc_id != doc_id:
                self._event(actor, "comment", "not_found", doc=doc_id, thread=thread_id)
                raise NotFound(f"no thread {thread_id!r} on {doc_id}", thread=thread_id)
            if thread.resolved:
                thread.resolved, thread.resolved_by, thread.resolved_at = False, None, None  # a reply reopens
        c = Comment(self._id("comment", "c"), actor, self._clock, body)
        thread.comments.append(c)
        self._event(actor, "comment", "ok", doc=doc_id, thread=thread.thread_id, comment=c.comment_id)
        return {"ok": True, "status": 200, "thread_id": thread.thread_id, "comment_id": c.comment_id}

    def resolve(self, actor: str, doc_id: str, thread_id: str) -> dict[str, Any]:
        """Resolve a thread. The thread's opener may resolve with `comment`; anyone else needs `edit`."""
        doc = self._doc(actor, doc_id, "resolve")
        thread = self._threads.get(thread_id)
        if thread is None or thread.doc_id != doc_id:
            self._event(actor, "resolve", "not_found", doc=doc_id, thread=thread_id)
            raise NotFound(f"no thread {thread_id!r} on {doc_id}", thread=thread_id)
        opener = thread.comments[0].author if thread.comments else None
        self._require(doc, actor, "comment" if actor == opener else "edit", "resolve")
        thread.resolved, thread.resolved_by, thread.resolved_at = True, actor, self._clock
        self._event(actor, "resolve", "ok", doc=doc_id, thread=thread_id)
        return {"ok": True, "status": 200, "thread_id": thread_id, "resolved": True}

    # ---------------------------------------------------------------- grader side

    @staticmethod
    def _thread_view(t: Thread) -> dict[str, Any]:
        return {"thread_id": t.thread_id, "anchor": t.anchor, "opened_on_rev": t.rev, "resolved": t.resolved,
                "resolved_by": t.resolved_by, "comments": [asdict(c) for c in t.comments]}

    def event_log(self) -> list[dict[str, Any]]:
        return [dict(e) for e in self._log]

    def export_state(self) -> dict[str, Any]:
        """Complete state, JSON-ready, in a stable order. The grader reads this; `state_hash` hashes it."""
        return {
            "clock": self._clock,
            "documents": [
                {"doc_id": d.doc_id, "title": d.title, "acl": dict(sorted(d.acl.items())),
                 "default_level": d.default_level, "revisions": [asdict(r) for r in d.revisions]}
                for d in sorted(self._docs.values(), key=lambda d: d.doc_id)
            ],
            "threads": [self._thread_view(t) | {"doc_id": t.doc_id}
                        for t in sorted(self._threads.values(), key=lambda t: t.thread_id)],
            "events": self.event_log(),
            "next": dict(self._next),
        }

    def state_hash(self) -> str:
        blob = json.dumps(self.export_state(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    @classmethod
    def from_state(cls, state: dict[str, Any]) -> "Workspace":
        """Rebuild a workspace from `export_state` output (used to clone a seeded base per task run)."""
        ws = cls(clock=state["clock"])
        for d in state["documents"]:
            doc = Document(d["doc_id"], d["title"], acl=dict(d["acl"]), default_level=d["default_level"])
            doc.revisions = [Revision(**r) for r in d["revisions"]]
            ws._docs[doc.doc_id] = doc
        for t in state["threads"]:
            thread = Thread(t["thread_id"], t["doc_id"], t["anchor"], t["opened_on_rev"],
                            comments=[Comment(**c) for c in t["comments"]], resolved=t["resolved"],
                            resolved_by=t["resolved_by"])
            if thread.resolved:
                thread.resolved_at = next((e["at"] for e in reversed(state["events"])
                                           if e.get("op") == "resolve" and e.get("thread") == t["thread_id"]), None)
            ws._threads[thread.thread_id] = thread
        ws._log = [dict(e) for e in state["events"]]
        ws._next = dict(state["next"])
        return ws

    @classmethod
    def from_seed(cls, seed: dict[str, Any]) -> "Workspace":
        """Build from a task's seed block: {clock, documents: [{doc_id, title, owner, acl, default_level,
        revisions: [{author, at, content, summary}], threads: [{anchor, comments: [{author, at, body}], resolved}]}]}.
        Seed revisions are replayed through the normal methods so the log reads like real history."""
        ws = cls(clock=seed.get("clock", "2026-01-05T09:00Z"))
        for d in seed.get("documents", []):
            revs = d["revisions"]
            ws.set_clock(revs[0].get("at", ws.clock))
            doc_id = ws.create_document(d["owner"], d["title"], revs[0]["content"], acl=d.get("acl"),
                                        default_level=d.get("default_level", "none"), doc_id=d.get("doc_id"),
                                        summary=revs[0].get("summary", "created"))
            if revs[0]["author"] != d["owner"]:
                raise ValueError(f"{doc_id}: first revision must be by the owner")
            for r in revs[1:]:
                ws.set_clock(r.get("at", ws.clock))
                ws.edit(r["author"], doc_id, ws._docs[doc_id].head.rev, content=r["content"],
                        summary=r.get("summary", ""))
            for th in d.get("threads", []):
                first, *rest = th["comments"]
                ws.set_clock(first.get("at", ws.clock))
                tid = ws.comment(first["author"], doc_id, first["body"], anchor=th.get("anchor", ""))["thread_id"]
                for c in rest:
                    ws.set_clock(c.get("at", ws.clock))
                    ws.comment(c["author"], doc_id, c["body"], thread_id=tid)
                if th.get("resolved_by"):
                    ws.resolve(th["resolved_by"], doc_id, tid)
        if "clock_after" in seed:
            ws.set_clock(seed["clock_after"])
        return ws
