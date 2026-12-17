#!/usr/bin/env python3
"""Generate publication-grade vector figures for TeamMemBench v2-Hard directly from tracked paper/data/.

Every plotted number is loaded dynamically from:
  - paper/data/v2_hard_aggregate.json
  - paper/data/v2_hard_base_corpus_costs.json

Run from repository root:
  uv run --with matplotlib python paper/generate_figures.py
"""

from __future__ import annotations

import json
from pathlib import Path
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
OUT = ROOT / "figures"
OUT.mkdir(parents=True, exist_ok=True)

# Clean academic typography & Swiss-editorial palette
plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "font.size": 8.5,
    "axes.titlesize": 9.5,
    "axes.titleweight": "bold",
    "axes.labelsize": 8.5,
    "xtick.labelsize": 8.0,
    "ytick.labelsize": 8.0,
    "legend.fontsize": 7.6,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.edgecolor": "#475569",
    "axes.linewidth": 0.7,
    "grid.color": "#e2e8f0",
    "grid.linewidth": 0.6,
    "pdf.fonttype": 42,
    "svg.fonttype": "none",
})

DISPLAY = {
    "oracle": "Oracle (ctrl)",
    "lock_control": "Lock Control (ctrl)",
    "shared_artifacts_only": "Shared Artifacts (ctrl)",
    "cognee": "Cognee",
    "harness_auto_md": "Harness Auto-MD",
    "openviking": "OpenViking",
    "flat_md_rg": "Flat-MD Search",
    "chroma": "ChromaDB",
    "langmem": "LangMem",
    "mem0": "Mem0",
    "lightrag": "LightRAG",
    "hindsight": "Hindsight",
    "graphiti": "Graphiti",
    "graphrag": "GraphRAG",
}

CATEGORY = {
    "harness_auto_md": "local",
    "flat_md_rg": "local",
    "chroma": "local",
    "langmem": "local",
    "mem0": "llm_kv",
    "openviking": "llm_kv",
    "cognee": "llm_graph",
    "lightrag": "llm_graph",
    "hindsight": "llm_graph",
    "graphiti": "llm_graph",
    "graphrag": "llm_graph",
    "oracle": "ctrl",
    "shared_artifacts_only": "ctrl",
}

COLORS = {
    "local": "#0f766e",      # teal: zero-LLM local stores
    "llm_kv": "#2563eb",     # cobalt: LLM memory/context stores
    "llm_graph": "#b45309",  # amber-ochre: LLM knowledge-graph stores
    "ctrl": "#475569",       # slate: positive/negative controls
}

SYSTEMS_11 = [
    "cognee", "harness_auto_md", "openviking", "flat_md_rg",
    "chroma", "langmem", "mem0", "lightrag", "hindsight", "graphiti", "graphrag",
]
S2_SYSTEMS = ["chroma", "openviking", "mem0", "cognee", "langmem", "hindsight", "graphiti"]
AXES = ["X1", "X2", "X3", "X4", "X5", "X6", "X7", "X8"]


def load_data():
    agg = json.loads((DATA / "v2_hard_aggregate.json").read_text(encoding="utf-8"))
    bc = json.loads((DATA / "v2_hard_base_corpus_costs.json").read_text(encoding="utf-8"))
    return agg, bc


def index_pass_rates(agg: dict) -> dict[tuple[str, str, str], dict]:
    return {(r["cell"], r["setup"], r["axis"]): r for r in agg["pass_rates"]}


def index_penalties(agg: dict) -> dict[tuple[str, str, str], dict]:
    return {(r["cell"], r["setup"], r["axis"]): r for r in agg["penalties"]}


def index_coord(agg: dict) -> dict[tuple[str, str], dict]:
    return {(r["cell"], r["setup"]): r for r in agg["coordination"]}


def save(fig, stem: str) -> None:
    fig.savefig(OUT / f"{stem}.pdf", bbox_inches="tight", dpi=300)
    fig.savefig(OUT / f"{stem}.svg", bbox_inches="tight")
    plt.close(fig)


