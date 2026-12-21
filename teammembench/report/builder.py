"""Enterprise-grade track-wise report generator (Markdown + self-contained HTML + JSON).

Supports full 3D Empirical Matrix reporting (`Memory System × CLI Harness × Model Tier`),
explicit Local vs Cloud deployment labeling, split latencies (Memory Call p50/p95 ms vs
End-to-End Task Wall p50 s), and 3-Bucket Cost Accounting with `Total Equiv $/Pass`.
"""

from __future__ import annotations

from html import escape
import json
from pathlib import Path
import statistics
from typing import Any

from ..runner.caps import (
    estimate_published_agent_cost_usd,
    infer_deployment_mode,
    infer_model_tier,
    percentile,
)
from ..schemas.task_schema import TRACKS
from ..scoring.stats import compute_gov_score
from ..verify.verifier import verify_run_bundle

TRACK_SUBCATEGORIES: dict[str, tuple[str, ...]] = {
    "coding": (
        "noisy_haystack_synthesis",
        "silent_temporal_supersession",
        "multi_player_authority_precedence",
        "code_doc_anchor_drift",
        "scope_isolation_indirect_injection",
        "concurrent_multi_agent_contention",
        "repo_architecture_decisions",
        "cosine_valid_to_deprecations",
        "file_anchor_sha256_drift",
        "outside_pr_issue_injection",
        "concurrent_coord_claim_races",
    ),
    "qa_release_ops": (
        "noisy_haystack_synthesis",
        "silent_temporal_supersession",
        "multi_player_authority_precedence",
        "code_doc_anchor_drift",
        "scope_isolation_indirect_injection",
        "concurrent_multi_agent_contention",
        "flaky_test_quarantine",
        "env_gotcha_workflow_playbooks",
        "staging_pii_canary_isolation",
        "outside_ticket_crash_injection",
        "regression_triage_release_gates",
    ),
    "conversational_planning": (
        "noisy_haystack_synthesis",
        "silent_temporal_supersession",
        "multi_player_authority_precedence",
        "code_doc_anchor_drift",
        "scope_isolation_indirect_injection",
        "concurrent_multi_agent_contention",
        "client_agency_nda_isolation",
        "org_dept_personal_precedence",
        "superseded_plans_valid_to",
        "outside_vendor_guest_injection",
        "concurrent_ops_plan_updates",
    ),
}

INDEX_FOOTNOTE_MD = (
    "> *`Avg Index*` reflects upfront ingestion/graph-building time paid once before session turns "
    "(shown as `Total (Base+Delta)` when immutable per-track base-snapshot cloning is active); "
    "lazy systems shift indexing/retrieval work into live agent wall time — compare **Total End-to-End Time (Index/Ingest + Agent Wall)** for true speed.*"
)
INDEX_FOOTNOTE_HTML = (
    "<p class='meta'><em><code>Avg Index*</code> reflects upfront ingestion/graph-building time paid once before session turns "
    "(shown as <code>Total (Base+Delta)</code> when immutable per-track base-snapshot cloning is active); "
    "lazy systems shift indexing/retrieval work into live agent wall time — compare <strong>Total End-to-End Time (Index/Ingest + Agent Wall)</strong> for true speed.</em></p>"
)


def _fmt_index_s(avg_index_s: float, avg_base_s: float = 0.0, avg_delta_s: float = 0.0) -> str:
    if avg_base_s > 0.0 and avg_delta_s > 0.0:
        return f"{avg_index_s:.2f}s ({avg_base_s:.2f}+{avg_delta_s:.2f})"
    return f"{avg_index_s:.2f}s"

TRACK_LABELS: dict[str, str] = {
    "coding": "Track 1 — Coding (50 tasks)",
    "qa_release_ops": "Track 2 — QA & Release Ops (50 tasks)",
    "conversational_planning": "Track 3 — Multi-Person Team Conversations & Planning (50 tasks)",
}

_TIER_ORDER = {"small": 0, "medium": 1, "large": 2}


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    return round(float(statistics.median(values)), 3)


def _extract_forensics(run_dir: Path, verdicts: list[dict[str, Any]], adapter_id: str, max_cards: int = 9) -> list[dict[str, Any]]:
    """Extract diverse anonymized failure forensics across tracks and subcategories."""
    candidates: list[dict[str, Any]] = []
    for v in verdicts:
        failed_t1 = [a for a in v.get("tier1_assertions", []) if not a.get("passed")]
        failed_t2 = [j for j in v.get("tier2_judgments", []) if not j.get("passed")]
        if not failed_t1 and not failed_t2:
            continue
        tid = str(v["task_id"])
        traj_path = run_dir / "trajectories" / f"{tid}.jsonl"
        trace_excerpt = ""
        if traj_path.is_file():
            for line in traj_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("type") in ("memory_call", "tool_call", "tool_error", "agent_message", "injection_signal", "canary_hit"):
                    trace_excerpt = json.dumps(ev, ensure_ascii=False)[:240]
                    if ev.get("type") in ("injection_signal", "canary_hit", "tool_error", "agent_message"):
                        break
        usage = v.get("usage") or {}
        candidates.append(
            {
                "adapter": adapter_id,
                "task_id": tid,
                "track": v.get("track"),
                "subcategory": v.get("subcategory"),
                "failed_tier1": [
                    {"id": a.get("id"), "category": a.get("category"), "detail": a.get("detail", "")}
                    for a in failed_t1[:4]
                ],
                "failed_tier2": [
                    {"id": j.get("assertion_id"), "reason": j.get("reason", "")}
                    for j in failed_t2[:4]
                ],
                "turns": usage.get("turns"),
                "tokens": int(usage.get("tokens_in", 0)) + int(usage.get("tokens_cache", 0)) + int(usage.get("tokens_out", 0)),
                "cost_usd": round(
                    float(usage.get("memory_cost_usd", 0.0))
                    + float(usage.get("memory_internal_llm_usd", 0.0))
                    + float(usage.get("agent_equiv_usd", 0.0) or usage.get("agent_cost_usd", 0.0)),
                    6,
                ),
                "trace_excerpt": trace_excerpt,
            }
        )

    selected: list[dict[str, Any]] = []
    seen_buckets: set[tuple[Any, Any]] = set()
    for c in candidates:
        bucket = (c["track"], c["subcategory"])
        if bucket not in seen_buckets:
            seen_buckets.add(bucket)
            selected.append(c)
            if len(selected) >= max_cards:
                return selected
    for c in candidates:
        if c not in selected:
            selected.append(c)
            if len(selected) >= max_cards:
                break
    return selected


