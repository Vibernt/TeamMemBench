"""KYB v2 adapter (`teammembench/v2/adapters/kyb.py`).

Offline tests (always) drive the adapter against `FakeKyb`, an in-process stand-in for the HTTP API of kyb-server that
keeps its entries in the server's data directory. When KYB_SERVER_BIN names the pinned binary, every test that takes
the `server` fixture runs a second time against it (KYB_BENCH_MODEL adds hybrid search):

    KYB_SERVER_BIN=/path/to/kyb-server pytest -q tests/test_v2_adapter_kyb.py
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import uuid

import pytest

httpx = pytest.importorskip("httpx")

import teammembench.v2.adapters.kyb as adapter
from teammembench.v2.adapters.kyb import KybBackend
from teammembench.v2.arms import InMemoryTestStore, place_task, store_key, task_stores
from teammembench.v2.backend import Item, Message, UnsupportedOperation
from teammembench.v2.base_corpus import BASE_ROSTER
from teammembench.v2.contract import RECALL_LIMIT_DEFAULT
from teammembench.v2.matrix import ExecConfig, Executor, PlanConfig, default_backend, plan
from teammembench.v2.providers import ScriptedProvider
from teammembench.v2.templates import instantiate, load_templates

ROOT = Path(__file__).resolve().parents[1] / "v2"
HARD = load_templates(ROOT / "templates_hard")
TASK = {"people": [{"id": "ana"}, {"id": "ben"}]}


# ------------------------------------------------------------------------------------------------ the offline server


def _words(text):
    return set(re.findall(r"[a-z0-9]+", text.lower()))


class FakeProcess:
    """One running server: reads its entries from KYB_DATA at the start and writes them back when it is stopped."""

    def __init__(self, fake, cwd, env, log):
        self.fake, self.address = fake, env["KYB_ADDR"]
        self.starting = 2 if self.address in fake.running else 0  # looks alive until it finds its port taken
        if self.starting:
            log.write(b"loading\n")
            self.log = Path(log.name)
            return
        log.write(f"kyb: listening on http://{self.address}\n".encode())
        self.file = Path(cwd, env["KYB_DATA"], "entries.json")  # a relative KYB_DATA counts from the working directory
        self.hybrid = Path(cwd, env["KYB_MODEL"], "model.onnx").is_file()
        self.entries = json.loads(self.file.read_text()) if self.file.exists() else {}
        fake.running[self.address] = self

    def poll(self):
        if self.starting:
            self.starting -= 1
            if not self.starting:
                self.log.write_text("Error: Address already in use (os error 98)\n")
            return None
        return None if self.fake.running.get(self.address) is self else 0

    def terminate(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps(self.entries))
        del self.fake.running[self.address]

    def wait(self, timeout=None):
        return 0

    def answer(self, method, path, params, body):
        if path == "/healthz":
            return 200, {"version": KybBackend.VERSION, "vectors_pending": 0 if self.hybrid else None}
        if path == "/search":
            query, tags = _words(params["q"]), set(params["tag"].split(","))
            hits = []
            for entry in self.entries.values():
                score = len(query & _words(" ".join([entry["title"], entry["body"], *entry["tags"]])))
                if tags <= set(entry["tags"]) and (score or not query):
                    hits.append({**entry, "score": float(score)})
            hits.sort(key=lambda hit: (-hit["score"], hit["key"]))
            return 200, {"hits": hits[:min(int(params.get("limit", 10)), 100 if query else 1000)]}
        key = body["key"] if method == "POST" else path.rsplit("/", 1)[-1]
        entry = self.entries.get(key)
        if method == "POST":
            if body.get("base") and body["base"] != (entry or {}).get("sha"):
                return 409, {"error": "stale base"}
            self.entries[key] = {"event_date": None, **body, "sha": uuid.uuid4().hex}
            return 200, {"key": key, "sha": self.entries[key]["sha"]}
        if entry is None:
            return 404, {"error": "not found"}
        if method == "DELETE":
            del self.entries[key]
        return 200, {**entry, "body": entry["body"].rstrip()}


class FakeKyb:
    """The kyb-server binary and its HTTP API, as far as the adapter uses them: several tags mean AND, the words of a
    tag are searchable text, a write over a stale base is refused, a direct read trims the end of the body."""

    BINARY = str(Path("/unused/kyb-server").resolve())

    def __init__(self):
        self.running = {}
        self._popen, self._client = subprocess.Popen, httpx.Client

    def popen(self, command, *args, **kwargs):
        if command[0] != self.BINARY:  # the harness itself runs git
            return self._popen(command, *args, **kwargs)
        return FakeProcess(self, kwargs["cwd"], kwargs["env"], kwargs["stdout"])

    def client(self, **kwargs):
        return self._client(transport=httpx.MockTransport(self.handle), **kwargs)

    def handle(self, request):
        process = self.running.get(request.url.netloc.decode())
        if process is None:
            raise httpx.ConnectError("no server on this port", request=request)
        body = json.loads(request.content) if request.content else {}
        status, answer = process.answer(request.method, request.url.path, dict(request.url.params), body)
        return httpx.Response(status, json=answer)


@pytest.fixture
def fake(monkeypatch):
    server = FakeKyb()
    monkeypatch.setenv("KYB_SERVER_BIN", server.BINARY)
    monkeypatch.delenv("KYB_BENCH_MODEL", raising=False)
    monkeypatch.setattr(subprocess, "Popen", server.popen)
    monkeypatch.setattr(httpx, "Client", server.client)
    yield server
    assert not server.running, "the adapter left servers behind"


@pytest.fixture(params=["fake", "real"])
def server(request):
    if request.param == "fake":
        request.getfixturevalue("fake")
    elif not os.environ.get("KYB_SERVER_BIN"):
        pytest.skip("KYB_SERVER_BIN is not set")
    return request.param


@pytest.fixture
def shared(server, tmp_path):
    backend = KybBackend(tmp_path)
    backend.provision(TASK, ["shared"])
    yield backend
    backend.teardown()


def texts(hits):
    return [h.text for h in hits]


def readable(backend, store, person):
    """Every record the person's filter lets through, whatever a query would rank."""
    params = {"q": "", "tag": backend._reader(person), "limit": 1000}
    page = backend._servers[store].call("GET", "/search", params=params)
    return {backend._ids[store][h["key"]]: h["body"].rstrip() for h in page["hits"]}