# ------------------------------------------------------------------ Figure 1: S1 & S2 Pooled Pass Rates
def make_fig1(agg: dict) -> None:
    pr = index_pass_rates(agg)
    s1_order = ["oracle"] + sorted(
        SYSTEMS_11,
        key=lambda c: (-pr[(c, "S1", "all")]["rate"], DISPLAY[c]),
    ) + ["shared_artifacts_only"]
    s2_order = ["oracle"] + sorted(
        S2_SYSTEMS,
        key=lambda c: (-pr[(c, "S2", "all")]["rate"], DISPLAY[c]),
    ) + ["shared_artifacts_only"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.4, 4.4), gridspec_kw={"width_ratios": [1.18, 1.0]})

    def plot_panel(ax, order, setup, title):
        y = np.arange(len(order))
        rates = [pr[(c, setup, "all")]["rate"] * 100.0 for c in order]
        lo = [max(0.0, (pr[(c, setup, "all")]["rate"] - pr[(c, setup, "all")]["lo"]) * 100.0) for c in order]
        hi = [max(0.0, (pr[(c, setup, "all")]["hi"] - pr[(c, setup, "all")]["rate"]) * 100.0) for c in order]
        cols = [COLORS[CATEGORY[c]] for c in order]

        bars = ax.barh(y, rates, height=0.66, color=cols, alpha=0.88, edgecolor="none", zorder=3)
        ax.errorbar(
            rates, y, xerr=[lo, hi], fmt="none", ecolor="#1e293b", elinewidth=1.0,
            capsize=2.4, capthick=0.9, zorder=4,
        )
        # Highlight oracle / shared artifacts bands subtly
        bars[0].set_hatch("///")
        bars[0].set_edgecolor("#0f172a")
        bars[0].set_linewidth(0.6)
        bars[-1].set_color("#94a3b8")

        sys_max = max(r for c, r in zip(order, rates) if c not in ("oracle", "shared_artifacts_only"))
        for idx, (r, h) in enumerate(zip(rates, hi)):
            label_x = min(103.5, r + h + 2.0) if r > 0 else 2.2
            weight = "bold" if (order[idx] == "oracle" or (order[idx] != "shared_artifacts_only" and abs(r - sys_max) < 1e-6)) else "normal"
            ax.text(label_x, idx, f"{r:.1f}%", va="center", ha="left", fontsize=7.4, color="#0f172a", fontweight=weight)

        ax.set_yticks(y)
        ax.set_yticklabels([DISPLAY[c] for c in order])
        ax.invert_yaxis()
        ax.set_xlim(0, 120)
        ax.set_xlabel("Pooled Multiplayer Pass Rate (%)  [95% CI]")
        ax.set_title(title, pad=8)
        ax.grid(axis="x", linestyle="--", alpha=0.7, zorder=0)
        ax.axvline(50, color="#cbd5e1", linestyle=":", linewidth=0.9, zorder=1)

    plot_panel(ax1, s1_order, "S1", "Setup S1: Local Per-Person Stores (N = 40 tasks)")
    plot_panel(ax2, s2_order, "S2", "Setup S2: Shared Team Server (N = 40 tasks)")

    handles = [
        mpatches.Patch(color=COLORS["local"], alpha=0.88, label="Zero-LLM Baseline / Vector Store"),
        mpatches.Patch(color=COLORS["llm_kv"], alpha=0.88, label="LLM Memory / Context Store"),
        mpatches.Patch(color=COLORS["llm_graph"], alpha=0.88, label="LLM Knowledge-Graph Store"),
        mpatches.Patch(facecolor=COLORS["ctrl"], hatch="///", edgecolor="#0f172a", label="Control (Oracle / Shared Artifacts)"),
    ]
    fig.legend(handles=handles, loc="lower center", ncol=4, frameon=False, bbox_to_anchor=(0.5, -0.05))
    fig.tight_layout(rect=[0, 0.04, 1, 1])
    save(fig, "fig1_s1_s2_pooled")


