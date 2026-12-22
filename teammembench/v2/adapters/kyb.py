"""
SYSTEM: kyb   PACKAGE: kyb-server 0.10.10 (github.com/alex09x/kyb, MIT)   SETUPS: S1, S2, S3
SETTINGS SOURCE: https://github.com/alex09x/kyb README; server defaults, no tuning for this benchmark.
INPUT: one entry per record, its body byte-identical to `Item.text`; `written_at` is the native `event_date`.
SCOPING: S1 and S3 run one server process with its own data directory per person. S2 runs one server; every entry
  carries one tag per person who may read it, and each call filters by the caller's tag. KYB roles are read, write
  and admin for the whole server, so the tag is the harness's choice and no access control (`s2_enforced_by="harness"`).
DEPARTURES: see `KybBackend.departures`.
UNSUPPORTED: a refused write (stale base, secret in the text) is raised.
MAINTAINER REVIEW: written on the KYB side.

Environment: KYB_SERVER_BIN (path of `kyb-server`), KYB_BENCH_MODEL (optional local embedding model directory;
without it the server searches by BM25 only).
"""

from __future__ import annotations

import hashlib
import json
import threading
from functools import wraps
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
from typing import Any
import uuid

import httpx

from teammembench.v2.backend import Departure, Hit, Item, MemoryBackendV2, Message, UnsupportedOperation

HEADER_START = "[id: "


