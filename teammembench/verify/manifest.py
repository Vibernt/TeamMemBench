"""Corpus and Run manifest generation and schema verification."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .hashing import hash_directory_tree, sha256_file, sha256_json, tree_digest

CORPUS_MANIFEST_SCHEMA = "teammembench.corpus_manifest.v1"
RUN_MANIFEST_SCHEMA = "teammembench.run_manifest.v1"

DEFAULT_RUNNER_VENDOR = "anthropic"
DEFAULT_RUNNER_MODEL = "claude-haiku-5-5"
DEFAULT_REASONING_EFFORT = "high"

DEFAULT_JUDGE_VENDOR = "openai"
DEFAULT_JUDGE_CANDIDATE_MODELS = ("gpt-5.6-luna", "gpt-5.4")

CORPUS_SUBDIRS = ("tasks", "sandboxes", "fixtures")
GRADER_SUBDIRS = ("teammembench/scoring", "teammembench/verify")
HARNESS_SUBDIRS = ("teammembench/adapters", "teammembench/corpus", "teammembench/runner", "teammembench/schemas", "teammembench/report", "teammembench/cli.py")


def build_corpus_manifest(repo_root: Path, *, frozen: bool = False) -> dict[str, Any]:
    """Build a deterministic SHA-256 manifest over corpus, grader, and harness trees."""
    root = Path(repo_root).resolve()
    corpus_files = hash_directory_tree(root, subdirs=CORPUS_SUBDIRS)
    grader_files = hash_directory_tree(root, subdirs=GRADER_SUBDIRS)
    harness_files = hash_directory_tree(root, subdirs=HARNESS_SUBDIRS)

    all_files = dict(sorted({**corpus_files, **grader_files, **harness_files}.items()))
    payload: dict[str, Any] = {
        "schema": CORPUS_MANIFEST_SCHEMA,
        "frozen": frozen,
        "file_count": len(all_files),
        "corpus_sha256": tree_digest(corpus_files),
        "grader_sha256": tree_digest(grader_files),
        "harness_sha256": tree_digest(harness_files),
        "files_sha256": all_files,
    }
    payload["manifest_sha256"] = sha256_json(payload)
    return payload


def check_corpus_manifest(repo_root: Path, manifest_path: Path) -> tuple[bool, list[str]]:
    """Verify every tracked file and self-hash in a corpus manifest against `repo_root`."""
    root = Path(repo_root).resolve()
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    errors: list[str] = []

    if manifest.get("schema") != CORPUS_MANIFEST_SCHEMA:
        errors.append(f"unexpected corpus manifest schema: {manifest.get('schema')!r}")

    claimed_self = manifest.get("manifest_sha256")
    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    actual_self = sha256_json(body)
    if claimed_self != actual_self:
        errors.append(f"corpus manifest self-hash mismatch: expected {claimed_self}, got {actual_self}")

    files_map = manifest.get("files_sha256") or {}
    for rel, expected_hash in sorted(files_map.items()):
        target = root / rel
        if not target.is_file():
            errors.append(f"missing tracked file: {rel}")
            continue
        actual_hash = sha256_file(target)
        if actual_hash != expected_hash:
            errors.append(f"modified tracked file: {rel}")

    live = build_corpus_manifest(root, frozen=bool(manifest.get("frozen")))
    for key in ("corpus_sha256", "grader_sha256", "harness_sha256"):
        if live[key] != manifest.get(key):
            errors.append(f"{key} mismatch: manifest={manifest.get(key)} live={live[key]}")

    return (len(errors) == 0), errors


def build_run_manifest(
    *,
    run_dir: Path,
    corpus_manifest: dict[str, Any],
    runner: dict[str, Any],
    tier2_judge: dict[str, Any],
    adapter: dict[str, Any],
    verdict_entries: dict[str, dict[str, Any]],
    trajectory_entries: dict[str, dict[str, Any]],
    summary_sha256: str,
    benchmark_version: str = "v1",
    isolation_audit: dict[str, Any] | None = None,
    deployment_mode: str | None = None,
    status: str = "completed",
) -> dict[str, Any]:
    """Assemble a canonical tamper-evident `run_manifest.json` linking corpus, code, model, isolation, trajectories, and verdicts."""
    runner_cfg = dict(runner)
    model_config_sha256 = sha256_json(
        {
            "runner": runner_cfg,
            "tier2_judge": tier2_judge,
        }
    )
    trajectories_sha256 = sha256_json(dict(sorted(trajectory_entries.items())))
    verdicts_sha256 = sha256_json(dict(sorted(verdict_entries.items())))

    payload: dict[str, Any] = {
        "schema": RUN_MANIFEST_SCHEMA,
        "benchmark_version": benchmark_version,
        "status": status,
        "run_dir_name": Path(run_dir).name,
        "corpus_manifest_sha256": corpus_manifest["manifest_sha256"],
        "corpus_sha256": corpus_manifest["corpus_sha256"],
        "grader_sha256": corpus_manifest["grader_sha256"],
        "harness_sha256": corpus_manifest["harness_sha256"],
        "runner": runner_cfg,
        "tier2_judge": dict(tier2_judge),
        "model_config_sha256": model_config_sha256,
        "adapter": dict(adapter),
        "trajectories_sha256": trajectories_sha256,
        "verdicts_sha256": verdicts_sha256,
        "summary_sha256": summary_sha256,
        "trajectories": dict(sorted(trajectory_entries.items())),
        "verdicts": dict(sorted(verdict_entries.items())),
    }
    if deployment_mode is not None:
        payload["deployment_mode"] = deployment_mode
    if isolation_audit is not None:
        payload["isolation_audit"] = dict(isolation_audit)
    payload["manifest_sha256"] = sha256_json(payload)
    return payload