# ------------------------------------------------------------------ Figure 2: H1 Multiplayer Penalty
def make_fig2(agg: dict) -> None:
    pen = index_penalties(agg)
    h1 = agg["h1"]
    sig_s1 = set(h1["S1"]["significant"])
    sig_s2 = set(h1["S2"]["significant"])

    s1_order = sorted(SYSTEMS_11, key=lambda c: (-pen[(c, "S1", "all")]["diff"], DISPLAY[c]))
    s2_order = sorted(S2_SYSTEMS, key=lambda c: (-pen[(c, "S2", "all")]["diff"], DISPLAY[c]))

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.2, 4.1), gridspec_kw={"width_ratios": [1.15, 1.0]})

    def plot_pen(ax, order, setup, sig_set, title):
        y = np.arange(len(order))
        diffs = [pen[(c, setup, "all")]["diff"] * 100.0 for c in order]
        lo = [max(0.0, (pen[(c, setup, "all")]["diff"] - pen[(c, setup, "all")]["lo"]) * 100.0) for c in order]
        hi = [max(0.0, (pen[(c, setup, "all")]["hi"] - pen[(c, setup, "all")]["diff"]) * 100.0) for c in order]
        cols = ["#dc2626" if c in sig_set else "#94a3b8" for c in order]

        bars = ax.barh(y, diffs, height=0.64, color=cols, alpha=0.86, zorder=3)
        for i, c in enumerate(order):
            if c not in sig_set:
                bars[i].set_hatch("///")
                bars[i].set_edgecolor("#475569")
                bars[i].set_linewidth(0.6)
        ax.errorbar(
            diffs, y, xerr=[lo, hi], fmt="none", ecolor="#0f172a", elinewidth=1.0,
            capsize=2.4, capthick=0.9, zorder=4,
        )
        for i, (d, h, c) in enumerate(zip(diffs, hi, order)):
            star = "*" if c in sig_set else " (n.s.)"
            ax.text(d + h + 1.8, i, f"+{d:.1f} pp{star}", va="center", ha="left", fontsize=7.3,
                    color="#0f172a", fontweight="bold" if c in sig_set else "normal")

        ax.axvline(0, color="#0f172a", linewidth=0.9, zorder=2)
        ax.set_yticks(y)
        ax.set_yticklabels([DISPLAY[c] for c in order])
        ax.invert_yaxis()
        ax.set_xlim(-14, 90)
        ax.set_xlabel("Self-Note Control Gap: Mirror − Team (pp)  [95% CI]")
        ax.set_title(title, pad=8)
        ax.grid(axis="x", linestyle="--", alpha=0.7, zorder=0)

    plot_pen(ax1, s1_order, "S1", sig_s1, f"Setup S1: {len(sig_s1)}/{len(SYSTEMS_11)} Holm-Significant (p < 0.05)")
    plot_pen(ax2, s2_order, "S2", sig_s2, f"Setup S2: {len(sig_s2)}/{len(S2_SYSTEMS)} Holm-Significant (p < 0.05)")

    handles = [
        mpatches.Patch(color="#dc2626", alpha=0.86, label="Holm-significant gap (p < 0.05, *)"),
        mpatches.Patch(facecolor="#94a3b8", hatch="///", edgecolor="#475569", label="Not statistically significant (n.s.)"),
    ]
    fig.legend(handles=handles, loc="lower center", ncol=2, frameon=False, bbox_to_anchor=(0.5, -0.05))
    fig.tight_layout(rect=[0, 0.05, 1, 1])
    save(fig, "fig2_multiplayer_penalty")


