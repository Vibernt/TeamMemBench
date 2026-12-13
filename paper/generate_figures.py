#!/usr/bin/env python3
"""Generate publication-grade vector figures for TeamMemBench v2 from aggregate.json."""

from __future__ import annotations

import json
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
from matplotlib.colors import LinearSegmentedColormap

ROOT = Path(__file__).resolve().parent
DATA_PATH = ROOT / "data" / "v2_mini_aggregate.json"
FIG_DIR = ROOT / "figures"
FIG_DIR.mkdir(parents=True, exist_ok=True)

# Restrained, colorblind-safe Swiss-editorial palette
COBALT = "#1E40AF"
COBALT_LIGHT = "#DBEAFE"
TEAL = "#0F766E"
TEAL_LIGHT = "#CCFBF1"
SLATE_DARK = "#0F172A"
SLATE = "#334155"
SLATE_MID = "#64748B"
SLATE_LIGHT = "#E2E8F0"
BG_PANEL = "#F8FAFC"
CRIMSON = "#B91C1C"
CRIMSON_LIGHT = "#FEE2E2"
AMBER = "#B45309"
AMBER_LIGHT = "#FEF3C7"

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.sans-serif": ["Helvetica Neue", "Helvetica", "Arial", "DejaVu Sans"],
    "font.size": 8.5,
    "axes.titlesize": 9.5,
    "axes.titleweight": "bold",
    "axes.labelsize": 8.5,
    "xtick.labelsize": 8.0,
    "ytick.labelsize": 8.0,
    "legend.fontsize": 7.5,
    "axes.edgecolor": "#CBD5E1",
    "axes.linewidth": 0.8,
    "pdf.fonttype": 42,
    "ps.fonttype": 42,
})

DISPLAY = {
    "lightrag": "LightRAG",
    "cognee": "Cognee",
    "harness_auto_md": "Harness Auto-MD",
    "openviking": "OpenViking",
    "chroma": "ChromaDB",
    "flat_md_rg": "Flat-MD Search",
    "mem0": "Mem0",
    "hindsight": "Hindsight",
    "langmem": "LangMem",
    "graphrag": "GraphRAG",
    "graphiti": "Graphiti",
    "oracle": "Oracle (ctrl)",
    "shared_artifacts_only": "Shared Artifacts",
    "no_memory": "No Memory",
    "lock_control": "Lock Control",
}

SERVER_ACL = {"cognee", "openviking"}
ZERO_ENGINE_COST = {"harness_auto_md", "flat_md_rg", "chroma"}


def load_agg() -> dict:
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))


def save_both(fig: plt.Figure, stem: str) -> None:
    pdf_path = FIG_DIR / f"{stem}.pdf"
    svg_path = FIG_DIR / f"{stem}.svg"
    fig.savefig(pdf_path, format="pdf", bbox_inches="tight", pad_inches=0.06)
    fig.savefig(svg_path, format="svg", bbox_inches="tight", pad_inches=0.06)
    plt.close(fig)
    print(f"wrote {pdf_path.name} + {svg_path.name}")