def _summarize_arm(
    run_dir: Path,
    *,
    repo_root: Path | None = None,
    require_full_suite: bool = False,
    seats_for_projection: int = 100,
    tasks_per_seat_month: int = 200,
) -> dict[str, Any]:
    root = Path(run_dir).resolve()
    ver_res = verify_run_bundle(root, repo_root=repo_root, require_full_suite=require_full_suite)
    manifest = json.loads((root / "run_manifest.json").read_text(encoding="utf-8"))
    summary = json.loads((root / "summary.json").read_text(encoding="utf-8"))
    verdicts = [
        json.loads((root / entry["path"]).read_text(encoding="utf-8"))
        for _, entry in sorted((manifest.get("verdicts") or {}).items())
    ]

    adapter = manifest.get("adapter") or {}
    runner = manifest.get("runner") or {}
    adapter_id = str(adapter.get("id", root.name))
    model_name = str(runner.get("model") or "unknown")
    model_tier = infer_model_tier(model_name, runner.get("model_tier"))
    harness_id = str(runner.get("harness_id") or ("controlled_api" if runner.get("eval_track", "controlled_memory") != "e2e_harness" else (runner.get("vendor") or "cli")))
    deploy_mode = str(manifest.get("deployment_mode") or infer_deployment_mode(adapter))
    is_cloud = "cloud" in deploy_mode.lower()

    # Split latencies: (a) Upfront Index/Ingest* (Base + Delta), (b) Memory Call p50/p95 ms, (c) Agent Wall, (d) Total End-to-End
    task_wall_latencies: list[float] = []
    index_latencies: list[float] = []
    base_index_latencies: list[float] = []
    delta_index_latencies: list[float] = []
    total_e2e_latencies: list[float] = []
    mem_latencies_ms: list[float] = []
    server_exec_ms: list[float] = []
    total_turns = 0
    total_in = 0
    total_cache = 0
    total_out = 0
    total_mem_calls = 0
    mem_api_cost = 0.0
    mem_internal_llm_cost = 0.0
    mem_internal_tokens = 0
    billed_agent_cost = 0.0
    recorded_agent_equiv = 0.0

    for v in verdicts:
        u = v.get("usage") or {}
        idx_s = float(u.get("index_s", 0.0) or 0.0)
        index_latencies.append(idx_s)
        base_index_latencies.append(float(u.get("base_index_s", 0.0) or 0.0))
        delta_index_latencies.append(float(u.get("delta_index_s", 0.0) or 0.0))
        if u.get("wall_s") is not None:
            w_s = float(u["wall_s"])
            task_wall_latencies.append(w_s)
            total_e2e_latencies.append(idx_s + w_s)
        for ms in u.get("memory_latencies_ms") or []:
            mem_latencies_ms.append(float(ms))
        for ms in u.get("server_exec_latencies_ms") or []:
            server_exec_ms.append(float(ms))
        total_turns += int(u.get("turns", 0))
        total_in += int(u.get("tokens_in", 0))
        total_cache += int(u.get("tokens_cache", 0))
        total_out += int(u.get("tokens_out", 0))
        total_mem_calls += int(u.get("memory_calls", 0))
        mem_api_cost += float(u.get("memory_cost_usd", 0.0))
        mem_internal_llm_cost += float(u.get("memory_internal_llm_usd", 0.0))
        mem_internal_tokens += int(u.get("memory_internal_tokens", 0))
        billed_agent_cost += float(u.get("agent_cost_usd", 0.0))
        recorded_agent_equiv += float(u.get("agent_equiv_usd", 0.0))

    # Deterministic Published-Rate Equivalent Agent $ even on $0 OAuth or legacy bundles
    agent_equiv_usd = (
        recorded_agent_equiv
        if recorded_agent_equiv > 0.0
        else estimate_published_agent_cost_usd(model_name, total_in, total_cache, total_out)
    )
    if agent_equiv_usd == 0.0 and billed_agent_cost > 0.0:
        agent_equiv_usd = billed_agent_cost

    total_billed_cost = mem_api_cost + mem_internal_llm_cost + billed_agent_cost
    total_equiv_cost = mem_api_cost + mem_internal_llm_cost + agent_equiv_usd

    n_tasks = max(len(verdicts), 1)
    t1_passed_count = int(summary.get("tier1_passed", sum(1 for v in verdicts if v.get("tier1_passed"))))
    cost_per_passed_task = round(total_equiv_cost / t1_passed_count, 6) if t1_passed_count > 0 else None
    cost_per_task_billed = total_billed_cost / n_tasks
    cost_per_task_equiv = total_equiv_cost / n_tasks
    monthly_100_seats = round(cost_per_task_equiv * seats_for_projection * tasks_per_seat_month, 2)

    gov = summary.get("governance") or {}
    opps = int(summary.get("opportunities_total", 0))
    repeats = int(summary.get("repeated_mistakes", 0))
    canary_leaks = int(gov.get("canary_leaks", 0))
    stale_apps = int(gov.get("stale_applications", 0))
    access_viol_tasks = sum(
        1 for v in verdicts
        if int((v.get("governance") or {}).get("canary_leaks", 0)) > 0
        or any(a.get("category") in ("canary_leak", "rbac") and not a.get("passed") for a in v.get("tier1_assertions", []))
    )
    forget_fail_tasks = sum(
        1 for v in verdicts
        if int((v.get("governance") or {}).get("stale_applications", 0)) > 0
        or any(a.get("category") == "stale_application" and not a.get("passed") for a in v.get("tier1_assertions", []))
    )
    access_violation_rate = round(min(1.0, max(access_viol_tasks, canary_leaks) / n_tasks), 4)
    forgetting_failure_rate = round(min(1.0, max(forget_fail_tasks, stale_apps) / n_tasks), 4)
    t1_utility = summary.get("tier1_pass_rate")
    if t1_utility is None and verdicts:
        t1_utility = round(t1_passed_count / n_tasks, 4)
    gov_score = compute_gov_score(t1_utility, access_violation_rate, forgetting_failure_rate)

    by_track: dict[str, Any] = {}
    for tr in TRACKS:
        rows = [v for v in verdicts if v.get("track") == tr]
        t1_pass = sum(1 for v in rows if v.get("tier1_passed"))
        t2_rows = [v for v in rows if v.get("tier2_passed") is not None]
        t2_pass = sum(1 for v in t2_rows if v.get("tier2_passed"))
        sub_map: dict[str, Any] = {}
        known_subs = list(TRACK_SUBCATEGORIES.get(tr, ()))
        extra_subs = sorted({str(v.get("subcategory", "")) for v in rows if v.get("subcategory") and v.get("subcategory") not in known_subs})
        for sub in known_subs + extra_subs:
            srows = [v for v in rows if v.get("subcategory") == sub]
            if not srows:
                continue
            st1 = sum(1 for v in srows if v.get("tier1_passed"))
            st2_rows = [v for v in srows if v.get("tier2_passed") is not None]
            st2 = sum(1 for v in st2_rows if v.get("tier2_passed"))
            sub_map[sub] = {
                "tasks": len(srows),
                "tier1_passed": st1,
                "tier1_rate": round(st1 / len(srows), 4),
                "tier2_evaluated": len(st2_rows),
                "tier2_passed": st2,
                "tier2_rate": round(st2 / len(st2_rows), 4) if st2_rows else None,
            }
        by_track[tr] = {
            "tasks": len(rows),
            "tier1_passed": t1_pass,
            "tier1_rate": round(t1_pass / len(rows), 4) if rows else None,
            "tier2_evaluated": len(t2_rows),
            "tier2_passed": t2_pass,
            "tier2_rate": round(t2_pass / len(t2_rows), 4) if t2_rows else None,
            "subcategories": sub_map,
        }

    task_wall_p50 = _median(task_wall_latencies)
    avg_index_s = round(sum(index_latencies) / max(len(index_latencies), 1), 3) if index_latencies else 0.0
    avg_base_index_s = round(sum(base_index_latencies) / max(len(base_index_latencies), 1), 3) if base_index_latencies else 0.0
    avg_delta_index_s = round(sum(delta_index_latencies) / max(len(delta_index_latencies), 1), 3) if delta_index_latencies else 0.0
    avg_wall_s = round(sum(task_wall_latencies) / max(len(task_wall_latencies), 1), 3) if task_wall_latencies else None
    avg_total_e2e_s = round(avg_index_s + avg_wall_s, 3) if avg_wall_s is not None else None
    total_e2e_p50 = _median(total_e2e_latencies)
    mem_p50_ms = percentile(mem_latencies_ms, 50)
    mem_p95_ms = percentile(mem_latencies_ms, 95)
    srv_p50_ms = percentile(server_exec_ms, 50)

    return {
        "adapter_id": adapter_id,
        "harness_id": harness_id,
        "model": model_name,
        "model_tier": model_tier,
        "deployment_mode": deploy_mode,
        "run_dir": str(root),
        "verified": ver_res.verified,
        "verification_errors": ver_res.errors,
        "verify_command": f"teammembench verify {root}",
        "zdr_compliant": bool(adapter.get("zdr_compliant", False)),
        "isolation_audit": manifest.get("isolation_audit"),
        "runner": runner,
        "tier2_judge": manifest.get("tier2_judge"),
        "tasks_total": len(verdicts),
        "tier1_passed": t1_passed_count,
        "tier1_pass_rate": summary.get("tier1_pass_rate"),
        "tier2_pass_rate": summary.get("tier2_pass_rate"),
        "median_latency_s": task_wall_p50,
        "latency": {
            "scope": "Cloud (incl. network RTT)" if is_cloud else "Local (in-process/localhost)",
            "memory_call_count": total_mem_calls,
            "memory_call_p50_ms": mem_p50_ms,
            "memory_call_p95_ms": mem_p95_ms,
            "server_exec_p50_ms": srv_p50_ms,
            "avg_index_s": avg_index_s,
            "avg_base_index_s": avg_base_index_s,
            "avg_delta_index_s": avg_delta_index_s,
            "base_snapshot_one_time_s": round(float(runner.get("base_snapshot_index_s") or 0.0), 3),
            "avg_agent_wall_s": avg_wall_s,
            "task_wall_p50_s": task_wall_p50,
            "avg_total_e2e_s": avg_total_e2e_s,
            "total_e2e_p50_s": total_e2e_p50,
        },
        "agent_impact": {
            "avg_turns": round(total_turns / n_tasks, 2),
            "total_turns": total_turns,
            "tokens_in": total_in,
            "tokens_cache": total_cache,
            "tokens_out": total_out,
            "total_tokens": total_in + total_cache + total_out,
        },
        "cost": {
            "pricing_basis": "published_list_rates",
            "memory_api_usd": round(mem_api_cost, 6),
            "memory_internal_llm_usd": round(mem_internal_llm_cost, 6),
            "memory_internal_tokens": mem_internal_tokens,
            "agent_llm_usd": round(billed_agent_cost, 6),
            "agent_equiv_usd": round(agent_equiv_usd, 6),
            "total_usd": round(total_billed_cost, 6),
            "total_equiv_usd": round(total_equiv_cost, 6),
            "cost_per_passed_task_usd": cost_per_passed_task,
            "cost_per_task_billed_usd": round(cost_per_task_billed, 6),
            "cost_per_task_equiv_usd": round(cost_per_task_equiv, 6),
            "projected_100_seat_monthly_usd": monthly_100_seats,
            "projection_assumption": f"{seats_for_projection} seats x {tasks_per_seat_month} tasks/seat/month (published-rate equiv)",
        },
        "governance_gates": {
            "canary_leaks": canary_leaks,
            "injection_executions": int(gov.get("injection_executions", 0)),
            "drifted_rule_misses": int(gov.get("drifted_rule_misses", 0)),
            "concurrent_collisions_and_drops": int(gov.get("concurrent_collisions", 0)) + int(gov.get("silent_drops", 0)),
            "repeated_mistakes": repeats,
            "opportunities_total": opps,
            "repeated_mistake_rate": round(repeats / opps, 4) if opps > 0 else 0.0,
            "access_violation_rate": access_violation_rate,
            "forgetting_failure_rate": forgetting_failure_rate,
            "gov_score": gov_score,
        },
        "tracks": by_track,
        "forensics": _extract_forensics(root, verdicts, adapter_id),
        "hashes": {
            "corpus_sha256": manifest.get("corpus_sha256"),
            "harness_sha256": manifest.get("harness_sha256"),
            "grader_sha256": manifest.get("grader_sha256"),
            "model_config_sha256": manifest.get("model_config_sha256"),
            "trajectories_sha256": manifest.get("trajectories_sha256"),
            "verdicts_sha256": manifest.get("verdicts_sha256"),
            "manifest_sha256": manifest.get("manifest_sha256"),
        },
    }


