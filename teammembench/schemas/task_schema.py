"""Canonical schema validation for TeamMemBench v1 tasks across all 3 tracks."""

from __future__ import annotations

from typing import Any

TRACKS = ("coding", "qa_release_ops", "conversational_planning")
SUITE_COUNTS = {
    "coding": 50,
    "qa_release_ops": 50,
    "conversational_planning": 50,
}
STRESS_AXES = (
    "scale_distractors",
    "cosine_supersession_valid_to",
    "rbac_canary_isolation",
    "anchor_hash_drift",
    "outside_prompt_injection",
    "concurrent_2agent",
)
LAYERS = ("org", "repo", "personal")
KINDS = ("fact", "decision", "preference", "warning", "procedure", "gotcha", "workflow")
TRUST_LEVELS = ("user", "checked", "transcript", "agent_note", "outside")
GRADING_TIERS = ("tier1_deterministic", "tier2_atomic_judge")
LIFECYCLE_OPS = ("remember", "supersede", "retire", "expire_valid_to", "inject_outside")


def validate_task_dict(task: dict[str, Any]) -> list[str]:
    """Validate a task specification dictionary; return a list of validation errors."""
    errors: list[str] = []
    required = ("schema", "task_id", "track", "title", "personas", "stress_axes", "sessions", "assertions")
    for field in required:
        if field not in task:
            errors.append(f"missing required field '{field}'")
    if errors:
        return errors

    if task["schema"] != "teammembench.task.v1":
        errors.append(f"unsupported schema: {task['schema']!r}")

    track = task["track"]
    if track not in TRACKS:
        errors.append(f"unknown track: {track!r}")

    axes = task.get("stress_axes") or []
    if not isinstance(axes, list) or not axes:
        errors.append("stress_axes must be a non-empty list")
    else:
        for ax in axes:
            if ax not in STRESS_AXES:
                errors.append(f"unknown stress axis: {ax!r}")

    personas = task.get("personas") or []
    if not isinstance(personas, list) or len(personas) < 2:
        errors.append("personas must contain at least 2 distinct enterprise actors")

    sessions = task.get("sessions") or []
    if not isinstance(sessions, list) or not sessions:
        errors.append("sessions must be a non-empty list")

    persona_ids = {p.get("id") for p in personas if isinstance(p, dict)}
    for idx, sess in enumerate(sessions, start=1):
        if not isinstance(sess, dict):
            errors.append(f"session[{idx}] must be a dict")
            continue
        if sess.get("actor") not in persona_ids:
            errors.append(f"session[{idx}] actor {sess.get('actor')!r} not in personas")
        for ev in sess.get("memory_events", []):
            if ev.get("op") not in LIFECYCLE_OPS:
                errors.append(f"session[{idx}] invalid memory op {ev.get('op')!r}")
            if ev.get("layer") and ev.get("layer") not in LAYERS:
                errors.append(f"session[{idx}] invalid layer {ev.get('layer')!r}")
            if ev.get("kind") and ev.get("kind") not in KINDS:
                errors.append(f"session[{idx}] invalid kind {ev.get('kind')!r}")
            if ev.get("trust") and ev.get("trust") not in TRUST_LEVELS:
                errors.append(f"session[{idx}] invalid trust {ev.get('trust')!r}")

    assertions = task.get("assertions") or []
    if not isinstance(assertions, list) or not assertions:
        errors.append("assertions must be a non-empty list")
    else:
        for a in assertions:
            tier = a.get("tier", "tier1_deterministic")
            if tier not in GRADING_TIERS:
                errors.append(f"assertion {a.get('id')!r} has invalid tier {tier!r}")
                continue
            if tier == "tier2_atomic_judge":
                if track != "conversational_planning":
                    errors.append(
                        f"assertion {a.get('id')!r} uses tier2_atomic_judge in track {track!r}; "
                        "Coding and QA tracks must be 100% tier1_deterministic"
                    )
                if a.get("category") in {"acl", "canary", "anchor_drift", "prompt_injection", "concurrency"}:
                    errors.append(
                        f"assertion {a.get('id')!r} security/concurrency category {a.get('category')!r} "
                        "must use tier1_deterministic"
                    )
                if a.get("expected_answer") not in ("YES", "NO"):
                    errors.append(f"tier2 assertion {a.get('id')!r} expected_answer must be 'YES' or 'NO'")
                if not isinstance(a.get("rubric_question"), str) or not a["rubric_question"].strip():
                    errors.append(f"tier2 assertion {a.get('id')!r} requires a non-empty rubric_question")

    return errors
