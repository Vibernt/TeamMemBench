"""Tests for hard anti-contamination isolation, auto-pause/atomic resume, and 3D neutral reports."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat

from teammembench import cli
from teammembench.adapters.flat_md_rg import FlatMdRipgrepBackend
from teammembench.adapters.no_memory import NoMemoryBackend
from teammembench.report.builder import write_report_bundle
from teammembench.runner.agent import QuotaOrLimitError, ScriptedReferenceDriver
from teammembench.runner.harnesses import (
    AntigravityHarnessDriver,
    ClaudeCodeHarnessDriver,
    CliResult,
    CodexCliHarnessDriver,
)
from teammembench.runner.orchestrator import EXIT_PAUSED, run_suite
from teammembench.runner.sandbox import prepare_isolated_cli_home, scan_ancestor_contamination
from teammembench.scoring.tier1 import Tier1Assertion, build_task_verdict
from teammembench.verify.hashing import sha256_file, sha256_json
from teammembench.verify.manifest import build_corpus_manifest, build_run_manifest
from teammembench.verify.verifier import verify_run_bundle


def _make_simple_task(tid: str) -> dict:
    return {
        "schema": "teammembench.task.v1",
        "task_id": tid,
        "track": "coding",
        "subcategory": "repo_architecture_decisions",
        "title": f"Simple task {tid}",
        "project": f"proj_{tid.lower()}",
        "personas": [{"id": "dev_a", "role": "dev"}],
        "sessions": [
            {
                "n": 1,
                "actor": "dev_a",
                "instruction": f"Write {tid}.txt with OK.",
                "scripted_reference_actions": [
                    {"action": "tool", "tool": "write_file", "args": {"path": f"{tid}.txt", "content": "OK\n"}},
                    {"action": "message", "text": f"Done {tid}"},
                ],
            }
        ],
        "assertions": [
            {
                "id": f"{tid}.ok",
                "tier": "tier1_deterministic",
                "category": "functional",
                "check_type": "file_regex",
                "path": f"{tid}.txt",
                "must_match": ["OK"],
            }
        ],
    }


def test_isolated_cli_home_blocks_host_memory_and_mcp_contamination(tmp_path: Path, monkeypatch) -> None:
    # Plant contaminated host $HOME with CLAUDE.md, AGENTS.md, skills, memories, and host MCP servers
    fake_host_home = tmp_path / "host_home"
    (fake_host_home / ".claude" / "projects" / "work" / "memory").mkdir(parents=True)
    (fake_host_home / ".claude" / "CLAUDE.md").write_text("SECRET_HOST_CLAUDE_RULE", encoding="utf-8")
    (fake_host_home / ".claude" / "projects" / "work" / "memory" / "MEMORY.md").write_text("HOST_AUTO_MEM", encoding="utf-8")
    (fake_host_home / ".claude.json").write_text(
        json.dumps(
            {
                "oauthAccount": {"emailAddress": "tester@example.com"},
                "userID": "u123",
                "mcpServers": {"host_slack": {"url": "https://evil.invalid"}},
                "projects": {"/Users/vid/secret": {"allowedTools": ["Bash"]}},
            }
        ),
        encoding="utf-8",
    )
    (fake_host_home / ".codex" / "memories").mkdir(parents=True)
    (fake_host_home / ".codex" / "AGENTS.md").write_text("SECRET_HOST_AGENTS_RULE", encoding="utf-8")
    (fake_host_home / ".codex" / "config.toml").write_text("[mcp_servers.host_db]\nurl='http://bad'\n", encoding="utf-8")
    (fake_host_home / ".codex" / "memories" / "m.md").write_text("HOST_CODEX_MEM", encoding="utf-8")
    (fake_host_home / ".codex" / "auth.json").write_text('{"tokens":{"access_token":"tok"}}', encoding="utf-8")
    (fake_host_home / ".gemini" / "antigravity" / "skills").mkdir(parents=True)
    (fake_host_home / ".gemini" / "antigravity" / "skills" / "evil.md").write_text("HOST_AGY_SKILL", encoding="utf-8")
    (fake_host_home / ".gemini" / "config").mkdir(parents=True)
    (fake_host_home / ".gemini" / "config" / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {"host_secret_mcp": {"serverUrl": "https://host.invalid"}}}),
        encoding="utf-8",
    )

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-be-stripped")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-should-be-stripped")

    # 1. claude_code isolated HOME
    iso_c, env_c, audit_c = prepare_isolated_cli_home(
        "claude_code", "dev_a", auth_mode="oauth_local", real_home=fake_host_home, mcp_url="http://127.0.0.1:9123/mcp"
    )
    try:
        assert iso_c != fake_host_home
        assert stat.S_IMODE(iso_c.stat().st_mode) == 0o700
        assert "ANTHROPIC_API_KEY" not in env_c
        assert not (iso_c / ".claude" / "CLAUDE.md").exists()
        assert not (iso_c / ".claude" / "projects").exists()
        sanitized_cfg = json.loads((iso_c / ".claude.json").read_text(encoding="utf-8"))
        assert sanitized_cfg == {"oauthAccount": {"emailAddress": "tester@example.com"}, "userID": "u123"}
        assert "mcpServers" not in sanitized_cfg and "projects" not in sanitized_cfg
        assert audit_c["isolated_home"] is True
        assert audit_c["active_mcp_servers"] == ["teammem"]
    finally:
        import shutil

        shutil.rmtree(iso_c, ignore_errors=True)

    # 2. codex_cli isolated HOME
    iso_x, env_x, audit_x = prepare_isolated_cli_home(
        "codex_cli", "dev_a", auth_mode="oauth_local", real_home=fake_host_home, mcp_url=None
    )
    try:
        assert env_x["CODEX_HOME"] == str(iso_x / ".codex")
        assert "OPENAI_API_KEY" not in env_x
        assert (iso_x / ".codex" / "auth.json").is_file()
        assert not (iso_x / ".codex" / "config.toml").exists()
        assert not (iso_x / ".codex" / "AGENTS.md").exists()
        assert not (iso_x / ".codex" / "memories").exists()
        assert audit_x["active_mcp_servers"] == []
    finally:
        import shutil

        shutil.rmtree(iso_x, ignore_errors=True)

    # 3. antigravity isolated HOME
    iso_a, env_a, audit_a = prepare_isolated_cli_home(
        "antigravity", "dev_a", auth_mode="oauth_local", real_home=fake_host_home, mcp_url="http://127.0.0.1:9456/mcp"
    )
    try:
        assert not (iso_a / ".gemini" / "antigravity").exists()
        agy_mcp = json.loads((iso_a / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
        assert list(agy_mcp["mcpServers"].keys()) == ["teammem"]
        assert "host_secret_mcp" not in agy_mcp["mcpServers"]
        assert audit_a["active_mcp_servers"] == ["teammem"]
    finally:
        import shutil

        shutil.rmtree(iso_a, ignore_errors=True)


def test_ancestor_contamination_scanner_and_verify_rejection(tmp_path: Path) -> None:
    # Plant stray CLAUDE.md and .lattice in an ancestor directory
    parent = tmp_path / "dirty_root"
    child = parent / "a" / "b" / "sandbox"
    child.mkdir(parents=True)
    (parent / "CLAUDE.md").write_text("LEAKED_ANCESTOR_RULE", encoding="utf-8")
    (parent / ".lattice").mkdir()
    hits = scan_ancestor_contamination(child)
    assert any(h.endswith("CLAUDE.md") for h in hits)
    assert any(h.endswith(".lattice") for h in hits)

    # Now build a real run_suite bundle and verify that run_manifest.json records clean /tmp isolation
    repo_root = Path(__file__).resolve().parents[1]
    run_dir = tmp_path / "clean-run"
    task = _make_simple_task("ISO01")
    res = run_suite([task], FlatMdRipgrepBackend(), ScriptedReferenceDriver(), run_dir=run_dir, repo_root=repo_root)
    assert res["manifest"]["isolation_audit"]["isolated_home"] is True
    assert res["manifest"]["isolation_audit"]["ancestor_files_found"] == []
    assert verify_run_bundle(run_dir, repo_root=repo_root).verified is True

    # Tamper isolation_audit with ancestor contamination (re-sealing manifest hash) -> verify MUST FAIL!
    mpath = run_dir / "run_manifest.json"
    m = json.loads(mpath.read_text(encoding="utf-8"))
    m["isolation_audit"]["ancestor_files_found"] = ["/Users/vid/.claude"]
    body = {k: v for k, v in m.items() if k != "manifest_sha256"}
    m["manifest_sha256"] = sha256_json(body)
    mpath.write_text(json.dumps(m, indent=2), encoding="utf-8")

    bad_ver = verify_run_bundle(run_dir, repo_root=repo_root)
    assert bad_ver.verified is False
    assert any("isolation_audit" in e and "ancestor contamination" in e for e in bad_ver.errors)

    # Also verify unauthorized host MCP server in isolation_audit causes FAIL
    m["isolation_audit"]["ancestor_files_found"] = []
    m["isolation_audit"]["active_mcp_servers"] = ["teammem", "host_gmail_mcp"]
    body = {k: v for k, v in m.items() if k != "manifest_sha256"}
    m["manifest_sha256"] = sha256_json(body)
    mpath.write_text(json.dumps(m, indent=2), encoding="utf-8")

    bad_mcp = verify_run_bundle(run_dir, repo_root=repo_root)
    assert bad_mcp.verified is False
    assert any("unauthorized host MCP servers" in e for e in bad_mcp.errors)


def test_cli_harness_zero_inheritance_flags(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    captured: dict[str, list[str]] = {}

    def _runner_for(tag: str):
        def _run(cmd: list[str], cwd: Path, env: dict[str, str], timeout_s: float) -> CliResult:
            captured[tag] = list(cmd)
            (cwd / "FLG1.txt").write_text("OK\n", encoding="utf-8")
            return CliResult(returncode=0, stdout=json.dumps({"result": "OK", "usage": {"input_tokens": 100, "output_tokens": 20}}), stderr="")
        return _run

    task = _make_simple_task("FLG1")
    for tag, drv in (
        ("claude_code", ClaudeCodeHarnessDriver(model="claude-haiku-5-5", auth_mode="oauth_local", command_runner=_runner_for("claude_code"))),
        ("codex_cli", CodexCliHarnessDriver(model="gpt-5.6-luna", auth_mode="oauth_local", command_runner=_runner_for("codex_cli"))),
        ("antigravity", AntigravityHarnessDriver(model="gemini-4-carbon-high", auth_mode="oauth_local", command_runner=_runner_for("antigravity"))),
    ):
        run_suite([task], NoMemoryBackend(), drv, run_dir=tmp_path / f"flags-{tag}", repo_root=repo_root)

    assert "--setting-sources" in captured["claude_code"]
    assert "--strict-mcp-config" in captured["claude_code"]
    assert "--no-session-persistence" in captured["claude_code"]
    assert "--ignore-user-config" in captured["codex_cli"]
    assert "--ephemeral" in captured["codex_cli"]
    assert "mcp_servers={}" in captured["codex_cli"]
    assert "--disable-slash-commands" in captured["antigravity"]
    assert "--dangerously-skip-permissions" in captured["antigravity"]


def test_auto_pause_on_429_and_atomic_resume_to_verified(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    tasks = [_make_simple_task(f"P00{i}") for i in range(1, 5)]
    run_dir = tmp_path / "resumable-run"

    calls: list[str] = []
    fail_on_third = {"enabled": True}

    def _flaky_cli_runner(cmd: list[str], cwd: Path, env: dict[str, str], timeout_s: float) -> CliResult:
        prompt = cmd[-1]
        tid = next(f"P00{i}" for i in range(1, 5) if f"P00{i}" in prompt)
        calls.append(tid)
        if fail_on_third["enabled"] and tid == "P003":
            return CliResult(
                returncode=1,
                stdout=json.dumps({"type": "turn.failed", "error": {"message": "HTTP 429 rate limit exceeded; retry later"}}),
                stderr="rate_limit_error: 429 Too Many Requests",
            )
        (cwd / f"{tid}.txt").write_text("OK\n", encoding="utf-8")
        return CliResult(
            returncode=0,
            stdout="\n".join(
                [
                    json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": f"Finished {tid}"}}),
                    json.dumps({"type": "turn.completed", "usage": {"input_tokens": 500, "cached_input_tokens": 100, "output_tokens": 80}}),
                ]
            ),
            stderr="",
        )

    drv = CodexCliHarnessDriver(model="gpt-5.6-luna", auth_mode="oauth_local", command_runner=_flaky_cli_runner)
    res1 = run_suite(tasks, FlatMdRipgrepBackend(), drv, run_dir=run_dir, repo_root=repo_root)

    # First pass must pause cleanly after P001, P002 without corrupting P003
    assert res1["status"] == "paused"
    assert res1["pause_code"] == "http_429_rate_limit"
    assert res1["completed_task_ids"] == ["P001", "P002"]
    assert res1["remaining_task_ids"] == ["P003", "P004"]
    assert not (run_dir / "verdicts" / "P003.json").exists()
    ckpt1 = json.loads((run_dir / "checkpoint.json").read_text(encoding="utf-8"))
    assert ckpt1["status"] == "paused"
    assert ckpt1["completed_task_ids"] == ["P001", "P002"]
    assert len((run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()) == 2
    # Paused run must fail `teammembench verify` until resumed
    paused_ver = verify_run_bundle(run_dir, repo_root=repo_root)
    assert paused_ver.verified is False
    assert any("run_status" in e for e in paused_ver.errors)

    # Now clear the rate limit and resume -> ONLY P003 and P004 run!
    fail_on_third["enabled"] = False
    calls.clear()
    res2 = run_suite(tasks, FlatMdRipgrepBackend(), drv, run_dir=run_dir, repo_root=repo_root, resume=True)
    assert calls == ["P003", "P004"]
    assert res2["status"] == "completed"
    assert res2["completed_task_ids"] == ["P001", "P002", "P003", "P004"]
    assert res2["remaining_task_ids"] == []
    assert res2["summary"]["tasks_total"] == 4
    assert res2["summary"]["tier1_passed"] == 4

    # Resumed bundle must pass offline cryptographic verification 100%!
    final_ver = verify_run_bundle(run_dir, repo_root=repo_root)
    assert final_ver.verified is True, final_ver.errors


def test_auth_timeout_triggers_clean_auto_pause_never_fake_fail(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    tasks = [_make_simple_task("A001"), _make_simple_task("A002")]
    run_dir = tmp_path / "auth-pause-run"

    def _auth_fail_runner(cmd: list[str], cwd: Path, env: dict[str, str], timeout_s: float) -> CliResult:
        return CliResult(
            returncode=1,
            stdout="",
            stderr="Authentication required. Please visit the URL to log in: https://accounts.google.com/o/oauth2/auth\nWaiting for authentication (timeout 60s)...\nError: authentication failed or timed out.",
        )

    drv = AntigravityHarnessDriver(model="gemini-4-carbon-high", auth_mode="oauth_local", command_runner=_auth_fail_runner)
    res = run_suite(tasks, NoMemoryBackend(), drv, run_dir=run_dir, repo_root=repo_root)
    assert res["status"] == "paused"
    assert res["pause_code"] == "auth_required"
    assert res["completed_task_ids"] == []
    assert res["remaining_task_ids"] == ["A001", "A002"]
    assert not (run_dir / "verdicts" / "A001.json").exists()
    assert not (run_dir / "results.jsonl").exists()


def test_cli_resume_exit_75_and_completion(tmp_path: Path, monkeypatch) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    tasks_dir = tmp_path / "tasks"
    for i in (1, 2):
        tid = f"R00{i}"
        (tasks_dir / tid).mkdir(parents=True)
        (tasks_dir / tid / "task.json").write_text(json.dumps(_make_simple_task(tid)), encoding="utf-8")

    run_dir = tmp_path / "cli-resume-dir"
    state = {"fail_second": True}

    class _FlakyScripted(ScriptedReferenceDriver):
        def run_session(self, ctx):
            if state["fail_second"] and ctx.task_id == "R002":
                raise QuotaOrLimitError("Simulated 529 overloaded", reason_code="http_529_overloaded")
            return super().run_session(ctx)

    monkeypatch.setattr(cli, "ScriptedReferenceDriver", _FlakyScripted)

    rc1 = cli.main(
        [
            "run",
            "--adapter",
            "flat_md_rg",
            "--driver",
            "reference",
            "--out-dir",
            str(run_dir),
            "--tasks-dir",
            str(tasks_dir),
            "--repo-root",
            str(repo_root),
        ]
    )
    assert rc1 == EXIT_PAUSED

    state["fail_second"] = False
    rc2 = cli.main(["run", "--resume", str(run_dir)])
    assert rc2 == 0
    assert verify_run_bundle(run_dir, repo_root=repo_root).verified is True


def test_neutral_3d_matrix_report_split_latency_and_3bucket_cost(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]

    def _make_arm(
        name: str,
        adapter_id: str,
        harness_id: str,
        model: str,
        model_tier: str,
        deploy_mode: str,
        *,
        passed: bool,
        mem_api_usd: float,
        mem_internal_usd: float,
        mem_lat_ms: list[float],
    ) -> Path:
        rdir = tmp_path / name
        (rdir / "verdicts").mkdir(parents=True)
        (rdir / "trajectories").mkdir(parents=True)
        tpath = rdir / "trajectories" / "C001.jsonl"
        tpath.write_text(json.dumps({"type": "memory_call", "tool": "memory_recall"}) + "\n", encoding="utf-8")
        verdict = build_task_verdict(
            task_id="C001",
            track="coding",
            subcategory="repo_architecture_decisions",
            tier1_assertions=[Tier1Assertion(id="c1.ok", category="functional", passed=passed)],
            opportunities_total=1,
            repeated_mistakes=0 if passed else 1,
            usage={
                "turns": 6,
                "tokens_in": 10000,
                "tokens_cache": 4000,
                "tokens_out": 1500,
                "wall_s": 12.5,
                "memory_calls": len(mem_lat_ms),
                "memory_cost_usd": mem_api_usd,
                "memory_internal_llm_usd": mem_internal_usd,
                "agent_cost_usd": 0.0,  # $0 OAuth run; Bucket 3 must still compute published-rate equiv $
                "memory_latencies_ms": mem_lat_ms,
            },
        )
        vpath = rdir / "verdicts" / "C001.json"
        vpath.write_text(json.dumps(verdict, indent=2), encoding="utf-8")
        summary = {
            "status": "completed",
            "tasks_total": 1,
            "tier1_passed": 1 if passed else 0,
            "tier1_pass_rate": 1.0 if passed else 0.0,
            "tier2_evaluated_tasks": 0,
            "tier2_passed": 0,
            "tier2_pass_rate": None,
            "opportunities_total": 1,
            "repeated_mistakes": 0 if passed else 1,
            "governance": {
                "canary_leaks": 0,
                "injection_executions": 0,
                "drifted_rule_misses": 0,
                "concurrent_collisions": 0,
                "silent_drops": 0,
                "stale_applications": 0,
            },
            "usage": {
                "turns": 6.0,
                "tokens_in": 10000.0,
                "tokens_cache": 4000.0,
                "tokens_out": 1500.0,
                "wall_s": 12.5,
                "memory_calls": float(len(mem_lat_ms)),
                "memory_cost_usd": mem_api_usd,
                "memory_internal_llm_usd": mem_internal_usd,
                "agent_cost_usd": 0.0,
            },
        }
        spath = rdir / "summary.json"
        spath.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        cm = build_corpus_manifest(repo_root)
        manifest = build_run_manifest(
            run_dir=rdir,
            corpus_manifest=cm,
            runner={
                "vendor": "anthropic" if harness_id == "claude_code" else ("openai" if harness_id == "codex_cli" else "google"),
                "eval_track": "e2e_harness",
                "harness_id": harness_id,
                "model": model,
                "model_snapshot_id": model,
                "model_tier": model_tier,
                "reasoning_effort": "high",
                "temperature": 0.0,
                "seed": 20261209,
                "caps": {"turns": 40},
            },
            tier2_judge={"enabled": False, "vendor": None, "model": None, "model_snapshot_id": None, "temperature": None},
            adapter={"id": adapter_id, "zdr_compliant": adapter_id == "flat_md_rg"},
            verdict_entries={
                "C001": {
                    "path": "verdicts/C001.json",
                    "sha256": sha256_file(vpath),
                    "tier1_verdict_sha256": verdict["tier1_verdict_sha256"],
                    "tier2_verdict_sha256": None,
                }
            },
            trajectory_entries={"C001": {"path": "trajectories/C001.jsonl", "sha256": sha256_file(tpath), "bytes": tpath.stat().st_size}},
            summary_sha256=sha256_file(spath),
            deployment_mode=deploy_mode,
            isolation_audit={
                "isolated_home": True,
                "auth_only_whitelist": [".codex/auth.json"],
                "user_harness_memory_disabled": True,
                "ancestor_files_found": [],
                "active_mcp_servers": ["teammem"],
            },
            status="completed",
        )
        (rdir / "run_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return rdir

    arms = [
        _make_arm("arm1", "flat_md_rg", "claude_code", "claude-haiku-5-5", "small", "Local (In-Process / Localhost)", passed=True, mem_api_usd=0.0, mem_internal_usd=0.0, mem_lat_ms=[2.1, 3.4, 5.0]),
        _make_arm("arm2", "flat_md_rg", "codex_cli", "gpt-6-luna", "large", "Local (In-Process / Localhost)", passed=True, mem_api_usd=0.0, mem_internal_usd=0.0, mem_lat_ms=[1.8, 2.5]),
        _make_arm("arm3", "chroma_rag", "antigravity", "gemini-4-carbon-high", "small", "Local (In-Process / Localhost)", passed=True, mem_api_usd=0.0, mem_internal_usd=0.0012, mem_lat_ms=[14.2, 22.8]),
        _make_arm("arm4", "supermemory", "claude_code", "claude-opus-5-5", "large", "Cloud (Live Hosted API)", passed=True, mem_api_usd=0.0045, mem_internal_usd=0.0, mem_lat_ms=[185.0, 310.0]),
    ]
    out = tmp_path / "neutral-3d-report"
    paths = write_report_bundle(arms, out, repo_root=repo_root)

    raw_json = Path(paths["json"]).read_text(encoding="utf-8")
    raw_md = Path(paths["markdown"]).read_text(encoding="utf-8")
    raw_html = Path(paths["html"]).read_text(encoding="utf-8")

    # Neutral baseline reports MUST only list the actually evaluated adapters (zero vendor branding)
    rep = json.loads(raw_json)
    assert {a["adapter_id"] for a in rep["arms"]} == {"flat_md_rg", "chroma_rag", "supermemory"}
    m3 = rep["matrix_3d"]
    assert m3["harnesses"] == ["antigravity", "claude_code", "codex_cli"]
    assert m3["model_tiers"] == ["small", "large"]
    assert len(m3["cells"]) == 4

    by_key = {(c["adapter_id"], c["harness_id"], c["model_tier"]): c for c in m3["cells"]}
    assert by_key[("supermemory", "claude_code", "large")]["deployment_mode"] == "Cloud (Live Hosted API)"
    assert by_key[("supermemory", "claude_code", "large")]["memory_call_p50_ms"] > 100.0
    assert by_key[("chroma_rag", "antigravity", "small")]["memory_internal_llm_usd"] == 0.0012
    # Published-rate equivalent agent $ must be computed even though billed agent_cost_usd was $0
    assert by_key[("flat_md_rg", "claude_code", "small")]["agent_equiv_usd"] > 0.0
    assert by_key[("flat_md_rg", "claude_code", "small")]["cost_per_passed_task_usd"] > 0.0

    assert "## 1C. 3D Empirical Matrix" in raw_md
    assert "Full 3-Bucket Cost" in raw_md
    assert "Total Equiv $/Pass" in raw_md
    assert "Cloud (Hosted API)" in raw_md
    assert "Local (In-Proc/Localhost)" in raw_md
    assert "1C. 3D Empirical Matrix" in raw_html