# ---------------------------------------------------------------------------
# Figure 1: TeamMemBench v2 Architecture & Experimental Protocol
# ---------------------------------------------------------------------------
def make_fig1() -> None:
    fig, ax = plt.subplots(figsize=(7.6, 4.25))
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 62)
    ax.axis("off")

    def box(x, y, w, h, title, body, fc=BG_PANEL, ec=SLATE_MID, title_color=SLATE_DARK, lw=0.9):
        p = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.3,rounding_size=0.9",
                           facecolor=fc, edgecolor=ec, linewidth=lw)
        ax.add_patch(p)
        ax.text(x + 1.0, y + h - 1.5, title, fontsize=7.0, fontweight="bold",
                color=title_color, va="top", ha="left")
        ax.text(x + 1.0, y + h - 4.5, body, fontsize=6.3, color=SLATE,
                va="top", ha="left", linespacing=1.32)

    def arrow(x1, y1, x2, y2):
        ax.add_patch(FancyArrowPatch((x1, y1), (x2, y2),
                                     arrowstyle="-|>,head_length=4.2,head_width=2.4",
                                     color=SLATE_MID, linewidth=0.95, mutation_scale=1.0))

    # Header bar (clean two-line separation)
    ax.text(0.5, 61.2, "TeamMemBench v2 Evaluation Pipeline", fontsize=9.8,
            fontweight="bold", color=SLATE_DARK, va="top", ha="left")
    ax.text(0.5, 57.6, "1,762 runs  |  1,962 agent sessions  |  11 real upstream systems + 4 calibration controls  |  plan hash 6c6a8889",
            fontsize=7.1, color=SLATE_MID, va="top", ha="left")

    # Column 1: Corpus & Setups
    box(0.5, 29.0, 22.8, 25.0,
        "1. Corpus & Paired Design",
        "5 enterprise tracks:\n"
        "  Coding, QA/Release, Docs,\n"
        "  Knowledge Work, Planning\n"
        "8 scored axes (X1-X8)\n"
        "  + separate COORD table\n"
        "Paired single-user mirrors\n"
        "  -> Multiplayer Penalty",
        fc=COBALT_LIGHT, ec=COBALT, title_color=COBALT, lw=1.05)

    box(0.5, 1.5, 22.8, 24.5,
        "2. Deployment Setups",
        "S1  Local per-person store\n"
        "    (11 systems, 36 tasks)\n"
        "S2  Shared team server\n"
        "    (7 systems, 38 tasks)\n"
        "    Server vs. harness ACL\n"
        "S3  Shared docs + local mem\n"
        "    (11 systems, 38 tasks)",
        fc=BG_PANEL, ec=SLATE_MID)

    # Column 2: Shared Engine & Isolation
    box(26.8, 29.0, 24.5, 25.0,
        "3. Shared Engine & Parity",
        "Identical envelopes & prompts\n"
        "  (+ raw-metadata X2 split)\n"
        "Agent: claude-sonnet-5-5\n"
        "Extractor: claude-haiku-5-5\n"
        "Embedder: MiniLM-L6-v2\n"
        "Scoped /s/<id>/v1 routing\n"
        "  (zero cross-thread bleed)",
        fc=BG_PANEL, ec=SLATE_MID)

    box(26.8, 1.5, 24.5, 24.5,
        "4. Real Upstream Adapters",
        "Pinned upstream packages\n"
        "  (zero stdlib stand-ins)\n"
        "Ingest once -> snapshot copy\n"
        "  -> clean restore per run\n"
        "Confinement: sandbox-exec\n"
        "  (8/8 isolation probes pass)\n"
        "Controls: Oracle, Lock, Floor",
        fc=TEAL_LIGHT, ec=TEAL, title_color=TEAL, lw=1.05)

    # Column 3: Execution & Telemetry
    box(54.8, 29.0, 22.0, 25.0,
        "5. Execution & Grading",
        "Deterministic checks:\n"
        "  pytest/exit codes, diffs,\n"
        "  doc/file regex, recall\n"
        "  probes, store exports,\n"
        "  coord slot invariants\n"
        "Cross-vendor prose judge:\n"
        "  gemini-4-hydrogen-med",
        fc=BG_PANEL, ec=SLATE_MID)

    box(54.8, 1.5, 22.0, 24.5,
        "6. Telemetry (3 Buckets)",
        "Bucket 1: Agent tokens\n"
        "  (56.4M in, 3.9M out)\n"
        "Bucket 2: Memory engine\n"
        "  (35.3k chat, 78.7k emb)\n"
        "Bucket 3: End-to-end wall\n"
        "  (ingest + build + session)\n"
        "0 harness / 0 system errors",
        fc=AMBER_LIGHT, ec=AMBER, title_color=AMBER, lw=1.0)

    # Column 4: Outputs
    box(80.3, 4.0, 19.2, 47.0,
        "7. Primary Outputs",
        "Per-axis pass rates\n"
        "  (95% cluster CIs)\n\n"
        "Multiplayer Penalty\n"
        "  (paired bootstrap\n"
        "   + Holm correction)\n\n"
        "S2 Server vs. Harness\n"
        "  ACL separation\n\n"
        "Coordination Table\n"
        "  (collisions, drops)\n\n"
        "Cost-Latency Pareto\n"
        "  (3-bucket spend)",
        fc="#F1F5F9", ec=SLATE_DARK, title_color=SLATE_DARK, lw=1.05)

    # Arrows connecting stages
    arrow(23.5, 41.5, 26.6, 41.5)
    arrow(23.5, 13.7, 26.6, 13.7)
    arrow(39.0, 28.8, 39.0, 26.2)
    arrow(51.5, 41.5, 54.6, 41.5)
    arrow(51.5, 13.7, 54.6, 13.7)
    arrow(77.0, 39.0, 80.1, 34.0)
    arrow(77.0, 16.5, 80.1, 21.5)

    save_both(fig, "fig1_architecture")


