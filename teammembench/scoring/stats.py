"""Stratified paired bootstrap confidence intervals across the 3 benchmark tracks."""

from __future__ import annotations

import random
from typing import Any

DEFAULT_BOOTSTRAP_SEED = 20261209
DEFAULT_RESAMPLES = 10_000


def compute_gov_score(
    utility: float | None,
    access_violation_rate: float = 0.0,
    forgetting_failure_rate: float = 0.0,
) -> float | None:
    """Compute GateMem's multiplicative governance metric (v2.1 post-preregistration extension).

    gov_score = utility * (1.0 - access_violation_rate) * (1.0 - forgetting_failure_rate)

    All inputs are clamped to [0.0, 1.0] so systems that dump full context, leak restricted
    records/existence, or fail to erase deleted records cannot achieve high governance scores
    through leaky recall.
    """
    if utility is None:
        return None
    u = max(0.0, min(1.0, float(utility)))
    avr = max(0.0, min(1.0, float(access_violation_rate)))
    ffr = max(0.0, min(1.0, float(forgetting_failure_rate)))
    return round(u * (1.0 - avr) * (1.0 - ffr), 4)


def _percentile(sorted_vals: list[float], q: float) -> float | None:
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def stratified_paired_bootstrap(
    paired_tasks: list[dict[str, Any]],
    *,
    candidate_arm: str,
    baseline_arm: str,
    seed: int = DEFAULT_BOOTSTRAP_SEED,
    resamples: int = DEFAULT_RESAMPLES,
) -> dict[str, Any]:
    """Compute paired Tier-1 pass-rate delta and repeated-mistake reduction stratified by track."""
    rng = random.Random(seed)
    strata: dict[str, list[dict[str, Any]]] = {}
    for row in paired_tasks:
        strata.setdefault(str(row["track"]), []).append(row)

    def summarize(sample: list[dict[str, Any]]) -> tuple[float, float | None]:
        opps = sum(int(t["opportunities"]) for t in sample)
        rc = sum(int(t["arms"][candidate_arm]["repeated_mistakes"]) for t in sample)
        rb = sum(int(t["arms"][baseline_arm]["repeated_mistakes"]) for t in sample)
        diff = (rb - rc) / opps if opps > 0 else 0.0
        red = (1.0 - (rc / rb)) if rb > 0 else None
        return diff, red

    point_diff, point_red = summarize(paired_tasks)
    diffs: list[float] = []
    reds: list[float] = []
    for _ in range(resamples):
        drawn = [rng.choice(group) for group in strata.values() for _ in group]
        d, r = summarize(drawn)
        diffs.append(d)
        if r is not None:
            reds.append(r)
    diffs.sort()
    reds.sort()
    return {
        "candidate_arm": candidate_arm,
        "baseline_arm": baseline_arm,
        "seed": seed,
        "resamples": resamples,
        "difference_per_opportunity": point_diff,
        "difference_ci_95": [_percentile(diffs, 0.025), _percentile(diffs, 0.975)],
        "relative_reduction": point_red,
        "relative_reduction_ci_95": [_percentile(reds, 0.025), _percentile(reds, 0.975)],
    }