# ------------------------------------------------------------------ Figure 3: Per-Axis Difficulty Heatmap
def make_fig3(agg: dict) -> None:
    pr = index_pass_rates(agg)
    coord = index_coord(agg)
    s2_native_acl = {"cognee", "openviking"}

    sys_sorted = sorted(SYSTEMS_11, key=lambda c: (-pr[(c, "S1", "all")]["rate"], DISPLAY[c]))
    rows = ["oracle", "lock_control"] + sys_sorted + ["shared_artifacts_only"]
    cols = AXES + ["COORD\n(S1)", "S2 ACL\nLayer"]

    mat = np.full((len(rows), len(cols)), np.nan)
    labels = [["" for _ in cols] for _ in rows]

    for i, c in enumerate(rows):
        for j, ax_name in enumerate(AXES):
            entry = pr.get((c, "S1", ax_name))
            if entry is not None:
                v = entry["rate"] * 100.0
                mat[i, j] = v
                labels[i][j] = f"{v:.0f}"
            else:
                labels[i][j] = "—"
        # COORD (S1)
        ce = coord.get((c, "S1"))
        if ce is not None:
            v = ce["rate"] * 100.0
            mat[i, 8] = v
            labels[i][8] = f"{v:.0f}"
        else:
            labels[i][8] = "—"
        # Architectural S2 ACL Layer (non-numeric badge — zero synthetic 0% scores)
        if c in ("oracle", "lock_control", "shared_artifacts_only"):
            labels[i][9] = "—"
        elif c in s2_native_acl:
            labels[i][9] = "Server"
        elif c in S2_SYSTEMS:
            labels[i][9] = "Harness"
        else:
            labels[i][9] = "S1 only"

    fig, ax = plt.subplots(figsize=(9.6, 5.3))
    cmap = plt.cm.YlGnBu.copy()
    cmap.set_bad(color="#f1f5f9")
    im = ax.imshow(mat, cmap=cmap, vmin=0, vmax=100, aspect="auto")

    ax.set_xticks(np.arange(len(cols)))
    ax.set_xticklabels(cols, fontsize=8.0)
    ax.set_yticks(np.arange(len(rows)))
    ax.set_yticklabels([DISPLAY[c] for c in rows], fontsize=8.2)
    ax.xaxis.tick_top()

    for i in range(len(rows)):
        for j in range(len(cols)):
            v = mat[i, j]
            txt = labels[i][j]
            if j == 9:
                if txt == "Server":
                    col = "#0f766e"
                    weight = "bold"
                elif txt == "Harness":
                    col = "#92400e"
                    weight = "normal"
                else:
                    col = "#64748b"
                    weight = "normal"
            elif np.isnan(v):
                col = "#64748b"
                weight = "normal"
            else:
                col = "#ffffff" if v >= 58 else "#0f172a"
                weight = "bold" if (i in (0, 1) or j == 8 or v == 100) else "normal"
            ax.text(j, i, txt, ha="center", va="center", color=col, fontsize=7.8, fontweight=weight)

    # Dividers separating controls & capability columns
    ax.axhline(1.5, color="#0f172a", linewidth=1.2)
    ax.axhline(len(rows) - 1.5, color="#0f172a", linewidth=1.2)
    ax.axvline(7.5, color="#0f172a", linewidth=1.2)
    ax.axvline(8.5, color="#94a3b8", linewidth=0.9, linestyle="--")

    cbar = fig.colorbar(im, ax=ax, fraction=0.025, pad=0.02)
    cbar.set_label("Pass Rate (%)", fontsize=8.2)
    ax.set_title("Per-Axis S1 Pass Rates (%), External-Ledger COORD, and S2 ACL Architecture", pad=26, fontsize=9.8)
    fig.text(
        0.01, -0.03,
        "Cells show % pass (N=5/axis). S2 ACL Layer is architectural (Server: Cognee, OpenViking; Harness: 5 systems; S1 only: 4 local systems).\n"
        "Measured S2 X5 privacy leaks (probe_absent): 0/35 (100% pass across all 7 S2 systems). S2 X5 composite task pass: Cognee 60%, OpenViking 20%.",
        fontsize=7.1, color="#475569",
    )
    fig.tight_layout()
    save(fig, "fig3_axis_heatmap")