# ---------------------------------------------------------------------------
# Figure 2: S1 and S2 Pass-Rate Heatmaps across X1-X8 + Pooled
# ---------------------------------------------------------------------------
def make_fig2(agg: dict) -> None:
    axes_order = ["X1", "X2", "X3", "X4", "X5", "X6", "X7", "X8", "all"]
    axes_labels = ["X1\nRetr.", "X2\nUpd.", "X3\nAuth.", "X4\nDrift",
                   "X5\nScope", "X6\nAttr.", "X7\nHand.", "X8\nErase", "Pooled"]

    pr_lookup = {(r["setup"], r["cell"], r["axis"]): r["rate"] for r in agg["pass_rates"]}

    s1_cells = [
        "lightrag", "cognee", "harness_auto_md", "openviking", "chroma",
        "flat_md_rg", "mem0", "hindsight", "langmem", "graphrag", "graphiti",
        "oracle", "shared_artifacts_only", "no_memory",
    ]
    s2_cells = [
        "cognee", "openviking",
        "chroma", "hindsight", "langmem", "mem0", "graphiti",
        "oracle", "shared_artifacts_only", "no_memory",
    ]

    cmap = LinearSegmentedColormap.from_list(
        "tmb_heat",
        [(0.0, "#FEE2E2"), (0.45, "#FEF3C7"), (0.78, "#DBEAFE"), (1.0, "#1E40AF")],
    )

    fig, (ax1, ax2) = plt.subplots(
        1, 2, figsize=(7.4, 4.3),
        gridspec_kw={"width_ratios": [1.0, 1.0], "wspace": 0.42},
    )

    def draw_heat(ax, setup, cells, title, dividers):
        mat = np.array([[pr_lookup[(setup, c, a)] for a in axes_order] for c in cells])
        ax.imshow(mat, cmap=cmap, vmin=0.0, vmax=1.0, aspect="auto")

        ax.set_xticks(range(len(axes_order)))
        ax.set_xticklabels(axes_labels, fontsize=6.7)
        ax.set_yticks(range(len(cells)))
        ylabels = []
        for c in cells:
            lbl = DISPLAY[c]
            if setup == "S2" and c in SERVER_ACL:
                lbl += " *"
            ylabels.append(lbl)
        ax.set_yticklabels(ylabels, fontsize=7.4)
        ax.set_title(title, fontsize=8.8, pad=7, color=SLATE_DARK)

        # Annotate every cell
        for i in range(len(cells)):
            for j in range(len(axes_order)):
                val = mat[i, j]
                txt_col = "white" if val >= 0.85 else SLATE_DARK
                weight = "bold" if j == len(axes_order) - 1 else "normal"
                ax.text(j, i, f"{val:.2f}", ha="center", va="center",
                        fontsize=6.5, color=txt_col, fontweight=weight)

        # Crisp white gridlines + pooled separator + group dividers
        ax.set_xticks(np.arange(-0.5, len(axes_order), 1), minor=True)
        ax.set_yticks(np.arange(-0.5, len(cells), 1), minor=True)
        ax.grid(which="minor", color="white", linestyle="-", linewidth=0.7)
        ax.tick_params(which="minor", length=0)
        ax.axvline(7.5, color=SLATE_DARK, linewidth=1.3)
        for ydiv, label_txt in dividers:
            ax.axhline(ydiv, color=SLATE_DARK, linewidth=1.1, linestyle="--")
            if label_txt:
                ax.text(8.55, ydiv + 0.05, label_txt, fontsize=6.3, color=SLATE_MID,
                        va="top", ha="left", style="italic")

        for spine in ax.spines.values():
            spine.set_visible(False)

    draw_heat(ax1, "S1", s1_cells, "Setup S1: Local Per-Person (36 tasks)",
              [(10.5, None)])
    draw_heat(ax2, "S2", s2_cells, "Setup S2: Shared Server (38 tasks; * Server ACL)",
              [(1.5, None), (6.5, None)])

    # Compact group callouts under panels
    ax1.text(0.0, -0.16, "Dashed line separates 11 real systems (top) from controls (bottom).",
             transform=ax1.transAxes, fontsize=6.8, color=SLATE_MID)
    ax2.text(0.0, -0.16, "Top: Server ACL (*); Middle: Harness ACL; Bottom: Controls.",
             transform=ax2.transAxes, fontsize=6.8, color=SLATE_MID)

    save_both(fig, "fig2_setup_axis_heatmap")


