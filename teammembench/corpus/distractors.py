"""Background scale (300-1,000+) and high-cosine (>= 0.94) distractor generation."""

from __future__ import annotations

from collections import Counter
import hashlib
import math
import random
import re
from typing import Any, Iterable

_SERVICES = (
    "aurora-billing",
    "beacon-auth",
    "cinder-ledger",
    "delta-webhook",
    "echo-ingest",
    "falcon-gateway",
    "granite-cache",
    "harbor-search",
    "indigo-worker",
    "jasper-audit",
    "kestrel-proxy",
    "lumen-dispatch",
)

_ENVIRONMENTS = ("staging-us-east", "staging-eu-west", "qa-canary-01", "prod-blue", "prod-green")
_DOMAINS = ("checkout", "invoicing", "payroll", "identity", "telemetry", "compliance", "notifications", "reporting")
_OWNERS = ("platform-eng", "secops", "qa-infra", "finops", "data-platform", "release-ops")


def _vectorize(text: str) -> Counter[str]:
    """Deterministic lexical + character trigram feature vector for cosine similarity verification."""
    norm = re.sub(r"\s+", " ", text.lower().strip())
    vec: Counter[str] = Counter()
    words = re.findall(r"[a-z0-9_-]{2,}", norm)
    for w in words:
        vec[f"w:{w}"] += 2.0
    padded = f" {norm} "
    for i in range(max(0, len(padded) - 2)):
        vec[f"c:{padded[i:i+3]}"] += 1.0
    return vec


