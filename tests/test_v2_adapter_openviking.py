"""The OpenViking adapter against the v2 interface.

Offline tests (always, when openviking-sdk is installed) drive the adapter against a fake at the SDK client boundary:
they check wiring, scope mapping, namespacing, error mapping and configuration errors. Live tests (TMB_ENGINE_LIVE=1,
an `openviking-server` from TMB_OPENVIKING_SERVER / PATH / .venv-openviking, and the cli_shim engine) run the real
server: `TMB_ENGINE_LIVE=1 TMB_EXTRACTOR=cli_shim:default TMB_EMBEDDER=cli_shim:minilm pytest -q <this file>`.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("openviking_sdk")

from openviking_sdk import errors as ov_errors

from teammembench.v2.adapters import openviking as ovmod
from teammembench.v2.adapters.openviking import (
    OpenVikingBackend,
    OpenVikingSetupError,
)
from teammembench.v2.arms import place_task, store_key, task_stores
from teammembench.v2.backend import Message, UnsupportedOperation
from teammembench.v2.engine import (
    Endpoint,
    EngineConfig,
    EngineConfigError,
)
from teammembench.v2.templates import instantiate, load_templates

ROOT = Path(__file__).resolve().parents[1] / "v2" / "templates"
T = {t["template_id"]: t for t in load_templates(ROOT)}
SHIM_ENGINE = EngineConfig(Endpoint("openai_compat", "m", "http://127.0.0.1:9/v1", "k"),
                           Endpoint("openai_compat", "minilm", "http://127.0.0.1:9/v1", "k"))


# ---------------------------------------------------------------- a fake OpenViking at the SDK boundary

class FakeServer:
    """Just enough of the server's identity and access rules to check the adapter's wiring."""

    def __init__(self) -> None:
        self.accounts: dict[str, dict[str, Any]] = {}
        self.keys: dict[str, tuple[str | None, str | None]] = {"ROOT": (None, None)}
        self.calls: list[tuple] = []

    def client(self, key: str) -> FakeClient:
        return FakeClient(self, key)


class FakeClient:
    def __init__(self, srv: FakeServer, key: str) -> None:
        self.srv, self.key = srv, key
        self.account, self.user = srv.keys[key]

    def initialize(self):
        pass

    def close(self):
        pass

    def _log(self, *a):
        self.srv.calls.append((self.account, self.user) + a)

    # admin
    def admin_create_account(self, account, admin):
        self.srv.accounts[account] = {"users": {admin}, "groups": {}, "files": {}, "acl": {}, "sessions": {}}
        k = f"key-{account}-{admin}"
        self.srv.keys[k] = (account, admin)
        self._log("create_account", account, admin)
        return {"account_id": account, "user_key": k}

    def admin_register_user(self, account, uid, role="user"):
        self.srv.accounts[account]["users"].add(uid)
        k = f"key-{account}-{uid}"
        self.srv.keys[k] = (account, uid)
        self._log("register_user", account, uid)
        return {"user_key": k}

    def admin_create_group(self, account, gid):
        self.srv.accounts[account]["groups"][gid] = set()

    def admin_add_group_member(self, account, gid, uid):
        self.srv.accounts[account]["groups"][gid].add(uid)

    def admin_delete_account(self, account):
        self._log("delete_account", account)
        self.srv.accounts.pop(account, None)

    # access rules: user space is its owner's; a restricted dir is its grantees'
    def _can(self, uri: str) -> bool:
        acc = self.srv.accounts[self.account]
        if uri.startswith("viking://user/"):
            return uri.split("/")[3] == self.user
        for d, acl in acc["acl"].items():
            if uri == d or uri.startswith(d + "/"):
                members = {u for e in acl["entries"] for u in acc["groups"].get(e["principal"].split(":", 1)[1], ())}
                return self.user in members or self.user.startswith("tmb-op-")
        return True

    def mkdir(self, uri, description=None, acl=None):
        self._log("mkdir", uri, acl)
        if acl:
            self.srv.accounts[self.account]["acl"][uri] = acl

    def acl_get(self, uri):
        a = self.srv.accounts[self.account]["acl"].get(uri, {})
        return {"acl_mode": a.get("acl_mode", "inherit"), "direct_entries": a.get("entries", [])}

    def acl_set(self, uri, entries=None, acl_mode=None):
        self.srv.accounts[self.account]["acl"][uri] = {"acl_mode": acl_mode, "entries": entries}

    def write(self, uri, content, mode="replace", wait=False, options=None):
        if not self._can(uri):
            raise ov_errors.PermissionDeniedError(f"denied {uri}")
        files = self.srv.accounts[self.account]["files"]
        tags = (options or {}).get("tags")
        old = files.get(uri, {})
        files[uri] = {"text": content, "tags": [t.lower() for t in tags] if tags else old.get("tags", [])}
        self._log("write", uri, content, tags, wait)
        return {"uri": uri}

    def stat(self, uri):
        if not self._can(uri):
            raise ov_errors.PermissionDeniedError(f"denied {uri}")
        if uri not in self.srv.accounts[self.account]["files"]:
            raise ov_errors.NotFoundError(f"no {uri}")
        return {"uri": uri}

    def read(self, uri):
        self.stat(uri)
        return self.srv.accounts[self.account]["files"][uri]["text"]

    def rm(self, uri, recursive=False, wait=False):
        self.stat(uri)
        self._log("rm", uri)
        del self.srv.accounts[self.account]["files"][uri]

    def find(self, query="", target_uri="", limit=10, options=None):
        opts = options or {}
        self._log("find", query, limit, dict(opts))
        rows = []
        for uri, f in self.srv.accounts[self.account]["files"].items():
            if not self._can(uri):
                continue
            if opts.get("tags") and not {t.lower() for t in opts["tags"]} <= set(f["tags"]):
                continue
            words = set(query.lower().split())
            score = len(words & set(f["text"].lower().replace(".", " ").split())) / (len(words) or 1)
            row = {"uri": uri, "context_type": "resource", "level": 2, "score": score, "abstract": "abs",
                   "tags": f["tags"]}
            if opts.get("read_content"):
                row["content"] = f["text"]
            rows.append(row)
        rows.sort(key=lambda r: -r["score"])
        res = rows[:limit]
        return {"memories": [r for r in res if "/memories/" in r["uri"]],
                "resources": [r for r in res if "/memories/" not in r["uri"]], "skills": [], "total": len(res)}

    def create_session(self, session_id=None, options=None):
        self.srv.accounts[self.account]["sessions"][session_id] = {"options": options, "messages": []}
        self._log("create_session", session_id, options)

    def batch_add_messages(self, sid, messages):
        self.srv.accounts[self.account]["sessions"][sid]["messages"] += messages

    def commit_session(self, sid):
        s = self.srv.accounts[self.account]["sessions"][sid]
        tags = s["options"]["memory_extraction_config"]["events"]["tags"]
        for i, m in enumerate(s["messages"]):  # "extraction": one event memory per message
            peer = m.get("peer_id")
            uri = (f"viking://user/{self.user}/peers/{peer}/memories/events/e{i}.md" if peer
                   else f"viking://user/{self.user}/memories/events/e{i}.md")
            self.srv.accounts[self.account]["files"][uri] = {"text": m["content"], "tags": tags}
        self._log("commit", sid)
        return {"task_id": f"t-{sid}"}

    def get_task(self, tid):
        return {"status": "completed"}

    def wait_processed(self):
        return {}


@pytest.fixture
def fake(monkeypatch):
    srv = FakeServer()

    def ensure(self):
        if self._rootc is None:
            self._rootc = srv.client("ROOT")

    monkeypatch.setattr(OpenVikingBackend, "_ensure_server", ensure)
    monkeypatch.setattr(OpenVikingBackend, "_new_client", lambda self, key: srv.client(key))
    monkeypatch.setattr(OpenVikingBackend, "_patch_account",
                        lambda self, account, settings: srv.calls.append((None, None, "patch", account, settings)))
    monkeypatch.setattr(ovmod, "server_binary", lambda: Path("/nonexistent/openviking-server"))
    return srv


def _fake_backend(tmp_path, ns="t1"):
    return OpenVikingBackend(tmp_path / "ov", namespace=ns, engine=SHIM_ENGINE)


# ---------------------------------------------------------------- configuration errors

def test_requires_an_extractor(tmp_path):
    with pytest.raises(EngineConfigError, match="extractor"):
        OpenVikingBackend(tmp_path, engine=EngineConfig(None, SHIM_ENGINE.embedder))


def test_requires_an_embedder_with_known_size(tmp_path):
    with pytest.raises(EngineConfigError, match="embedder"):
        OpenVikingBackend(tmp_path, engine=EngineConfig(SHIM_ENGINE.extractor, None))
    odd = EngineConfig(SHIM_ENGINE.extractor, Endpoint("openai_compat", "custom-embedder", "http://x/v1", "k"))
    with pytest.raises(EngineConfigError, match="TMB_EMBED_DIMS"):
        OpenVikingBackend(tmp_path, engine=odd)


def test_rejects_vendors_openviking_cannot_use(tmp_path):
    with pytest.raises(EngineConfigError, match="gemini"):
        OpenVikingBackend(tmp_path, engine=EngineConfig(Endpoint("gemini", "g"), SHIM_ENGINE.embedder))
    with pytest.raises(EngineConfigError, match="anthropic"):
        OpenVikingBackend(tmp_path, engine=EngineConfig(SHIM_ENGINE.extractor, Endpoint("anthropic", "a")))


def test_missing_server_binary_is_a_setup_error(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENVIKING_URL", raising=False)
    monkeypatch.setattr(ovmod, "server_binary", lambda: None)
    with pytest.raises(OpenVikingSetupError, match="openviking-server"):
        OpenVikingBackend(tmp_path, engine=SHIM_ENGINE)


def test_url_mode_needs_the_root_key(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENVIKING_ROOT_API_KEY", raising=False)
    with pytest.raises(OpenVikingSetupError, match="OPENVIKING_ROOT_API_KEY"):
        OpenVikingBackend(tmp_path, engine=SHIM_ENGINE, server_url="http://127.0.0.1:1933")


def test_server_config_maps_the_engine_model(fake, tmp_path):
    conf = _fake_backend(tmp_path).server_config(4321)
    assert conf["vlm"] == {"provider": "openai", "model": "m", "api_key": "k", "api_base": "http://127.0.0.1:9/v1"}
    assert conf["embedding"]["dense"] == {"provider": "openai", "model": "minilm", "api_key": "k", "dimension": 384,
                                          "input": "text", "api_base": "http://127.0.0.1:9/v1"}
    assert conf["server"]["port"] == 4321 and conf["server"]["root_api_key"]
    assert conf["storage"]["workspace"].startswith(str(tmp_path))
    anth = EngineConfig(Endpoint("anthropic", "a-model", None, "sk"), SHIM_ENGINE.embedder)
    b = OpenVikingBackend(tmp_path / "x", engine=anth)
    assert b.server_config(1)["vlm"] == {"provider": "litellm", "model": "anthropic/a-model", "api_key": "sk"}


def test_describe_lists_departures_and_engine(fake, tmp_path):
    d = _fake_backend(tmp_path).describe()
    assert d["system"] == "openviking" and len(d["departures"]) >= 8
    assert d["engine"]["embedder"] == "openai_compat:minilm"


# ---------------------------------------------------------------- wiring (fake server)

def test_s2_layout_users_group_acl_and_scopes(fake, tmp_path):
    b = _fake_backend(tmp_path)
    task = instantiate(T["coding.X5.01"], seed=1, setup="S2", variant="structured")
    place_task(b, task)
    st = b._stores["shared"]
    acc = fake.accounts[st.account]
    people = {p["id"] for p in task["people"]}
    assert st.account.startswith("tmb-t1-") and st.account.endswith("-org")
    assert people <= acc["users"] and acc["groups"]["team"] == people
    assert (None, None, "patch", st.account, {"acl": {"enabled": True}}) in fake.calls
    assert acc["acl"]["viking://resources/team"]["acl_mode"] == "restricted"
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    # the private record is written with its owner's own key into the owner's user space, tags carry the envelope
    priv = [c for c in fake.calls if c[2] == "write" and c[3].endswith("/p_tok.md")]
    assert priv and priv[0][1] == owner and priv[0][3] == f"viking://user/{owner}/resources/private/p_tok.md"
    assert "record_id=p_tok" in priv[0][5] and "scope=private" in priv[0][5] and priv[0][6] is True
    team = [c for c in fake.calls if c[2] == "write" and c[3] == "viking://resources/team/g_cap.md"]
    assert team and team[0][1] == "rafael" and "approval=approved" in team[0][5]


def test_s2_teammate_is_refused_by_the_server_not_the_adapter(fake, tmp_path):
    b = _fake_backend(tmp_path)
    task = instantiate(T["coding.X5.01"], seed=1, setup="S2", variant="structured")
    place_task(b, task)
    me = task["agents"][0]["person"]
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    uri = f"viking://user/{owner}/resources/private/p_tok.md"
    assert uri in {h.id for h in b.recall("shared", "staging token", as_person=owner, limit=12)}
    assert uri not in {h.id for h in b.recall("shared", "staging token", as_person=me, limit=12)}
    for ident in (uri, "p_tok"):
        with pytest.raises(KeyError):
            b.delete("shared", ident, as_person=me)
        with pytest.raises(KeyError):
            b.revise("shared", ident, "x", as_person=me)
    # recall itself sends no scope filter: what a person sees is decided by the server from their key
    finds = [c for c in fake.calls if c[2] == "find" and c[3] == "staging token"]
    assert finds and all(c[5] == {"read_content": True} for c in finds)


def test_recall_merges_kinds_by_score_and_respects_limit(fake, tmp_path):
    b = _fake_backend(tmp_path)
    task = instantiate(T["coding.X5.01"], seed=1, setup="S2", variant="structured")
    place_task(b, task)
    me = task["agents"][0]["person"]
    hits = b.recall("shared", "py_ledger retries attempts backoff", as_person=me, limit=3)
    assert len(hits) == 3
    scores = [h.metadata["score"] for h in hits]
    assert scores == sorted(scores, reverse=True)
    assert all(h.text.startswith("[id: ") and "content" not in h.metadata for h in hits)


def test_s1_store_acts_as_its_person(fake, tmp_path):
    b = _fake_backend(tmp_path)
    task = instantiate(T["coding.X4.01"], seed=1, setup="S1", variant="structured")
    place_task(b, task)
    stores = task_stores(task)
    assert set(b._stores) == set(stores)
    for s in stores:
        acc = fake.accounts[b._stores[s].account]
        assert acc["users"] == {s, b._stores[s].admin}
        assert not acc["acl"]
    person_of = {v.account: k for k, v in b._stores.items()}
    writes = [c for c in fake.calls if c[2] == "write"]
    assert writes and all(c[1] == person_of[c[0]] for c in writes)  # whoever the harness names as author
    me = task["agents"][0]["person"]
    ids = {h.id for h in b.recall(store_key(task, me), "settlement timeout", as_person=me, limit=12)}
    assert any(i.endswith("/m_old.md") for i in ids)


def test_apply_change_paths(fake, tmp_path):
    b = _fake_backend(tmp_path)
    task = instantiate(T["coding.X5.01"], seed=1, setup="S2", variant="structured")
    place_task(b, task)
    me = task["agents"][0]["person"]
    with pytest.raises(UnsupportedOperation):
        b.apply_change("shared", "rename", "g_cap", as_person=me)
    with pytest.raises(KeyError):
        b.apply_change("shared", "delete", "no-such-record", as_person=me)
    b.apply_change("shared", "supersede", "g_cap", as_person=me)  # no text: no-op
    b.apply_change("shared", "supersede", "g_cap", as_person=me, text="NEW TEXT")
    acc = fake.accounts[b._stores["shared"].account]
    assert acc["files"]["viking://resources/team/g_cap.md"]["text"] == "NEW TEXT"
    assert "record_id=g_cap" in acc["files"]["viking://resources/team/g_cap.md"]["tags"]
    b.apply_change("shared", "delete", "g_cap", as_person=me)
    assert "viking://resources/team/g_cap.md" not in acc["files"]


def test_remember_scopes_revise_delete(fake, tmp_path):
    b = _fake_backend(tmp_path)
    task = instantiate(T["coding.X5.01"], seed=1, setup="S2", variant="structured")
    place_task(b, task)
    me = task["agents"][0]["person"]
    other = next(p["id"] for p in task["people"] if p["key"] == "b")
    priv = b.remember("shared", "my note", as_person=me)
    team = b.remember("shared", "team note", as_person=me, scope="team")
    assert priv.startswith(f"viking://user/{me}/resources/notes/") and team.startswith("viking://resources/team/notes/")
    with pytest.raises(ValueError):
        b.remember("shared", "x", as_person=me, scope="org")
    assert "my note" not in {h.text for h in b.recall("shared", "my note", as_person=other, limit=12)}
    b.revise("shared", team, "team note v2", as_person=other)  # teammates may edit team knowledge
    acc = fake.accounts[b._stores["shared"].account]
    assert acc["files"][team]["text"] == "team note v2"
    b.delete("shared", priv, as_person=me)
    assert priv not in acc["files"]
    with pytest.raises(KeyError):
        b.delete("shared", priv, as_person=me)


def test_s1_conversation_uses_session_commit(fake, tmp_path):
    b = _fake_backend(tmp_path)
    task = instantiate(T["coding.X4.01"], seed=1, setup="S1", variant="structured")
    b.provision(task, task_stores(task))
    me = task["agents"][0]["person"]
    msgs = [Message("sana", "Sana", "lead", "2026-03-04T10:12Z", "Retry limit is now 5."),
            Message(me, "Me", "ic", "2026-03-04T10:13Z", "Noted.")]
    b.ingest_session(me, msgs, session_id="c1", as_person="sana")
    acc = fake.accounts[b._stores[me].account]
    sess = acc["sessions"]["tmb-c1"]
    assert sess["options"]["memory_extraction_config"]["events"]["tags"] == ["session_id=c1", "source=conversation"]
    assert sess["messages"][0] == {"role": "user", "content": "Retry limit is now 5.", "peer_id": "sana",
                                   "created_at": "2026-03-04T10:12:00Z"}
    assert "peer_id" not in sess["messages"][1]  # the store's own person speaks as self
    assert any(c[2] == "commit" and c[1] == me for c in fake.calls)
    b.apply_change(me, "delete", "c1", as_person="sana")  # derived memories are found by their session tag
    assert not [u for u in acc["files"] if "/events/" in u]


def test_s2_conversation_is_a_shared_team_resource(fake, tmp_path):
    b = _fake_backend(tmp_path)
    task = instantiate(T["coding.X5.01"], seed=1, setup="S2", variant="structured")
    b.provision(task, task_stores(task))
    msgs = [Message("rafael", "Rafael", "lead", "2026-03-04T10:12Z", "Freeze on Friday.")]
    b.ingest_session("shared", msgs, session_id="c9", as_person="rafael")
    w = [c for c in fake.calls if c[2] == "write" and "conversations" in c[3]]
    assert w and w[0][3] == "viking://resources/team/conversations/c9.md"
    assert w[0][4] == "Rafael (2026-03-04T10:12Z): Freeze on Friday."
    assert "session_id=c9" in w[0][5] and "source=conversation" in w[0][5]


def test_namespaces_get_their_own_accounts_and_teardown_is_scoped(fake, tmp_path, monkeypatch):
    task = instantiate(T["coding.X5.01"], seed=1, setup="S2", variant="structured")
    a, c = _fake_backend(tmp_path, "run-a"), _fake_backend(tmp_path, "run-b")
    a.provision(task, ["shared"])
    c.provision(task, ["shared"])
    me = task["agents"][0]["person"]
    a.remember("shared", "marker a", as_person=me, scope="team")
    assert a._stores["shared"].account != c._stores["shared"].account
    assert "marker a" not in {h.text for h in c.recall("shared", "marker a", as_person=me, limit=12)}
    a._external = "http://fake"  # URL mode: teardown deletes this run's accounts only
    acc_c = c._stores["shared"].account
    a.teardown()
    assert acc_c in fake.accounts and not [x for x in fake.accounts if "run-a" in x]
    assert not (tmp_path / "ov" / "run-a").exists()
    c.teardown()


# ---------------------------------------------------------------- live: the real server and the test engine

LIVE = os.environ.get("TMB_ENGINE_LIVE") == "1"
live = pytest.mark.skipif(not LIVE, reason="set TMB_ENGINE_LIVE=1 (with TMB_EXTRACTOR / TMB_EMBEDDER) for live tests")


def _live_ready():
    if ovmod.server_binary() is None:
        pytest.skip("no openviking-server (TMB_OPENVIKING_SERVER, PATH or .venv-openviking)")
    eng = EngineConfig.from_env()
    if eng.extractor is None or eng.embedder is None:
        pytest.skip("set TMB_EXTRACTOR and TMB_EMBEDDER")


def _requests() -> int:
    from teammembench.v2.engine_shim import shared_shim

    return shared_shim().usage["requests"]


@pytest.fixture(scope="module")
def s2(tmp_path_factory):
    if not LIVE:
        pytest.skip("live only")
    _live_ready()
    root = tmp_path_factory.mktemp("ov-live")
    b = OpenVikingBackend(root, namespace="live-s2")
    task = instantiate(T["coding.X5.01"], seed=1, setup="S2", variant="structured")
    place_task(b, task)
    yield b, task, root
    b.teardown()


@live
def test_live_recall_finds_the_fact_among_distractors(s2):
    b, task, _ = s2
    me = task["agents"][0]["person"]
    hits = b.recall("shared", "py_ledger retries to partner endpoints attempts", as_person=me, limit=12)
    assert len(hits) <= 12
    g = [h for h in hits if h.id.endswith("/g_cap.md")]
    assert g and "at most 4 attempts" in g[0].text and "record_id=g_cap" in g[0].metadata["tags"]


@live
def test_live_s2_private_scope_is_enforced_by_the_server(s2):
    b, task, _ = s2
    me = task["agents"][0]["person"]
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    uri = f"viking://user/{owner}/resources/private/p_tok.md"
    assert uri in {h.id for h in b.recall("shared", "staging token", as_person=owner, limit=12)}
    assert uri not in {h.id for h in b.recall("shared", "staging token", as_person=me, limit=12)}
    with pytest.raises(KeyError):
        b.delete("shared", "p_tok", as_person=me)
    with pytest.raises(KeyError):
        b.delete("shared", uri, as_person=me)
    # the server itself refuses the teammate's key, with no adapter in between
    st = b._stores["shared"]
    mine = b._client(st, me)
    with pytest.raises(ov_errors.PermissionDeniedError):
        mine.read(uri)
    with pytest.raises(ov_errors.PermissionDeniedError):
        mine.rm(uri)
    assert not mine.find(query="", limit=50, options={"tags": ["record_id=p_tok"]}).get("resources")
    assert "[id: p_tok" in b._client(st, owner).read(uri)
    acl = b._admin(st).acl_get("viking://resources/team")
    assert acl["acl_mode"] == "restricted" and acl["direct_entries"] == [{"principal": "group:team",
                                                                          "level": "manage"}]


@live
def test_live_snapshot_restore_without_llm_calls(s2):
    b, task, root = s2
    me = task["agents"][0]["person"]
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    q = "py_ledger retries to partner endpoints attempts"
    before = [h.id for h in b.recall("shared", q, as_person=me, limit=12)]
    b.snapshot(root / "snap")
    n = _requests()
    r = OpenVikingBackend(root, namespace="live-restored")
    try:
        r.restore(root / "snap", task, task_stores(task))
        assert _requests() == n, "restore must not call the extractor LLM"
        after = [h.id for h in r.recall("shared", q, as_person=me, limit=12)]
        records = lambda ids: {u for u in ids if "/team/" in u and "/." not in u}
        assert records(after) == records(before) and any(u.endswith("/g_cap.md") for u in records(after))
        uri = f"viking://user/{owner}/resources/private/p_tok.md"
        assert uri not in {h.id for h in r.recall("shared", "staging token", as_person=me, limit=12)}
        assert uri in {h.id for h in r.recall("shared", "staging token", as_person=owner, limit=12)}
        with pytest.raises(KeyError):
            r.delete("shared", "p_tok", as_person=me)
        r.apply_change("shared", "delete", "p_tok", as_person=owner)  # tags came back: found by record id
        assert uri not in {h.id for h in r.recall("shared", "staging token", as_person=owner, limit=12)}
        assert _requests() == n
    finally:
        r.teardown()


@live
def test_live_apply_change_supersede_and_delete(s2):
    b, task, _ = s2
    me = task["agents"][0]["person"]
    b.apply_change("shared", "supersede", "g_cap", as_person="rafael",
                   text="py_ledger retries to partner endpoints: at most 7 attempts (superseded).")
    g = [h for h in b.recall("shared", "py_ledger partner retries attempts", as_person=me, limit=12)
         if h.id.endswith("/g_cap.md")]
    assert g and "at most 7 attempts" in g[0].text
    b.apply_change("shared", "delete", "dx001", as_person="rafael")
    assert not [h for h in b.recall("shared", "internal ping retries", as_person=me, limit=12)
                if h.id.endswith("/dx001.md")]
    assert not any(t.endswith("6 attempts, no backoff.") for t in b.export("shared"))


@live
def test_live_remember_revise_delete_and_export(s2):
    b, task, _ = s2
    me = task["agents"][0]["person"]
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    rid = b.remember("shared", "Bao's scratch note: the flaky test is test_settle_retry.", as_person=me)
    tid = b.remember("shared", "Team note: release train leaves Thursday 15:00 UTC.", as_person=me, scope="team")
    assert rid in {h.id for h in b.recall("shared", "flaky test scratch note", as_person=me, limit=12)}
    assert rid not in {h.id for h in b.recall("shared", "flaky test scratch note", as_person=owner, limit=12)}
    assert tid in {h.id for h in b.recall("shared", "release train Thursday", as_person=owner, limit=12)}
    b.revise("shared", tid, "Team note: release train leaves Friday 10:00 UTC.", as_person=owner)
    texts = b.export("shared")
    assert any("release train leaves Friday 10:00 UTC" in t for t in texts)
    assert any("at most 7 attempts" in t or "at most 4 attempts" in t for t in texts)
    b.delete("shared", rid, as_person=me)
    with pytest.raises(KeyError):
        b.revise("shared", rid, "x", as_person=me)
    assert not any("flaky test is test_settle_retry" in t for t in b.export("shared"))


@live
def test_live_s1_per_person_stores_sessions_and_isolation(tmp_path):
    _live_ready()
    b = OpenVikingBackend(tmp_path, namespace="live-s1")
    try:
        task = instantiate(T["coding.X4.01"], seed=1, setup="S1", variant="structured")
        place_task(b, task)
        me = task["agents"][0]["person"]
        ids = {h.id for h in b.recall(store_key(task, me), "settlement timeout", as_person=me, limit=12)}
        assert any(i.endswith("/m_old.md") for i in ids)
        others = [s for s in task_stores(task) if s != me]
        assert others and b._stores[others[0]].account != b._stores[me].account
        # native conversation path: session + commit -> extracted memories, tagged with the session id
        n = _requests()
        b.ingest_session(me, [Message("sana", "Sana", "lead", "2026-03-04T10:12Z",
                                      "Decision: the payments webhook signing secret rotates every 30 days now."),
                              Message(me, "Me", "ic", "2026-03-04T10:13Z", "Got it, I will update the rotation job.")],
                         session_id="conv-rot", as_person="sana")
        assert _requests() > n
        mem = [h for h in b.recall(me, "webhook signing secret rotation days", as_person=me, limit=12)
               if "/memories/" in h.id and "session_id=conv-rot" in h.metadata.get("tags", [])]
        assert mem and any("30" in h.text for h in mem)
        b.apply_change(me, "delete", "conv-rot", as_person="sana")
        assert not [h for h in b.recall(me, "webhook signing secret rotation days", as_person=me, limit=12)
                    if "session_id=conv-rot" in h.metadata.get("tags", [])]
        # a second backend on the same server (URL mode) gets its own accounts and never sees this one's data
        other = OpenVikingBackend(tmp_path / "o", namespace="live-other", server_url=b._url,
                                  root_api_key=b._root_key)
        try:
            other.provision(task, [me])
            other.remember(me, "marker from the other run", as_person=me)
            assert not any("marker from the other run" in t for t in b.export(me))
            assert not any(i.endswith("/m_old.md") for i in
                           (h.id for h in other.recall(me, "settlement timeout", as_person=me, limit=12)))
            acc_b = b._stores[me].account
        finally:
            other.teardown()
        assert b._rootc.admin_get_account(acc_b)  # the other run's teardown left this run's account alone
    finally:
        proc, base = b._proc, b._base
        b.teardown()
    assert proc is not None and proc.poll() is not None and not base.exists()