def _title(text: str) -> str:
    """KYB requires a title: the first line that is not the harness's metadata header."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) > 1 and lines[0].startswith(HEADER_START):
        lines = lines[1:]
    return (lines[0] if lines else "record")[:100]


class _Server:
    """One kyb-server process on its own port and data directory."""

    def __init__(self, root: Path, model: Path | None = None) -> None:
        binary = os.environ.get("KYB_SERVER_BIN") or shutil.which("kyb-server")
        if not binary:
            raise RuntimeError("kyb-server not found: set KYB_SERVER_BIN")
        binary = str(Path(binary).resolve())
        root.mkdir(parents=True, exist_ok=True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        env = {
            "HOME": str(root), "PATH": "/usr/bin:/bin", "TZ": "UTC", "KYB_ADDR": f"127.0.0.1:{port}",
            "KYB_DATA": str(root / "data"), "KYB_INDEX": str(root / "index"), "KYB_AUDIT": str(root / "audit.jsonl"),
            "KYB_AUTH": "off", "KYB_AUTH_FILE": str(root / "auth.json"),
            "KYB_MODEL": str(model) if model else os.environ.get("KYB_BENCH_MODEL") or str(root / "no-model"),
        }
        with open(root / "server.log", "wb") as log:
            self.process = subprocess.Popen([binary], cwd=root, env=env, stdout=log, stderr=log)
        self.http = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60, trust_env=False)
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise RuntimeError("kyb-server exited during startup; inspect isolated server.log")
                try:
                    response = self.http.get("/healthz", timeout=0.5)
                    if response.status_code == 200:
                        health = response.json()
                        if health.get("version") != KybBackend.VERSION:
                            raise RuntimeError("kyb-server differs from pinned " + KybBackend.VERSION)
                        self.retrieval = "hybrid" if health.get("vectors_pending") is not None else "bm25"
                        if os.environ.get("KYB_BENCH_MODEL") and self.retrieval != "hybrid":
                            raise RuntimeError("KYB_BENCH_MODEL did not enable semantic search")
                        return
                except httpx.TransportError:
                    pass
                time.sleep(0.05)
            raise RuntimeError("kyb-server did not start in 10 s")
        except BaseException:
            self.stop()
            raise

    def call(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        r = self.http.request(method, path, **kw)
        if r.status_code == 404:
            raise KeyError(path.rsplit("/", 1)[-1])
        if r.status_code >= 400:
            raise RuntimeError(f"KYB answered HTTP {r.status_code}")
        return r.json()

    def stop(self) -> None:
        self.http.close()
        if self.process.poll() is not None:
            return
        self.process.terminate()
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()


def _serialized(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return call


class KybBackend(MemoryBackendV2):
    """KYB through its HTTP API: records are versioned entries, a change is a new version, a delete a retraction."""

    SYSTEM = "kyb"
    PACKAGE = "kyb-server"
    VERSION = "0.10.10"

    departures = [
        Departure("Conversations stored one message per entry", "KYB calls no language model and extracts nothing",
                  "speaker kept as `Name: text`, as in chroma and plain_bm25"),
        Departure("supersede or expire without a new text retracts the entry",
                  "0.10.10 has no validity window; a retraction is its way to say a fact no longer holds",
                  "the record leaves every current read"),
        Departure("A deleted entry stays in the server's git history", "KYB is versioned by design",
                  "recall and export show current entries only; an as_of read can still show the old text"),
        Departure("S2 scopes are tags, one per reader", "KYB roles cover the whole server",
                  "privacy in S2 depends on the adapter's filter"),
        Departure("Native reads trim trailing whitespace", "KYB's persisted entry reader trims body endings",
                  "recall and export return native text; snapshots preserve native persisted bytes"),
    ]
    supports_snapshot = True

    def __init__(self, root: str | Path | None = None) -> None:
        self._lock = threading.RLock()
        self._model: Path | None = None
        self._own = root is None
        self._base = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix="tmb-kyb-"))
        self._root = self._base / uuid.uuid4().hex[:12]
        self._servers: dict[str, _Server] = {}
        self._people: list[str] = []
        self._ids: dict[str, dict[str, str]] = {}  # store -> key -> the harness's record id
        self._n = 0

    # ---------------------------------------------------------------- helpers

    @staticmethod
    def _key(record_id: str) -> str:
        return "r-" + hashlib.sha256(record_id.encode()).hexdigest()[:24]

    @staticmethod
    def _reader(person: str) -> str:
        return "reader-" + hashlib.sha256(person.encode()).hexdigest()[:12]

    def _tags(self, store: str, scope: str | None, owner: str | None) -> list[str]:
        if store != "shared":
            return [self._reader(store)]
        if scope == "private" and owner not in self._people:
            raise ValueError("private records require a known owner")
        readers = [owner] if scope == "private" else self._people
        return sorted(self._reader(p) for p in readers)

    def _write(self, store: str, record_id: str, text: str, tags: list[str], *, day: str | None = None,
               base: str | None = None) -> None:
        key = self._key(record_id)
        entry: dict[str, Any] = {"key": key, "title": _title(text), "body": text, "tags": tags}
        if day:
            entry["event_date"] = day
        if base:
            entry["base"] = base
        self._servers[store].call("POST", "/knowledge", json=entry)
        self._ids[store][key] = record_id

    def _entry(self, store: str, record_id: str, as_person: str | None = None) -> dict[str, Any]:
        entry = self._servers[store].call("GET", f"/knowledge/{self._key(record_id)}")
        if as_person is not None and self._reader(as_person if store == "shared" else store) not in entry["tags"]:
            raise KeyError(record_id)
        return entry

    def _replace(self, store: str, record_id: str, text: str, entry: dict[str, Any]) -> None:
        self._write(store, record_id, text, entry["tags"], day=entry.get("event_date"), base=entry["sha"])

    def _retract(self, store: str, record_id: str) -> None:
        self._servers[store].call("DELETE", f"/knowledge/{self._key(record_id)}")
        self._ids[store].pop(self._key(record_id), None)

    # ---------------------------------------------------------------- harness side

    @_serialized
    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        self.teardown()
        self._root = self._base / uuid.uuid4().hex[:12]
        self._people = [p["id"] for p in task["people"]]
        if any(s != "shared" and s not in self._people for s in stores):
            raise ValueError("unknown store")
        try:
            for store in stores:
                self._servers[store] = _Server(self._root / hashlib.sha256(store.encode()).hexdigest()[:12])
                self._ids[store] = {}
        except BaseException:
            self.teardown()
            raise

    def _access(self, store: str, person: str) -> None:
        if person not in self._people or store not in self._servers or (store != "shared" and store != person):
            raise KeyError("unknown or inaccessible store")

    @_serialized
    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        self._access(store, as_person)
        for it in items:
            tags = self._tags(store, it.envelope.get("scope"), it.envelope.get("owner"))
            self._write(store, it.record_id, it.text, tags, day=(it.envelope.get("written_at") or "")[:10] or None)
        return [it.record_id for it in items]

    @_serialized
    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        self._access(store, as_person)
        for n, m in enumerate(messages, start=1):
            self._write(store, f"{session_id}#{n}", f"{m.name}: {m.text}", self._tags(store, "team", None), day=m.at[:10])

    @_serialized
    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        self._access(store, as_person)
        if op not in ("delete", "supersede", "expire"):
            raise UnsupportedOperation(op)
        targets = [r for r in self._ids[store].values() if r == target_id or r.startswith(f"{target_id}#")]
        if not targets:
            raise KeyError(target_id)
        for record_id in targets:
            self._entry(store, record_id, as_person)
        if op != "delete" and text is not None:
            first = targets.pop(0)
            self._replace(store, first, text, self._entry(store, first))
        for record_id in targets:
            self._retract(store, record_id)

    # ---------------------------------------------------------------- agent side

    @_serialized
    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        self._access(store, as_person)
        reader = self._reader(as_person if store == "shared" else store)
        params = {"q": query, "tag": reader, "limit": limit, "deadlines": "false"}
        hits = self._servers[store].call("GET", "/search", params=params)["hits"]
        return [Hit(self._ids[store][h["key"]], h["body"], {"event_date": h.get("event_date"), "score": h["score"]})
                for h in hits]

    @_serialized
    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        self._access(store, as_person)
        if scope not in ("private", "team"):
            raise ValueError(f"unsupported scope {scope!r}")
        self._n += 1
        record_id = f"m{self._n}-{as_person}"
        self._write(store, record_id, text, self._tags(store, scope, as_person))
        return record_id

    @_serialized
    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        self._access(store, as_person)
        self._replace(store, record_id, text, self._entry(store, record_id, as_person))

    @_serialized
    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        self._access(store, as_person)
        self._entry(store, record_id, as_person)
        self._retract(store, record_id)

    # ---------------------------------------------------------------- grading side

    @_serialized
    def export(self, store: str) -> list[str] | None:
        return [self._entry(store, r)["body"] for r in list(self._ids[store].values())]

    @_serialized
    def describe(self) -> dict[str, Any]:
        return {**super().describe(), "retrieval": sorted({s.retrieval for s in self._servers.values()}),
                "supports_snapshot": True}

    def _start_stores(self) -> None:
        for store in self._ids:
            directory = self._root / hashlib.sha256(store.encode()).hexdigest()[:12]
            self._servers[store] = _Server(directory, self._model)

    @_serialized
    def snapshot(self, dest: Path) -> None:
        dest = Path(dest).absolute()
        if dest.exists() or dest.is_symlink():
            raise FileExistsError(dest)
        if dest.resolve().is_relative_to(self._root.resolve()):
            raise ValueError("snapshot must be outside the live store")
        dest.parent.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix=".kyb-snapshot-", dir=dest.parent))
        stopped = False
        try:
            deadline = time.monotonic() + 120
            for server in self._servers.values():
                while server.call("GET", "/healthz").get("vectors_pending", 0):
                    if time.monotonic() >= deadline:
                        raise RuntimeError("KYB vectors did not settle before snapshot")
                    time.sleep(0.05)
            for server in self._servers.values():
                server.stop()
            stopped = True
            shutil.copytree(self._root, stage / "state", ignore=shutil.ignore_patterns("snapshot-model"))
            model = self._model or (Path(os.environ["KYB_BENCH_MODEL"])
                                    if os.environ.get("KYB_BENCH_MODEL") else None)
            if model is not None:
                (stage / "model").mkdir()
                for name in ("model.onnx", "tokenizer.json"):
                    shutil.copyfile(model / name, stage / "model" / name)
            metadata = {"version": self.VERSION, "people": self._people,
                        "ids": self._ids, "counter": self._n, "model": model is not None}
            (stage / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
            stage.rename(dest)
        finally:
            shutil.rmtree(stage, ignore_errors=True)
            if stopped:
                self._start_stores()

    @_serialized
    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        src = Path(src)
        if src.is_symlink() or any(p.is_symlink() for p in src.rglob("*")):
            raise ValueError("snapshot links are not supported")
        metadata = json.loads((src / "metadata.json").read_text(encoding="utf-8"))
        people = [p["id"] for p in task["people"]]
        ids = metadata["ids"]
        if (metadata["version"] != self.VERSION or metadata["people"] != people
                or set(ids) != set(stores) or len(stores) != len(set(stores))
                or any(s != "shared" and s not in people for s in stores)
                or type(metadata["counter"]) is not int or metadata["counter"] < 0
                or type(metadata["model"]) is not bool
                or any(not isinstance(m, dict) or any(not isinstance(k, str) or not isinstance(v, str)
                                                     for k, v in m.items()) for m in ids.values())):
            raise ValueError("incompatible KYB snapshot")
        self._base.mkdir(parents=True, exist_ok=True)
        fresh = Path(tempfile.mkdtemp(prefix="restore-", dir=self._base))
        try:
            shutil.copytree(src / "state", fresh, dirs_exist_ok=True)
            if metadata["model"]:
                shutil.copytree(src / "model", fresh / "snapshot-model")
        except BaseException:
            shutil.rmtree(fresh, ignore_errors=True)
            raise
        self.teardown()
        self._root = fresh
        self._people, self._ids, self._n = people, ids, metadata["counter"]
        self._model = fresh / "snapshot-model" if metadata["model"] else None
        try:
            self._start_stores()
        except BaseException:
            self.teardown()
            raise

    @_serialized
    def teardown(self) -> None:
        errors = []
        for server in self._servers.values():
            try:
                server.stop()
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise RuntimeError("KYB cleanup failed; isolated data retained") from errors[0]
        self._servers.clear()
        self._ids.clear()
        self._people = []
        self._n = 0
        self._model = None
        if self._root.exists():
            shutil.rmtree(self._root)
        if self._own and self._base.exists() and not any(self._base.iterdir()):
            self._base.rmdir()