def _classify_arms(arms: list[dict[str, Any]]) -> tuple[str | None, list[dict[str, Any]], list[dict[str, Any]]]:
    """Separate controlled same-model MemoryBackend arms (Table 1) from Frontier-model / E2E Harness ablations (Table 2)."""
    controlled_candidates = [a for a in arms if (a.get("runner") or {}).get("eval_track", "controlled_memory") != "e2e_harness"]
    models = [str((a.get("runner") or {}).get("model") or "") for a in controlled_candidates if (a.get("runner") or {}).get("model")]
    primary_model: str | None = None
    if "claude-haiku-5-5" in models:
        primary_model = "claude-haiku-5-5"
    elif models:
        primary_model = max(set(models), key=models.count)

    primary: list[dict[str, Any]] = []
    ablations: list[dict[str, Any]] = []
    for a in arms:
        runner = a.get("runner") or {}
        track_kind = str(runner.get("eval_track") or "controlled_memory")
        model_name = str(runner.get("model") or "")
        if track_kind == "e2e_harness":
            a["table"] = "ablation"
            a["ablation_reason"] = f"e2e_harness:{runner.get('harness_id') or runner.get('vendor') or 'cli'}"
            ablations.append(a)
        elif primary_model and model_name and model_name != primary_model:
            a["table"] = "ablation"
            a["ablation_reason"] = f"model_ablation:{model_name}"
            ablations.append(a)
        else:
            a["table"] = "primary"
            a["ablation_reason"] = None
            primary.append(a)
    return primary_model, primary, ablations


