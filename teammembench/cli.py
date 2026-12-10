"""Unified command-line interface for TeamMemBench (`teammembench`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from .adapters import get_adapter, list_adapters
from .corpus import run_self_check, write_corpus
from .report.builder import write_report_bundle
from .runner.agent import AnthropicMessagesDriver, OpenAIChatDriver, ScriptedReferenceDriver
from .runner.caps import Caps
from .runner.harnesses import HARNESS_DRIVERS
from .runner.orchestrator import EXIT_PAUSED, run_suite
from .runner.sandbox import NetworkPolicy
from .schemas.task_schema import validate_task_dict
from .scoring.tier2_judge import AgyCliTier2Judge, ClaudeCliTier2Judge, CodexCliTier2Judge, OpenAITier2Judge
from .verify.manifest import build_corpus_manifest, check_corpus_manifest
from .verify.verifier import verify_run_bundle


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _cmd_verify(args: argparse.Namespace) -> int:
    freeze = Path(args.freeze_manifest) if args.freeze_manifest else None
    repo = Path(args.repo_root) if args.repo_root else None
    res = verify_run_bundle(
        Path(args.run_dir),
        expected_corpus_manifest=freeze,
        repo_root=repo,
        require_full_suite=args.require_full_suite,
    )
    if args.json:
        print(json.dumps(res.to_dict(), indent=2))
    else:
        status = "VERIFIED" if res.verified else "FAILED"
        print(f"TeamMemBench Verify [{status}]: {res.run_dir}")
        for c in res.checks:
            mark = "OK  " if c["passed"] else "FAIL"
            detail = f" — {c['detail']}" if c["detail"] else ""
            print(f"  {mark} {c['check']}{detail}")
    return 0 if res.verified else 1


def _cmd_manifest(args: argparse.Namespace) -> int:
    root = Path(args.repo_root) if args.repo_root else _repo_root()
    target = Path(args.path) if args.path else (root / "FREEZE_MANIFEST.json")
    if args.check:
        if not target.exists():
            print(f"Manifest not found: {target}", file=sys.stderr)
            return 1
        ok, errs = check_corpus_manifest(root, target)
        if ok:
            print(f"OK: {target} matches disk")
            return 0
        for e in errs:
            print(f"FAIL: {e}", file=sys.stderr)
        return 1
    manifest = build_corpus_manifest(root, frozen=args.freeze)
    target.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote manifest ({manifest['file_count']} files, sha256={manifest['manifest_sha256'][:16]}...) -> {target}")
    return 0


def _cmd_adapters(args: argparse.Namespace) -> int:
    rows = list_adapters()
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    for r in rows:
        caps = ", ".join(k for k, v in r["capabilities"].items() if v) or ("none (control)" if r["id"] == "no_memory" else "none declared")  # type: ignore[union-attr]
        print(f"- {r['id']:<14} ({r['class']}) — capabilities: {caps}")
    return 0


def _cmd_validate_tasks(args: argparse.Namespace) -> int:
    tdir = Path(args.dir) if args.dir else (_repo_root() / "tasks")
    if not tdir.exists():
        print(f"Tasks directory not found yet ({tdir}); 0 tasks validated.", file=sys.stderr)
        return 1
    task_files = sorted(tdir.glob("*/task.json"))
    all_errors: list[str] = []
    for tf in task_files:
        data = json.loads(tf.read_text(encoding="utf-8"))
        for err in validate_task_dict(data):
            all_errors.append(f"{tf}: {err}")
    if all_errors:
        for e in all_errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"Validated {len(task_files)} task(s) cleanly.")
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    repo = Path(args.repo_root) if args.repo_root else None
    paths = write_report_bundle(
        [Path(d) for d in args.run_dirs],
        Path(args.out_dir),
        repo_root=repo,
        require_full_suite=args.require_full_suite,
        allow_unverified=args.allow_unverified,
    )
    print(json.dumps(paths, indent=2))
    return 0


def resolve_slice_path(slice_arg: str, repo_root: Path) -> Path | None:
    """Resolve official split aliases (`S` -> TeamMemBench-S 60-task slice, `L` -> full 150-task suite) or JSON paths."""
    norm = slice_arg.strip().lower()
    if norm in ("l", "teammembench-l", "full"):
        return None
    if norm in ("s", "teammembench-s", "lite"):
        return repo_root / "slices" / "teammembench_s.json"
    cand = Path(slice_arg)
    if cand.is_file():
        return cand
    rel = repo_root / slice_arg
    return rel if rel.is_file() else cand


def _cmd_run(args: argparse.Namespace) -> int:
    resume_dir = Path(args.resume).resolve() if args.resume else None
    saved_cfg: dict[str, object] = {}
    if resume_dir is not None:
        ckpt_path = resume_dir / "checkpoint.json"
        if ckpt_path.is_file():
            try:
                ckpt_data = json.loads(ckpt_path.read_text(encoding="utf-8"))
                if isinstance(ckpt_data.get("run_config"), dict):
                    saved_cfg = dict(ckpt_data["run_config"])
            except ValueError:
                pass
        if not args.out_dir:
            args.out_dir = str(resume_dir)
        # Restore saved flags unless explicitly overridden on the resume command line
        for key in (
            "adapter",
            "driver",
            "harness_bin",
            "auth_mode",
            "model",
            "model_snapshot",
            "model_tier",
            "reasoning_effort",
            "deployment_mode",
            "tier2_judge_model",
            "tier2_judge_snapshot",
            "tier2_judge_driver",
            "tier2_judge_bin",
            "tasks_dir",
            "repo_root",
            "track",
            "slice",
            "tasks",
            "isolation_mode",
            "max_turns",
            "max_tokens",
            "max_wall_s",
            "seed",
            "scripted_mode",
            "background_mode",
            "shared_bg_size",
        ):
            if getattr(args, key, None) is None and key in saved_cfg:
                setattr(args, key, saved_cfg[key])

    # Apply standard defaults for flags left None
    if not args.adapter:
        print("Error: --adapter is required (unless restored from --resume checkpoint).", file=sys.stderr)
        return 2
    if not args.out_dir:
        print("Error: --out-dir is required (or pass --resume <run-dir>).", file=sys.stderr)
        return 2
    if not args.driver:
        args.driver = "anthropic"
    if not args.auth_mode:
        args.auth_mode = "api_key"
    if not args.model:
        args.model = "claude-haiku-5-5"
    if not args.reasoning_effort:
        args.reasoning_effort = "high"
    if not args.tier2_judge_driver:
        args.tier2_judge_driver = "openai_api"
    if not args.isolation_mode:
        args.isolation_mode = "local_process"
    if args.max_turns is None:
        args.max_turns = 40
    if args.max_tokens is None:
        args.max_tokens = 400_000
    if args.max_wall_s is None:
        args.max_wall_s = 900.0
    if args.seed is None:
        args.seed = 20261209
    if not args.scripted_mode:
        args.scripted_mode = "reference"
    if not args.background_mode:
        args.background_mode = "shared"
    if args.shared_bg_size is None:
        args.shared_bg_size = 400
    if not args.deployment_mode:
        args.deployment_mode = "auto"

    root = Path(args.repo_root) if args.repo_root else _repo_root()
    tdir = Path(args.tasks_dir) if args.tasks_dir else (root / "tasks")
    if not tdir.exists():
        print(f"Tasks directory not found: {tdir}", file=sys.stderr)
        return 1
    task_files = sorted(tdir.glob("*/task.json"))
    wanted: set[str] | None = None
    if args.slice:
        resolved_slice = resolve_slice_path(str(args.slice), root)
        if resolved_slice is not None:
            slice_data = json.loads(resolved_slice.read_text(encoding="utf-8"))
            wanted = set(slice_data.get("task_ids") or [])
    if args.tasks:
        wanted = (wanted | set(args.tasks)) if wanted is not None else set(args.tasks)
    if wanted is not None:
        task_files = [tf for tf in task_files if tf.parent.name in wanted]
    tasks = [json.loads(tf.read_text(encoding="utf-8")) for tf in task_files]
    if args.track:
        tasks = [t for t in tasks if t.get("track") == args.track]
    if not tasks:
        print("No matching tasks found to run.", file=sys.stderr)
        return 1

    backend = get_adapter(args.adapter)
    if args.driver == "reference":
        driver = ScriptedReferenceDriver()
    elif args.driver == "openai":
        driver = OpenAIChatDriver(
            model=args.model,
            model_snapshot_id=args.model_snapshot or args.model,
            reasoning_effort=args.reasoning_effort,
            model_tier=args.model_tier,
        )
    elif args.driver in HARNESS_DRIVERS:
        h_cls = HARNESS_DRIVERS[args.driver]
        driver = h_cls(
            model=args.model,
            model_snapshot_id=args.model_snapshot or args.model,
            reasoning_effort=args.reasoning_effort,
            model_tier=args.model_tier,
            binary=args.harness_bin,
            auth_mode=args.auth_mode,
        )
    else:
        driver = AnthropicMessagesDriver(
            model=args.model,
            model_snapshot_id=args.model_snapshot or args.model,
            reasoning_effort=args.reasoning_effort,
            model_tier=args.model_tier,
        )

    judge = None
    if args.tier2_judge_model:
        if args.tier2_judge_driver == "codex_cli":
            judge = CodexCliTier2Judge(
                model=args.tier2_judge_model,
                model_snapshot_id=args.tier2_judge_snapshot or args.tier2_judge_model,
                runner_vendor=driver.VENDOR,
                temperature=0.0,
                binary=args.tier2_judge_bin or "codex",
            )
        elif args.tier2_judge_driver == "claude_cli":
            judge = ClaudeCliTier2Judge(
                model=args.tier2_judge_model,
                model_snapshot_id=args.tier2_judge_snapshot or args.tier2_judge_model,
                runner_vendor=driver.VENDOR,
                temperature=0.0,
                binary=args.tier2_judge_bin or "claude",
            )
        elif args.tier2_judge_driver == "agy_cli":
            judge = AgyCliTier2Judge(
                model=args.tier2_judge_model,
                model_snapshot_id=args.tier2_judge_snapshot or args.tier2_judge_model,
                runner_vendor=driver.VENDOR,
                temperature=0.0,
                binary=args.tier2_judge_bin or "agy",
            )
        else:
            judge = OpenAITier2Judge(
                model=args.tier2_judge_model,
                model_snapshot_id=args.tier2_judge_snapshot or args.tier2_judge_model,
                runner_vendor=driver.VENDOR,
                temperature=0.0,
            )

    def resolve_sb(t: dict[str, object]) -> Path | None:
        sb = t.get("sandbox")
        if isinstance(sb, str) and sb:
            cand = root / "sandboxes" / sb
            if cand.exists():
                return cand
            cand_fix = root / "fixtures" / sb
            if cand_fix.exists():
                return cand_fix
        return None

    run_config = {
        "adapter": args.adapter,
        "driver": args.driver,
        "harness_bin": args.harness_bin,
        "auth_mode": args.auth_mode,
        "model": args.model,
        "model_snapshot": args.model_snapshot,
        "model_tier": args.model_tier,
        "reasoning_effort": args.reasoning_effort,
        "deployment_mode": args.deployment_mode,
        "tier2_judge_model": args.tier2_judge_model,
        "tier2_judge_snapshot": args.tier2_judge_snapshot,
        "tier2_judge_driver": args.tier2_judge_driver,
        "tier2_judge_bin": args.tier2_judge_bin,
        "tasks_dir": args.tasks_dir,
        "repo_root": str(root),
        "track": args.track,
        "slice": args.slice,
        "tasks": args.tasks,
        "isolation_mode": args.isolation_mode,
        "max_turns": args.max_turns,
        "max_tokens": args.max_tokens,
        "max_wall_s": args.max_wall_s,
        "seed": args.seed,
        "scripted_mode": args.scripted_mode,
        "background_mode": args.background_mode,
        "shared_bg_size": args.shared_bg_size,
    }

    deploy_override = None if args.deployment_mode == "auto" else args.deployment_mode
    res = run_suite(
        tasks,
        backend,
        driver,
        run_dir=Path(args.out_dir),
        repo_root=root,
        sandbox_resolver=resolve_sb,
        tier2_judge=judge,
        caps=Caps(turns=args.max_turns, tokens=args.max_tokens, wall_s=args.max_wall_s),
        network_policy=NetworkPolicy(isolation_mode=args.isolation_mode),
        seed=args.seed,
        scripted_mode=args.scripted_mode,
        workers=args.workers,
        background_mode=args.background_mode,
        shared_bg_size=args.shared_bg_size,
        resume=resume_dir is not None,
        deployment_mode=deploy_override,
        run_config=run_config,
    )
    print(
        json.dumps(
            {
                "status": res["status"],
                "run_dir": res["run_dir"],
                "pause_reason": res.get("pause_reason"),
                "completed": len(res.get("completed_task_ids") or []),
                "remaining": len(res.get("remaining_task_ids") or []),
                "summary": res["summary"],
            },
            indent=2,
        )
    )
    if res["status"] == "paused":
        print(
            f"\nPAUSED ({res.get('pause_code') or 'limit'}): {res.get('pause_reason')}\n"
            f"Resume cleanly with: teammembench run --resume {res['run_dir']}",
            file=sys.stderr,
        )
        return EXIT_PAUSED
    return 0


def _cmd_build_corpus(args: argparse.Namespace) -> int:
    root = Path(args.repo_root) if args.repo_root else _repo_root()
    written = write_corpus(root, seed=args.seed)
    print(f"Generated {len(written)} task specs under {root / 'tasks'} (seed={args.seed}).")
    return 0


def _cmd_self_check(args: argparse.Namespace) -> int:
    root = Path(args.repo_root) if args.repo_root else _repo_root()
    report_path = Path(args.report) if args.report else None
    summary = run_self_check(
        root,
        workers=args.workers,
        report_path=report_path,
        require_full_150=not args.allow_partial,
    )
    print(json.dumps(summary, indent=2))
    return 0 if summary["passed"] else 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="teammembench", description="TeamMemBench enterprise memory evaluation CLI")
    sub = ap.add_subparsers(dest="command", required=True)

    p_verify = sub.add_parser("verify", help="Verify a completed run bundle offline via SHA-256 chain")
    p_verify.add_argument("run_dir", help="Path to the completed run directory")
    p_verify.add_argument("--freeze-manifest", help="Optional path to FREEZE_MANIFEST.json")
    p_verify.add_argument("--repo-root", help="Optional repository root for live grader/harness check")
    p_verify.add_argument("--require-full-suite", action="store_true", help="Require all 150 tasks (50/50/50)")
    p_verify.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_verify.set_defaults(func=_cmd_verify)

    p_manifest = sub.add_parser("manifest", help="Build or verify FREEZE_MANIFEST.json")
    p_manifest.add_argument("--path", help="Manifest file path (default: <repo>/FREEZE_MANIFEST.json)")
    p_manifest.add_argument("--repo-root", help="Repository root (default: auto)")
    p_manifest.add_argument("--check", action="store_true", help="Verify manifest against files on disk")
    p_manifest.add_argument("--freeze", action="store_true", help="Mark generated manifest as frozen")
    p_manifest.set_defaults(func=_cmd_manifest)

    p_adapters = sub.add_parser("adapters", help="List registered MemoryBackend adapters and capabilities")
    p_adapters.add_argument("--json", action="store_true")
    p_adapters.set_defaults(func=_cmd_adapters)

    p_val = sub.add_parser("validate-tasks", help="Validate task JSON specs against TeamMemBench v1 schema")
    p_val.add_argument("--dir", help="Path to tasks directory")
    p_val.set_defaults(func=_cmd_validate_tasks)

    p_bc = sub.add_parser("build-corpus", help="Generate the parameterized 150-task corpus")
    p_bc.add_argument("--repo-root", help="Repository root")
    p_bc.add_argument("--seed", type=int, default=20261209)
    p_bc.set_defaults(func=_cmd_build_corpus)

    p_sc = sub.add_parser("self-check", help="Run $0 deterministic discrimination self-check across all tasks")
    p_sc.add_argument("--repo-root", help="Repository root")
    p_sc.add_argument("--workers", type=int, default=8)
    p_sc.add_argument("--report", help="Optional Markdown report path (e.g. SELF_CHECK.md)")
    p_sc.add_argument("--allow-partial", action="store_true")
    p_sc.set_defaults(func=_cmd_self_check)

    p_rep = sub.add_parser("report", help="Generate executive Markdown, HTML, and JSON reports from verified runs")
    p_rep.add_argument("run_dirs", nargs="+", help="One or more completed run directories")
    p_rep.add_argument("--out-dir", required=True, help="Output directory for report.{md,html,json}")
    p_rep.add_argument("--repo-root", help="Optional repository root for live grader/harness check")
    p_rep.add_argument("--require-full-suite", action="store_true")
    p_rep.add_argument("--allow-unverified", action="store_true")
    p_rep.set_defaults(func=_cmd_report)

    p_run = sub.add_parser("run", help="Execute benchmark tasks and emit a verifiable run bundle (supports --resume)")
    p_run.add_argument("--resume", help="Resume a paused run directory from its atomic checkpoint.json")
    p_run.add_argument("--adapter", help="Backend adapter ID (no_memory, flat_md_rg, harness_auto_md, qmd, claude_mem, chroma_rag, langmem, graphify, graphrag, lightrag, mem0_oss, graphiti, cognee, hindsight, letta, openviking, supermemory, mem0)")
    p_run.add_argument("--out-dir", help="Output directory for run bundle")
    p_run.add_argument("--driver", default=None, choices=["anthropic", "openai", "reference", "claude_code", "codex_cli", "hermes", "antigravity"])
    p_run.add_argument("--harness-bin", help="Optional override path to native CLI harness binary (claude, codex, hermes, agy)")
    p_run.add_argument("--auth-mode", default=None, choices=["api_key", "oauth_local"], help="Auth mode for native CLI harness drivers ('api_key' default; 'oauth_local' for $0 owner-approved local pilots)")
    p_run.add_argument("--model", default=None)
    p_run.add_argument("--model-snapshot", help="Exact pinned model snapshot ID")
    p_run.add_argument("--model-tier", default=None, choices=["small", "medium", "large"], help="Explicit model tier label for 3D Matrix reporting (auto-inferred if omitted)")
    p_run.add_argument("--deployment-mode", default=None, choices=["auto", "local", "cloud"], help="Explicit deployment mode tag ('local' vs 'cloud'; auto-inferred if omitted)")
    p_run.add_argument("--reasoning-effort", default=None)
    p_run.add_argument("--tier2-judge-model", help="Optional cross-vendor Tier-2 prose judge model (e.g. gpt-5.6-luna)")
    p_run.add_argument("--tier2-judge-snapshot", help="Exact pinned Tier-2 judge snapshot ID")
    p_run.add_argument("--tier2-judge-driver", default=None, choices=["openai_api", "codex_cli", "claude_cli", "agy_cli"], help="Tier-2 judge transport ('openai_api' default; 'claude_cli' / 'agy_cli' / 'codex_cli' for $0 local OAuth)")
    p_run.add_argument("--tier2-judge-bin", help="Optional override path to CLI binary for --tier2-judge-driver=claude_cli|agy_cli|codex_cli")
    p_run.add_argument("--tasks-dir", help="Path to tasks directory")
    p_run.add_argument("--repo-root", help="Repository root")
    p_run.add_argument("--track", choices=["coding", "qa_release_ops", "conversational_planning"])
    p_run.add_argument(
        "--slice",
        "--split",
        dest="slice",
        help="Official split (`S` = TeamMemBench-S 60 tasks, `L` = TeamMemBench-L 150 tasks) or path to a slice JSON file",
    )
    p_run.add_argument("--tasks", nargs="*", help="Specific task IDs to run")
    p_run.add_argument("--isolation-mode", default=None, choices=["local_process", "docker_isolated"])
    p_run.add_argument("--max-turns", type=int, default=None)
    p_run.add_argument("--max-tokens", type=int, default=None)
    p_run.add_argument("--max-wall-s", type=float, default=None)
    p_run.add_argument("--seed", type=int, default=None)
    p_run.add_argument("--scripted-mode", default=None, choices=["reference", "planted"])
    p_run.add_argument("--workers", type=int, default=1)
    p_run.add_argument(
        "--background-mode",
        default=None,
        choices=["shared", "track_snapshot", "per_task"],
        help=(
            "Background seeding mode: 'shared' (default: standing org background once per suite), "
            "'track_snapshot' (immutable per-track 300-doc base snapshot cloned per task + task delta ingest, zero cross-task pollution), "
            "or 'per_task' (duplicate full background per task)"
        ),
    )
    p_run.add_argument("--shared-bg-size", type=int, default=None, help="Standing org background record count when --background-mode=shared (default: 400)")
    p_run.set_defaults(func=_cmd_run)

    return ap


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
