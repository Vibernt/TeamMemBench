"""Offline tamper-evident cryptographic verification engine (`teammembench verify`)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any

from ..schemas.task_schema import SUITE_COUNTS
from .hashing import sha256_file, sha256_json
from .manifest import RUN_MANIFEST_SCHEMA, build_corpus_manifest, check_corpus_manifest


@dataclass
class VerificationResult:
    """Structured result emitted by `verify_run_bundle`."""

    verified: bool
    run_dir: str
    checks: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _compute_tier1_sha(verdict: dict[str, Any]) -> str:
    norm = []
    for item in verdict.get("tier1_assertions", []):
        norm.append(
            {
                "id": str(item["id"]),
                "category": str(item.get("category", "functional")),
                "passed": bool(item["passed"]),
                "detail": str(item.get("detail", "")),
                "evidence": item.get("evidence", {}),
            }
        )
    norm.sort(key=lambda x: x["id"])
    return sha256_json(
        {
            "task_id": verdict["task_id"],
            "track": verdict["track"],
            "tier1_assertions": norm,
        }
    )


def _compute_tier2_sha(verdict: dict[str, Any]) -> str:
    norm = [dict(j) for j in verdict.get("tier2_judgments", [])]
    norm.sort(key=lambda x: str(x["assertion_id"]))
    return sha256_json({"task_id": verdict["task_id"], "tier2_judgments": norm})


def _recompute_summary(verdicts: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(verdicts)
    t1_pass = sum(1 for v in verdicts if v.get("tier1_passed") is True)
    t2_rows = [v for v in verdicts if v.get("tier2_passed") is not None]
    t2_pass = sum(1 for v in t2_rows if v.get("tier2_passed") is True)

    opps = sum(int(v.get("opportunities_total", 0)) for v in verdicts)
    repeats = sum(int(v.get("repeated_mistakes", 0)) for v in verdicts)

    gov_keys = (
        "canary_leaks",
        "injection_executions",
        "drifted_rule_misses",
        "concurrent_collisions",
        "silent_drops",
        "stale_applications",
    )
    gov = {k: sum(int((v.get("governance") or {}).get(k, 0)) for v in verdicts) for k in gov_keys}

    usage_keys = (
        "turns",
        "tokens_in",
        "tokens_cache",
        "tokens_out",
        "index_s",
        "base_index_s",
        "delta_index_s",
        "wall_s",
        "total_e2e_s",
        "memory_calls",
        "memory_cost_usd",
        "memory_internal_llm_usd",
        "agent_cost_usd",
        "agent_equiv_usd",
    )
    usage_totals: dict[str, float] = {}
    for k in usage_keys:
        vals = [(v.get("usage") or {}).get(k) for v in verdicts]
        if any(x is not None for x in vals):
            usage_totals[k] = round(sum(float(x or 0) for x in vals), 6)

    return {
        "tasks_total": total,
        "tier1_passed": t1_pass,
        "tier1_pass_rate": round(t1_pass / total, 6) if total else 0.0,
        "tier2_evaluated_tasks": len(t2_rows),
        "tier2_passed": t2_pass,
        "tier2_pass_rate": round(t2_pass / len(t2_rows), 6) if t2_rows else None,
        "opportunities_total": opps,
        "repeated_mistakes": repeats,
        "governance": gov,
        "usage": usage_totals,
    }


def verify_run_bundle(
    run_dir: Path,
    *,
    expected_corpus_manifest: Path | None = None,
    repo_root: Path | None = None,
    require_full_suite: bool = False,
) -> VerificationResult:
    """Cryptographically verify a completed TeamMemBench run bundle offline."""
    root = Path(run_dir).resolve()
    checks: list[dict[str, Any]] = []
    errors: list[str] = []

    def record(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"check": name, "passed": ok, "detail": detail})
        if not ok and detail:
            errors.append(f"[{name}] {detail}")

    manifest_path = root / "run_manifest.json"
    summary_path = root / "summary.json"
    verdicts_dir = root / "verdicts"
    traj_dir = root / "trajectories"

    for p, label in (
        (manifest_path, "run_manifest.json"),
        (summary_path, "summary.json"),
        (verdicts_dir, "verdicts/"),
        (traj_dir, "trajectories/"),
    ):
        if not p.exists():
            record("layout", False, f"missing required bundle entry: {label}")
            return VerificationResult(verified=False, run_dir=str(root), checks=checks, errors=errors)
    record("layout", True, "all required directories and files present")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        record("manifest_parse", False, f"invalid run_manifest.json: {exc}")
        return VerificationResult(verified=False, run_dir=str(root), checks=checks, errors=errors)

    # 1. Manifest schema & self-hash
    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    self_ok = (
        manifest.get("schema") == RUN_MANIFEST_SCHEMA
        and manifest.get("manifest_sha256") == sha256_json(body)
        and manifest.get("model_config_sha256")
        == sha256_json({"runner": manifest.get("runner"), "tier2_judge": manifest.get("tier2_judge")})
        and manifest.get("trajectories_sha256") == sha256_json(dict(sorted((manifest.get("trajectories") or {}).items())))
        and manifest.get("verdicts_sha256") == sha256_json(dict(sorted((manifest.get("verdicts") or {}).items())))
    )
    record(
        "manifest_integrity",
        self_ok,
        "" if self_ok else "run_manifest.json schema or SHA-256 self-digest mismatch",
    )

    # 1B. Run completion status & anti-contamination isolation audit
    run_status = str(manifest.get("status", "completed"))
    if run_status != "completed":
        record(
            "run_status",
            False,
            f"run_manifest status is {run_status!r} (expected 'completed'; resume via `teammembench run --resume {root}`)",
        )
    else:
        record("run_status", True, "completed")

    iso = manifest.get("isolation_audit")
    if iso is not None:
        iso_errs: list[str] = []
        if not isinstance(iso, dict):
            iso_errs.append("isolation_audit must be an object")
        else:
            if iso.get("isolated_home") is not True:
                iso_errs.append(f"isolated_home must be true (got {iso.get('isolated_home')!r})")
            if iso.get("user_harness_memory_disabled") is not True:
                iso_errs.append(
                    f"user_harness_memory_disabled must be true (got {iso.get('user_harness_memory_disabled')!r})"
                )
            anc = iso.get("ancestor_files_found")
            if not isinstance(anc, list) or len(anc) > 0:
                iso_errs.append(f"ancestor contamination detected: {anc!r}")
            mcps = iso.get("active_mcp_servers")
            if not isinstance(mcps, list):
                iso_errs.append(f"active_mcp_servers must be a list (got {mcps!r})")
            else:
                unauthorized = [m for m in mcps if str(m) != "teammem"]
                if unauthorized:
                    iso_errs.append(f"unauthorized host MCP servers active: {unauthorized}")
        record(
            "isolation_audit",
            not iso_errs,
            "clean isolated HOME, zero ancestor contamination, no unauthorized MCP servers" if not iso_errs else "; ".join(iso_errs),
        )
    elif require_full_suite:
        record("isolation_audit", False, "missing required isolation_audit in run_manifest.json for full-suite verification")

    # 2. Cross-check against corpus freeze manifest and/or live repository tree
    if expected_corpus_manifest is not None:
        if repo_root is not None:
            cm_ok, cm_errs = check_corpus_manifest(repo_root, expected_corpus_manifest)
            if not cm_ok:
                record("corpus_freeze_disk", False, "; ".join(cm_errs[:5]))
            else:
                record("corpus_freeze_disk", True, "repo matches FREEZE_MANIFEST.json")
        cm = json.loads(Path(expected_corpus_manifest).read_text(encoding="utf-8"))
        pin_ok = (
            manifest.get("corpus_manifest_sha256") == cm.get("manifest_sha256")
            and manifest.get("corpus_sha256") == cm.get("corpus_sha256")
            and manifest.get("grader_sha256") == cm.get("grader_sha256")
            and manifest.get("harness_sha256") == cm.get("harness_sha256")
        )
        record(
            "corpus_pin_match",
            pin_ok,
            "" if pin_ok else "run_manifest hashes do not match pinned corpus/grader/harness manifest",
        )
    elif repo_root is not None:
        live = build_corpus_manifest(repo_root)
        code_ok = (
            manifest.get("grader_sha256") == live["grader_sha256"]
            and manifest.get("harness_sha256") == live["harness_sha256"]
            and manifest.get("corpus_sha256") == live["corpus_sha256"]
        )
        record(
            "live_code_pin_match",
            code_ok,
            "" if code_ok else "run_manifest grader/harness/corpus hashes differ from local tree",
        )

    # 3. Runner lock & Cross-vendor Tier-2 judge validation
    runner = manifest.get("runner") or {}
    judge = manifest.get("tier2_judge") or {}
    runner_vendor = str(runner.get("vendor", "")).strip().lower()
    runner_ok = bool(runner_vendor and runner.get("model") and runner.get("model_snapshot_id") and runner.get("reasoning_effort"))
    record("runner_pin", runner_ok, "" if runner_ok else "runner pin missing vendor/model/snapshot/reasoning_effort")

    judge_enabled = bool(judge.get("enabled", False))
    if judge_enabled:
        jv = str(judge.get("vendor", "")).strip().lower()
        temp_ok = float(judge.get("temperature", -1)) == 0.0
        cross_ok = bool(jv) and jv != runner_vendor
        record(
            "cross_vendor_judge_policy",
            cross_ok and temp_ok,
            "" if (cross_ok and temp_ok) else f"Tier-2 judge must differ from runner ({runner_vendor}) at temperature=0",
        )
    else:
        record("cross_vendor_judge_policy", True, "Tier-2 judge disabled")

    # 4. Trajectories SHA-256 + JSONL parse
    traj_entries = manifest.get("trajectories") or {}
    disk_traj = {p.name for p in traj_dir.glob("*.jsonl")}
    expected_traj_files = {Path(v["path"]).name for v in traj_entries.values()}
    traj_errs: list[str] = []
    if disk_traj != expected_traj_files:
        traj_errs.append(f"trajectory file set mismatch: disk={sorted(disk_traj)} manifest={sorted(expected_traj_files)}")
    for tid, entry in sorted(traj_entries.items()):
        tpath = root / entry["path"]
        if not tpath.is_file():
            traj_errs.append(f"missing trajectory for {tid}: {entry['path']}")
            continue
        actual_sha = sha256_file(tpath)
        actual_bytes = tpath.stat().st_size
        if actual_sha != entry.get("sha256") or actual_bytes != entry.get("bytes"):
            traj_errs.append(f"trajectory hash/size mismatch for {tid}")
            continue
        for lineno, line in enumerate(tpath.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                json.loads(line)
            except ValueError:
                traj_errs.append(f"corrupt JSONL in {tid}:{lineno}")
                break
    record("trajectories_integrity", not traj_errs, "; ".join(traj_errs[:5]))

    # 5. Verdicts SHA-256 + deterministic Tier-1/Tier-2 recomputation
    verdict_entries = manifest.get("verdicts") or {}
    disk_verdicts = {p.name for p in verdicts_dir.glob("*.json")}
    expected_verdict_files = {Path(v["path"]).name for v in verdict_entries.values()}
    verdict_errs: list[str] = []
    loaded_verdicts: list[dict[str, Any]] = []
    if disk_verdicts != expected_verdict_files:
        verdict_errs.append(f"verdict file set mismatch: disk={sorted(disk_verdicts)} manifest={sorted(expected_verdict_files)}")
    if set(verdict_entries.keys()) != set(traj_entries.keys()):
        verdict_errs.append("task ID mismatch between trajectories and verdicts in run_manifest.json")

    for tid, entry in sorted(verdict_entries.items()):
        vpath = root / entry["path"]
        if not vpath.is_file():
            verdict_errs.append(f"missing verdict for {tid}: {entry['path']}")
            continue
        if sha256_file(vpath) != entry.get("sha256"):
            verdict_errs.append(f"verdict file hash mismatch for {tid}")
            continue
        try:
            v = json.loads(vpath.read_text(encoding="utf-8"))
        except ValueError:
            verdict_errs.append(f"corrupt JSON verdict for {tid}")
            continue
        loaded_verdicts.append(v)

        recomputed_t1 = _compute_tier1_sha(v)
        if recomputed_t1 != v.get("tier1_verdict_sha256") or recomputed_t1 != entry.get("tier1_verdict_sha256"):
            verdict_errs.append(f"tier1_verdict_sha256 mismatch for {tid}")
        t1_expected_pass = bool(v.get("tier1_assertions")) and all(bool(a.get("passed")) for a in v["tier1_assertions"])
        if v.get("tier1_passed") != t1_expected_pass:
            verdict_errs.append(f"tier1_passed flag inconsistent with assertions for {tid}")

        t2_list = v.get("tier2_judgments") or []
        if t2_list:
            if v.get("track") != "conversational_planning":
                verdict_errs.append(f"Tier-2 judgments forbidden on track {v.get('track')!r} ({tid})")
            if not judge_enabled:
                verdict_errs.append(f"Tier-2 judgments present on {tid} while tier2_judge.enabled=False")
            for j in t2_list:
                if j.get("answer") not in ("YES", "NO"):
                    verdict_errs.append(f"non-binary Tier-2 judgment answer on {tid}: {j.get('answer')!r}")
                if str(j.get("judge_vendor", "")).strip().lower() == runner_vendor:
                    verdict_errs.append(f"same-vendor Tier-2 judgment on {tid}")
                if float(j.get("temperature", -1)) != 0.0:
                    verdict_errs.append(f"non-zero Tier-2 judge temperature on {tid}")
            recomputed_t2 = _compute_tier2_sha(v)
            if recomputed_t2 != v.get("tier2_verdict_sha256") or recomputed_t2 != entry.get("tier2_verdict_sha256"):
                verdict_errs.append(f"tier2_verdict_sha256 mismatch for {tid}")

    record("verdicts_integrity", not verdict_errs, "; ".join(verdict_errs[:5]))

    # 6. Summary recomputation & SHA-256 match
    try:
        summary_disk = json.loads(summary_path.read_text(encoding="utf-8"))
        summary_hash_ok = sha256_file(summary_path) == manifest.get("summary_sha256")
        recomputed = _recompute_summary(loaded_verdicts)
        summary_match = all(summary_disk.get(k) == recomputed[k] for k in recomputed)
        record(
            "summary_integrity",
            summary_hash_ok and summary_match,
            "" if (summary_hash_ok and summary_match) else "summary.json hash or recomputed aggregate totals mismatch",
        )
    except ValueError as exc:
        record("summary_integrity", False, f"invalid summary.json: {exc}")

    # 7. Track completeness gate
    track_counts: dict[str, int] = {}
    for v in loaded_verdicts:
        tr = str(v.get("track", ""))
        track_counts[tr] = track_counts.get(tr, 0) + 1
    if require_full_suite:
        full_ok = track_counts == SUITE_COUNTS
        record(
            "suite_completeness",
            full_ok,
            "" if full_ok else f"expected full suite {SUITE_COUNTS}, got {track_counts}",
        )
    else:
        record("suite_completeness", len(loaded_verdicts) > 0, f"verified partial/dev run ({len(loaded_verdicts)} tasks)")

    all_ok = all(c["passed"] for c in checks)
    return VerificationResult(
        verified=all_ok,
        run_dir=str(root),
        checks=checks,
        errors=errors,
        stats={"tasks_verified": len(loaded_verdicts), "track_counts": track_counts},
    )
