"""KYB v2 adapter (`teammembench/v2/adapters/kyb.py`) against a real `kyb-server`.

Runs only when KYB_SERVER_BIN names the server binary; each test starts its own servers in a temporary folder.
"""

from __future__ import annotations

import os

import pytest

pytest.importorskip("httpx")

from teammembench.v2.adapters.kyb import KybBackend
from teammembench.v2.backend import Item

TASK = {"people": [{"id": "ana"}, {"id": "ben"}]}


@pytest.fixture
def shared(tmp_path):
    if not os.environ.get("KYB_SERVER_BIN"):
        pytest.skip("KYB_SERVER_BIN is not set")
    backend = KybBackend(tmp_path)
    backend.provision(TASK, ["shared"])
    yield backend
    backend.teardown()


def texts(hits):
    return [h.text for h in hits]


@pytest.mark.parametrize("store", ["ana", "shared"])
def test_reset_and_account_boundary(tmp_path, monkeypatch, store):
    import teammembench.v2.adapters.kyb as adapter

    class Server:
        retrieval = "bm25"

        def __init__(self, root):
            self.stopped = False

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(adapter, "_Server", Server)
    backend = KybBackend(tmp_path)
    backend.provision(TASK, [store])
    old = backend._servers[store]
    backend._ids[store]["old"] = "r1"
    backend._n = 5
    for person in (["ben", "outsider"] if store == "ana" else ["outsider"]):
        with pytest.raises(KeyError):
            backend.recall(store, "query", as_person=person, limit=5)
        with pytest.raises(KeyError):
            backend.remember(store, "text", as_person=person)
    with pytest.raises(ValueError):
        backend._tags("shared", "private", None)
    backend.provision(TASK, [store])
    assert old.stopped
    assert backend._ids == {store: {}}
    assert backend._n == 0
    backend.teardown()
    backend.teardown()


def test_missing_private_owner_is_rejected(shared):
    with pytest.raises(ValueError):
        shared.ingest("shared", [Item("r1", "private fact", {"scope": "private"})], as_person="ana")


