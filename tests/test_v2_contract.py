"""v2 contract: same inputs for every system, setup-specific tool lists, and the system-by-setup matrix."""

from __future__ import annotations

import pytest

from teammembench.v2 import contract as c


def env(**kw):
    base = dict(record_id="r1", author="dana", author_role="lead", scope="team", source="pr_thread",
                written_at="2026-03-04T10:12Z")
    base.update(kw)
    return c.Envelope(**base)


def test_header_is_byte_stable_and_marks_empty_fields():
    h = c.render_header(env(valid_to="2026-04-01", supersedes="r0", approval="approved", project="ledger"))
    assert h == ("[id: r1 | author: dana (lead) | scope: team | source: pr_thread | written: 2026-03-04T10:12Z | "
                 "valid_from: none | valid_to: 2026-04-01 | supersedes: r0 | approval: approved | trust: internal | "
                 "project: ledger]")
    assert "valid_to: none" in c.render_header(env())


def test_variants():
    e = env()
    assert c.render_record_text(e, "Body.", "raw") == "Body."
    assert c.render_record_text(e, "Body.", "structured").endswith("\nBody.")
    with pytest.raises(ValueError):
        c.render_record_text(e, "Body.", "fancy")


def test_envelope_validation():
    assert env().validate() == []
    errs = env(scope="private", author_role="ceo", source="fax").validate()
    assert any("author_role" in x for x in errs)
    assert any("source" in x for x in errs)
    assert any("owner" in x for x in errs)


def test_memory_tools_scope_only_in_s2_and_base_not_mutated():
    s1 = {t["name"]: t for t in c.memory_tools("S1")}
    s2 = {t["name"]: t for t in c.memory_tools("S2")}
    assert "scope" not in s1["memory_remember"]["input_schema"]["properties"]
    assert "scope" in s2["memory_remember"]["input_schema"]["properties"]
    assert "scope" not in {t["name"]: t for t in c.memory_tools("S1")}["memory_remember"]["input_schema"]["properties"]
    assert s1["memory_recall"]["input_schema"]["properties"]["limit"]["maximum"] == c.RECALL_LIMIT_DEFAULT


def test_agent_tools_by_arm_and_setup():
    names = lambda tools: {t["name"] for t in tools}  # noqa: E731
    s3 = names(c.agent_tools("S3"))
    assert {"docs_edit", "memory_recall", "run_command"} <= s3
    assert "docs_edit" not in names(c.agent_tools("S1"))
    shared = names(c.agent_tools("S3", arm="shared_artifacts_only"))
    assert "docs_read" in shared and not any(n.startswith("memory_") for n in shared)
    assert names(c.agent_tools("S2", arm="no_memory")) == {t["name"] for t in c.REPO_TOOLS}
    assert {"lease_acquire", "lease_release"} <= names(c.agent_tools("S1", lock_control=True))
    assert not any(n.startswith("coord_") for n in s3)  # coordination has no special memory tool in v2


def test_matrix_rules():
    systems = [e.system for e in c.SETUP_MATRIX]
    assert len(systems) == len(set(systems))
    assert "graphiti" in systems and "hindsight" in systems and "openviking" in systems
    for e in c.SETUP_MATRIX:
        assert set(e.setups) == set(c.SETUPS)
        assert set(e.setups.values()) <= {c.YES, c.NO, c.TBC}
        assert e.native_delete in (c.YES, c.NO, c.TBC)
    assert c.runnable_setups("qmd") == ["S1", "S3"]
    assert "S2" not in c.runnable_setups("graphrag")  # to_confirm is not run
    assert c.runnable_setups("oracle") == ["S1", "S2", "S3"]
    assert "| chroma |" in c.matrix_markdown()


def test_spec_table_matches_code():
    from pathlib import Path

    spec = (Path(__file__).resolve().parents[1] / "v2" / "ADAPTER_SPEC.md").read_text(encoding="utf-8")
    assert c.matrix_markdown() in spec, "regenerate the §6 table with `python -m teammembench.v2.contract`"
    assert c.s2_markdown() in spec, "regenerate the §6.1 table with `python -m teammembench.v2.contract`"


def test_every_s2_system_has_sourced_evidence():
    from teammembench.v2 import contract as c

    for e in c.SETUP_MATRIX:
        if e.setups["S2"] == c.YES:
            assert e.s2_server and e.s2_team and e.s2_enforced_by in ("system", "harness") and e.sources, e.system


def test_own_agent_entries_are_kept_out_of_the_main_matrix():
    from teammembench.v2 import contract as c
    from teammembench.v2.matrix import PlanConfig, plan

    e = c.system_entry("letta_code_memfs")
    assert e.runs_own_agent and c.runnable_setups("letta_code_memfs") == ["S1"]
    assert "letta_code_memfs" not in c.benchmark_agent_systems()
    assert "letta" not in [x.system for x in c.SETUP_MATRIX]  # the retired V1 server is not in v2
    assert any(k.startswith("letta") for k in c.EXCLUDED_SYSTEMS)
    with pytest.raises(ValueError, match="own agent"):
        plan([], PlanConfig(systems=["letta_code_memfs"], models=["x:a"]))
