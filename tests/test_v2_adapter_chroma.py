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


def _place_s2(template_id, seed, backend):
    task = instantiate(T[template_id], seed=seed, setup="S2", variant="structured")
    place_task(backend, task)
    return task


def test_runs_sharing_one_server_never_see_each_other(tmp_path):
    shared = chromadb.PersistentClient(path=str(tmp_path / "server"))  # stands in for one Chroma server
    a = ChromaBackend(tmp_path / "a", namespace="run-a", shared_client=shared)
    b = ChromaBackend(tmp_path / "b", namespace="run-b", shared_client=shared)
    ta = _place_s2("coding.X2.01", 1, a)
    tb = _place_s2("coding.X8.01", 1, b)
    me_a, me_b = ta["agents"][0]["person"], tb["agents"][0]["person"]
    ids_a = {h.id for h in a.recall("shared", "my mobile on-call school pickup", as_person=me_a, limit=12)}
    assert not ids_a & {x["id"] for x in tb["timeline"]} - {x["id"] for x in ta["timeline"]}
    texts_b = b.export("shared")
    assert not set(a.export("shared")) & set(texts_b)
    with pytest.raises(KeyError):
        a.delete("shared", "p_phone", as_person=me_a)
    a.teardown()  # removes only run-a's collections from the shared server
    assert b.export("shared") == texts_b
    assert all(n.startswith("rrun-b-") for n in (c.name for c in shared.list_collections()))
    b.teardown()


def test_concurrent_runs_on_one_server(tmp_path):
    import threading

    shared = chromadb.PersistentClient(path=str(tmp_path / "server"))
    out, errs = {}, []

    def work(k):
        try:
            be = ChromaBackend(tmp_path / k, namespace=k, shared_client=shared)
            task = _place_s2("coding.X2.01", 1, be)
            be.remember("shared", f"marker {k}", as_person=task["agents"][0]["person"], scope="team")
            out[k] = be.export("shared")
        except Exception as e:  # noqa: BLE001
            errs.append(e)

    ths = [threading.Thread(target=work, args=(f"w{i}",)) for i in range(4)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert not errs, errs
    for k, texts in out.items():
        assert sum(t.startswith("marker ") for t in texts) == 1 and f"marker {k}" in texts


def test_snapshot_restore_round_trip(tmp_path):
    a = ChromaBackend(tmp_path / "a")
    task = _place_s2("coding.X2.01", 1, a)
    me = task["agents"][0]["person"]
    before = [h.id for h in a.recall("shared", "py_ledger webhook replay window", as_person=me, limit=12)]
    a.snapshot(tmp_path / "snap")
    a.teardown()
    from teammembench.v2.arms import task_stores

    b = ChromaBackend(tmp_path / "b")
    b.restore(tmp_path / "snap", task, task_stores(task))
    after = [h.id for h in b.recall("shared", "py_ledger webhook replay window", as_person=me, limit=12)]
    assert after == before
    b.teardown()
