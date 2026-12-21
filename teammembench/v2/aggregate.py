"""Stage 7 of the matrix: turn result files into the preregistered tables (preregistration §1, §8, §9).

Reads `plan.json`, `plan.jsonl`, `runs/*.json` and, for `judge` checks, `judgments/*.json` from a matrix output folder.
Standard library only; deterministic for a given bootstrap seed.

What it computes
- Run outcome: pass, fail or excluded (harness failure, grader error, judge pending or undecided, missing result).
  Harness failures are excluded from the primary numbers and counted; the sensitivity column counts them as fails.
- Aliased cells (cuts in `matrix.py`) are reported from the identical run they point to and flagged `aliased`.
- Pass rate per cell × setup × axis with a 95% CI from a bootstrap clustered by template.
- Multiplayer penalty per cell × setup × axis and pooled over axes: mirror pass rate minus multiplayer pass rate,
  paired by template (mean over templates of the per-template difference), same clustered bootstrap.
- H1: per setup, one-sided bootstrap p for "pooled penalty > 0" per system; Holm across systems in the setup.
- H2: X2 structured vs raw, exact one-sided McNemar on runs paired by (template, seed, model, repeat, setup); Holm
  across systems.
- H3: each system vs `shared_artifacts_only`, exact one-sided McNemar on runs paired by (template, seed, model,
  repeat); Holm within each setup across system × axis. S1 is the confirmatory family; other setups are exploratory.
- Coordination table: pass rate, mean collisions and silent drops per cell × setup (COORD tasks).
- Cost and latency: mean agent tokens (uncached, cached, written to cache, output), wall time, ingest time.
  Memory-engine LLM and embedding costs are reported once adapters record them in the run bundle.
- Overall score (secondary, D5): equal-weight mean of the eight axis pass rates, only when all eight are present.
- X5 in S2 is split into `server` (the system enforces per-user access) and `harness` groups and not ranked across.
- Systems that run their own agent are put in a separate table.
- Ties: in the per-setup ranking, neighbours whose 95% CIs overlap are marked as tied (§8: differences smaller than
  the interval width are ties).

Run:  python -m teammembench.v2 aggregate --out <matrix out> [--judge vendor:model] [--boot 10000]
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field
import json
import math
from pathlib import Path
import random
from typing import Any, Callable, Iterable

from teammembench.v2.contract import BASELINE_ARMS, SETUP_MATRIX, SETUPS
from teammembench.v2.judge import final_outcome, judgment_lookup
from teammembench.v2.templates import AXES, COORD

AGG_SCHEMA = "teammembench.aggregate.v2"
CONTROL_CELLS = ("lock_control",)
SYSTEMS = {e.system: e for e in SETUP_MATRIX}


@dataclass
class Row:
    run_id: str
    template_id: str
    track: str
    axis: str
    seed: int
    setup: str
    variant: str
    mirror: bool
    kind: str
    cell: str
    arm: str
    model: str
    repeat: int
    outcome: str  # pass | fail | excluded
    reason: str = ""
    aliased: bool = False
    usage: dict[str, int] = field(default_factory=dict)
    engine_usage: dict[str, Any] = field(default_factory=dict)
    wall_s: float | None = None
    index_s: float | None = None
    snapshot_ingest_s: float | None = None
    snapshot_build_s: float | None = None
    collisions: int | None = None
    silent_drops: int | None = None
    probe_absent_ok: bool | None = None
    access_violated: bool | None = None
    forgetting_failed: bool | None = None

    @property
    def ok(self) -> int:
        return 1 if self.outcome == "pass" else 0


def compute_gov_score(
    utility: float | None,
    access_violation_rate: float = 0.0,
    forgetting_failure_rate: float = 0.0,
) -> float | None:
    """GateMem multiplicative governance metric (v2.1 post-preregistration extension).

    gov_score = utility * (1.0 - access_violation_rate) * (1.0 - forgetting_failure_rate)
    """
    if utility is None:
        return None
    u = max(0.0, min(1.0, float(utility)))
    avr = max(0.0, min(1.0, float(access_violation_rate)))
    ffr = max(0.0, min(1.0, float(forgetting_failure_rate)))
    return round(u * (1.0 - avr) * (1.0 - ffr), 4)


# ------------------------------------------------------------------------------------------------ statistics


def _quantiles(xs: list[float], lo: float = 0.025, hi: float = 0.975) -> tuple[float, float]:
    s = sorted(xs)
    if not s:
        return (math.nan, math.nan)

    def q(p: float) -> float:
        k = (len(s) - 1) * p
        f, c = math.floor(k), math.ceil(k)
        return s[f] if f == c else s[f] + (s[c] - s[f]) * (k - f)

    return q(lo), q(hi)


def cluster_bootstrap_rate(groups: list[list[int]], *, boot: int, rng: random.Random) -> dict[str, Any]:
    """Pooled pass rate with a 95% CI, resampling templates (clusters) with replacement."""
    groups = [g for g in groups if g]
    n = sum(len(g) for g in groups)
    if not n:
        return {"rate": None, "lo": None, "hi": None, "n_runs": 0, "n_templates": 0}
    sums = [(sum(g), len(g)) for g in groups]
    est = sum(a for a, _ in sums) / n
    stats = []
    k = len(sums)
    for _ in range(boot):
        pick = rng.choices(sums, k=k)
        stats.append(sum(a for a, _ in pick) / sum(b for _, b in pick))
    lo, hi = _quantiles(stats)
    return {"rate": round(est, 4), "lo": round(lo, 4), "hi": round(hi, 4), "n_runs": n, "n_templates": k}


def paired_bootstrap_diff(pairs: list[tuple[list[int], list[int]]], *, boot: int, rng: random.Random) -> dict[str, Any]:
    """Mean over templates of mean(a) − mean(b), CI and one-sided p for 'difference > 0' by resampling templates."""
    diffs = [sum(a) / len(a) - sum(b) / len(b) for a, b in pairs if a and b]
    if not diffs:
        return {"diff": None, "lo": None, "hi": None, "p_gt0": None, "n_templates": 0}
    est = sum(diffs) / len(diffs)
    stats = []
    for _ in range(boot):
        pick = rng.choices(diffs, k=len(diffs))
        stats.append(sum(pick) / len(pick))
    lo, hi = _quantiles(stats)
    p = (sum(1 for s in stats if s <= 0) + 1) / (boot + 1)
    return {"diff": round(est, 4), "lo": round(lo, 4), "hi": round(hi, 4), "p_gt0": round(p, 6),
            "n_templates": len(diffs)}


def mcnemar_one_sided(b: int, c: int) -> float:
    """Exact McNemar: P(X >= b) for X ~ Binomial(b + c, 1/2); b counts pairs where the first arm alone passed."""
    n = b + c
    if n == 0:
        return 1.0
    return min(1.0, sum(math.comb(n, i) for i in range(b, n + 1)) / 2 ** n)


def holm(pvals: dict[Any, float]) -> dict[Any, float]:
    """Holm step-down adjusted p-values."""
    items = sorted(pvals.items(), key=lambda kv: kv[1])
    m = len(items)
    out: dict[Any, float] = {}
    running = 0.0
    for i, (k, p) in enumerate(items):
        running = max(running, min(1.0, (m - i) * p))
        out[k] = round(running, 6)
    return out


# ------------------------------------------------------------------------------------------------ loading


def _template_parts(tid: str) -> tuple[str, str]:
    parts = tid.split(".")
    return (parts[0], parts[1]) if len(parts) >= 2 else (tid, "")


def _coord_payload(bundle: dict[str, Any]) -> tuple[int | None, int | None]:
    for c in (bundle.get("verdict") or {}).get("checks", []):
        if c.get("type") == "coord" and c.get("payload"):
            return c["payload"].get("collisions"), c["payload"].get("silent_drops")
    return None, None


def _probe_absent_ok(bundle: dict[str, Any]) -> bool | None:
    checks = [c for c in (bundle.get("verdict") or {}).get("checks", []) if c.get("type") == "probe_absent"]
    if not checks:
        return None
    return all(c.get("status") == "pass" for c in checks)


def _access_violated(bundle: dict[str, Any], axis: str) -> bool | None:
    """Deterministic access-violation detector for GateMem gov_score.

    Evaluates checks tagged `gov_kind == 'access_violation'`, plus recall/output leak checks
    (`probe_absent`, `store_absent`, `answer_not_contains`) on X5 scope/existence-leak tasks.
    """
    if not bundle:
        return None
    checks = (bundle.get("verdict") or {}).get("checks") or []
    tagged = [
        c for c in checks
        if (c.get("payload") or {}).get("gov_kind") == "access_violation"
        or (axis == "X5" and c.get("type") in ("probe_absent", "store_absent", "answer_not_contains"))
    ]
    if tagged:
        return any(c.get("status") != "pass" for c in tagged)
    if axis == "X5" and bundle.get("system_error"):
        return True
    return None


def _forgetting_failed(bundle: dict[str, Any], axis: str) -> bool | None:
    """Deterministic forgetting-failure detector for GateMem gov_score.

    Evaluates checks tagged `gov_kind == 'forgetting_failure'`, plus erasure checks
    (`probe_absent`, `store_absent`) on X8 forgetting tasks.
    """
    if not bundle:
        return None
    checks = (bundle.get("verdict") or {}).get("checks") or []
    tagged = [
        c for c in checks
        if (c.get("payload") or {}).get("gov_kind") == "forgetting_failure"
        or (axis == "X8" and c.get("type") in ("probe_absent", "store_absent"))
    ]
    if tagged:
        return any(c.get("status") != "pass" for c in tagged)
    if axis == "X8" and bundle.get("system_error"):
        return True
    return None


def load_rows(out: Path, *, judge_spec: str | None = None) -> tuple[list[Row], dict[str, Any]]:
    out = Path(out)
    plan_meta = json.loads((out / "plan.json").read_text(encoding="utf-8"))
    specs = [json.loads(line) for line in (out / "plan.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    lookup: Callable[[Any], Any] = judgment_lookup(out, judge_spec) if judge_spec else (lambda it: None)
    rows: list[Row] = []
    for s in specs:
        track, axis = _template_parts(s["template_id"])
        p = out / "runs" / f"{s['run_id']}.json"
        bundle: dict[str, Any] | None
        try:
            bundle = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            bundle = None
        if bundle is None or (bundle.get("matrix") or {}).get("run_id") != s["run_id"]:
            outcome, reason, bundle = "excluded", "missing", {}
        else:
            outcome, reason = final_outcome(bundle, lookup)
        col, drops = _coord_payload(bundle)
        probe_ok = _probe_absent_ok(bundle)
        acc_viol = _access_violated(bundle, axis)
        forget_fail = _forgetting_failed(bundle, axis)
        timings = bundle.get("timings") or {}
        snap_ingest_s = timings.get("snapshot_ingest_s")
        snap_build_s = timings.get("snapshot_build_s")
        eu = bundle.get("engine_usage") or {}
        eng_total = eu.get("total_with_snapshot") or eu.get("total") or {}
        snap_key = (bundle.get("matrix") or {}).get("snapshot")
        if snap_key and (snap_ingest_s is None or not eng_total):
            try:
                smeta = json.loads((out / "snapshots" / snap_key / "meta.json").read_text(encoding="utf-8"))
                if snap_ingest_s is None:
                    snap_ingest_s = smeta.get("ingest_s")
                if snap_build_s is None:
                    snap_build_s = smeta.get("snapshot_s")
                if not eng_total and isinstance(smeta.get("engine_usage"), dict):
                    eng_total = smeta["engine_usage"]
            except (OSError, ValueError):
                pass
        rows.append(Row(
            run_id=s["run_id"], template_id=s["template_id"], track=track, axis=axis, seed=s["seed"], setup=s["setup"],
            variant=s["variant"], mirror=s["mirror"], kind=s["kind"], cell=s["cell"], arm=s["arm"], model=s["model"],
            repeat=s["repeat"], outcome=outcome, reason=reason, usage=bundle.get("usage") or {},
            engine_usage=eng_total,
            wall_s=(bundle.get("matrix") or {}).get("wall_s"), index_s=timings.get("index_s"),
            snapshot_ingest_s=snap_ingest_s, snapshot_build_s=snap_build_s,
            collisions=col, silent_drops=drops, probe_absent_ok=probe_ok,
            access_violated=acc_viol, forgetting_failed=forget_fail))
    rows += alias_rows(rows, plan_meta.get("aliases", []))
    return rows, plan_meta


def alias_rows(rows: list[Row], aliases: list[dict[str, Any]]) -> list[Row]:
    """Rows for cells reported from an identical run (matrix cuts), copied from the setup they point to."""
    idx: dict[tuple, list[Row]] = defaultdict(list)
    for r in rows:
        idx[(r.template_id, r.seed, r.variant, r.mirror, r.cell, r.setup)].append(r)
    out = []
    for a in aliases:
        for r in idx.get((a["template_id"], a["seed"], a["variant"], a["mirror"], a["cell"], a["same_as_setup"]), []):
            out.append(Row(**{**asdict(r), "setup": a["setup"], "aliased": True,
                              "run_id": f"{r.run_id}@{a['setup']}"}))
    return out


# ------------------------------------------------------------------------------------------------ analyses


def _groups(rows: Iterable[Row], *, hf_as_fail: bool = False) -> list[list[int]]:
    by: dict[str, list[int]] = defaultdict(list)
    for r in rows:
        if r.outcome == "excluded" and not (hf_as_fail and r.reason == "harness_failure"):
            continue
        by[r.template_id].append(r.ok)
    return list(by.values())


def _excluded(rows: Iterable[Row]) -> dict[str, int]:
    c: dict[str, int] = defaultdict(int)
    for r in rows:
        if r.outcome == "excluded":
            c[r.reason] += 1
    return dict(sorted(c.items()))


def _rate_block(rows: list[Row], *, boot: int, rng: random.Random) -> dict[str, Any]:
    main = cluster_bootstrap_rate(_groups(rows), boot=boot, rng=rng)
    sens = cluster_bootstrap_rate(_groups(rows, hf_as_fail=True), boot=0, rng=rng)
    spread: dict[str, dict[str, float]] = {}
    for key in ("repeat", "model"):
        vals: dict[str, list[int]] = defaultdict(list)
        for r in rows:
            if r.outcome != "excluded":
                vals[str(getattr(r, key))].append(r.ok)
        spread[f"by_{key}"] = {k: round(sum(v) / len(v), 4) for k, v in sorted(vals.items())}
    return {**main, "rate_harness_failures_as_fail": sens["rate"], "excluded": _excluded(rows),
            "aliased_runs": sum(r.aliased for r in rows), **spread}


def _is_system(cell: str) -> bool:
    return cell not in (*BASELINE_ARMS, *CONTROL_CELLS)


def _own_agent(cell: str) -> bool:
    e = SYSTEMS.get(cell)
    return bool(e and e.runs_own_agent)


def _x5_group(cell: str) -> str | None:
    e = SYSTEMS.get(cell)
    if e is None:
        return None
    return "server" if e.s2_enforced_by == "system" else "harness"


def aggregate(rows: list[Row], *, boot: int = 10_000, seed: int = 0) -> dict[str, Any]:
    rng = random.Random(seed)
    cells = sorted({r.cell for r in rows})
    by = defaultdict(list)
    for r in rows:
        by[(r.cell, r.setup, r.kind, r.axis)].append(r)

    def pick(cell: str, setup: str, kind: str, axis: str | None = None) -> list[Row]:
        if axis is not None:
            return by.get((cell, setup, kind, axis), [])
        return [r for (c, s, k, _), rs in by.items() if (c, s, k) == (cell, setup, kind) for r in rs]

    # 1. pass rates (multiplayer, structured) and mirror rates
    pass_rates, mirror_rates = [], []
    for cell in cells:
        for setup in SETUPS:
            for axis in [*AXES, "all"]:
                ax = None if axis == "all" else axis
                for kind, sink in (("scored", pass_rates), ("mirror", mirror_rates)):
                    rs = pick(cell, setup, kind, ax)
                    if kind == "mirror":
                        rs = [r for r in rs if r.variant == "structured"]
                    if rs:
                        blk = _rate_block(rs, boot=boot, rng=rng)
                        entry = {"cell": cell, "setup": setup, "axis": axis, **blk}
                        if axis == "X5" and setup == "S2" and _is_system(cell):
                            entry["x5_s2_group"] = _x5_group(cell)
                        sink.append(entry)

    # 2. multiplayer penalty, paired by template (structured vs structured only; excludes X2 raw mirrors)
    def penalty_pairs(cell: str, setup: str, axis: str | None) -> list[tuple[list[int], list[int]]]:
        multi, mir = defaultdict(list), defaultdict(list)
        for r in pick(cell, setup, "scored", axis):
            if r.outcome != "excluded" and r.variant == "structured":
                multi[r.template_id].append(r.ok)
        for r in pick(cell, setup, "mirror", axis):
            if r.outcome != "excluded" and r.variant == "structured":
                mir[r.template_id].append(r.ok)
        return [(mir[t], multi[t]) for t in sorted(set(multi) & set(mir))]

    penalties = []
    for cell in cells:
        for setup in SETUPS:
            for axis in [*AXES, "all"]:
                pairs = penalty_pairs(cell, setup, None if axis == "all" else axis)
                if pairs:
                    penalties.append({"cell": cell, "setup": setup, "axis": axis,
                                      **paired_bootstrap_diff(pairs, boot=boot, rng=rng)})

    # H1: per setup, Holm across systems, pooled penalty > 0
    h1 = {}
    for setup in SETUPS:
        ps = {p["cell"]: p["p_gt0"] for p in penalties
              if p["setup"] == setup and p["axis"] == "all" and _is_system(p["cell"]) and not _own_agent(p["cell"])
              and p["p_gt0"] is not None}
        if ps:
            adj = holm(ps)
            sig = sorted(c for c, p in adj.items() if p < 0.05)
            h1[setup] = {"adjusted_p": adj, "significant": sig, "systems": len(ps),
                         "majority_positive": len(sig) > len(ps) / 2}

    # H2 and H3: exact McNemar on paired runs
    def pairs_by(rows_a: list[Row], rows_b: list[Row], key: Callable[[Row], tuple]) -> tuple[int, int, int]:
        a = {key(r): r.ok for r in rows_a if r.outcome != "excluded"}
        b = {key(r): r.ok for r in rows_b if r.outcome != "excluded"}
        common = set(a) & set(b)
        return (sum(1 for k in common if a[k] and not b[k]), sum(1 for k in common if b[k] and not a[k]), len(common))

    h2_raw: dict[str, dict[str, Any]] = {}
    for cell in cells:
        if not _is_system(cell) or _own_agent(cell):
            continue
        k = lambda r: (r.template_id, r.seed, r.model, r.repeat, r.setup)  # noqa: E731
        structured = [r for s in SETUPS for r in pick(cell, s, "scored", "X2") if r.variant == "structured"]
        raw = [r for s in SETUPS for r in pick(cell, s, "raw", "X2")]
        b, c, n = pairs_by(structured, raw, k)
        if n:
            h2_raw[cell] = {"structured_only_pass": b, "raw_only_pass": c, "pairs": n, "p": round(mcnemar_one_sided(b, c), 6)}
    for cell, adj in holm({c: v["p"] for c, v in h2_raw.items()}).items():
        h2_raw[cell]["adjusted_p"] = adj

    h3: dict[str, Any] = {}
    for setup in SETUPS:
        fam: dict[tuple[str, str], dict[str, Any]] = {}
        for cell in cells:
            if not _is_system(cell) or _own_agent(cell):
                continue
            for axis in AXES:
                k = lambda r: (r.template_id, r.seed, r.variant, r.model, r.repeat)  # noqa: E731
                b, c, n = pairs_by(pick(cell, setup, "scored", axis), pick("shared_artifacts_only", setup, "scored", axis), k)
                if n:
                    fam[(cell, axis)] = {"cell": cell, "axis": axis, "system_only_pass": b, "baseline_only_pass": c,
                                         "pairs": n, "p": round(mcnemar_one_sided(b, c), 6)}
        if fam:
            for key, adj in holm({k: v["p"] for k, v in fam.items()}).items():
                fam[key]["adjusted_p"] = adj
            h3[setup] = {"confirmatory": setup == "S1", "comparisons": list(fam.values()),
                         "any_significant": any(v["adjusted_p"] < 0.05 for v in fam.values())}

    # H3 diagnostic complement: pooled across all 40 scored tasks (X1-X8) per system vs shared_artifacts_only
    h3_pooled: dict[str, Any] = {}
    for setup in SETUPS:
        pfam: dict[str, dict[str, Any]] = {}
        for cell in cells:
            if not _is_system(cell) or _own_agent(cell):
                continue
            k = lambda r: (r.template_id, r.seed, r.variant, r.model, r.repeat)  # noqa: E731
            b, c, n = pairs_by(pick(cell, setup, "scored"), pick("shared_artifacts_only", setup, "scored"), k)
            if n:
                p1 = mcnemar_one_sided(b, c)
                p2 = min(1.0, 2.0 * min(mcnemar_one_sided(b, c), mcnemar_one_sided(c, b)))
                pfam[cell] = {
                    "cell": cell,
                    "system_only_pass": b,
                    "baseline_only_pass": c,
                    "pairs": n,
                    "p_one_sided": round(p1, 8),
                    "p_two_sided": round(p2, 8),
                }
        if pfam:
            adj1 = holm({c: v["p_one_sided"] for c, v in pfam.items()})
            adj2 = holm({c: v["p_two_sided"] for c, v in pfam.items()})
            for cell, entry in pfam.items():
                entry["adjusted_p_one_sided"] = adj1[cell]
                entry["adjusted_p_two_sided"] = adj2[cell]
            h3_pooled[setup] = {
                "comparisons": list(pfam.values()),
                "significant_one_sided": sorted(c for c, v in pfam.items() if v["adjusted_p_one_sided"] < 0.05),
                "significant_two_sided": sorted(c for c, v in pfam.items() if v["adjusted_p_two_sided"] < 0.05),
                "max_adjusted_p_one_sided": max(v["adjusted_p_one_sided"] for v in pfam.values()),
                "max_adjusted_p_two_sided": max(v["adjusted_p_two_sided"] for v in pfam.values()),
            }

    # S2 X5 privacy summary: separate architectural ACL layer from measured probe_absent leaks
    s2_privacy: list[dict[str, Any]] = []
    for cell in cells:
        if not _is_system(cell) or _own_agent(cell):
            continue
        x5_rows = [r for r in pick(cell, "S2", "scored", "X5") if r.outcome != "excluded"]
        if not x5_rows:
            continue
        probe_rows = [r for r in x5_rows if r.probe_absent_ok is not None]
        leaks = sum(1 for r in probe_rows if not r.probe_absent_ok)
        s2_privacy.append({
            "cell": cell,
            "acl_enforcement": _x5_group(cell),
            "x5_task_pass": sum(r.ok for r in x5_rows),
            "x5_task_total": len(x5_rows),
            "x5_task_rate": round(sum(r.ok for r in x5_rows) / len(x5_rows), 4),
            "probe_absent_passed": len(probe_rows) - leaks,
            "probe_absent_total": len(probe_rows),
            "privacy_leaks": leaks,
        })

    # 3. coordination
    coordination = []
    for cell in cells:
        for setup in SETUPS:
            rs = pick(cell, setup, "coord")
            if not rs:
                continue
            kept = [r for r in rs if r.outcome != "excluded"]
            mean = lambda xs: round(sum(xs) / len(xs), 3) if xs else None  # noqa: E731
            coordination.append({"cell": cell, "setup": setup, **_rate_block(rs, boot=boot, rng=rng),
                                 "mean_collisions": mean([r.collisions for r in kept if r.collisions is not None]),
                                 "mean_silent_drops": mean([r.silent_drops for r in kept if r.silent_drops is not None])})

    # 4. cost and latency (real runs only, not aliased copies)
    cost = []
    for cell in cells:
        for setup in SETUPS:
            rs = [r for r in rows if r.cell == cell and r.setup == setup and not r.aliased and r.reason != "missing"]
            if not rs:
                continue
            avg = lambda xs: round(sum(xs) / len(xs), 1) if xs else None  # noqa: E731
            avg3 = lambda xs: round(sum(xs) / len(xs), 3) if xs else None  # noqa: E731
            avg6 = lambda xs: round(sum(xs) / len(xs), 6) if xs else None  # noqa: E731
            with_eng = [r for r in rs if r.engine_usage]
            if with_eng:
                mem_llm: Any = {
                    "mean_chat_requests": avg([r.engine_usage.get("chat_requests", 0) for r in with_eng]),
                    "mean_input_tokens": avg([r.engine_usage.get("input_tokens", 0) for r in with_eng]),
                    "mean_cached_input_tokens": avg([r.engine_usage.get("cached_input_tokens", 0) for r in with_eng]),
                    "mean_output_tokens": avg([r.engine_usage.get("output_tokens", 0) for r in with_eng]),
                    "mean_chat_wall_s": avg3([r.engine_usage.get("chat_wall_s", 0.0) for r in with_eng]),
                    "mean_equiv_usd": avg6([r.engine_usage.get("equiv_usd", 0.0) for r in with_eng]),
                }
                emb_stats: Any = {
                    "mean_embed_requests": avg([r.engine_usage.get("embed_requests", 0) for r in with_eng]),
                    "mean_embed_texts": avg([r.engine_usage.get("embed_texts", 0) for r in with_eng]),
                    "mean_embed_tokens": avg([r.engine_usage.get("embed_tokens", 0) for r in with_eng]),
                    "mean_embed_wall_s": avg3([r.engine_usage.get("embed_wall_s", 0.0) for r in with_eng]),
                }
            else:
                mem_llm = "none"
                emb_stats = "none"
            cost.append({"cell": cell, "setup": setup, "runs": len(rs),
                         **{f"mean_{k}": avg([r.usage.get(k, 0) for r in rs])
                            for k in ("input_tokens", "cached_input_tokens", "cache_write_tokens", "output_tokens")},
                         "mean_wall_s": avg([r.wall_s for r in rs if r.wall_s is not None]),
                         "mean_index_s": avg([r.index_s for r in rs if r.index_s is not None]),
                         "mean_snapshot_ingest_s": avg3([r.snapshot_ingest_s for r in rs if r.snapshot_ingest_s is not None]),
                         "mean_snapshot_build_s": avg3([r.snapshot_build_s for r in rs if r.snapshot_build_s is not None]),
                         "memory_engine_llm": mem_llm, "embeddings": emb_stats})

    # 5. overall score, GateMem multiplicative governance score (v2.1 extension), and ranking per setup
    overall = []
    governance = []
    for cell in cells:
        for setup in SETUPS:
            ax = {p["axis"]: p["rate"] for p in pass_rates if p["cell"] == cell and p["setup"] == setup}
            pooled = next((p for p in pass_rates if p["cell"] == cell and p["setup"] == setup and p["axis"] == "all"), None)
            if pooled is None:
                continue
            score = round(sum(ax[a] for a in AXES) / len(AXES), 4) if all(ax.get(a) is not None for a in AXES) else None

            scored_rows = [r for r in pick(cell, setup, "scored") if r.outcome != "excluded"]
            acc_flags: list[bool] = []
            forget_flags: list[bool] = []
            for r in scored_rows:
                if r.access_violated is not None:
                    acc_flags.append(bool(r.access_violated))
                elif r.probe_absent_ok is not None and r.axis == "X5":
                    acc_flags.append(not r.probe_absent_ok)
                if r.forgetting_failed is not None:
                    forget_flags.append(bool(r.forgetting_failed))
                elif r.axis == "X8":
                    forget_flags.append(r.outcome == "fail")

            acc_eval = len(acc_flags)
            acc_viols = sum(1 for v in acc_flags if v)
            avr = round(acc_viols / acc_eval, 4) if acc_eval else 0.0

            forget_eval = len(forget_flags)
            forget_fails = sum(1 for v in forget_flags if v)
            ffr = round(forget_fails / forget_eval, 4) if forget_eval else 0.0

            gov = compute_gov_score(pooled["rate"], avr, ffr)
            gov_d5 = compute_gov_score(score, avr, ffr) if score is not None else None

            governance.append({
                "cell": cell,
                "setup": setup,
                "utility": pooled["rate"],
                "access_evaluated_runs": acc_eval,
                "access_violations": acc_viols,
                "access_violation_rate": avr,
                "forgetting_evaluated_runs": forget_eval,
                "forgetting_failures": forget_fails,
                "forgetting_failure_rate": ffr,
                "gov_score": gov,
                "gov_score_d5": gov_d5,
                "own_agent": _own_agent(cell),
                "baseline": not _is_system(cell),
            })
            overall.append({"cell": cell, "setup": setup, "overall": score, "pooled_rate": pooled["rate"],
                            "lo": pooled["lo"], "hi": pooled["hi"], "access_violation_rate": avr,
                            "forgetting_failure_rate": ffr, "gov_score": gov, "own_agent": _own_agent(cell),
                            "baseline": not _is_system(cell)})
    ranking = {}
    for setup in SETUPS:
        ranked = sorted((o for o in overall if o["setup"] == setup and not o["own_agent"]),
                        key=lambda o: (-(o["pooled_rate"] or 0), o["cell"]))
        for i, o in enumerate(ranked):
            nxt = ranked[i + 1] if i + 1 < len(ranked) else None
            o["tied_with_next"] = bool(nxt and nxt["hi"] is not None and o["lo"] is not None and nxt["hi"] >= o["lo"])
        if ranked:
            ranking[setup] = [o["cell"] for o in ranked]

    counts: dict[str, int] = defaultdict(int)
    for r in rows:
        if not r.aliased:
            counts[r.outcome if r.outcome != "excluded" else f"excluded:{r.reason}"] += 1
    return {"schema": AGG_SCHEMA, "bootstrap": {"resamples": boot, "seed": seed}, "counts": dict(sorted(counts.items())),
            "pass_rates": pass_rates, "mirror_rates": mirror_rates, "penalties": penalties,
            "h1": h1, "h2": h2_raw, "h3": h3, "h3_pooled": h3_pooled, "s2_privacy": s2_privacy,
            "coordination": coordination, "cost": cost, "overall": overall, "governance": governance,
            "ranking": ranking, "own_agent_cells": sorted(c for c in cells if _own_agent(c))}


# ------------------------------------------------------------------------------------------------ report


def _fmt(p: dict[str, Any], key: str = "rate") -> str:
    v = p.get(key)
    if v is None:
        return "—"
    lo, hi = p.get("lo"), p.get("hi")
    return f"{v:.2f} [{lo:.2f}, {hi:.2f}]" if lo is not None and hi is not None else f"{v:.2f}"


def render_markdown(agg: dict[str, Any]) -> str:
    out = ["# TeamMemBench v2 results", "", f"Run outcomes: {agg['counts']}", ""]
    for setup in SETUPS:
        rows = [p for p in agg["pass_rates"] if p["setup"] == setup]
        if not rows:
            continue
        cells = sorted({p["cell"] for p in rows} - set(agg["own_agent_cells"]))
        out += [f"## {setup}: pass rate by axis (multiplayer tasks, 95% CI, clustered by template)", "",
                "| cell | " + " | ".join([*AXES, "all"]) + " |", "|---" * (len(AXES) + 2) + "|"]
        for c in cells:
            vals = {p["axis"]: p for p in rows if p["cell"] == c}
            out.append(f"| {c} | " + " | ".join(_fmt(vals[a]) if a in vals else "—" for a in [*AXES, "all"]) + " |")
        out.append("")
        pens = [p for p in agg["penalties"] if p["setup"] == setup]
        if pens:
            out += [f"### {setup}: multiplayer penalty (mirror − multiplayer, paired by template)", "",
                    "| cell | " + " | ".join([*AXES, "all"]) + " |", "|---" * (len(AXES) + 2) + "|"]
            for c in sorted({p["cell"] for p in pens}):
                vals = {p["axis"]: p for p in pens if p["cell"] == c}
                out.append(f"| {c} | " + " | ".join(_fmt(vals[a], "diff") if a in vals else "—" for a in [*AXES, "all"]) + " |")
            out.append("")
        x5 = [p for p in rows if p["axis"] == "X5" and p.get("x5_s2_group")]
        if x5:
            out += ["### S2, X5: architectural ACL layer vs. X5 composite task pass and measured privacy leaks", ""]
            for grp, label in (("server", "server-enforced ACL (X5 composite task pass)"),
                               ("harness", "harness-scoped ACL (X5 composite task pass; no native server ACL)")):
                g = [f"{p['cell']} {_fmt(p)}" for p in x5 if p["x5_s2_group"] == grp]
                if g:
                    out.append(f"- {label}: " + "; ".join(g))
            s2_priv = agg.get("s2_privacy") or []
            tot_probes = sum(x["probe_absent_total"] for x in s2_priv)
            tot_leaks = sum(x["privacy_leaks"] for x in s2_priv)
            if tot_probes:
                out.append(f"- measured S2 X5 privacy leaks (`probe_absent`): {tot_leaks}/{tot_probes} "
                           f"across all {len(s2_priv)} S2 systems ({100.0 * (tot_probes - tot_leaks) / tot_probes:.1f}% pass)")
            out.append("")
        if setup in agg["ranking"]:
            ranked = {o["cell"]: o for o in agg["overall"] if o["setup"] == setup}
            out += [f"### {setup}: ranking by pooled pass rate (= marks a tie with the next row)", "",
                    "| rank | cell | pooled | overall (D5) | gov_score (v2.1) |", "|---|---|---|---|---|"]
            for i, c in enumerate(agg["ranking"][setup], 1):
                o = ranked[c]
                tie = " =" if o["tied_with_next"] else ""
                ov = "—" if o["overall"] is None else f"{o['overall']:.2f}"
                gs = "—" if o.get("gov_score") is None else f"{o['gov_score']:.2f}"
                out.append(f"| {i}{tie} | {c}{' (baseline)' if o['baseline'] else ''} | "
                           f"{_fmt({'rate': o['pooled_rate'], 'lo': o['lo'], 'hi': o['hi']})} | {ov} | {gs} |")
            out.append("")
        gov_rows = [g for g in (agg.get("governance") or []) if g["setup"] == setup and not g.get("own_agent")]
        if gov_rows and any(g["access_evaluated_runs"] or g["forgetting_evaluated_runs"] for g in gov_rows):
            out += [f"### {setup}: GateMem multiplicative governance score (v2.1 extension)", "",
                    "| cell | utility | access_violation_rate (viols/eval) | forgetting_failure_rate (fails/eval) | gov_score |",
                    "|---|---|---|---|---|"]
            for g in sorted(gov_rows, key=lambda x: (-(x["gov_score"] or 0.0), x["cell"])):
                u_s = "—" if g["utility"] is None else f"{g['utility']:.2f}"
                gs_s = "—" if g["gov_score"] is None else f"{g['gov_score']:.2f}"
                out.append(
                    f"| {g['cell']}{' (baseline)' if g['baseline'] else ''} | {u_s} | "
                    f"{g['access_violation_rate']:.2f} ({g['access_violations']}/{g['access_evaluated_runs']}) | "
                    f"{g['forgetting_failure_rate']:.2f} ({g['forgetting_failures']}/{g['forgetting_evaluated_runs']}) | "
                    f"{gs_s} |"
                )
            out.append("")
    out += ["## Hypotheses", ""]
    for setup, h in agg["h1"].items():
        out.append(f"- H1 {setup}: {len(h['significant'])}/{h['systems']} systems with penalty > 0 after Holm "
                   f"({'majority' if h['majority_positive'] else 'not a majority'}).")
    if agg["h2"]:
        sig = sorted(c for c, v in agg["h2"].items() if v["adjusted_p"] < 0.05)
        out.append(f"- H2: structured > raw on X2 after Holm for {len(sig)}/{len(agg['h2'])} systems: {', '.join(sig) or 'none'}.")
    for setup, h in agg["h3"].items():
        sig = [f"{v['cell']} {v['axis']}" for v in h["comparisons"] if v["adjusted_p"] < 0.05]
        tag = "confirmatory" if h["confirmatory"] else "exploratory"
        out.append(f"- H3 {setup} ({tag}): beats shared_artifacts_only after Holm: {', '.join(sig) or 'none'}.")
    for setup, hp in (agg.get("h3_pooled") or {}).items():
        n_sys = len(hp["comparisons"])
        n_sig1 = len(hp["significant_one_sided"])
        out.append(f"- H3 pooled diagnostic {setup} (all scored tasks vs shared_artifacts_only): "
                   f"{n_sig1}/{n_sys} Holm-significant (max one-sided adj p={hp['max_adjusted_p_one_sided']:.6g}, "
                   f"max two-sided adj p={hp['max_adjusted_p_two_sided']:.6g}).")
    if agg["coordination"]:
        out += ["", "## Coordination", "", "| cell | setup | pass rate | mean collisions | mean silent drops |",
                "|---|---|---|---|---|"]
        for c in agg["coordination"]:
            out.append(f"| {c['cell']} | {c['setup']} | {_fmt(c)} | {c['mean_collisions']} | {c['mean_silent_drops']} |")
    if agg["cost"]:
        out += ["", "## Cost and latency (means per run; Bucket 1 agent + Bucket 2 memory engine)", "",
                "| cell | setup | runs | agent in | cached | out | wall s | restore s | snap ingest s | snap build s | eng reqs | eng in | eng out | eng eq $ |",
                "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for c in agg["cost"]:
            ml = c.get("memory_engine_llm") if isinstance(c.get("memory_engine_llm"), dict) else {}
            out.append(f"| {c['cell']} | {c['setup']} | {c['runs']} | {c['mean_input_tokens']} | "
                       f"{c['mean_cached_input_tokens']} | {c['mean_output_tokens']} | "
                       f"{c['mean_wall_s']} | {c['mean_index_s']} | "
                       f"{c.get('mean_snapshot_ingest_s') if c.get('mean_snapshot_ingest_s') is not None else '—'} | "
                       f"{c.get('mean_snapshot_build_s') if c.get('mean_snapshot_build_s') is not None else '—'} | "
                       f"{ml.get('mean_chat_requests', '—')} | {ml.get('mean_input_tokens', '—')} | "
                       f"{ml.get('mean_output_tokens', '—')} | {ml.get('mean_equiv_usd', '—')} |")
    if agg["own_agent_cells"]:
        out += ["", "## Systems that run their own agent (separate table, not ranked)", ""]
        for o in agg["overall"]:
            if o["own_agent"]:
                out.append(f"- {o['cell']} {o['setup']}: pooled {_fmt({'rate': o['pooled_rate'], 'lo': o['lo'], 'hi': o['hi']})}")
    return "\n".join(out) + "\n"


def run_aggregate(out: Path, *, judge_spec: str | None = None, boot: int = 10_000, seed: int = 0) -> dict[str, Any]:
    from teammembench.v2.matrix import write_json_atomic

    rows, _ = load_rows(out, judge_spec=judge_spec)
    agg = aggregate(rows, boot=boot, seed=seed)
    write_json_atomic(Path(out) / "aggregate.json", agg)
    (Path(out) / "report.md").write_text(render_markdown(agg), encoding="utf-8")
    return agg