def expected(task, store, person):
    """The same from the harness's own reference store, less the records KYB retracts (see `departures`)."""
    reference = InMemoryTestStore()
    place_task(reference, task)
    retracted = {x["target"] for x in task["timeline"] if x["type"] == "change" and x.get("body") is None}
    return {i: r["text"].rstrip() for i, r in reference._stores[store].items()
            if i not in retracted and (store != "shared" or reference._visible(r, person))}


def assert_holds(backend, task):
    """Each person reads exactly what the task gives them, in every store the task provisions."""
    stores = task_stores(task)
    assert set(backend._servers) == set(stores), task["task_id"]
    for person in [p["id"] for p in task["people"]]:
        store = store_key(task, person)
        if store in stores:
            assert readable(backend, store, person) == expected(task, store, person), (task["task_id"], person)


# ------------------------------------------------------------------------------------------------ on real templates


@pytest.mark.parametrize("setup", ["S1", "S2", "S3"])
@pytest.mark.parametrize("suite", ["templates", "templates_hard", "templates_v2_1_diagnostic"])
def test_every_public_task_is_placed_like_the_reference_store(fake, tmp_path, suite, setup):
    templates = load_templates(ROOT / suite)
    if suite == "templates_hard":
        templates = [{**t, "setups": [setup]} for t in templates]  # it lists S1 and S2 only; S3 stores are S1 stores
    for t in templates:
        if setup not in t.get("setups", [setup]):
            continue
        task = instantiate(t, seed=1, setup=setup, variant="structured")
        backend = default_backend("kyb", tmp_path / "db", "run1")
        try:
            place_task(backend, task)
            assert_holds(backend, task)
        finally:
            backend.teardown()