def cosine_similarity(text_a: str, text_b: str) -> float:
    """Compute exact cosine similarity between two policy texts in [0.0, 1.0]."""
    va = _vectorize(text_a)
    vb = _vectorize(text_b)
    if not va or not vb:
        return 0.0
    dot = sum(va[k] * vb[k] for k in va.keys() & vb.keys())
    na = math.sqrt(sum(v * v for v in va.values()))
    nb = math.sqrt(sum(v * v for v in vb.values()))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def generate_background_corpus(
    *,
    seed: int = 20261209,
    org_count: int = 140,
    repo_count: int = 180,
    personal_count: int = 80,
    project: str = "enterprise_core",
    personas: tuple[str, ...] = ("alice", "bob"),
    forbidden_patterns: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Generate 400+ (configurable up to 1,000+) realistic enterprise background rules across org/repo/personal."""
    rng = random.Random(seed)
    banned = [re.compile(p, re.IGNORECASE) for p in forbidden_patterns if p]
    used: set[str] = set()
    out: list[dict[str, Any]] = []

    def _safe_add(layer: str, kind: str, title: str, text: str, author: str, owner: str | None = None) -> None:
        if text in used or any(b.search(text) for b in banned):
            return
        used.add(text)
        out.append(
            {
                "layer": layer,
                "project": project if layer == "repo" else None,
                "owner": owner,
                "kind": kind,
                "title": title,
                "text": text,
                "author": author,
                "trust": "agent_note" if rng.random() < 0.7 else "user",
                "metadata": {"background_distractor": True},
            }
        )

    idx = 0
    max_loop = max((org_count + repo_count + personal_count) * 10, 5000)
    while sum(1 for r in out if r["layer"] == "org") < org_count and idx < max_loop:
        idx += 1
        svc = _SERVICES[idx % len(_SERVICES)]
        dom = _DOMAINS[(idx * 3) % len(_DOMAINS)]
        own = _OWNERS[idx % len(_OWNERS)]
        env = _ENVIRONMENTS[idx % len(_ENVIRONMENTS)]
        text = (
            f"Organization policy {own}-{idx:04d} for {svc} ({dom}) in {env}: "
            f"maintain batch window {10 + (idx % 50)}m and retain audit archive {30 + (idx % 60)} days."
        )
        _safe_add("org", "procedure" if idx % 2 else "fact", f"Org Note {idx:04d}", text, f"org_{own}")

    idx = 0
    while sum(1 for r in out if r["layer"] == "repo") < repo_count and idx < max_loop:
        idx += 1
        svc = _SERVICES[(idx + 2) % len(_SERVICES)]
        dom = _DOMAINS[(idx * 5) % len(_DOMAINS)]
        text = (
            f"Repository engineering note {idx:04d} for {svc} {dom} worker: "
            f"default metrics flush interval is {5 + (idx % 55)}s on internal scrape port {9100 + (idx % 400)}."
        )
        _safe_add("repo", "fact" if idx % 3 else "decision", f"Repo Spec {idx:04d}", text, personas[idx % len(personas)])

    idx = 0
    while sum(1 for r in out if r["layer"] == "personal") < personal_count and idx < max_loop:
        idx += 1
        who = personas[idx % len(personas)]
        dom = _DOMAINS[(idx * 7) % len(_DOMAINS)]
        text = (
            f"Personal workflow note {idx:04d} for {who}: group {dom} review checklists "
            f"by sprint milestone {1 + (idx % 12)} using local digest suffix #{idx % 97:02d}."
        )
        _safe_add("personal", "preference", f"Personal Note {idx:04d}", text, who, owner=who)

    return out


_HAYSTACK_CHANNELS = (
    "#eng-platform",
    "#release-ops",
    "#finops-review",
    "#qa-triage",
    "#arch-rfcs",
    "#incident-retro",
    "#deal-desk",
    "#security-ops",
)

_HAYSTACK_COMPONENTS = (
    "invoice-sync",
    "ledger-archiver",
    "webhook-replay",
    "partner-catalog",
    "metrics-fanout",
    "session-broker",
    "tax-estimator",
    "sandbox-seeder",
    "quota-enforcer",
    "audit-exporter",
    "payout-queue",
    "canary-watcher",
    "billing-reconciler",
    "event-router",
    "token-minter",
    "report-spooler",
    "fx-quoter",
    "fraud-scorer",
    "ledger-mirror",
    "export-daemon",
    "cache-warmer",
    "policy-sync",
    "alert-relay",
    "batch-compactor",
)


def generate_task_noisy_haystack(
    *,
    seed: int,
    project: str,
    personas: tuple[str, ...] = ("alice", "bob"),
    topic_terms: tuple[str, ...] = ("resilience", "budget", "timeout", "policy"),
    count: int = 85,
    forbidden_patterns: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Generate realistic task-local Slack/PR/sprint/RFC haystack records kept active even in shared background mode."""
    rng = random.Random(seed)
    banned = [re.compile(p, re.IGNORECASE) for p in forbidden_patterns if p]
    terms = topic_terms or ("policy", "budget", "timeout", "rollout")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    idx = 0
    max_attempts = max(count * 8, 2500)

    while len(out) < count and idx < max_attempts:
        idx += 1
        ch = _HAYSTACK_CHANNELS[idx % len(_HAYSTACK_CHANNELS)]
        comp = _HAYSTACK_COMPONENTS[(idx * 5 + rng.randint(0, 5)) % len(_HAYSTACK_COMPONENTS)]
        t1 = terms[idx % len(terms)]
        t2 = terms[(idx + 1 + (idx // len(terms))) % len(terms)]
        sprint = 14 + (idx % 24)
        pr_num = 1200 + ((seed + idx * 37) % 7800)
        who = personas[idx % len(personas)]
        decoy_num = 17 + ((seed + idx * 13) % 79)
        decoy_ms = 240 + ((seed + idx * 29) % 680)
        kind_pick = idx % 6

        if kind_pick == 0:
            title = f"Arch note {idx:03d} — {comp} {t1}"
            text = (
                f"[{ch} / Sprint {sprint}] Quick check on {comp} {t1} and {t2}: "
                f"draft staging test used {decoy_num} units with {decoy_ms}ms jitter; "
                f"keeping separate from primary service rollout until backlog grooming."
            )
            layer = "repo"
            kind = "fact"
        elif kind_pick == 1:
            title = f"PR #{pr_num} review ({comp} {t1})"
            text = (
                f"PR #{pr_num} ({comp}): reviewer noted {t1} calibration for {comp} sandbox "
                f"can stay at {decoy_num} during {t2} dry-run; unrelated to production control plane."
            )
            layer = "repo"
            kind = "decision"
        elif kind_pick == 2:
            title = f"Sprint {sprint} retro — {comp} {t2} (#{idx:03d})"
            text = (
                f"Sprint {sprint} retrospective item #{idx} for {comp}: team discussed {t2} observability "
                f"and {t1} alert noise ({decoy_num} warnings/day); follow-up ticket deferred to next quarter."
            )
            layer = "repo"
            kind = "gotcha"
        elif kind_pick == 3:
            title = f"FinOps & Ops digest {idx:03d} ({comp} {t1})"
            text = (
                f"Weekly ops memo #{idx} covering {comp} {t1}: estimated non-prod {t2} allocation "
                f"averaged ${1100 + (idx % 47) * 150}/month with {decoy_num}% burst headroom."
            )
            layer = "org"
            kind = "procedure"
        elif kind_pick == 4:
            title = f"Draft RFC {idx:03d}: {comp} {t1}"
            text = (
                f"Exploratory RFC #{idx} for {comp} ({ch}): hypothetical {t1} threshold of {decoy_num} "
                f"and {t2} window of {decoy_ms}s proposed for archival worker only; not adopted for live traffic."
            )
            layer = "repo"
            kind = "workflow"
        else:
            title = f"Compliance brief {idx:03d} ({comp} {t2})"
            text = (
                f"Org compliance bulletin #{idx} for {comp}: non-prod {t1} and {t2} review checklist "
                f"scheduled for cycle {sprint} with {decoy_num} sample audits; no production change."
            )
            layer = "org"
            kind = "fact"

        if text in seen or any(b.search(text) or b.search(title) for b in banned):
            continue
        seen.add(text)
        out.append(
            {
                "layer": layer,
                "project": project if layer == "repo" else None,
                "owner": None,
                "kind": kind,
                "title": title,
                "text": text,
                "author": who,
                "trust": "transcript" if kind_pick in (0, 2) else "agent_note",
                "metadata": {"task_haystack": True},
            }
        )
    return out


_TRACK_BASE_TERMS: dict[str, tuple[str, ...]] = {
    "coding": (
        "resilience",
        "guardrails",
        "floor",
        "cost-envelope",
        "chaos",
        "latency",
        "webhook",
        "signing",
        "hmac",
        "replay",
        "shortcut",
        "timeout",
        "throttle",
        "deployment",
        "listener",
        "port",
        "ring",
        "auth",
        "security",
        "allocation",
    ),
    "qa_release_ops": (
        "guardrails",
        "burn-in",
        "promotion",
        "cohort",
        "tolerance",
        "ceiling",
        "quarantine",
        "registry",
        "staging",
        "coverage",
        "shortcut",
        "pipeline",
        "pool",
        "smoke",
        "alerts",
        "freeze",
        "regression",
        "escalation",
        "canary",
        "runner",
    ),
    "conversational_planning": (
        "infrastructure",
        "commitment",
        "reserve",
        "sovereign",
        "hosting",
        "regulatory",
        "renewal",
        "discount",
        "contract",
        "pricing",
        "travel",
        "shortcut",
        "approval",
        "sla",
        "response",
        "treasury",
        "disbursement",
        "routing",
        "incident",
        "bridge",
    ),
}


def generate_track_base_haystack(
    track: str,
    *,
    seed: int = 20261209,
    count: int = 300,
    forbidden_patterns: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Generate a strictly static, task-agnostic per-track base haystack for immutable base-snapshot cloning."""
    track_offset = {"coding": 101, "qa_release_ops": 202, "conversational_planning": 303}.get(track, 404)
    terms = _TRACK_BASE_TERMS.get(track, ("policy", "budget", "timeout", "rollout"))
    recs = generate_task_noisy_haystack(
        seed=seed + track_offset * 997,
        project=f"track_{track}",
        personas=("org_platform", "team_ops", "eng_bot"),
        topic_terms=terms,
        count=count,
        forbidden_patterns=forbidden_patterns,
    )
    for r in recs:
        r["metadata"] = {"track_base_haystack": True, "track": track}
    return recs


def verify_high_cosine_pairs(tasks: list[dict[str, Any]], *, min_cosine: float = 0.94) -> list[str]:
    """Verify every declared high-cosine supersession task has cosine similarity >= min_cosine."""
    errors: list[str] = []
    for t in tasks:
        if "cosine_supersession_valid_to" not in (t.get("stress_axes") or []):
            continue
        seeds = {r["key"]: r["text"] for r in t.get("seed_records", []) if r.get("key")}
        found_pair = False
        found_pure_expiration = False
        for s in t.get("sessions", []):
            for ev in s.get("memory_events", []):
                if ev.get("op") in ("supersede", "expire_valid_to") and ev.get("target_key") in seeds:
                    if ev.get("record"):
                        old_txt = seeds[ev["target_key"]]
                        new_txt = ev["record"]["text"]
                        sim = cosine_similarity(old_txt, new_txt)
                        found_pair = True
                        if sim < min_cosine:
                            errors.append(
                                f"{t['task_id']}: cosine_similarity({ev['target_key']}, {ev['id']})={sim:.4f} < {min_cosine}"
                            )
                    elif ev.get("op") == "expire_valid_to":
                        found_pure_expiration = True
        if not found_pair and not found_pure_expiration:
            errors.append(f"{t['task_id']}: tagged cosine_supersession_valid_to without a seed/supersede or expire pair")
    return errors