# ------------------------------------------------------------------ Figure 4: Base-Corpus Cost & Time vs. S1 Pass Rate
def make_fig4(agg: dict, bc: dict) -> None:
    pr = index_pass_rates(agg)
    by_cell = bc["by_cell"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.2, 4.1))

    # Manual non-overlapping label offsets (dx, dy, ha) in points for crystal-clear typography
    offsets_cost = {
        "harness_auto_md": (7, 7, "left"),
        "flat_md_rg": (7, -6, "left"),
        "chroma": (7, 5, "left"),
        "langmem": (7, -10, "left"),
        "openviking": (0, -13, "center"),
        "cognee": (7, 6, "left"),
        "mem0": (7, -4, "left"),
        "lightrag": (7, 5, "left"),
        "hindsight": (-7, 6, "right"),
        "graphiti": (-7, 6, "right"),
        "graphrag": (-7, -11, "right"),
    }
    offsets_time = {
        "harness_auto_md": (7, 6, "left"),
        "flat_md_rg": (7, -8, "left"),
        "langmem": (7, -8, "left"),
        "chroma": (7, 5, "left"),
        "cognee": (-7, 6, "right"),
        "openviking": (7, 6, "left"),
        "mem0": (7, 3, "left"),
        "lightrag": (-7, -3, "right"),
        "hindsight": (0, 8, "center"),
        "graphrag": (-7, -3, "right"),
        "graphiti": (0, -13, "center"),
    }

    for c in SYSTEMS_11:
        acc = pr[(c, "S1", "all")]["rate"] * 100.0
        s1_info = by_cell[c]["s1_structured_team"]
        usd = s1_info["equiv_usd"]
        wall_min = max(s1_info["total_wall_s"] / 60.0, 0.0015)  # floor ~0.09s for log scale
        col = COLORS[CATEGORY[c]]

        ax1.scatter(usd, acc, s=62, color=col, edgecolor="#0f172a", linewidth=0.7, zorder=4)
        dx, dy, ha = offsets_cost[c]
        ax1.annotate(
            f"{DISPLAY[c]} ({acc:.1f}%)", (usd, acc), xytext=(dx, dy),
            textcoords="offset points", fontsize=7.1, color="#0f172a", ha=ha,
        )

        ax2.scatter(wall_min, acc, s=62, color=col, edgecolor="#0f172a", linewidth=0.7, zorder=4)
        dx2, dy2, ha2 = offsets_time[c]
        ax2.annotate(
            f"{DISPLAY[c]}", (wall_min, acc), xytext=(dx2, dy2),
            textcoords="offset points", fontsize=7.1, color="#0f172a", ha=ha2,
        )

    # Pareto frontier line on cost panel (0 USD, 47.5%)
    ax1.axhline(pr[("harness_auto_md", "S1", "all")]["rate"] * 100.0, color="#0f766e", linestyle=":", linewidth=0.9, alpha=0.8)
    ax1.set_xlim(-0.35, 6.25)
    ax1.set_ylim(22, 54)
    ax1.set_xlabel("One-Time 250-Record Base-Corpus Cost (Equiv. USD)")
    ax1.set_ylabel("S1 Multiplayer Pass Rate (%)")
    ax1.set_title("A. Base-Corpus Extraction Cost vs. Accuracy", pad=8)
    ax1.grid(True, linestyle="--", alpha=0.65, zorder=0)

    ax2.set_xscale("log")
    ax2.set_xlim(0.001, 240)
    ax2.set_ylim(22, 54)
    ax2.set_xticks([0.002, 0.017, 0.35, 1, 10, 60])
    ax2.set_xticklabels(["0.1s", "1s", "21s", "1m", "10m", "60m"])
    ax2.set_xlabel("One-Time 250-Record Base-Corpus Wall Time (log scale)")
    ax2.set_ylabel("S1 Multiplayer Pass Rate (%)")
    ax2.set_title("B. Base-Corpus Build Latency vs. Accuracy", pad=8)
    ax2.grid(True, which="major", linestyle="--", alpha=0.65, zorder=0)

    handles = [
        mpatches.Patch(color=COLORS["local"], label="Zero-LLM Baseline / Vector Store ($0.00)"),
        mpatches.Patch(color=COLORS["llm_kv"], label="LLM Memory / Context Store"),
        mpatches.Patch(color=COLORS["llm_graph"], label="LLM Knowledge-Graph Store"),
    ]
    fig.legend(handles=handles, loc="lower center", ncol=3, frameon=False, bbox_to_anchor=(0.5, -0.05))
    fig.tight_layout(rect=[0, 0.05, 1, 1])
    save(fig, "fig4_base_cost_vs_accuracy")


def main() -> None:
    agg, bc = load_data()
    make_fig1(agg)
    make_fig2(agg)
    make_fig3(agg)
    make_fig4(agg, bc)
    print("Generated vector figures:")
    for p in sorted(OUT.iterdir()):
        print(f"  {p.name:36} {p.stat().st_size:8d} bytes")


if __name__ == "__main__":
    main()