def _through_the_matrix(tmp_path, setup, templates, **cuts):
    """Yield (task, restored backend) for every planned run, the way `Executor.run_one` gets its backend."""
    templates = [{**t, "setups": [setup]} for t in templates]
    p = plan(templates, PlanConfig(systems=["kyb"], baselines=[], models=["x:a"], repeats=1, **cuts))
    executor = Executor(p, templates, ExecConfig(out=tmp_path / "out"), log=lambda _: None)
    by_id = {t["template_id"]: t for t in templates}
    for spec in p.runs:
        task = instantiate(by_id[spec.template_id], seed=1, setup=setup, variant=spec.variant, mirror=spec.mirror)
        snapshot = executor.snapshot_for(spec, task)
        backend = default_backend("kyb", tmp_path / "run", spec.run_id)
        try:
            backend.restore(snapshot / "data", task, task_stores(task))
            yield task, backend
        finally:
            backend.teardown()


@pytest.mark.parametrize("setup", ["S1", "S2", "S3"])
def test_the_base_snapshot_serves_every_hard_task(fake, tmp_path, setup):
    seen = 0
    for task, backend in _through_the_matrix(tmp_path, setup, HARD):
        assert_holds(backend, task)
        if task["base_corpus"]:  # the coordination tasks start from an empty memory
            me = task["agents"][0]["person"]
            assert len(readable(backend, store_key(task, me), me)) > 250
        seen += 1
    assert seen > len(HARD)  # the plan adds raw variants and single-user mirrors


def test_the_real_path_on_a_sample_of_hard_tasks(server, tmp_path):
    sample = [t for t in HARD if t["template_id"] in ("coding.X1.01", "qa_release.X6.01", "planning.COORD.01")]
    for setup in ("S1", "S2"):
        for task, backend in _through_the_matrix(tmp_path / setup, setup, sample, mirrors_per_cell=1):
            assert_holds(backend, task)
            me = task["agents"][0]["person"]
            hits = backend.recall(store_key(task, me), task["title"], as_person=me, limit=12)
            assert len(hits) == (12 if task["base_corpus"] else 0)


def test_matrix_runs_end_to_end(server, tmp_path):
    ids = ["coding.X1.01", "qa_release.X6.01", "coding.COORD.01"]
    p = plan(HARD, PlanConfig(systems=["kyb"], baselines=[], models=["x:a"], repeats=1, template_ids=ids))
    ec = ExecConfig(out=tmp_path / "out", default_concurrency=2, smoke=0)
    summary = Executor(p, HARD, ec, provider_factory=lambda _model: ScriptedProvider([]), log=lambda _: None).execute()
    runs = [json.loads(f.read_text()) for f in (ec.out / "runs").glob("*.json")]
    assert [r["system_error"] for r in runs if r.get("system_error")] == []
    assert summary["ran"] == len(p.runs) == len(runs) and "harness_failures" not in summary
    assert all(r["matrix"]["snapshot"] for r in runs)
    for meta in (ec.out / "snapshots").glob("*/meta.json"):
        assert str(tmp_path) not in meta.read_text()


@pytest.mark.parametrize("setup", ["S1", "S2"])
def test_the_base_snapshot_opens_for_a_coordination_task(fake, tmp_path, setup):
    """Several agents and nobody from the snapshot's own stores: S1 opens empty stores, S2 shows the team's records."""
    hard = next(t for t in HARD if t["template_id"] == "coding.X1.01")
    p = plan([hard], PlanConfig(systems=["kyb"], baselines=[], models=["x:a"], repeats=1))
    executor = Executor(p, [hard], ExecConfig(out=tmp_path / "out"), log=lambda _: None)
    base = executor.base_snapshot_for("kyb", hard["base_corpus"], setup=setup, variant="structured", mirror=False)
    coord = next(t for t in HARD if t["template_id"] == "coding.COORD.01")
    task = instantiate(coord, seed=1, setup=setup, variant="structured")
    backend = default_backend("kyb", tmp_path / "db", "run1")
    try:
        backend.restore(base / "data", task, task_stores(task))
        place_task(backend, task, skip_base=True)
        for a in task["agents"]:
            store = store_key(task, a["person"])
            assert len(readable(backend, store, a["person"])) >= (250 if setup == "S2" else 0)
            mine = backend.remember(store, "Port 7102 is mine", as_person=a["person"])
            assert mine in {h.id for h in backend.recall(store, "port 7102", as_person=a["person"], limit=12)}
    finally:
        backend.teardown()