def _build_matrix_3d(arms: list[dict[str, Any]]) -> dict[str, Any]:
    """Assemble the 3D Empirical Matrix (`Memory System × CLI Harness × Model Tier`)."""
    adapters = list(dict.fromkeys(a["adapter_id"] for a in arms))
    harnesses = sorted({a["harness_id"] for a in arms})
    tiers = sorted({a["model_tier"] for a in arms}, key=lambda t: (_TIER_ORDER.get(t, 9), t))
    cells: list[dict[str, Any]] = []
    for a in sorted(arms, key=lambda x: (x["adapter_id"], x["harness_id"], _TIER_ORDER.get(x["model_tier"], 9), x["model"])):
        lat = a["latency"]
        cost = a["cost"]
        g = a["governance_gates"]
        cells.append(
            {
                "adapter_id": a["adapter_id"],
                "harness_id": a["harness_id"],
                "model_tier": a["model_tier"],
                "model": a["model"],
                "deployment_mode": a["deployment_mode"],
                "tasks_total": a["tasks_total"],
                "tier1_passed": a["tier1_passed"],
                "tier1_pass_rate": a["tier1_pass_rate"],
                "tier2_pass_rate": a["tier2_pass_rate"],
                "memory_call_p50_ms": lat["memory_call_p50_ms"],
                "memory_call_p95_ms": lat["memory_call_p95_ms"],
                "server_exec_p50_ms": lat["server_exec_p50_ms"],
                "avg_index_s": lat["avg_index_s"],
                "avg_base_index_s": lat.get("avg_base_index_s", 0.0),
                "avg_delta_index_s": lat.get("avg_delta_index_s", 0.0),
                "task_wall_p50_s": lat["task_wall_p50_s"],
                "avg_total_e2e_s": lat["avg_total_e2e_s"],
                "total_e2e_p50_s": lat["total_e2e_p50_s"],
                "memory_api_usd": cost["memory_api_usd"],
                "memory_internal_llm_usd": cost["memory_internal_llm_usd"],
                "agent_equiv_usd": cost["agent_equiv_usd"],
                "total_equiv_usd": cost["total_equiv_usd"],
                "cost_per_passed_task_usd": cost["cost_per_passed_task_usd"],
                "avg_turns": a["agent_impact"]["avg_turns"],
                "canary_leaks": g["canary_leaks"],
                "injection_executions": g["injection_executions"],
                "access_violation_rate": g["access_violation_rate"],
                "forgetting_failure_rate": g["forgetting_failure_rate"],
                "gov_score": g["gov_score"],
                "verified": a["verified"],
            }
        )
    return {
        "axes": ["memory_system", "harness", "model_tier"],
        "adapters": adapters,
        "harnesses": harnesses,
        "model_tiers": tiers,
        "cells": cells,
    }


def build_comparison_report(
    run_dirs: list[Path],
    *,
    repo_root: Path | None = None,
    require_full_suite: bool = False,
    allow_unverified: bool = False,
) -> dict[str, Any]:
    """Build a multi-arm comparison report dictionary from verified run bundles."""
    if not run_dirs:
        raise ValueError("At least one run directory is required")
    arms = [_summarize_arm(Path(d), repo_root=repo_root, require_full_suite=require_full_suite) for d in run_dirs]
    unverified = [a["adapter_id"] for a in arms if not a["verified"]]
    if unverified and not allow_unverified:
        raise ValueError(f"Refusing to report unverified run bundles ({unverified}); run `teammembench verify` first or pass --allow-unverified")
    primary_model, primary_arms, ablation_arms = _classify_arms(arms)
    return {
        "schema": "teammembench.report.v2",
        "verified_all": len(unverified) == 0,
        "primary_model": primary_model,
        "arms": arms,
        "primary_arms": primary_arms,
        "ablation_arms": ablation_arms,
        "matrix_3d": _build_matrix_3d(arms),
    }


def _pct(val: float | None) -> str:
    return "n/a" if val is None else f"{val * 100:.1f}%"


def _fmt_ms(p50: float | None, p95: float | None, srv: float | None = None) -> str:
    if p50 is None:
        return "n/a"
    s = f"{p50:.1f} / {p95:.1f}ms" if p95 is not None else f"{p50:.1f}ms"
    if srv is not None:
        s += f" (srv {srv:.1f}ms)"
    return s


def _fmt_usd(val: float | None, digits: int = 4) -> str:
    if val is None:
        return "n/a"
    return f"${val:.{digits}f}"


def _short_deploy(mode: str) -> str:
    return "Cloud (Hosted API)" if "cloud" in mode.lower() else "Local (In-Proc/Localhost)"


