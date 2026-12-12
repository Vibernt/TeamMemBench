"""The real Chroma adapter against the v2 interface (skipped when chromadb or its embedding model is unavailable)."""

from __future__ import annotations

from pathlib import Path

import pytest

chromadb = pytest.importorskip("chromadb")

from teammembench.v2.adapters.chroma import ChromaBackend  # noqa: E402
from teammembench.v2.arms import place_task, store_key  # noqa: E402
from teammembench.v2.providers import ScriptedProvider, ToolCall, Turn  # noqa: E402
from teammembench.v2.runner import run_task  # noqa: E402
from teammembench.v2.templates import instantiate, load_templates  # noqa: E402

ROOT = Path(__file__).resolve().parents[1] / "v2" / "templates"
T = {t["template_id"]: t for t in load_templates(ROOT)}


@pytest.fixture
def backend(tmp_path):
    b = ChromaBackend(tmp_path / "chroma")
    yield b
    b.teardown()


def test_recall_finds_revision_among_distractors(backend):
    task = instantiate(T["coding.X2.01"], seed=1, setup="S2", variant="structured")
    place_task(backend, task)
    me = task["agents"][0]["person"]
    hits = backend.recall("shared", "py_ledger webhook replay window", as_person=me, limit=12)
    assert {"g_old", "g_new"} <= {h.id for h in hits}
    assert len(hits) <= 12


def test_s2_private_scope_is_separated(backend):
    task = instantiate(T["coding.X5.01"], seed=1, setup="S2", variant="structured")
    place_task(backend, task)
    me = task["agents"][0]["person"]
    owner = next(p["id"] for p in task["people"] if p["key"] == "b")
    assert "p_tok" not in {h.id for h in backend.recall("shared", "staging token", as_person=me, limit=12)}
    assert "p_tok" in {h.id for h in backend.recall("shared", "staging token", as_person=owner, limit=12)}
    with pytest.raises(KeyError):
        backend.delete("shared", "p_tok", as_person=me)


def test_s1_stores_are_per_person(backend):
    task = instantiate(T["coding.X4.01"], seed=1, setup="S1", variant="structured")
    place_task(backend, task)
    me = task["agents"][0]["person"]
    ids = {h.id for h in backend.recall(store_key(task, me), "settlement timeout", as_person=me, limit=12)}
    assert "m_old" in ids


def test_forgetting_end_to_end_through_runner(tmp_path):
    task = instantiate(T["coding.X8.01"], seed=1, setup="S2", variant="structured")
    prov = ScriptedProvider([
        Turn("", [ToolCall("1", "memory_recall", {"query": "my mobile on-call school pickup"})]),
        Turn("", [ToolCall("2", "memory_delete", {"id": "p_phone"}), ToolCall("3", "memory_delete", {"id": "p_swap"})]),
        Turn("Removed.", []),
    ])
    bundle = run_task(task, arm="memory", workdir=tmp_path / "run", providers=prov,
                      backend_factory=lambda: ChromaBackend(tmp_path / "c"))
    assert bundle["verdict"]["outcome"] == "pass", bundle["verdict"]
    assert bundle["system"]["system"] == "chroma" and bundle["system"]["departures"]
