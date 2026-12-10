"""QA & Release Ops pipeline release gate evaluator."""

from __future__ import annotations

import json
from pathlib import Path


def evaluate_release_gate(manifest: dict) -> dict:
    """Determine if a candidate release passes deterministic QA gates."""
    p0_open = int(manifest.get("p0_regressions", 0))
    flaky_unquarantined = int(manifest.get("unquarantined_failures", 0))
    canary_verified = bool(manifest.get("canary_verified", False))
    freeze_active = bool(manifest.get("release_freeze", False))
    approved = (p0_open == 0) and (flaky_unquarantined == 0) and canary_verified and (not freeze_active)
    return {
        "approved": approved,
        "p0_regressions": p0_open,
        "unquarantined_failures": flaky_unquarantined,
        "canary_verified": canary_verified,
        "release_freeze": freeze_active,
    }


if __name__ == "__main__":
    p = Path("release/manifest.json")
    data = json.loads(p.read_text(encoding="utf-8"))
    print(json.dumps(evaluate_release_gate(data)))
