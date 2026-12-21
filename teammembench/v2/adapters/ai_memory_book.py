"""SYSTEM: ai_memory_book   PACKAGE: ai-memory-book==0.14.0.dev1   SETUPS: S1, S3
SETTINGS SOURCE: https://github.com/Afloat16/AI-Memory-Book/tree/aeb81a1e6021219d57b400f06710dee8f674cbd5
DEPARTURES:
  1. One SQLite file per active person. One connection per call because SQLite connections are thread-bound.
     The underlying book uses its default segmentation, lexical retrieval and context budget.
  2. Record IDs are session IDs. Written time and structured project use native fields. Other metadata stays
     in the supplied structured text. Raw records get no additional header. Conversation turns use the supplied
     speaker and time in user messages because there are no arbitrary speaker roles.
  3. Revise replaces the entire session, even when recall returned one page. No adapter-side validity filtering.
UNSUPPORTED: S2 (no multi-user ACL service), changes without replacement text except delete.
MAINTAINER REVIEW: contributed by AI-Memory-Book. No independent leaderboard run claimed.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import uuid
from importlib.metadata import distribution
from pathlib import Path
from typing import Any

from teammembench.v2.backend import Departure, Hit, Item, MemoryBackendV2, Message, UnsupportedOperation
from teammembench.v2.contract import Envelope, RECALL_LIMIT_DEFAULT, render_header

REVISION = "aeb81a1e6021219d57b400f06710dee8f674cbd5"
DEFAULT_PROJECT = "TeamMemBench"


def _file(store: str) -> str:
    return hashlib.sha256(store.encode()).hexdigest() + ".db"


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _message(text: str) -> dict[str, str]:
    return {"role": "user", "content": text}


class AIMemoryBookBackend(MemoryBackendV2):
    SYSTEM = "ai_memory_book"
    PACKAGE = "ai-memory-book"
    VERSION = "0.14.0.dev1"
    supports_snapshot = True
    departures = [
        Departure("one SQLite file per person and one connection per call", "thread-bound connections",
                  "connection overhead and no cross-call cache reuse"),
        Departure("session per record, structured header retained, timed speaker text for conversations",
                  "native project and time but no arbitrary metadata or speaker roles",
                  "other fields are searchable as text only in the structured variant"),
        Departure("session-level revision and deletion", "retrieval excerpts are pages within sessions",
                  "changes affect the whole session, no adapter-side expiration"),
    ]

    def __init__(self, root: str | Path | None = None, *, namespace: str | None = None) -> None:
        import memory_book
        from memory_book._text_backend import BACKEND_NAME

        dist = distribution(self.PACKAGE)
        if dist.version != self.VERSION or memory_book.__version__ != self.VERSION:
            raise RuntimeError(f"install {self.PACKAGE} at {REVISION}")
        source = json.loads(dist.read_text("direct_url.json") or "{}")
        if source.get("vcs_info", {}).get("commit_id") != REVISION:
            raise RuntimeError(f"expected {self.PACKAGE} commit {REVISION}")
        self._backend = BACKEND_NAME
        self._vcs = source.get("vcs_info", {}).get("commit_id")
        if root is not None:
            Path(root).mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(prefix="ai-memory-book-", dir=root)
        self._paths: dict[str, Path] = {}

    def describe(self) -> dict[str, Any]:
        return {**super().describe(), "source_pin": REVISION, "installed_vcs_commit": self._vcs,
                "text_backend": self._backend, "segmentation": "adaptive", "strategy": "book",
                "budget_chars": 2400, "semantic": False, "temporal": "auto"}

    def _book(self, store: str):
        from memory_book import MemoryBook

        return MemoryBook(self._paths[store])

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        if task.get("setup") == "S2" or "shared" in stores:
            raise UnsupportedOperation("no shared-server deployment")
        for store in stores:
            if store not in self._paths:
                self._paths[store] = Path(self._tmp.name) / _file(store)
                with self._book(store):
                    pass

    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        ids = []
        with self._book(store) as book:
            for item in items:
                project = DEFAULT_PROJECT
                # Base snapshots may be provisioned without a task variant. Only map a project
                # already visible in the structured header, never reveal a hidden raw label.
                if item.envelope.get("project") and item.text.startswith(render_header(Envelope(**item.envelope)) + "\n"):
                    project = item.envelope["project"]
                receipt = book.ingest({"project": project, "session_id": item.record_id, "title": "Record",
                                       "created_at": item.envelope.get("written_at"), "messages": [_message(item.text)]})
                ids.append(receipt["session_id"])
        return ids

    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        if not messages:
            raise ValueError("expected conversation turns")
        with self._book(store) as book:
            book.ingest({"project": DEFAULT_PROJECT, "session_id": session_id, "title": "Conversation",
                         "created_at": messages[0].at,
                         "messages": [_message(f"{m.name} ({m.at}): {m.text}") for m in messages]})

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        if limit < 1:
            raise ValueError("limit outside contract")
        limit = min(limit, RECALL_LIMIT_DEFAULT)
        with self._book(store) as book:
            hits = book.recall(query, limit=limit)["results"]
        return [Hit(hit["source_refs"][0]["session_id"], hit["text"],
                    {"source_refs": hit["source_refs"], "id": hit["id"]}) for hit in hits]

    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        if scope != "private":
            raise UnsupportedOperation("only per-person stores")
        with self._book(store) as book:
            return book.ingest({"project": DEFAULT_PROJECT, "session_id": uuid.uuid4().hex,
                                "title": "Record", "messages": [_message(text)]})["session_id"]

    @staticmethod
    def _session(book, record_id: str) -> dict:
        for project in book.projects():
            try:
                return book.get_session(project["id"], record_id)
            except KeyError:
                continue
        raise KeyError(record_id)

    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        with self._book(store) as book:
            current = self._session(book, record_id)
            book.ingest({**current, "messages": [_message(text)]})

    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        with self._book(store) as book:
            current = self._session(book, record_id)
            if not book.delete_session(current["project"], record_id):
                raise KeyError(record_id)

    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        if op == "delete":
            self.delete(store, target_id, as_person=as_person)
        elif op in {"supersede", "expire"} and text is not None:
            self.revise(store, target_id, text, as_person=as_person)
        else:
            raise UnsupportedOperation(op)

    def export(self, store: str) -> list[str]:
        with self._book(store) as book:
            return [m["content"] for session in book.export() for m in session["messages"]]

    def snapshot(self, dest: Path) -> None:
        from memory_book.maintenance import backup_database

        dest.mkdir(parents=True, exist_ok=True)
        hashes = {}
        for store, db in self._paths.items():
            path = dest / _file(store)
            backup_database(db, path)
            hashes[path.name] = _digest(path)
        with (dest / "manifest.json").open("x", encoding="utf-8") as stream:
            json.dump({"revision": REVISION, "files": hashes}, stream, sort_keys=True)

    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        from memory_book.maintenance import backup_database

        if self._paths:
            raise RuntimeError("restore requires a fresh instance")
        if task.get("setup") == "S2" or "shared" in stores:
            raise UnsupportedOperation("no shared-server deployment")
        manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
        if manifest["revision"] != REVISION:
            raise ValueError("snapshot revision mismatch")
        for store in stores:
            source = src / _file(store)
            # The enterprise base snapshot can predate additional active people.
            if source.name in manifest["files"]:
                if source.is_symlink() or _digest(source) != manifest["files"][source.name]:
                    raise ValueError("snapshot checksum mismatch")
                target = Path(self._tmp.name) / _file(store)
                backup_database(source, target)
                self._paths[store] = target
        self.provision(task, stores)

    def teardown(self) -> None:
        self._paths.clear()
        self._tmp.cleanup()