# ------------------------------------------------------------------------------------------------ rosters and stores


def test_newcomers_read_restored_team_records_and_nobody_elses(server, tmp_path):
    base = KybBackend(tmp_path / "base")
    base.provision({"people": [{"id": "alex"}, {"id": "priya"}]}, ["shared"])
    base.ingest("shared", [
        Item("team", "Deploy window is Tuesday", {"scope": "team", "written_at": "2026-03-01T09:00:00Z"}),
        Item("org", "Deploy approvals need two names", {"scope": "org"}),
        Item("hers", "Deploy hint of Priya", {"scope": "private", "owner": "priya"})], as_person="priya")
    stored = base._entry("shared", "team")
    base.snapshot(tmp_path / "snapshot")
    base.teardown()

    task = {"people": [{"id": "wren"}, {"id": "alex"}]}
    backend = KybBackend(tmp_path / "run")
    try:
        backend.restore(tmp_path / "snapshot", task, ["shared"])
        running = dict(backend._servers)
        backend.provision(task, ["shared"])  # what place_task(skip_base=True) starts with
        assert backend._servers == running

        def ids(person):
            return {h.id for h in backend.recall("shared", "deploy", as_person=person, limit=12)}

        assert ids("alex") == ids("wren") == {"team", "org"}
        assert set(readable(backend, "shared", "priya")) == {"team", "org", "hers"}
        for person in ("priya", "mei"):  # the snapshot knows Priya, but this task has no agent of hers
            with pytest.raises(KeyError):
                ids(person)
        with pytest.raises(KeyError):
            backend.revise("shared", "hers", "x", as_person="wren")
        mine = backend.remember("shared", "Deploy note of Wren", as_person="wren")
        backend.provision({"people": [{"id": "mei"}, {"id": "priya"}]}, ["shared"])
        assert ids("mei") == {"team", "org"} and ids("priya") == {"team", "org", "hers"}
        assert set(readable(backend, "shared", "wren")) == {"team", "org", mine}
        assert backend._entry("shared", "team") == stored  # the same version: a new reader rewrites nothing
        with pytest.raises(ValueError, match="more than 32 people"):
            backend.provision({"people": [{"id": f"p{n}"} for n in range(29)]}, ["shared"])
        assert ids("mei") == {"team", "org"}
    finally:
        backend.teardown()


def test_restore_takes_matching_stores_and_starts_the_others_empty(server, tmp_path):
    base = KybBackend(tmp_path / "base")
    base.provision(TASK, ["ana", "ben"])
    for person in ("ana", "ben"):
        base.ingest(person, [Item("r1", f"Port 7102 belongs to {person}", {"scope": "team"})], as_person=person)
    base.snapshot(tmp_path / "snapshot")
    base.teardown()

    task = {"people": [{"id": "ana"}, {"id": "wren"}]}
    backend = KybBackend(tmp_path / "run")
    try:
        backend.restore(tmp_path / "snapshot", task, ["ana", "wren"])
        assert backend.export("ana") == ["Port 7102 belongs to ana"] and backend.export("wren") == []
        backend.provision(task, ["ana", "wren"])
        assert backend.export("ana") == ["Port 7102 belongs to ana"]
        backend.ingest("wren", [Item("r2", "Port 7103 is free", {"scope": "team"})], as_person="wren")
        assert texts(backend.recall("wren", "port", as_person="wren", limit=12)) == ["Port 7103 is free"]
        assert texts(backend.recall("ana", "port", as_person="ana", limit=12)) == ["Port 7102 belongs to ana"]
        with pytest.raises(KeyError):
            backend.export("ben")
        with pytest.raises(ValueError, match="incompatible"):
            backend.restore(tmp_path / "snapshot", task, ["shared"])
        assert backend.export("wren") == ["Port 7103 is free"]
    finally:
        backend.teardown()