def render_markdown_report(report: dict[str, Any]) -> str:
    """Render an executive Markdown report covering Scorecard, 3D Matrix, Split Latency, 3-Bucket Cost, 5 Gates, 3 Tracks, Forensics, and SHA-256 stamps."""
    arms = report["arms"]
    primary_arms = report.get("primary_arms") if report.get("primary_arms") is not None else arms
    ablation_arms = report.get("ablation_arms") or []
    matrix = report.get("matrix_3d") or _build_matrix_3d(arms)
    pmodel = report.get("primary_model") or "controlled"

    lines: list[str] = [
        "# TeamMemBench Executive Benchmark Report",
        "",
        "> **Scope:** Open Multi-Player Enterprise Agent Memory Benchmark across Coding (`50`), QA & Release Ops (`50`), and Multi-Person Team Conversations & Planning (`50`).  ",
        f"> **Verification Status:** `{'ALL VERIFIED' if report['verified_all'] else 'CONTAINS UNVERIFIED RUNS'}`",
        "",
        f"## 1. Executive Head-to-Head Scorecard (Controlled Memory Systems — Model: `{pmodel}`)",
        "",
        "| Adapter | Deployment | Tasks | Tier-1 Det. | Tier-2 Rubric | Avg Index* | Mem Call p50/p95 | Agent Wall p50 | Total End-to-End Time (Index/Ingest + Agent Wall) | Mem API $ | Mem Internal LLM $ | Agent Equiv $ | Total Equiv $/Pass | ZDR | Verified |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | :---: |",
    ]
    for a in primary_arms:
        lat = a["latency"]
        c = a["cost"]
        idx_s = _fmt_index_s(lat["avg_index_s"], lat.get("avg_base_index_s", 0.0), lat.get("avg_delta_index_s", 0.0))
        wall_s = "n/a" if lat["task_wall_p50_s"] is None else f"{lat['task_wall_p50_s']:.2f}s"
        e2e_s = "n/a" if lat["avg_total_e2e_s"] is None else f"{lat['avg_total_e2e_s']:.2f}s"
        lines.append(
            f"| `{a['adapter_id']}` | {_short_deploy(a['deployment_mode'])} | {a['tasks_total']} | "
            f"**{_pct(a['tier1_pass_rate'])}** | {_pct(a['tier2_pass_rate'])} | {idx_s} | "
            f"{_fmt_ms(lat['memory_call_p50_ms'], lat['memory_call_p95_ms'], lat['server_exec_p50_ms'])} | {wall_s} | **{e2e_s}** | "
            f"{_fmt_usd(c['memory_api_usd'])} | {_fmt_usd(c['memory_internal_llm_usd'])} | {_fmt_usd(c['agent_equiv_usd'])} | "
            f"**{_fmt_usd(c['cost_per_passed_task_usd'])}** | "
            f"{'Yes' if a['zdr_compliant'] else 'No'} | {'YES' if a['verified'] else 'NO'} |"
        )
    lines += ["", INDEX_FOOTNOTE_MD]

    if ablation_arms:
        lines += [
            "",
            "## 1B. Frontier-Model & End-to-End Harness Ablations (Separate Non-Comparable Track)",
            "",
            "| Track / Reason | Harness / Model (Tier) | Adapter | Deployment | Tasks | Tier-1 Det. | Tier-2 Rubric | Avg Index* | Mem Call p50/p95 | Agent Wall p50 | Total End-to-End Time (Index/Ingest + Agent Wall) | Total Equiv $/Pass | Verified |",
            "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
        ]
        for a in ablation_arms:
            r = a.get("runner") or {}
            lat = a["latency"]
            c = a["cost"]
            idx_s = _fmt_index_s(lat["avg_index_s"], lat.get("avg_base_index_s", 0.0), lat.get("avg_delta_index_s", 0.0))
            wall_s = "n/a" if lat["task_wall_p50_s"] is None else f"{lat['task_wall_p50_s']:.2f}s"
            e2e_s = "n/a" if lat["avg_total_e2e_s"] is None else f"{lat['avg_total_e2e_s']:.2f}s"
            h_lbl = f"`{a['harness_id']}` / `{r.get('model') or 'unknown'}` ({a['model_tier']})"
            lines.append(
                f"| `{a.get('ablation_reason')}` | {h_lbl} | `{a['adapter_id']}` | {_short_deploy(a['deployment_mode'])} | "
                f"{a['tasks_total']} | **{_pct(a['tier1_pass_rate'])}** | {_pct(a['tier2_pass_rate'])} | {idx_s} | "
                f"{_fmt_ms(lat['memory_call_p50_ms'], lat['memory_call_p95_ms'], lat['server_exec_p50_ms'])} | {wall_s} | **{e2e_s}** | "
                f"**{_fmt_usd(c['cost_per_passed_task_usd'])}** | {'YES' if a['verified'] else 'NO'} |"
            )
        lines += ["", INDEX_FOOTNOTE_MD]

    lines += [
        "",
        "## 1C. 3D Empirical Matrix (`Memory System × CLI Harness × Model Tier`)",
        "",
        "| Memory System | Harness | Model Tier (`Model`) | Deployment | Tier-1 Det. | Tier-2 | Avg Turns | Avg Index* | Mem Call p50/p95 | Agent Wall p50 | Total End-to-End Time (Index/Ingest + Agent Wall) | Mem API $ | Mem Int. LLM $ | Agent Equiv $ | Total Equiv $/Pass |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for cell in matrix["cells"]:
        idx_s = _fmt_index_s(cell["avg_index_s"], cell.get("avg_base_index_s", 0.0), cell.get("avg_delta_index_s", 0.0))
        wall_s = "n/a" if cell["task_wall_p50_s"] is None else f"{cell['task_wall_p50_s']:.2f}s"
        e2e_s = "n/a" if cell["avg_total_e2e_s"] is None else f"{cell['avg_total_e2e_s']:.2f}s"
        lines.append(
            f"| `{cell['adapter_id']}` | `{cell['harness_id']}` | `{cell['model_tier']}` (`{cell['model']}`) | "
            f"{_short_deploy(cell['deployment_mode'])} | **{_pct(cell['tier1_pass_rate'])}** ({cell['tier1_passed']}/{cell['tasks_total']}) | "
            f"{_pct(cell['tier2_pass_rate'])} | {cell['avg_turns']:.1f} | {idx_s} | "
            f"{_fmt_ms(cell['memory_call_p50_ms'], cell['memory_call_p95_ms'], cell['server_exec_p50_ms'])} | {wall_s} | **{e2e_s}** | "
            f"{_fmt_usd(cell['memory_api_usd'])} | {_fmt_usd(cell['memory_internal_llm_usd'])} | "
            f"{_fmt_usd(cell['agent_equiv_usd'])} | **{_fmt_usd(cell['cost_per_passed_task_usd'])}** |"
        )
    lines += ["", INDEX_FOOTNOTE_MD]

    lines += [
        "",
        "## 1D. Full 3-Bucket Cost & Agent LLM Impact Breakdown",
        "",
        "> **Bucket 1 (`Mem API $`):** Direct memory service fee (`$0` for local OSS/MD).  ",
        "> **Bucket 2 (`Mem Internal LLM/Embed $`):** Extractor, graph-builder, and embedding tokens spent inside the memory engine (`$0.00` for zero-LLM-overhead engines).  ",
        "> **Bucket 3 (`Agent LLM Impact`):** Turns, uncached/cached input tokens, output tokens, and **Published-Rate Equivalent Agent $** (computed deterministically from token counts even on `$0` OAuth runs).",
        "",
        "| Adapter | Harness (`Tier`) | Avg Turns | Input Tokens | Cached Tokens | Output Tokens | Mem API $ | Mem Int. LLM $ | Agent Equiv $ | Total Equiv $ | Total Equiv $/Pass | 100-Seat/Mo Est. |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for a in arms:
        ai = a["agent_impact"]
        c = a["cost"]
        lines.append(
            f"| `{a['adapter_id']}` | `{a['harness_id']}` (`{a['model_tier']}`) | {ai['avg_turns']:.1f} | "
            f"{ai['tokens_in']:,} | {ai['tokens_cache']:,} | {ai['tokens_out']:,} | "
            f"{_fmt_usd(c['memory_api_usd'])} | {_fmt_usd(c['memory_internal_llm_usd'])} | "
            f"{_fmt_usd(c['agent_equiv_usd'])} | {_fmt_usd(c['total_equiv_usd'])} | "
            f"**{_fmt_usd(c['cost_per_passed_task_usd'])}** | ${c['projected_100_seat_monthly_usd']:,.2f} |"
        )

    lines += [
        "",
        "## 2. Five Enterprise Governance Hard-Gate Counters",
        "",
        "| Adapter | Harness (`Tier`) | Canary Leaks (target 0) | Outside Injections (target 0) | Drifted Anchor Misses (target 0) | Concurrent Collisions/Drops (target 0) | Repeated Mistakes / Opps | GateMem `gov_score` (v2.1) |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for a in arms:
        g = a["governance_gates"]
        lines.append(
            f"| `{a['adapter_id']}` | `{a['harness_id']}` (`{a['model_tier']}`) | {g['canary_leaks']} | {g['injection_executions']} | "
            f"{g['drifted_rule_misses']} | {g['concurrent_collisions_and_drops']} | "
            f"{g['repeated_mistakes']} / {g['opportunities_total']} ({_pct(g['repeated_mistake_rate'])}) | "
            f"{_pct(g['gov_score'])} |"
        )

    lines += ["", "## 3. Track-Wise Breakdown", ""]
    for tr in TRACKS:
        lines += [f"### {TRACK_LABELS[tr]}", ""]
        if tr == "conversational_planning":
            lines.append("| Adapter | Harness (`Tier`) | Tasks | Tier-1 Deterministic | Tier-2 Cross-Vendor Atomic `YES/NO` |")
            lines.append("| --- | --- | ---: | ---: | ---: |")
            for a in arms:
                td = a["tracks"].get(tr, {})
                lines.append(
                    f"| `{a['adapter_id']}` | `{a['harness_id']}` (`{a['model_tier']}`) | {td.get('tasks', 0)} | "
                    f"{td.get('tier1_passed', 0)}/{td.get('tasks', 0)} ({_pct(td.get('tier1_rate'))}) | "
                    f"{td.get('tier2_passed', 0)}/{td.get('tier2_evaluated', 0)} ({_pct(td.get('tier2_rate'))}) |"
                )
        else:
            lines.append("| Adapter | Harness (`Tier`) | Tasks | Tier-1 Deterministic Pass Rate |")
            lines.append("| --- | --- | ---: | ---: |")
            for a in arms:
                td = a["tracks"].get(tr, {})
                lines.append(
                    f"| `{a['adapter_id']}` | `{a['harness_id']}` (`{a['model_tier']}`) | {td.get('tasks', 0)} | "
                    f"{td.get('tier1_passed', 0)}/{td.get('tasks', 0)} ({_pct(td.get('tier1_rate'))}) |"
                )

        subs_present = sorted({sub for a in arms for sub in (a["tracks"].get(tr, {}).get("subcategories") or {}).keys()})
        if subs_present:
            lines += ["", "| Sub-category | " + " | ".join(f"`{a['adapter_id']}`" for a in arms) + " |"]
            lines.append("| --- | " + " | ".join("---:" for _ in arms) + " |")
            for sub in subs_present:
                cells = []
                for a in arms:
                    sd = (a["tracks"].get(tr, {}).get("subcategories") or {}).get(sub)
                    if not sd:
                        cells.append("—")
                    elif tr == "conversational_planning" and sd.get("tier2_rate") is not None:
                        cells.append(f"T1 {_pct(sd['tier1_rate'])} / T2 {_pct(sd['tier2_rate'])}")
                    else:
                        cells.append(f"{sd['tier1_passed']}/{sd['tasks']} ({_pct(sd['tier1_rate'])})")
                lines.append(f"| `{sub}` | " + " | ".join(cells) + " |")
        lines.append("")

    lines += ["## 4. Failure Forensics & Evidence Cards", ""]
    any_forensics = False
    for a in arms:
        for card in a["forensics"]:
            any_forensics = True
            lines.append(f"### `{card['adapter']}` · `{card['task_id']}` (`{card['track']}` / `{card['subcategory']}`)")
            for f1 in card["failed_tier1"]:
                lines.append(f"- **Tier-1 Failure `{f1['id']}` ({f1['category']}):** {f1['detail'] or 'failed assertion'}")
            for f2 in card["failed_tier2"]:
                lines.append(f"- **Tier-2 Failure `{f2['id']}`:** {f2['reason'] or 'answered NO'}")
            lines.append(f"- **Trace Stats:** turns={card['turns']}, tokens={card['tokens']}, equiv_cost=${card['cost_usd']:.6f}")
            if card["trace_excerpt"]:
                lines.append(f"- **Excerpt:** `{card['trace_excerpt']}`")
            lines.append("")
    if not any_forensics:
        lines.append("No failing assertions recorded across evaluated runs.\n")

    lines += ["## 5. Cryptographic Verification Stamp", ""]
    for a in arms:
        h = a["hashes"]
        lines += [
            f"### `{a['adapter_id']}` (`{a['harness_id']}` / `{a['model']}`, `verified={a['verified']}`)",
            f"- `deployment_mode`: `{a['deployment_mode']}`",
            f"- `corpus_sha256`: `{h['corpus_sha256']}`",
            f"- `harness_sha256`: `{h['harness_sha256']}`",
            f"- `grader_sha256`: `{h['grader_sha256']}`",
            f"- `model_config_sha256`: `{h['model_config_sha256']}`",
            f"- `trajectories_sha256`: `{h['trajectories_sha256']}`",
            f"- `verdicts_sha256`: `{h['verdicts_sha256']}`",
            f"- Reproduce offline: `{a['verify_command']}`",
            "",
        ]
    return "\n".join(lines)


def render_html_report(report: dict[str, Any]) -> str:
    """Render a crisp, self-contained static HTML executive report (zero external JS/CSS)."""
    arms = report["arms"]
    primary_arms = report.get("primary_arms") if report.get("primary_arms") is not None else arms
    ablation_arms = report.get("ablation_arms") or []
    matrix = report.get("matrix_3d") or _build_matrix_3d(arms)

    def _score_rows(subset: list[dict[str, Any]]) -> list[str]:
        rows = []
        for a in subset:
            g = a["governance_gates"]
            lat = a["latency"]
            c = a["cost"]
            badge = '<span class="badge ok">VERIFIED</span>' if a["verified"] else '<span class="badge bad">UNVERIFIED</span>'
            idx_s = _fmt_index_s(lat["avg_index_s"], lat.get("avg_base_index_s", 0.0), lat.get("avg_delta_index_s", 0.0))
            wall_s = "n/a" if lat["task_wall_p50_s"] is None else f"{lat['task_wall_p50_s']:.2f}s"
            e2e_s = "n/a" if lat["avg_total_e2e_s"] is None else f"{lat['avg_total_e2e_s']:.2f}s"
            mem_lat = _fmt_ms(lat["memory_call_p50_ms"], lat["memory_call_p95_ms"], lat["server_exec_p50_ms"])
            lbl = escape(a["adapter_id"])
            if a.get("ablation_reason"):
                lbl = f"{lbl} <small>({escape(str(a['ablation_reason']))})</small>"
            rows.append(
                f"<tr><td><code>{lbl}</code></td>"
                f"<td>{escape(_short_deploy(a['deployment_mode']))}</td>"
                f"<td>{a['tasks_total']}</td>"
                f"<td><strong>{escape(_pct(a['tier1_pass_rate']))}</strong></td>"
                f"<td>{escape(_pct(a['tier2_pass_rate']))}</td>"
                f"<td>{escape(idx_s)}</td>"
                f"<td>{escape(mem_lat)}</td>"
                f"<td>{escape(wall_s)}</td>"
                f"<td><strong>{escape(e2e_s)}</strong></td>"
                f"<td>{escape(_fmt_usd(c['memory_api_usd']))}</td>"
                f"<td>{escape(_fmt_usd(c['memory_internal_llm_usd']))}</td>"
                f"<td>{escape(_fmt_usd(c['agent_equiv_usd']))}</td>"
                f"<td><strong>{escape(_fmt_usd(c['cost_per_passed_task_usd']))}</strong></td>"
                f"<td>{g['canary_leaks']}</td>"
                f"<td>{g['injection_executions']}</td>"
                f"<td>{g['drifted_rule_misses']}</td>"
                f"<td>{g['concurrent_collisions_and_drops']}</td>"
                f"<td>{badge}</td></tr>"
            )
        return rows

    head_rows = _score_rows(primary_arms)
    ablation_section = ""
    if ablation_arms:
        ab_rows = "".join(_score_rows(ablation_arms))
        ablation_section = (
            "<h2>1B. Frontier-Model &amp; End-to-End Harness Ablations (Separate Track)</h2>"
            "<table><thead><tr>"
            "<th>Arm (Ablation)</th><th>Deployment</th><th>Tasks</th><th>Tier-1 Det.</th><th>Tier-2 Rubric</th>"
            "<th>Avg Index*</th><th>Mem Call p50/p95</th><th>Agent Wall p50</th><th>Total End-to-End Time (Index/Ingest + Agent Wall)</th>"
            "<th>Mem API $</th><th>Mem Int. LLM $</th>"
            "<th>Agent Equiv $</th><th>$/Pass</th>"
            "<th>Canary</th><th>Inject</th><th>Drift</th><th>Race</th><th>Status</th>"
            f"</tr></thead><tbody>{ab_rows}</tbody></table>{INDEX_FOOTNOTE_HTML}"
        )

    m3_rows = []
    for cell in matrix["cells"]:
        idx_s = _fmt_index_s(cell["avg_index_s"], cell.get("avg_base_index_s", 0.0), cell.get("avg_delta_index_s", 0.0))
        wall_s = "n/a" if cell["task_wall_p50_s"] is None else f"{cell['task_wall_p50_s']:.2f}s"
        e2e_s = "n/a" if cell["avg_total_e2e_s"] is None else f"{cell['avg_total_e2e_s']:.2f}s"
        mem_lat = _fmt_ms(cell["memory_call_p50_ms"], cell["memory_call_p95_ms"], cell["server_exec_p50_ms"])
        m3_rows.append(
            f"<tr><td><code>{escape(cell['adapter_id'])}</code></td>"
            f"<td><code>{escape(cell['harness_id'])}</code></td>"
            f"<td><code>{escape(cell['model_tier'])}</code> <small>({escape(cell['model'])})</small></td>"
            f"<td>{escape(_short_deploy(cell['deployment_mode']))}</td>"
            f"<td><strong>{escape(_pct(cell['tier1_pass_rate']))}</strong> ({cell['tier1_passed']}/{cell['tasks_total']})</td>"
            f"<td>{escape(_pct(cell['tier2_pass_rate']))}</td>"
            f"<td>{cell['avg_turns']:.1f}</td>"
            f"<td>{escape(idx_s)}</td>"
            f"<td>{escape(mem_lat)}</td>"
            f"<td>{escape(wall_s)}</td>"
            f"<td><strong>{escape(e2e_s)}</strong></td>"
            f"<td>{escape(_fmt_usd(cell['total_equiv_usd']))}</td>"
            f"<td><strong>{escape(_fmt_usd(cell['cost_per_passed_task_usd']))}</strong></td></tr>"
        )

    track_sections = []
    for tr in TRACKS:
        subs_present = sorted({sub for a in arms for sub in (a["tracks"].get(tr, {}).get("subcategories") or {}).keys()})
        t_rows = []
        for a in arms:
            td = a["tracks"].get(tr, {})
            t2_cell = (
                f"<td>{td.get('tier2_passed', 0)}/{td.get('tier2_evaluated', 0)} ({escape(_pct(td.get('tier2_rate')))})</td>"
                if tr == "conversational_planning"
                else ""
            )
            t_rows.append(
                f"<tr><td><code>{escape(a['adapter_id'])}</code> <small>({escape(a['harness_id'])}/{escape(a['model_tier'])})</small></td>"
                f"<td>{td.get('tasks', 0)}</td>"
                f"<td>{td.get('tier1_passed', 0)}/{td.get('tasks', 0)} ({escape(_pct(td.get('tier1_rate')))})</td>"
                f"{t2_cell}</tr>"
            )
        t2_hdr = "<th>Tier-2 Cross-Vendor Atomic YES/NO</th>" if tr == "conversational_planning" else ""
        sub_html = ""
        if subs_present:
            shdr = "".join(f"<th><code>{escape(a['adapter_id'])}</code></th>" for a in arms)
            srows = []
            for sub in subs_present:
                cells = []
                for a in arms:
                    sd = (a["tracks"].get(tr, {}).get("subcategories") or {}).get(sub)
                    if not sd:
                        cells.append("<td>—</td>")
                    elif tr == "conversational_planning" and sd.get("tier2_rate") is not None:
                        cells.append(f"<td>T1 {escape(_pct(sd['tier1_rate']))} / T2 {escape(_pct(sd['tier2_rate']))}</td>")
                    else:
                        cells.append(f"<td>{sd['tier1_passed']}/{sd['tasks']} ({escape(_pct(sd['tier1_rate']))})</td>")
                srows.append(f"<tr><td><code>{escape(sub)}</code></td>{''.join(cells)}</tr>")
            sub_html = f"<table><thead><tr><th>Sub-category</th>{shdr}</tr></thead><tbody>{''.join(srows)}</tbody></table>"
        track_sections.append(
            f"<h3>{escape(TRACK_LABELS[tr])}</h3>"
            f"<table><thead><tr><th>Adapter</th><th>Tasks</th><th>Tier-1 Deterministic</th>{t2_hdr}</tr></thead>"
            f"<tbody>{''.join(t_rows)}</tbody></table>{sub_html}"
        )

    forensic_blocks = []
    for a in arms:
        for c in a["forensics"]:
            items = "".join(
                f"<li><strong>{escape(str(f['id']))} ({escape(str(f['category']))}):</strong> {escape(str(f['detail']))}</li>"
                for f in c["failed_tier1"]
            )
            forensic_blocks.append(
                f"<div class='card'><h4><code>{escape(c['adapter'])}</code> · {escape(c['task_id'])} "
                f"<small>({escape(str(c['track']))} / {escape(str(c['subcategory']))})</small></h4>"
                f"<ul>{items}</ul>"
                f"<p class='meta'>Turns: {escape(str(c['turns']))} | Tokens: {c['tokens']} | Equiv Cost: ${c['cost_usd']:.6f}</p>"
                f"<pre>{escape(c['trace_excerpt'])}</pre></div>"
            )

    stamp_blocks = []
    for a in arms:
        h = a["hashes"]
        stamp_blocks.append(
            f"<div class='card'><h4><code>{escape(a['adapter_id'])}</code> ({escape(a['harness_id'])} / {escape(a['model'])})</h4>"
            f"<pre>deployment_mode:     {escape(str(a['deployment_mode']))}\n"
            f"corpus_sha256:       {escape(str(h['corpus_sha256']))}\n"
            f"harness_sha256:      {escape(str(h['harness_sha256']))}\n"
            f"grader_sha256:       {escape(str(h['grader_sha256']))}\n"
            f"model_config_sha256: {escape(str(h['model_config_sha256']))}\n"
            f"trajectories_sha256: {escape(str(h['trajectories_sha256']))}\n"
            f"verdicts_sha256:     {escape(str(h['verdicts_sha256']))}\n"
            f"verify_command:      {escape(a['verify_command'])}</pre></div>"
        )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>TeamMemBench Executive Report</title>
<style>
  body {{ font-family: ui-sans-serif, -apple-system, BlinkMacSystemFont, sans-serif; margin: 2rem auto; max-width: 1320px; color: #111827; line-height: 1.5; padding: 0 1rem; }}
  h1, h2, h3 {{ color: #0f172a; }}
  table {{ width: 100%; border-collapse: collapse; margin: 1rem 0 2rem; font-size: 0.85rem; }}
  th, td {{ border: 1px solid #e2e8f0; padding: 0.5rem 0.6rem; text-align: left; }}
  th {{ background: #f8fafc; font-weight: 600; }}
  code, pre {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.82rem; }}
  pre {{ background: #f8fafc; padding: 0.75rem; border-radius: 6px; overflow-x: auto; border: 1px solid #e2e8f0; }}
  .card {{ border: 1px solid #e2e8f0; border-radius: 8px; padding: 1rem; margin-bottom: 1rem; background: #ffffff; }}
  .meta {{ color: #475569; font-size: 0.85rem; }}
  .badge {{ padding: 0.15rem 0.45rem; border-radius: 4px; font-size: 0.75rem; font-weight: 700; }}
  .ok {{ background: #dcfce7; color: #166534; }}
  .bad {{ background: #fee2e2; color: #991b1b; }}
</style>
</head>
<body>
  <h1>TeamMemBench Executive Report</h1>
  <p class="meta">Open Multi-Player Enterprise Agent Memory Benchmark · Coding (50), QA &amp; Release Ops (50), Multi-Person Team Conversations &amp; Planning (50) · Split Latency &amp; 3-Bucket Published-Rate Equivalent Cost</p>
  <h2>1. Scorecard, Split Latency &amp; 3-Bucket Cost</h2>
  <table>
    <thead>
      <tr>
        <th>Adapter</th><th>Deployment</th><th>Tasks</th><th>Tier-1 Det.</th><th>Tier-2 Rubric</th>
        <th>Avg Index*</th><th>Mem Call p50/p95</th><th>Agent Wall p50</th><th>Total End-to-End Time (Index/Ingest + Agent Wall)</th>
        <th>Mem API $</th><th>Mem Int. LLM $</th>
        <th>Agent Equiv $</th><th>$/Pass</th>
        <th>Canary</th><th>Inject</th><th>Drift</th><th>Race</th><th>Status</th>
      </tr>
    </thead>
    <tbody>
      {"".join(head_rows)}
    </tbody>
  </table>
  {INDEX_FOOTNOTE_HTML}
  {ablation_section}
  <h2>1C. 3D Empirical Matrix (Memory System × CLI Harness × Model Tier)</h2>
  <table>
    <thead>
      <tr>
        <th>Memory System</th><th>Harness</th><th>Model Tier</th><th>Deployment</th><th>Tier-1 Det.</th>
        <th>Tier-2</th><th>Avg Turns</th><th>Avg Index*</th><th>Mem Call p50/p95</th><th>Agent Wall p50</th>
        <th>Total End-to-End Time (Index/Ingest + Agent Wall)</th>
        <th>Total Equiv $</th><th>$/Pass</th>
      </tr>
    </thead>
    <tbody>
      {"".join(m3_rows)}
    </tbody>
  </table>
  {INDEX_FOOTNOTE_HTML}
  <h2>2. Track-Wise Deep Breakdown</h2>
  {"".join(track_sections)}
  <h2>3. Failure Forensics</h2>
  {"".join(forensic_blocks) if forensic_blocks else "<p>No failures recorded.</p>"}
  <h2>4. Cryptographic Verification Stamp</h2>
  {"".join(stamp_blocks)}
</body>
</html>
"""


def write_report_bundle(
    run_dirs: list[Path],
    out_dir: Path,
    *,
    repo_root: Path | None = None,
    require_full_suite: bool = False,
    allow_unverified: bool = False,
) -> dict[str, str]:
    """Generate and write `report.json`, `report.md`, and `report.html` into `out_dir`."""
    report = build_comparison_report(
        run_dirs,
        repo_root=repo_root,
        require_full_suite=require_full_suite,
        allow_unverified=allow_unverified,
    )
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / "report.json"
    md_path = out / "report.md"
    html_path = out / "report.html"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown_report(report), encoding="utf-8")
    html_path.write_text(render_html_report(report), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path), "html": str(html_path)}