@pytest.mark.parametrize("health", [{"version": "wrong"}, None, {"version": "0.10.10", "vectors_pending": None}])
def test_startup_errors_close_client_and_stop_process(tmp_path, monkeypatch, health):
    import teammembench.v2.adapters.kyb as adapter

    class Process:
        stopped = False

        def poll(self):
            return None

        def terminate(self):
            self.stopped = True

        def wait(self, timeout=None):
            return 0

    class Response:
        status_code = 200

        def json(self):
            if health is None:
                raise ValueError("invalid JSON")
            return health

    class Client:
        closed = False

        def get(self, *args, **kwargs):
            return Response()

        def close(self):
            self.closed = True

    process, client = Process(), Client()
    monkeypatch.setenv("KYB_SERVER_BIN", "/unused/kyb-server")
    monkeypatch.setenv("KYB_BENCH_MODEL", "/unused/model")
    monkeypatch.setattr(adapter.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(adapter.httpx, "Client", lambda **kwargs: client)
    with pytest.raises((RuntimeError, ValueError)):
        adapter._Server(tmp_path)
    assert process.stopped
    assert client.closed


def test_a_private_record_stays_with_its_owner(shared):
    mine = shared.remember("shared", "Staging password rotates on Mondays", as_person="ana")
    team = shared.remember("shared", "Staging deploys on Mondays", as_person="ana", scope="team")
    assert {h.id for h in shared.recall("shared", "staging Mondays", as_person="ana", limit=5)} == {mine, team}
    assert [h.id for h in shared.recall("shared", "staging Mondays", as_person="ben", limit=5)] == [team]
    for change in (lambda: shared.revise("shared", mine, "x", as_person="ben"), lambda: shared.delete("shared", mine, as_person="ben")):
        with pytest.raises(KeyError):
            change()


def test_revise_and_delete_leave_no_old_value(shared):
    rid = shared.remember("shared", "Retry delay is 30 seconds", as_person="ana", scope="team")
    shared.revise("shared", rid, "Retry delay is 45 seconds", as_person="ben")
    assert texts(shared.recall("shared", "retry delay", as_person="ana", limit=5)) == ["Retry delay is 45 seconds"]
    shared.delete("shared", rid, as_person="ana")
    assert shared.recall("shared", "retry delay", as_person="ben", limit=5) == []
    assert shared.export("shared") == []


def test_a_write_over_an_unseen_version_is_refused(shared):
    rid = shared.remember("shared", "Limit is 10", as_person="ana", scope="team")
    seen = shared._entry("shared", rid)
    shared.revise("shared", rid, "Limit is 20", as_person="ben")
    with pytest.raises(RuntimeError, match="409"):
        shared._replace("shared", rid, "Limit is 30", seen)
    assert texts(shared.recall("shared", "limit", as_person="ana", limit=5)) == ["Limit is 20"]


def test_ingested_text_comes_back_byte_for_byte(shared):
    text = "[id: r1] [scope: team]\n  Port 7102 is taken.\n\n\ttrailing  "
    item = Item(record_id="r1", text=text, envelope={"scope": "team", "written_at": "2026-03-01T09:00:00Z"})
    shared.ingest("shared", [item], as_person="ana")
    assert texts(shared.recall("shared", "port 7102", as_person="ben", limit=5)) == [text]


def test_native_two_stage_fork(shared, tmp_path, monkeypatch):
    import hashlib

    def disk_bytes(root):
        return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in root.rglob("*") if p.is_file()}

    text = "[id: base]\n  Port 7102 café\n\n\ttrailing  "
    shared.ingest("shared", [Item("base", text, {"scope": "team", "written_at": "2026-03-01"})], as_person="ana")
    stored_text = shared._entry("shared", "base")["body"]
    private = shared.remember("shared", "Port 7102 private detail", as_person="ana")
    base = tmp_path / "base-snapshot"
    shared.snapshot(base)
    if os.environ.get("KYB_BENCH_MODEL"):
        assert {p.name for p in (base / "model").iterdir()} == {"model.onnx", "tokenizer.json"}
    base_bytes = disk_bytes(base)
    processes = [s.process for s in shared._servers.values()]
    shared.teardown()
    assert all(p.poll() is not None for p in processes)
    assert disk_bytes(base) == base_bytes

    stage = KybBackend(tmp_path / "stage")
    clones = [KybBackend(tmp_path / f"clone-{i}") for i in range(2)]
    task_snapshot = tmp_path / "task-snapshot"
    try:
        stage.restore(base, TASK, ["shared"])
        assert stage._entry("shared", "base")["event_date"] == "2026-03-01"
        assert stage.remember("shared", "Incremental port note", as_person="ana", scope="team") == "m2-ana"
        stage.snapshot(task_snapshot)
        stage.teardown()
        before = disk_bytes(task_snapshot)
        # Restores use their copied model even if the producer environment disappears.
        monkeypatch.delenv("KYB_BENCH_MODEL", raising=False)
        for clone in clones:
            clone.restore(task_snapshot, TASK, ["shared"])
            assert stored_text.encode() in [s.encode() for s in clone.export("shared")]
            assert private in {h.id for h in clone.recall("shared", "Port 7102", as_person="ana", limit=12)}
            assert private not in {h.id for h in clone.recall("shared", "Port 7102", as_person="ben", limit=12)}
            with pytest.raises(KeyError):
                clone.revise("shared", private, "forbidden", as_person="ben")
        clones[0].revise("shared", "base", "Port changed", as_person="ana")
        clones[0].delete("shared", private, as_person="ana")
        assert clones[0].remember("shared", "new entry", as_person="ana") == "m3-ana"
        assert stored_text in clones[1].export("shared")
        assert clones[1]._entry("shared", private)["body"] == "Port 7102 private detail"
        assert disk_bytes(task_snapshot) == before
        assert disk_bytes(base) == base_bytes
    finally:
        for backend in [stage, *clones]:
            processes = [s.process for s in backend._servers.values()]
            root = backend._root
            backend.teardown()
            backend.teardown()
            assert not root.exists()
            assert all(p.poll() is not None for p in processes)
    assert (tmp_path / "clone-0").is_dir()


def test_snapshot_rejects_caller_directory_and_links(shared, tmp_path):
    owned = tmp_path / "caller"
    owned.mkdir()
    marker = owned / "keep"
    marker.write_text("caller data")
    with pytest.raises(FileExistsError):
        shared.snapshot(owned)
    link = tmp_path / "linked-snapshot"
    link.symlink_to(owned, target_is_directory=True)
    with pytest.raises(ValueError, match="links"):
        shared.restore(link, TASK, ["shared"])
    assert marker.read_text() == "caller data"