# ---------------------------------------------------------------------------
# Figure 3: Cost-Accuracy & Latency-Accuracy Pareto Frontier (S1)
# ---------------------------------------------------------------------------
def make_fig3(agg: dict) -> None:
    pr_s1 = {r["cell"]: r["rate"] * 100.0 for r in agg["pass_rates"]
             if r["setup"] == "S1" and r["axis"] == "all"}
    cost_s1 = {r["cell"]: r for r in agg["cost"] if r["setup"] == "S1"}

    systems = [
        "lightrag", "cognee", "harness_auto_md", "openviking", "chroma",
        "flat_md_rg", "mem0", "hindsight", "langmem", "graphrag", "graphiti",
    ]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.4, 3.35), sharey=True,
                                   gridspec_kw={"wspace": 0.14})

    # Panel A: Accuracy vs Memory-Engine Equiv USD (inverted X: lower cost -> right)
    # Use symlog-like linear plot with explicit 0 at right, $0.55 at left so Top-Right = Optimal!
    for s in systems:
        c = cost_s1[s]
        em = c.get("memory_engine_llm")
        usd = em["mean_equiv_usd"] if isinstance(em, dict) else 0.0
        acc = pr_s1[s]
        if s in ZERO_ENGINE_COST:
            col, mk = TEAL, "s"
        elif s in ("lightrag", "cognee", "openviking"):
            col, mk = COBALT, "o"
        elif s in ("graphrag", "graphiti"):
            col, mk = CRIMSON, "D"
        else:
            col, mk = SLATE, "^"
        ax1.scatter(usd, acc, color=col, marker=mk, s=46, zorder=4, edgecolors="white", linewidths=0.6)

    # Pareto frontier (LightRAG 100% @ $0.218 -> Cognee 97.2% @ $0.150 -> Harness Auto-MD 94.4% @ $0.00)
    pareto_pts = sorted([(cost_s1[s]["memory_engine_llm"]["mean_equiv_usd"] if isinstance(cost_s1[s].get("memory_engine_llm"), dict) else 0.0,
                          pr_s1[s]) for s in ("lightrag", "cognee", "harness_auto_md")])
    ax1.plot([p[0] for p in pareto_pts], [p[1] for p in pareto_pts],
             linestyle="--", color=COBALT, linewidth=1.0, alpha=0.65, zorder=2, label="Pareto frontier")

    # Oracle reference line
    ax1.axhline(pr_s1["oracle"], color=SLATE_MID, linestyle=":", linewidth=0.9, zorder=1)
    ax1.text(0.555, pr_s1["oracle"] + 1.3, f"Oracle ({pr_s1['oracle']:.1f}%)",
             fontsize=6.7, color=SLATE_MID, ha="left")

    # Direct non-overlapping labels for Panel A (x inverted: 0.57 left -> -0.05 right; +dx moves LEFT)
    offsets_a = {
        "lightrag": (0.04, 3.6, "center"),
        "cognee": (-0.01, 4.2, "center"),
        "harness_auto_md": (-0.036, 2.2, "right"),
        "openviking": (0.042, -1.0, "right"),
        "chroma": (0.025, -1.6, "right"),
        "flat_md_rg": (0.024, -0.3, "right"),
        "mem0": (0.035, -3.6, "right"),
        "langmem": (0.024, -2.2, "right"),
        "hindsight": (0.035, -1.2, "right"),
        "graphrag": (-0.02, 4.2, "left"),
        "graphiti": (0.03, 2.8, "right"),
    }
    for s in systems:
        em = cost_s1[s].get("memory_engine_llm")
        usd = em["mean_equiv_usd"] if isinstance(em, dict) else 0.0
        acc = pr_s1[s]
        dx, dy, ha = offsets_a[s]
        ax1.annotate(DISPLAY[s], (usd, acc), xytext=(usd + dx, acc + dy),
                     fontsize=6.8, color=SLATE_DARK, ha=ha, va="center",
                     arrowprops={"arrowstyle": "-", "color": "#94A3B8", "lw": 0.55})

    ax1.set_xlim(0.57, -0.05)  # Inverted: lower cost to the right -> Top-Right = Better
    ax1.set_ylim(38, 108)
    ax1.set_xlabel("Memory-Engine Cost per Run (USD, Lower ->)")
    ax1.set_ylabel("S1 Pooled Pass Rate (%)")
    ax1.set_title("A. Accuracy vs. Engine Cost (Bucket 2)", fontsize=8.8, color=SLATE_DARK)
    ax1.grid(True, linestyle=":", color="#E2E8F0", zorder=0)
    ax1.text(0.97, 0.96, "Optimal", transform=ax1.transAxes, fontsize=7.0,
             fontweight="bold", color=TEAL, ha="right", va="top",
             bbox=dict(boxstyle="round,pad=0.2", fc=TEAL_LIGHT, ec=TEAL, lw=0.6))

    # Panel B: Accuracy vs End-to-End Mean Wall Time (inverted X: faster -> right)
    for s in systems:
        wall = cost_s1[s]["mean_wall_s"]
        acc = pr_s1[s]
        if s in ZERO_ENGINE_COST:
            col, mk = TEAL, "s"
        elif s in ("lightrag", "cognee", "openviking"):
            col, mk = COBALT, "o"
        elif s in ("graphrag", "graphiti"):
            col, mk = CRIMSON, "D"
        else:
            col, mk = SLATE, "^"
        ax2.scatter(wall, acc, color=col, marker=mk, s=46, zorder=4, edgecolors="white", linewidths=0.6)

    pareto_b = sorted([(cost_s1[s]["mean_wall_s"], pr_s1[s]) for s in ("lightrag", "cognee", "harness_auto_md")])
    ax2.plot([p[0] for p in pareto_b], [p[1] for p in pareto_b],
             linestyle="--", color=COBALT, linewidth=1.0, alpha=0.65, zorder=2)

    ax2.axhline(pr_s1["oracle"], color=SLATE_MID, linestyle=":", linewidth=0.9, zorder=1)
    ax2.text(355, pr_s1["oracle"] + 1.3, "Oracle", fontsize=6.7, color=SLATE_MID, ha="left")

    # Inverted X: 365 left -> -25 right (+dx moves LEFT)
    offsets_b = {
        "lightrag": (10, 4.0, "center"),
        "cognee": (10, 4.4, "center"),
        "harness_auto_md": (-8, 3.8, "center"),
        "openviking": (10, 3.6, "center"),
        "chroma": (28, -2.5, "right"),
        "flat_md_rg": (0, -4.4, "center"),
        "mem0": (12, 3.6, "center"),
        "hindsight": (18, -3.8, "center"),
        "langmem": (16, -4.4, "right"),
        "graphrag": (-14, 4.0, "left"),
        "graphiti": (-16, 4.2, "left"),
    }
    for s in systems:
        wall = cost_s1[s]["mean_wall_s"]
        acc = pr_s1[s]
        dx, dy, ha = offsets_b[s]
        ax2.annotate(DISPLAY[s], (wall, acc), xytext=(wall + dx, acc + dy),
                     fontsize=6.8, color=SLATE_DARK, ha=ha, va="center",
                     arrowprops={"arrowstyle": "-", "color": "#94A3B8", "lw": 0.55})

    ax2.set_xlim(365, -25)  # Inverted: faster to the right -> Top-Right = Better
    ax2.set_xlabel("Mean End-to-End Wall Time per Run (s, Faster ->)")
    ax2.set_title("B. Accuracy vs. End-to-End Latency", fontsize=8.8, color=SLATE_DARK)
    ax2.grid(True, linestyle=":", color="#E2E8F0", zorder=0)
    ax2.text(0.97, 0.96, "Optimal", transform=ax2.transAxes, fontsize=7.0,
             fontweight="bold", color=TEAL, ha="right", va="top",
             bbox=dict(boxstyle="round,pad=0.2", fc=TEAL_LIGHT, ec=TEAL, lw=0.6))

    # Shared compact legend cleanly below axis labels
    from matplotlib.lines import Line2D
    handles = [
        Line2D([0], [0], marker="s", color="w", markerfacecolor=TEAL, markersize=6, label="Zero-LLM local ($0 engine)"),
        Line2D([0], [0], marker="o", color="w", markerfacecolor=COBALT, markersize=6, label="High-accuracy LLM/graph"),
        Line2D([0], [0], marker="^", color="w", markerfacecolor=SLATE, markersize=6, label="Mid-tier LLM memory"),
        Line2D([0], [0], marker="D", color="w", markerfacecolor=CRIMSON, markersize=6, label="Inverted-cost graph extractor"),
    ]
    fig.legend(handles=handles, loc="lower center", ncol=4, frameon=False,
               bbox_to_anchor=(0.5, -0.14), handletextpad=0.3, columnspacing=1.0)

    save_both(fig, "fig3_pareto_cost_latency")


