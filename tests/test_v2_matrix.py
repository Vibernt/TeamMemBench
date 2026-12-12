"""The v2 run matrix: planning cuts, pipeline execution, snapshots, isolation, resume and the smoke gate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from teammembench.v2.arms import InMemoryTestStore
from teammembench.v2.matrix import ExecConfig, Executor, PlanConfig, mirror_templates, plan, select_size
from teammembench.v2.providers import ScriptedProvider
from teammembench.v2.templates import load_templates

ROOT = Path(__file__).resolve().parents[1] / "v2" / "templates"
TEMPLATES = load_templates(ROOT)


def _fake_provider(_model: str) -> ScriptedProvider:
    return ScriptedProvider([])  # answers "done" at once: exercises the pipeline, not the agent


def test_plan_is_deterministic_and_ids_unique():
    pc = PlanConfig(systems=["test-store"], models=["x:a", "y:b"], repeats=2)
    a, b = plan(TEMPLATES, pc), plan(TEMPLATES, pc)
    assert a.plan_hash == b.plan_hash
    ids = [r.run_id for r in a.runs]
    assert len(ids) == len(set(ids))
    assert a.summary()["agent_sessions"] > a.summary()["runs"]  # coordination tasks run two agents


def test_cuts_do_what_they_say():
    full = plan(TEMPLATES, PlanConfig(systems=["test-store"], models=["x:a"], repeats=2, s3_docs_only=False,
                                      mirror_one_setup=False, calib_light=False, raw_one_setup=False))
    cut = plan(TEMPLATES, PlanConfig(systems=["test-store"], models=["x:a"], repeats=2))
    assert len(cut.runs) < len(full.runs)
    by_t = {t["template_id"]: t for t in TEMPLATES}
    for r in cut.runs:
        if r.setup == "S3" and "S1" in by_t[r.template_id].get("setups", ["S1", "S2", "S3"]):
            from teammembench.v2.templates import instantiate

            task = instantiate(by_t[r.template_id], seed=r.seed, setup="S3", variant=r.variant, mirror=r.mirror)
            assert task.get("docs_seed") or any(x["type"].startswith("doc") for x in task["timeline"]), r.template_id
        primary = by_t[r.template_id].get("setups", ["S1", "S2", "S3"])[0]
        if r.kind == "mirror":
            assert r.cell in ("test-store", "shared_artifacts_only") and r.setup == primary
        if r.kind == "raw":
            assert r.setup == primary
        if r.cell in ("oracle", "no_memory", "lock_control"):
            assert r.repeat == 1
        if r.cell == "no_memory" and "S1" in by_t[r.template_id].get("setups", ["S1", "S2", "S3"]):
            assert r.setup != "S2"
        if r.cell == "lock_control":
            assert r.kind == "coord" and r.lock_control and r.arm == "shared_artifacts_only"
    reasons = {a["reason"] for a in cut.aliases}
    assert any("S3 task is identical" in x for x in reasons)
    assert any("no_memory" in x for x in reasons)
    m1 = plan(TEMPLATES, PlanConfig(systems=["test-store"], models=["x:a"], repeats=2, mirror_repeats=1))
    assert all(r.repeat == 1 for r in m1.runs if r.kind == "mirror")


def test_mirrors_per_cell_and_sizes():
    one = plan(TEMPLATES, PlanConfig(systems=["test-store"], models=["x:a"], repeats=1))
    every = plan(TEMPLATES, PlanConfig(systems=["test-store"], models=["x:a"], repeats=1, mirrors_per_cell=0))
    mirrored = {r.template_id for r in one.runs if r.kind == "mirror"}
    assert mirrored and all(tid.endswith(".01") for tid in mirrored)
    assert {r.template_id for r in every.runs if r.kind == "mirror"} > mirrored
    # at most one mirrored template per track x axis
    cells = [tuple(t.split(".")[:2]) for t in mirror_templates(TEMPLATES, 1)]
    assert len(cells) == len(set(cells))
    # sizes select by number, so S never contains .03+ (except COORD) and adding templates cannot change it
    s, _problems = select_size(TEMPLATES, "S")
    for t in s:
        n = int(t["template_id"].rsplit(".", 1)[1])
        assert n <= (3 if t["axis"] == "COORD" else 2)
    fake = [dict(t, template_id=t["template_id"].rsplit(".", 1)[0] + ".09") for t in TEMPLATES[:3]]
    s2, _ = select_size(TEMPLATES + fake, "S")
    assert [t["template_id"] for t in s2] == [t["template_id"] for t in s]
    _l, problems_l = select_size(TEMPLATES, "L")
    assert any(".05" in p for p in problems_l)  # the hidden set is not in the public folder
    mini, problems_mini = select_size(TEMPLATES, "mini")
    assert problems_mini == []
    assert len(mini) == 45  # 40 scored (.01 across 8 axes x 5 tracks) + 5 COORD (.01 across 5 tracks)
    assert sum(1 for t in mini if t["axis"] != "COORD") == 40
    assert sum(1 for t in mini if t["axis"] == "COORD") == 5
    assert all(t["template_id"].endswith(".01") for t in mini)


def test_size_mini_plan_counts_11_systems():
    eleven = ["chroma", "flat_md_rg", "harness_auto_md", "mem0", "langmem", "lightrag",
              "graphiti", "graphrag", "cognee", "openviking", "hindsight"]
    mini, problems = select_size(TEMPLATES, "mini")
    assert problems == []
    pc = PlanConfig(systems=eleven, models=["claude_cli:sonnet"], repeats=1)
    p = plan(mini, pc)
    s = p.summary()
    assert s["runs"] > 0 and s["by_kind"]["coord"] > 0 and s["by_kind"]["mirror"] > 0 and s["by_kind"]["raw"] > 0
    assert set(s["by_cell"]) == set(eleven) | {"no_memory", "shared_artifacts_only", "oracle", "lock_control"}
    # Unique (task_id, cell) snapshots needed for memory arm
    from teammembench.v2.templates import instantiate

    by_t = {t["template_id"]: t for t in mini}
    snaps = set()
    for r in p.runs:
        if r.arm == "memory":
            tk = instantiate(by_t[r.template_id], seed=r.seed, setup=r.setup, variant=r.variant, mirror=r.mirror)
            snaps.add((tk["task_id"], r.cell))
    assert len(snaps) == sum(1 for r in p.runs if r.arm == "memory")  # 1 repeat = 1 snapshot per memory run


def _small(tmp_path, **ec_kw):
    pc = PlanConfig(systems=["test-store"], models=["x:a", "y:b"], repeats=2, baselines=["oracle", "lock_control"],
                    template_ids=["coding.X8.01", "coding.X2.01", "coding.COORD.01"])
    p = plan(TEMPLATES, pc)
    ec = ExecConfig(out=tmp_path / "out", default_concurrency=3, smoke=1, **ec_kw)
    return p, ec


def test_execute_snapshots_and_resume(tmp_path):
    p, ec = _small(tmp_path)
    s = Executor(p, TEMPLATES, ec, provider_factory=_fake_provider, log=lambda _: None).execute()
    assert s["planned"] == len(p.runs) == s["ran"]
    assert s.get("harness_failures", 0) == 0
    results = [json.loads(f.read_text()) for f in (ec.out / "runs").glob("*.json")]
    assert len(results) == len(p.runs)
    mem = [r for r in results if r["arm"] == "memory"]
    assert mem and all(r["matrix"]["snapshot"] for r in mem)
    distinct_tasks = {(r["matrix"]["spec"]["template_id"], r["matrix"]["spec"]["setup"],
                       r["matrix"]["spec"]["variant"], r["matrix"]["spec"]["mirror"]) for r in mem}
    assert s["snapshots_built"] == len(distinct_tasks) < len(mem)  # one ingestion per task, reused across runs
    assert {r["matrix"]["spec"]["model"] for r in results} == {"x:a", "y:b"}
    assert not list((ec.out / "work").glob("*"))  # work folders removed after each run
    again = Executor(p, TEMPLATES, ec, provider_factory=_fake_provider, log=lambda _: None).execute()
    assert again.get("ran", 0) == 0 and again["already_done"] == len(p.runs)


def test_order_is_interleaved_and_seeded(tmp_path):
    p, ec = _small(tmp_path)
    o1 = Executor(p, TEMPLATES, ec, provider_factory=_fake_provider)._ordered(p.runs)
    o2 = Executor(p, TEMPLATES, ec, provider_factory=_fake_provider)._ordered(p.runs)
    assert [r.run_id for r in o1] == [r.run_id for r in o2]
    assert [r.model for r in o1[:4]] == ["x:a", "y:b", "x:a", "y:b"]


def test_smoke_gate_blocks_a_broken_system_and_resume_recovers(tmp_path):
    p, ec = _small(tmp_path, retries=1)

    def broken(cell, root, ns):
        raise RuntimeError("adapter cannot start")

    s = Executor(p, TEMPLATES, ec, provider_factory=_fake_provider, backend_factory=broken,
                 log=lambda _: None).execute()
    assert s["blocked"] == ["test-store on x:a", "test-store on y:b"]
    # The system failing to start is the system's failure (a fail, not retried), not a harness failure.
    assert s["skipped_blocked"] > 0 and s["system_errors"] == 2 and "harness_failures" not in s
    bad = [json.loads(f.read_text()) for f in (ec.out / "runs").glob("*.json")]
    bad = [b for b in bad if b.get("system_error")]
    assert len(bad) == 2 and all("adapter cannot start" in b["system_error"] for b in bad)
    assert all(b["verdict"]["outcome"] == "fail" and b["matrix"]["attempt"] == 1 for b in bad)

    ec.rerun_system_errors = True
    fixed = Executor(p, TEMPLATES, ec, provider_factory=_fake_provider,
                     backend_factory=lambda c, r, n: InMemoryTestStore(), log=lambda _: None).execute()
    assert fixed["blocked"] == [] and fixed.get("harness_failures", 0) == 0 and "system_errors" not in fixed
    assert fixed["already_done"] + fixed["ran"] == len(p.runs)


def test_provider_failure_is_a_retried_harness_failure(tmp_path):
    p, ec = _small(tmp_path, retries=1)

    class Down(ScriptedProvider):
        def complete(self, system, messages, tools):
            raise ConnectionError("provider unreachable")

    s = Executor(p, TEMPLATES, ec, provider_factory=lambda m: Down([]), log=lambda _: None).execute()
    assert s.get("harness_failures", 0) > 0 and s.get("harness_failure_attempts", 0) >= 2 * s["harness_failures"]


def test_chroma_runs_in_parallel_on_one_server(tmp_path):
    chromadb = pytest.importorskip("chromadb")
    from teammembench.v2.adapters.chroma import ChromaBackend

    server = chromadb.PersistentClient(path=str(tmp_path / "server"))
    pc = PlanConfig(systems=["chroma"], models=["x:a"], repeats=2, baselines=[],
                    template_ids=["coding.X8.01", "coding.X2.01"])
    p = plan(TEMPLATES, pc)
    ec = ExecConfig(out=tmp_path / "out", default_concurrency=4, smoke=0)
    s = Executor(p, TEMPLATES, ec, provider_factory=_fake_provider,
                 backend_factory=lambda c, r, n: ChromaBackend(r, namespace=n, shared_client=server),
                 log=lambda _: None).execute()
    assert s["ran"] == len(p.runs) and s.get("harness_failures", 0) == 0
    assert list(server.list_collections()) == []  # every run removed its own collections, and only those


def test_cell_setups_restricts_each_cell():
    from teammembench.v2.__main__ import _cell_setups
    spec = _cell_setups("harness_auto_md=S1,chroma=S2,flat_md_rg=S3+S1")
    assert spec == {"harness_auto_md": ["S1"], "chroma": ["S2"], "flat_md_rg": ["S3", "S1"]}
    assert _cell_setups("") is None