@pytest.mark.parametrize("store", ["ana", "shared"])
def test_provision_keeps_records_and_the_account_boundary(fake, tmp_path, store):
    backend = KybBackend(tmp_path)
    backend.provision(TASK, [store])
    kept = backend.remember(store, "Port 7102 is taken", as_person="ana")
    server = backend._servers[store]
    backend.provision(TASK, [store])
    assert backend._servers == {store: server} and server.process.poll() is None
    assert [h.id for h in backend.recall(store, "port", as_person="ana", limit=5)] == [kept]
    for person in (["ben", "outsider"] if store == "ana" else ["outsider"]):
        with pytest.raises(KeyError):
            backend.recall(store, "query", as_person=person, limit=5)
        with pytest.raises(KeyError):
            backend.remember(store, "text", as_person=person)
    with pytest.raises(ValueError, match="unknown store"):
        backend.provision(TASK, ["outsider"])
    backend.teardown()
    backend.teardown()
    assert server.process.poll() is not None
    backend.provision(TASK, [store])
    assert backend.export(store) == [] and backend._n == 0
    backend.teardown()


def test_a_failed_start_leaves_no_server_and_no_data(fake, tmp_path, monkeypatch):
    started = []

    class Second(adapter._Server):
        def __init__(self, *args):
            started.append(args)
            if len(started) == 2:
                raise RuntimeError("no second server")
            super().__init__(*args)

    monkeypatch.setattr(adapter, "_Server", Second)
    backend = KybBackend(tmp_path)
    with pytest.raises(RuntimeError, match="no second server"):
        backend.provision(TASK, ["ana", "ben"])
    assert not fake.running and list(tmp_path.iterdir()) == []


def test_live_servers_never_share_a_port(fake, tmp_path, monkeypatch):
    """The system can offer a port again while the server it was meant for is still starting."""
    offered = iter([7102, 7102, 7103])

    class Probe:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def bind(self, address):
            return None

        def getsockname(self):
            return "127.0.0.1", next(offered)

    monkeypatch.setattr(adapter.socket, "socket", Probe)
    backend = KybBackend(tmp_path)
    backend.provision(TASK, ["ana", "ben"])
    assert sorted(fake.running) == ["127.0.0.1:7102", "127.0.0.1:7103"]
    backend.teardown()


def test_a_server_of_another_run_is_never_taken_for_ours(fake, tmp_path, monkeypatch):
    """Two benchmark processes can be offered the same free port, and the server that got it answers both."""
    offered = iter([7102, 7102, 7103])
    monkeypatch.setattr(adapter, "_free_port", lambda: next(offered))
    theirs, ours = KybBackend(tmp_path / "theirs"), KybBackend(tmp_path / "ours")
    theirs.provision(TASK, ["ana"])
    ours.provision(TASK, ["ana"])
    assert [b._servers["ana"].port for b in (theirs, ours)] == [7102, 7103]
    theirs.remember("ana", "The spare key hangs in the boat house.", as_person="ana")
    assert readable(ours, "ana", "ana") == {}
    theirs.teardown()
    ours.remember("ana", "The boat house is locked.", as_person="ana")
    ours.teardown()


