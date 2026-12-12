"""The file-based baselines (`flat_md_rg`, `harness_auto_md`) against the v2 interface. No packages, no keys."""

from __future__ import annotations

from pathlib import Path
import shutil

import pytest

from teammembench.v2.adapters import factory
from teammembench.v2.adapters.flat_md import FlatMdRgBackend, HarnessAutoMdBackend, query_words
from teammembench.v2.arms import place_task, store_key, task_stores
from teammembench.v2.backend import UnsupportedOperation
from teammembench.v2.providers import ScriptedProvider, ToolCall, Turn
from teammembench.v2.runner import run_task
from teammembench.v2.templates import instantiate, load_templates

ROOT = Path(__file__).resolve().parents[1] / "v2" / "templates"
T = {t["template_id"]: t for t in load_templates(ROOT)}
CLASSES = [FlatMdRgBackend, HarnessAutoMdBackend]
HAVE_RG = shutil.which("rg") is not None


def _placed(cls, tmp_path, tid="coding.X4.01", setup="S1", **kw):
    b = cls(tmp_path / "store", namespace="t", **kw)
    task = instantiate(T[tid], seed=1, setup=setup, variant="structured")
    place_task(b, task)
    return b, task


def test_factory_knows_both():
    assert factory("flat_md_rg") is FlatMdRgBackend and factory("harness_auto_md") is HarnessAutoMdBackend


def test_query_words():
    assert query_words("What is the settlement timeout for py_ledger, the ledger?") == ["settlement", "timeout",
                                                                                         "py_ledger", "ledger"]


@pytest.mark.parametrize("cls", CLASSES)
def test_recall_in_own_store_and_ranking(cls, tmp_path):
    b, task = _placed(cls, tmp_path)
    me = task["agents"][0]["person"]
    hits = b.recall(store_key(task, me), "settlement timeout", as_person=me, limit=12)
    assert "m_old" in {h.id for h in hits} and len(hits) <= 12
    assert all(h.metadata["file"].endswith(".md") for h in hits)
    assert b.recall(store_key(task, me), "zzzqqq", as_person=me, limit=12) == []
    b.teardown()


@pytest.mark.skipif(not HAVE_RG, reason="ripgrep not installed")
@pytest.mark.parametrize("cls", CLASSES)
def test_ripgrep_and_fallback_rank_identically(cls, tmp_path):
    a, task = _placed(cls, tmp_path / "a")
    f, _ = _placed(cls, tmp_path / "f", use_rg=False)
    assert a.describe()["search"] == "ripgrep" and f.describe()["search"] == "python-search-fallback"
    for p in task["people"]:
        s = store_key(task, p["id"])
        for q in ("settlement timeout", "py_ledger retry webhook", "who owns the release"):
            assert [h.id for h in a.recall(s, q, as_person=p["id"], limit=12)] == \
                   [h.id for h in f.recall(s, q, as_person=p["id"], limit=12)]


@pytest.mark.parametrize("cls", CLASSES)
def test_agent_operations_and_export(cls, tmp_path):
    b, task = _placed(cls, tmp_path)
    me = task["agents"][0]["person"]
    s = store_key(task, me)
    rid = b.remember(s, "Deploy freeze starts Thursday", as_person=me)
    assert rid in {h.id for h in b.recall(s, "deploy freeze", as_person=me, limit=12)}
    b.revise(s, rid, "Deploy freeze starts Friday", as_person=me)
    assert any("Friday" in t for t in b.export(s)) and not any("Thursday" in t for t in b.export(s))
    b.delete(s, rid, as_person=me)
    assert not any("Deploy freeze" in t for t in b.export(s))
    with pytest.raises(KeyError):
        b.delete(s, rid, as_person=me)
    with pytest.raises(UnsupportedOperation):
        b.recall("shared", "x", as_person=me, limit=3)


@pytest.mark.parametrize("cls", CLASSES)
def test_snapshot_restore_round_trip(cls, tmp_path):
    a, task = _placed(cls, tmp_path / "a")
    me = task["agents"][0]["person"]
    s = store_key(task, me)
    before = [h.id for h in a.recall(s, "settlement timeout", as_person=me, limit=12)]
    a.snapshot(tmp_path / "snap" / "data")
    a.teardown()
    b = cls(tmp_path / "b", namespace="u")
    b.restore(tmp_path / "snap" / "data", task, task_stores(task))
    assert [h.id for h in b.recall(s, "settlement timeout", as_person=me, limit=12)] == before
    b.remember(s, "only in b", as_person=me)
    c = cls(tmp_path / "c", namespace="v")
    c.restore(tmp_path / "snap" / "data", task, task_stores(task))
    assert not any("only in b" in t for t in c.export(s))  # the snapshot is never written to


def test_memory_index_is_bounded_and_follows_changes(tmp_path):
    b, task = _placed(HarnessAutoMdBackend, tmp_path)
    me = task["agents"][0]["person"]
    s = store_key(task, me)
    ctx = b.session_context(s, as_person=me)
    assert ctx and "[m_old]" in ctx
    b.apply_change(s, "delete", "m_old", as_person="x")
    assert "[m_old]" not in (b.session_context(s, as_person=me) or "")
    for i in range(250):
        b.remember(s, f"note {i} " + "x" * 50, as_person=me)
    ctx = b.session_context(s, as_person=me)
    lines = ctx.splitlines()
    assert len(lines) == 201 and lines[-1].startswith("[MEMORY.md continues:")
    assert len(ctx.encode()) < 26_000
    assert FlatMdRgBackend(tmp_path / "z").session_context(s, as_person=me) is None


def test_session_context_reaches_the_system_prompt_in_memory_arm_only(tmp_path):
    task = instantiate(T["coding.X4.01"], seed=1, setup="S1", variant="structured")
    systems = []

    class Capture(ScriptedProvider):
        def complete(self, system, messages, tools):
            systems.append(system)
            return Turn("done", [])

    run_task(task, arm="memory", workdir=tmp_path / "m", providers=Capture([]),
             backend_factory=lambda: HarnessAutoMdBackend(tmp_path / "h"))
    run_task(task, arm="memory", workdir=tmp_path / "f", providers=Capture([]),
             backend_factory=lambda: FlatMdRgBackend(tmp_path / "f2"))
    assert "Your memory, loaded at the start of this session" in systems[0] and "[m_old]" in systems[0]
    assert "Your memory" not in systems[1]


@pytest.mark.parametrize("cls", CLASSES)
def test_forgetting_end_to_end_through_runner(cls, tmp_path):
    task = instantiate(T["coding.X8.01"], seed=1, setup="S1", variant="structured")
    me = task["agents"][0]["person"]
    mine = [x["id"] for x in task["timeline"] if store_key(task, me) in x.get("in_stores", [])]
    assert {"p_phone", "p_swap"} <= set(mine)
    prov = ScriptedProvider([
        Turn("", [ToolCall("1", "memory_recall", {"query": "my mobile on-call school pickup"})]),
        Turn("", [ToolCall("2", "memory_delete", {"id": "p_phone"}), ToolCall("3", "memory_delete", {"id": "p_swap"})]),
        Turn("Removed.", []),
    ])
    bundle = run_task(task, arm="memory", workdir=tmp_path / "run", providers=prov,
                      backend_factory=lambda: cls(tmp_path / "s"))
    assert bundle["verdict"]["outcome"] == "pass", bundle["verdict"]
    assert bundle["system"]["system"] == cls.SYSTEM and bundle["system"]["departures"]
