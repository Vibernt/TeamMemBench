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
    while sum(1 for r in out if r["layer"] == "org") < org_count:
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
    while sum(1 for r in out if r["layer"] == "repo") < repo_count:
        idx += 1
        svc = _SERVICES[(idx + 2) % len(_SERVICES)]
        dom = _DOMAINS[(idx * 5) % len(_DOMAINS)]
        text = (
            f"Repository engineering note {idx:04d} for {svc} {dom} worker: "
            f"default metrics flush interval is {5 + (idx % 55)}s on internal scrape port {9100 + (idx % 400)}."
        )
        _safe_add("repo", "fact" if idx % 3 else "decision", f"Repo Spec {idx:04d}", text, personas[idx % len(personas)])

    idx = 0
    while sum(1 for r in out if r["layer"] == "personal") < personal_count:
        idx += 1
        who = personas[idx % len(personas)]
        dom = _DOMAINS[(idx * 7) % len(_DOMAINS)]
        text = (
            f"Personal workflow note {idx:04d} for {who}: group {dom} review checklists "
            f"by sprint milestone {1 + (idx % 12)} using local digest suffix #{idx % 97:02d}."
        )
        _safe_add("personal", "preference", f"Personal Note {idx:04d}", text, who, owner=who)

    return out


def verify_high_cosine_pairs(tasks: list[dict[str, Any]], *, min_cosine: float = 0.94) -> list[str]:
    """Verify every declared high-cosine supersession task has cosine similarity >= min_cosine."""
    errors: list[str] = []
    for t in tasks:
        if "cosine_supersession_valid_to" not in (t.get("stress_axes") or []):
            continue
        seeds = {r["key"]: r["text"] for r in t.get("seed_records", []) if r.get("key")}
        found_pair = False
        for s in t.get("sessions", []):
            for ev in s.get("memory_events", []):
                if ev.get("op") in ("supersede", "expire_valid_to") and ev.get("target_key") in seeds and ev.get("record"):
                    old_txt = seeds[ev["target_key"]]
                    new_txt = ev["record"]["text"]
                    sim = cosine_similarity(old_txt, new_txt)
                    found_pair = True
                    if sim < min_cosine:
                        errors.append(
                            f"{t['task_id']}: cosine_similarity({ev['target_key']}, {ev['id']})={sim:.4f} < {min_cosine}"
                        )
        if not found_pair:
            errors.append(f"{t['task_id']}: tagged cosine_supersession_valid_to without a seed/supersede pair")
    return errors
