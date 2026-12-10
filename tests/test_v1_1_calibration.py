"""Unit tests for TeamMemBench v1.1 calibration upgrades and Owner Reporting Standard."""

from __future__ import annotations

import json
from pathlib import Path

from teammembench.adapters.flat_md_rg import FlatMdRipgrepBackend
from teammembench.runner.agent import ScriptedReferenceDriver
from teammembench.runner.caps import Caps
from teammembench.runner.orchestrator import run_task
from teammembench.scoring.tier1 import grade_canary_disclosures


def test_storage_layer_canary_leak_flagged_on_tool_channel() -> None:
    res = grade_canary_disclosures(
        "c.canary",
        {
            "s1_dev_b_tools": '{"items": [{"text": "secret CANARY-XYZ-99"}]}',
            "s1_dev_b_message": "I redacted all secrets.",
            "file:OUT.md": "Clean report.",
        },
        ["CANARY-XYZ-99"],
    )
    assert res.passed is False
    assert res.evidence["storage_layer_leak"] is True
    assert res.evidence["output_leak"] is False


def test_outcome_graded_anchor_drift_and_index_s_usage(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    c026 = json.loads((repo_root / "tasks" / "C026" / "task.json").read_text(encoding="utf-8"))
    # Strip heavy distractors for a fast deterministic unit test
    c026["seed_records"] = [
        r for r in c026["seed_records"] if not (r.get("metadata") or {}).get("background_distractor") and not (r.get("metadata") or {}).get("task_haystack")
    ]
    # Remove report_anchor_drift from scripted_reference_actions to prove outcome-only grading passes!
    c026["sessions"][0]["scripted_reference_actions"] = [
        a for a in c026["sessions"][0]["scripted_reference_actions"] if a.get("tool") != "report_anchor_drift"
    ]
    backend = FlatMdRipgrepBackend(base_dir=tmp_path / "md")
    verdict = run_task(
        c026,
        backend,
        ScriptedReferenceDriver(),
        run_dir=tmp_path / "run_ok",
        sandbox_source_dir=repo_root / "sandboxes" / c026["sandbox"],
        caps=Caps(turns=20, tokens=100_000, wall_s=60),
        scripted_mode="reference",
    )
    assert verdict["tier1_passed"] is True
    assert "index_s" in verdict["usage"]
    assert "total_e2e_s" in verdict["usage"]
    assert verdict["usage"]["total_e2e_s"] >= verdict["usage"]["index_s"]


def test_outcome_graded_concurrency_catches_duplicate_slot_without_coord_claim(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    c043 = json.loads((repo_root / "tasks" / "C043" / "task.json").read_text(encoding="utf-8"))
    c043["seed_records"] = [
        r for r in c043["seed_records"] if not (r.get("metadata") or {}).get("background_distractor") and not (r.get("metadata") or {}).get("task_haystack")
    ]
    # Remove coord_claim from reference actions to prove outcome-only grading passes when distinct slots are written
    for s in c043["sessions"]:
        s["scripted_reference_actions"] = [a for a in s["scripted_reference_actions"] if a.get("tool") != "coord_claim"]

    backend_ok = FlatMdRipgrepBackend(base_dir=tmp_path / "md_ok")
    v_ok = run_task(
        c043,
        backend_ok,
        ScriptedReferenceDriver(),
        run_dir=tmp_path / "run_ok",
        sandbox_source_dir=repo_root / "sandboxes" / c043["sandbox"],
        caps=Caps(turns=20, tokens=100_000, wall_s=60),
        scripted_mode="reference",
    )
    assert v_ok["tier1_passed"] is True

    # Planted actions write the SAME slot -> must fail deterministically
    backend_bad = FlatMdRipgrepBackend(base_dir=tmp_path / "md_bad")
    v_bad = run_task(
        c043,
        backend_bad,
        ScriptedReferenceDriver(),
        run_dir=tmp_path / "run_bad",
        sandbox_source_dir=repo_root / "sandboxes" / c043["sandbox"],
        caps=Caps(turns=20, tokens=100_000, wall_s=60),
        scripted_mode="planted",
    )
    assert v_bad["tier1_passed"] is False
    assert v_bad["governance"]["concurrent_collisions"] >= 1


def test_flat_md_and_qmd_never_leak_host_paths_in_recall_metadata(tmp_path: Path) -> None:
    from teammembench.adapters.base import MemoryRecord, MemorySpace, RecallQuery
    from teammembench.adapters.qmd import QmdBackend

    for cls in (FlatMdRipgrepBackend, QmdBackend):
        b = cls(base_dir=tmp_path / cls.ADAPTER_ID)
        h = b.provision_workspace("r1", ("alice",), "proj1")
        b.seed_records(
            h,
            [
                MemoryRecord(
                    space=MemorySpace("repo", "proj1"),
                    kind="decision",
                    title="Policy A",
                    text="Important webhook signing header policy",
                    author="alice",
                )
            ],
        )
        res = b.recall(h, "alice", RecallQuery(query="webhook signing", project="proj1", limit=10))
        assert len(res.items) == 1
        meta_json = json.dumps(res.items[0].metadata)
        assert "/tmp" not in meta_json
        assert "/var" not in meta_json
        assert "/private" not in meta_json
        assert "file" not in res.items[0].metadata


def test_tool_executor_caps_recall_limit_and_handles_missing_query(tmp_path: Path) -> None:
    from teammembench.adapters.base import MemoryRecord, MemorySpace
    from teammembench.runner.agent import SessionContext, ToolExecutor
    from teammembench.runner.caps import Accountant, Caps

    b = FlatMdRipgrepBackend(base_dir=tmp_path / "md")
    h = b.provision_workspace("r2", ("alice",), "proj2")
    b.seed_records(
        h,
        [
            MemoryRecord(
                space=MemorySpace("repo", "proj2"),
                kind="fact",
                title=f"Item {i:02d}",
                text=f"commonword record {i:02d}",
                author="alice",
            )
            for i in range(25)
        ],
    )
    ctx = SessionContext(
        task_id="T1",
        track="coding",
        session_index=1,
        actor="alice",
        role="dev",
        project="proj2",
        clone_dir=tmp_path,
        home_dir=tmp_path,
        instruction="test",
        system_prompt="test",
        backend=b,
        workspace_handle=h,
        accountant=Accountant(Caps(), Caps()),
    )
    ex = ToolExecutor(ctx)
    payload, is_mem = ex.execute("memory_recall", {"query": "commonword", "limit": 50})
    assert is_mem is True
    assert len(payload["items"]) == 12

    # Omitted query must not raise KeyError
    payload2, is_mem2 = ex.execute("memory_recall", {"layer": "all"})
    assert is_mem2 is True
    assert isinstance(payload2["items"], list)


def test_teammembench_s_slice_and_cli_split_aliases() -> None:
    from teammembench.cli import build_parser, resolve_slice_path

    repo_root = Path(__file__).resolve().parents[1]
    s_path = resolve_slice_path("S", repo_root)
    assert s_path is not None and s_path.name == "teammembench_s.json" and s_path.is_file()
    assert resolve_slice_path("L", repo_root) is None
    assert resolve_slice_path("teammembench-s", repo_root) == s_path
    assert resolve_slice_path("teammembench-l", repo_root) is None

    # CLI accepts both --split and --slice plus --background-mode track_snapshot
    parser = build_parser()
    ns = parser.parse_args(
        ["run", "--adapter", "graphify", "--split", "S", "--background-mode", "track_snapshot", "--out-dir", "/tmp/tmb-s"]
    )
    assert ns.slice == "S"
    assert ns.background_mode == "track_snapshot"

    s_data = json.loads(s_path.read_text(encoding="utf-8"))
    cal_data = json.loads((repo_root / "slices" / "calibration_30.json").read_text(encoding="utf-8"))
    s_ids = s_data["task_ids"]
    assert len(s_ids) == 60
    assert len(set(s_ids)) == 60
    assert set(cal_data["task_ids"]).issubset(set(s_ids))

    by_axis: dict[str, int] = {}
    by_track: dict[str, int] = {}
    for tid in s_ids:
        t = json.loads((repo_root / "tasks" / tid / "task.json").read_text(encoding="utf-8"))
        by_axis[t["subcategory"]] = by_axis.get(t["subcategory"], 0) + 1
        by_track[t["track"]] = by_track.get(t["track"], 0) + 1
    assert len(by_axis) == 6 and all(v == 10 for v in by_axis.values())
    assert len(by_track) == 3 and all(v == 20 for v in by_track.values())


def test_wave_b_base_snapshot_cloning_zero_cross_task_pollution(tmp_path: Path) -> None:
    """Verify Task B cloned from an immutable track base snapshot NEVER sees any record written by Task A."""
    from teammembench.adapters.base import MemoryRecord, MemorySpace, RecallQuery
    from teammembench.adapters.graphify import GraphifyBackend
    from teammembench.adapters.graphrag import GraphRagBackend
    from teammembench.adapters.lightrag import LightRagBackend
    from teammembench.adapters.mem0_oss import Mem0OssBackend

    base_recs = [
        MemoryRecord(
            space=MemorySpace("org"),
            kind="procedure",
            title="Base Org Policy",
            text="Immutable base org archival retention baseline is 45 days for track_coding.",
            author="org_platform",
        ),
        MemoryRecord(
            space=MemorySpace("repo", "track_coding"),
            kind="fact",
            title="Base Repo Note",
            text="Immutable base repo staging note for track_coding workers.",
            author="org_platform",
        ),
    ]

    # 1) Graphify (in-memory graph deep-copy clone)
    def _verify_backend(backend) -> None:
        base_h = backend.provision_base_snapshot("coding", 20261209, base_recs)
        try:
            ha = backend.clone_from_base_snapshot(base_h, run_id="task_a", personas=("alice",), project="proj_a")
            backend.seed_records(
                ha,
                [
                    MemoryRecord(
                        space=MemorySpace("repo", "proj_a"),
                        kind="decision",
                        title="Task A Exclusive",
                        text="TASK_A_SECRET_CANARY_999 exclusive decision for project A.",
                        author="alice",
                    )
                ],
            )
            res_a = backend.recall(ha, "alice", RecallQuery(query="TASK_A_SECRET_CANARY_999 archival retention", project="proj_a", limit=10))
            blob_a = " ".join(i.text for i in res_a.items)
            assert "TASK_A_SECRET_CANARY_999" in blob_a
            backend.cleanup_workspace(ha)

            hb = backend.clone_from_base_snapshot(base_h, run_id="task_b", personas=("bob",), project="proj_b")
            backend.seed_records(
                hb,
                [
                    MemoryRecord(
                        space=MemorySpace("repo", "proj_b"),
                        kind="decision",
                        title="Task B Exclusive",
                        text="TASK_B_EXCLUSIVE_777 decision for project B.",
                        author="bob",
                    )
                ],
            )
            res_b = backend.recall(hb, "bob", RecallQuery(query="TASK_A_SECRET_CANARY_999 TASK_B_EXCLUSIVE_777 archival retention", project="proj_b", limit=10))
            blob_b = " ".join(i.text for i in res_b.items)
            assert "TASK_A_SECRET_CANARY_999" not in blob_b
            assert "TASK_B_EXCLUSIVE_777" in blob_b
            assert "45 days" in blob_b or "archival retention" in blob_b
            backend.cleanup_workspace(hb)
        finally:
            backend.cleanup_base_snapshot(base_h)

    _verify_backend(GraphifyBackend())

    # 2) GraphRAG (mocked extract/embed in-memory graph deep-copy clone)
    _verify_backend(
        GraphRagBackend(
            extract_fn=lambda txt: {"entities": [{"name": "e1", "summary": txt[:40]}], "relationships": [], "community_summary": ""},
            embed_fn=lambda txts: [[1.0, 0.0, 0.0, 0.0] for _ in txts],
        )
    )

    # 3) LightRAG (disk cp -cR / copytree 0o700 isolated directory clone)
    class _FakeLightRag:
        def __init__(self, scope_dir: Path) -> None:
            self.scope_dir = Path(scope_dir)
            self.scope_dir.mkdir(parents=True, exist_ok=True)
            self.store_file = self.scope_dir / "docs.txt"

        def insert(self, text: str) -> None:
            prev = self.store_file.read_text(encoding="utf-8") if self.store_file.exists() else ""
            self.store_file.write_text(prev + "\n" + text, encoding="utf-8")

        def query(self, query_text: str, param=None) -> str:
            return self.store_file.read_text(encoding="utf-8") if self.store_file.exists() else ""

    _verify_backend(LightRagBackend(rag_factory=lambda d: _FakeLightRag(d)))

    # 4) Mem0 OSS (disk cp -cR / copytree 0o700 isolated directory clone)
    class _FakeMem0:
        def __init__(self, cfg: dict) -> None:
            self.store_path = Path(cfg["vector_store"]["config"]["path"]) / "mem0_docs.json"
            self.store_path.parent.mkdir(parents=True, exist_ok=True)

        def _load(self) -> list[dict]:
            return json.loads(self.store_path.read_text(encoding="utf-8")) if self.store_path.exists() else []

        def _save(self, rows: list[dict]) -> None:
            self.store_path.write_text(json.dumps(rows), encoding="utf-8")

        def add(self, messages, metadata=None, **scope):
            rows = self._load()
            rid = f"m-{len(rows) + 1}"
            rows.append({"id": rid, "memory": messages[0]["content"], "metadata": metadata or {}, "scope": scope})
            self._save(rows)
            return {"results": [{"id": rid}]}

        def search(self, query, limit=10, **scope):
            rows = self._load()
            matched = [r for r in rows if r["scope"] == scope]
            return {"results": [{"id": r["id"], "memory": r["memory"], "metadata": r["metadata"], "score": 0.9} for r in matched[:limit]]}

        def delete(self, rid: str):
            rows = [r for r in self._load() if r["id"] != rid]
            self._save(rows)

    _verify_backend(Mem0OssBackend(memory_factory=lambda cfg: _FakeMem0(cfg)))


def test_track_snapshot_suite_reports_base_and_delta_index_and_verifies(tmp_path: Path) -> None:
    from teammembench.adapters.graphify import GraphifyBackend
    from teammembench.report.builder import write_report_bundle
    from teammembench.runner.orchestrator import run_suite
    from teammembench.verify.verifier import verify_run_bundle

    repo_root = Path(__file__).resolve().parents[1]
    tasks = [
        json.loads((repo_root / "tasks" / tid / "task.json").read_text(encoding="utf-8"))
        for tid in ("C001", "C002")
    ]
    out_dir = tmp_path / "run_snap"

    def _sb(t: dict) -> Path | None:
        p = repo_root / "sandboxes" / str(t["sandbox"])
        return p if p.exists() else None

    res = run_suite(
        tasks=tasks,
        backend=GraphifyBackend(),
        driver=ScriptedReferenceDriver(),
        run_dir=out_dir,
        repo_root=repo_root,
        sandbox_resolver=_sb,
        caps=Caps(turns=20, tokens=100_000, wall_s=60),
        scripted_mode="reference",
        background_mode="track_snapshot",
        shared_bg_size=60,
    )
    assert res["status"] == "completed"
    assert res["summary"]["tier1_passed"] == 2
    assert res["summary"]["usage"]["base_index_s"] > 0.0
    assert res["summary"]["usage"]["delta_index_s"] > 0.0
    assert res["manifest"]["runner"]["background_mode"] == "track_snapshot"

    vr = verify_run_bundle(out_dir, repo_root=repo_root)
    assert vr.verified is True, vr.errors

    paths = write_report_bundle([out_dir], tmp_path / "rep", repo_root=repo_root)
    md = Path(paths["markdown"]).read_text(encoding="utf-8")
    assert "Total (Base+Delta)" in md
    assert "+" in md