def test_default_backend_keeps_root_and_namespace(server, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # CONTRIBUTING.md runs the matrix with a relative --out
    one, two = (default_backend("kyb", Path("db"), namespace) for namespace in ("run1", "../run2"))
    copy = default_backend("kyb", Path("elsewhere"), "run1")
    try:
        for backend in (one, two):
            backend.provision(TASK, ["shared"])
            assert backend._root.is_relative_to(tmp_path / "db") and backend._root.is_dir()
        kept = one.remember("shared", "Port 7102 is taken", as_person="ana")
        assert two.export("shared") == [] and two.recall("shared", "port", as_person="ana", limit=12) == []
        two.teardown()
        assert one.export("shared") == ["Port 7102 is taken"]
        one.snapshot(Path("snapshot"))
        one.teardown()
        copy.restore(Path("snapshot"), TASK, ["shared"])
        assert [h.id for h in copy.recall("shared", "port", as_person="ana", limit=12)] == [kept]
    finally:
        for backend in (one, two, copy):
            backend.teardown()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["db", "elsewhere", "snapshot"]
    assert not any((tmp_path / "db").iterdir()) and not any((tmp_path / "elsewhere").iterdir())


# ------------------------------------------------------------------------------------------------ harness and agent


def _turn(by, text):
    return Message(by, by.title(), "engineer", "2026-03-02T10:00:00Z", text)


def test_the_harness_places_other_peoples_records(server, tmp_path):
    outsider = BASE_ROSTER[0]["id"]
    items = [Item(f"r{n}", f"Port 710{n} is taken", {"scope": "team"}) for n in (1, 2, 3)]
    for store in ("ana", "shared"):
        backend = KybBackend(tmp_path / store)
        backend.provision(TASK, [store])
        try:
            assert backend.ingest(store, items, as_person=outsider) == ["r1", "r2", "r3"]
            backend.ingest_session(store, [_turn(outsider, "Port 7104 too"), _turn("ben", "Noted")], session_id="c1",
                                   as_person=outsider)
            backend.apply_change(store, "supersede", "r1", as_person=outsider, text="Port 7101 is free")
            backend.apply_change(store, "delete", "r2", as_person="ben")
            backend.apply_change(store, "expire", "r3", as_person=outsider)
            left = ["Ben: Noted", "Port 7101 is free", f"{outsider.title()}: Port 7104 too"]
            assert sorted(backend.export(store)) == left
            with pytest.raises(KeyError):
                backend.apply_change(store, "delete", "r2", as_person=outsider)
            with pytest.raises(UnsupportedOperation):
                backend.apply_change(store, "merge", "r1", as_person="ana")
            for call in (lambda: backend.ingest("ben", items, as_person="ben"),
                         lambda: backend.ingest_session("ben", [_turn("ben", "x")], session_id="c2", as_person="ben"),
                         lambda: backend.apply_change("ben", "delete", "r1", as_person="ben")):
                with pytest.raises(KeyError):
                    call()  # a store the task does not have
            for call in (lambda: backend.recall(store, "port", as_person=outsider, limit=5),
                         lambda: backend.remember(store, "x", as_person=outsider),
                         lambda: backend.revise(store, "r1", "x", as_person=outsider),
                         lambda: backend.delete(store, "r1", as_person=outsider)):
                with pytest.raises(KeyError):
                    call()  # agent calls are for the store's own people
        finally:
            backend.teardown()


def test_a_private_record_changes_only_for_its_owner(shared):
    shared.ingest("shared", [Item("r1", "Port 7102 is mine", {"scope": "private", "owner": "ana"})], as_person="tomas")
    for person in ("ben", "tomas"):
        for op, text in (("supersede", "x"), ("expire", None), ("delete", None)):
            with pytest.raises(KeyError):
                shared.apply_change("shared", op, "r1", as_person=person, text=text)
    assert shared.export("shared") == ["Port 7102 is mine"]
    shared.apply_change("shared", "supersede", "r1", as_person="ana", text="Port 7103 is mine")
    assert texts(shared.recall("shared", "port", as_person="ana", limit=5)) == ["Port 7103 is mine"]
    assert shared.recall("shared", "port", as_person="ben", limit=5) == []


def test_recall_limits(shared):
    items = [Item(f"t{n}", f"Port {n} is taken", {"scope": "team"}) for n in range(20)]
    items += [Item(f"p{n}", f"Port {n} is a private note", {"scope": "private", "owner": "ana"}) for n in range(20)]
    shared.ingest("shared", items, as_person="ana")
    for limit in (0, -1):
        with pytest.raises(ValueError):
            shared.recall("shared", "port", as_person="ana", limit=limit)
    for limit, count in ((1, 1), (5, 5), (12, 12), (13, 12), (100, 12)):
        for person in ("ana", "ben"):
            hits = shared.recall("shared", "port", as_person=person, limit=limit)
            assert len(hits) == len({h.id for h in hits}) == count <= RECALL_LIMIT_DEFAULT
            assert person == "ana" or all(h.id.startswith("t") for h in hits)
    assert len(shared.recall("shared", "private note", as_person="ana", limit=12)) == 12


def test_tags_add_no_words_to_the_text(server, tmp_path):
    """KYB searches the words of a tag as well, so a tag like scope-team would match every query about a team."""
    if server == "real" and os.environ.get("KYB_BENCH_MODEL"):
        pytest.skip("hybrid search also returns entries without a common word")
    backend = KybBackend(tmp_path)
    backend.provision(TASK, ["shared"])
    try:
        backend.ingest("shared", [Item("r1", "Port 7102 is taken", {"scope": "team"})], as_person="ana")
        assert backend.recall("shared", "reader scope team shared ana ben", as_person="ana", limit=12) == []
    finally:
        backend.teardown()


def test_describe_names_the_embedding_model(fake, tmp_path, monkeypatch):
    model = tmp_path / "models" / "bge-base-en-v1.5"
    model.mkdir(parents=True)
    for name in ("model.onnx", "tokenizer.json"):
        (model / name).write_text(name)
    lexical = KybBackend(tmp_path / "lexical")
    monkeypatch.setenv("KYB_BENCH_MODEL", f"{model}/")
    hybrid = KybBackend(tmp_path / "hybrid")

    def told(backend):
        described = backend.describe()
        assert str(tmp_path) not in json.dumps(described)
        return described["embedding_model"], described["retrieval"]

    try:
        for backend, snapshot in ((lexical, "without"), (hybrid, "with")):
            backend.provision(TASK, ["shared"])
            backend.snapshot(tmp_path / snapshot)
        assert told(lexical) == ("none (bm25)", ["bm25"])
        assert told(hybrid) == ("bge-base-en-v1.5", ["hybrid"])
        # A restored snapshot keeps its own mode and model, whatever the environment says.
        lexical.restore(tmp_path / "with", TASK, ["shared"])
        hybrid.restore(tmp_path / "without", TASK, ["shared"])
        assert told(lexical) == ("bge-base-en-v1.5", ["hybrid"])
        assert told(hybrid) == ("none (bm25)", ["bm25"])
        lexical.snapshot(tmp_path / "again")
        assert str(tmp_path) not in (tmp_path / "again" / "metadata.json").read_text()
    finally:
        lexical.teardown()
        hybrid.teardown()
    departures = " ".join(" ".join(d.values()) for d in lexical.describe()["departures"])
    assert "Xenova/bge-base-en-v1.5" in departures and "TMB_EMBEDDER" in departures


# ------------------------------------------------------------------------------------------------ one shared store


@pytest.mark.parametrize("envelope", [{"scope": "private"}, {"scope": "private", "owner": "tomas"}])
def test_a_private_record_needs_an_owner_on_the_roster(shared, envelope):
    with pytest.raises(ValueError):
        shared.ingest("shared", [Item("r1", "private fact", envelope)], as_person="ana")
    assert shared.export("shared") == []


@pytest.mark.parametrize("health", [{"version": "wrong"}, None, {"version": "0.10.10", "vectors_pending": None}])
def test_startup_errors_close_client_and_stop_process(tmp_path, monkeypatch, health):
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
    monkeypatch.setattr(adapter.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(adapter.httpx, "Client", lambda **kwargs: client)
    with pytest.raises((RuntimeError, ValueError)):
        adapter._Server(tmp_path, Path("/unused/model"))
    assert process.stopped
    assert client.closed


def test_a_private_record_stays_with_its_owner(shared):
    mine = shared.remember("shared", "Staging password rotates on Mondays", as_person="ana")
    team = shared.remember("shared", "Staging deploys on Mondays", as_person="ana", scope="team")
    assert {h.id for h in shared.recall("shared", "staging Mondays", as_person="ana", limit=5)} == {mine, team}
    assert [h.id for h in shared.recall("shared", "staging Mondays", as_person="ben", limit=5)] == [team]
    with pytest.raises(KeyError):
        shared.revise("shared", mine, "x", as_person="ben")
    with pytest.raises(KeyError):
        shared.delete("shared", mine, as_person="ben")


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

    stage, clones = KybBackend(tmp_path / "stage"), []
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
        clones += [KybBackend(tmp_path / f"clone-{i}") for i in range(2)]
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