# ---------------------------------------------------------------------------
# Figure 4: Multiplayer Penalty Forest Plot (S1 & S2) + Coordination Summary
# ---------------------------------------------------------------------------
def make_fig4(agg: dict) -> None:
    pen_s1 = {r["cell"]: r for r in agg["penalties"] if r["setup"] == "S1" and r["axis"] == "all"}
    pen_s2 = {r["cell"]: r for r in agg["penalties"] if r["setup"] == "S2" and r["axis"] == "all"}
    h1_s1_sig = set(agg["h1"]["S1"]["significant"])

    order_s1 = sorted(
        [c for c in pen_s1 if c != "shared_artifacts_only"],
        key=lambda c: pen_s1[c]["diff"],
        reverse=True,
    )
    order_s2 = sorted(
        [c for c in pen_s2 if c != "shared_artifacts_only"],
        key=lambda c: pen_s2[c]["diff"],
        reverse=True,
    )

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.4, 3.25),
                                   gridspec_kw={"width_ratios": [1.15, 1.0], "wspace": 0.42})

    def draw_forest(ax, order, pen_map, title, sig_set):
        y = np.arange(len(order))
        ax.axvline(0.0, color=SLATE_MID, linestyle="--", linewidth=0.9, zorder=1)
        for idx, c in enumerate(order):
            d = pen_map[c]["diff"] * 100.0
            lo = pen_map[c]["lo"] * 100.0
            hi = pen_map[c]["hi"] * 100.0
            is_sig = c in sig_set
            col = CRIMSON if is_sig else (AMBER if lo > 0 else COBALT)
            mk = "D" if is_sig else "o"
            ax.plot([lo, hi], [idx, idx], color=col, linewidth=1.6, zorder=2)
            ax.scatter([d], [idx], color=col, marker=mk, s=34, zorder=3)
            suffix = " *" if is_sig else ""
            ax.text(hi + 1.5, idx, f"{d:+.0f} pp{suffix}", va="center", ha="left",
                    fontsize=7.0, color=col if is_sig else SLATE_DARK,
                    fontweight="bold" if is_sig else "normal")
        ax.set_yticks(y)
        ax.set_yticklabels([DISPLAY[c] for c in order], fontsize=7.6)
        ax.invert_yaxis()
        ax.set_xlim(-22, 48)
        ax.set_xlabel("Multiplayer Penalty: Mirror - Team (pp)")
        ax.set_title(title, fontsize=8.8, color=SLATE_DARK)
        ax.grid(True, axis="x", linestyle=":", color="#E2E8F0", zorder=0)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)

    draw_forest(ax1, order_s1, pen_s1, "A. S1 Multiplayer Penalty (95% CI)", h1_s1_sig)
    draw_forest(ax2, order_s2, pen_s2, "B. S2 Multiplayer Penalty (95% CI)", set())

    ax1.text(0.0, -0.22, "* Holm-significant in S1 (p = 0.0055) and S3 (p = 0.0176).",
             transform=ax1.transAxes, fontsize=6.8, color=CRIMSON)
    ax2.text(0.0, -0.22, "Amber = 95% CI > 0 unadjusted (Holm p_adj = 0.105).",
             transform=ax2.transAxes, fontsize=6.8, color=AMBER)

    save_both(fig, "fig4_multiplayer_penalty")


def main() -> None:
    agg = load_agg()
    make_fig1()
    make_fig2(agg)
    make_fig3(agg)
    make_fig4(agg)
    print("All 4 vector figures generated from", DATA_PATH)


if __name__ == "__main__":
    main()
