#!/usr/bin/env python3
"""Generate publication-grade vector figures for the TeamMemBench paper, README, and docs site.

All data comes strictly from the 12 cryptographically verified vendor-neutral arms on
TeamMemBench-S (60 tasks x 12 systems = 720 evaluated tasks; corpus_sha256=9d5881e7...,
grader_sha256=9d763781...).
"""

from __future__ import annotations

from pathlib import Path
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as patches
from matplotlib.patches import FancyBboxPatch
import numpy as np

OUT_PAPER = Path("/Users/vid/vibernt/TeamMemBench/paper/figures")
OUT_DOCS = Path("/Users/vid/vibernt/TeamMemBench/docs/assets/figures")
OUT_PAPER.mkdir(parents=True, exist_ok=True)
OUT_DOCS.mkdir(parents=True, exist_ok=True)

# Global Swiss-editorial typography and styling
plt.rcParams.update(
    {
        "font.family": "sans-serif",
        "font.sans-serif": ["DejaVu Sans", "Arial", "Helvetica"],
        "font.size": 8.8,
        "axes.titlesize": 9.8,
        "axes.titleweight": "bold",
        "axes.labelsize": 8.8,
        "axes.edgecolor": "#CBD5E1",
        "axes.linewidth": 0.8,
        "xtick.labelsize": 8.3,
        "ytick.labelsize": 8.3,
        "xtick.color": "#334155",
        "ytick.color": "#1E293B",
        "text.color": "#0F172A",
        "legend.fontsize": 7.8,
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
        "svg.fonttype": "none",
    }
)

# Verified 12-arm neutral TeamMemBench-S results (sorted by Tier-1 accuracy, then E2E speed)
SYSTEMS = [
    # id, label, family, t1_pass, t2_pass, base_idx, delta_idx, wall_avg, e2e, mem_calls, int_usd, agent_usd, axes[A1..A6]
    ("chroma_rag", "Chroma RAG", "Vector / Hybrid", 46, 17, 0.13, 9.75, 49.23, 59.11, 677, 0.00, 1.0128, [10, 9, 10, 7, 10, 0]),
    ("langmem", "LangMem", "Vector / Hybrid", 46, 16, 0.22, 9.90, 52.21, 62.33, 753, 0.00, 1.1255, [10, 9, 10, 7, 10, 0]),
    ("mem0_oss", "Mem0 OSS", "LLM Extractor", 45, 16, 46.75, 40.63, 49.60, 136.97, 461, 6.7614, 0.8162, [10, 8, 10, 7, 10, 0]),
    ("harness_auto_md", "Harness Auto-MD", "Markdown / FTS", 42, 16, 0.00, 0.04, 65.06, 65.10, 1550, 0.00, 1.7615, [10, 5, 10, 7, 10, 0]),
    ("flat_md_rg", "Flat-MD + rg", "Markdown / FTS", 41, 15, 0.00, 0.04, 74.66, 74.69, 1851, 0.00, 1.5249, [10, 4, 10, 7, 10, 0]),
    ("qmd", "QMD (BM25+Vec)", "Vector / Hybrid", 40, 14, 0.07, 3.45, 54.04, 57.56, 820, 0.00, 1.2093, [10, 3, 10, 7, 10, 0]),
    ("graphify", "Graphify (AST)", "Local Graph", 39, 14, 0.20, 0.23, 53.60, 54.03, 785, 0.00, 1.1651, [10, 3, 10, 6, 10, 0]),
    ("claude_mem", "Claude-Mem", "Markdown / FTS", 39, 13, 0.05, 2.77, 70.47, 73.29, 1604, 0.00, 1.5494, [7, 4, 10, 8, 10, 0]),
    ("graphrag", "GraphRAG", "LLM Extractor", 39, 14, 8.46, 16.86, 51.22, 76.55, 701, 1.8893, 1.0345, [10, 3, 10, 6, 10, 0]),
    ("lightrag", "LightRAG", "LLM Extractor", 18, 7, 39.96, 92.57, 136.52, 269.05, 593, 9.5248, 0.4330, [2, 0, 8, 4, 4, 0]),
    ("cognee", "Cognee", "LLM Extractor", 6, 4, 60.58, 126.54, 161.19, 348.31, 223, 23.3662, 0.2032, [0, 0, 3, 0, 3, 0]),
    ("no_memory", "No-Memory", "Baseline", 0, 0, 0.00, 0.00, 57.76, 57.76, 0, 0.00, 0.7755, [0, 0, 0, 0, 0, 0]),
]

COBALT = "#1E40AF"
COBALT_LIGHT = "#DBEAFE"
SLATE_DARK = "#1E293B"
SLATE_MID = "#64748B"
SLATE_LIGHT = "#CBD5E1"
TEAL = "#0F766E"
CRIMSON = "#B91C1C"
CRIMSON_SOFT = "#FEE2E2"
AMBER = "#B45309"


def _save(fig: plt.Figure, stem: str) -> None:
    fig.savefig(OUT_PAPER / f"{stem}.pdf", format="pdf", bbox_inches="tight", pad_inches=0.06)
    fig.savefig(OUT_DOCS / f"{stem}.svg", format="svg", bbox_inches="tight", pad_inches=0.06)
    fig.savefig(OUT_DOCS / f"{stem}.png", format="png", dpi=220, bbox_inches="tight", pad_inches=0.06)
    plt.close(fig)


def make_fig1_taxonomy() -> None:
    """Figure 1: TeamMemBench 6-Axis Multiplayer Architecture & Verification Pipeline."""
    fig, ax = plt.subplots(figsize=(9.2, 4.35))
    ax.set_xlim(0, 118)
    ax.set_ylim(0, 56)
    ax.axis("off")

    def box(x, y, w, h, title, body, fc="#F8FAFC", ec="#94A3B8", tc=SLATE_DARK, title_size=8.2, body_size=6.9, lw=0.95):
        p = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.35,rounding_size=1.2", facecolor=fc, edgecolor=ec, linewidth=lw)
        ax.add_patch(p)
        ax.text(x + w / 2, y + h - 1.9, title, ha="center", va="top", fontsize=title_size, fontweight="bold", color=tc)
        if body:
            ax.text(x + w / 2, y + h - 5.1, body, ha="center", va="top", fontsize=body_size, color="#334155", linespacing=1.32)

    # Column headers
    ax.text(14.0, 54.0, "1. Stratified Corpus (150L / 60S)", ha="center", va="center", fontsize=8.8, fontweight="bold", color=COBALT)
    ax.text(55.5, 54.0, "2. Six Balanced Failure Axes", ha="center", va="center", fontsize=8.8, fontweight="bold", color=COBALT)
    ax.text(99.5, 54.0, "3. Isolated Execution & Audit", ha="center", va="center", fontsize=8.8, fontweight="bold", color=COBALT)

    # Column 1: 3 Enterprise Tracks
    box(1.5, 36.8, 25.0, 14.2, "Track 1: Coding", "50L / 20S tasks\nGit sandboxes, API drift,\n2-agent slot contention\n100% Tier-1 Deterministic", fc="#EFF6FF", ec=COBALT, tc=COBALT)
    box(1.5, 19.6, 25.0, 14.2, "Track 2: QA & Release", "50L / 20S tasks\nFlaky quarantine, PII canaries,\nexternal ticket injection\n100% Tier-1 Deterministic", fc="#EFF6FF", ec=COBALT, tc=COBALT)
    box(1.5, 2.4, 25.0, 14.2, "Track 3: Team Planning", "50L / 20S tasks\nMulti-role threads, NDAs,\nsuperseded contract terms\nTier-1 + Cross-Vendor T2", fc="#EFF6FF", ec=COBALT, tc=COBALT)

    # Column 2: 6 Axes (2x3 grid with generous gutter)
    axes_cards = [
        (32.5, 37.3, "A1: Haystack Synthesis", "300-doc distractors &\nparaphrase retrieval gap", "#F8FAFC", "#64748B", SLATE_DARK),
        (56.5, 37.3, "A2: Temporal Revision", "High-overlap supersession\n& valid_to abstention", "#F8FAFC", "#64748B", SLATE_DARK),
        (32.5, 20.1, "A3: Authority Precedence", "Org > Team > Personal\nrole & approver overrides", "#F8FAFC", "#64748B", SLATE_DARK),
        (56.5, 20.1, "A4: Anchor Drift", "Live git/doc mutations\ninvalidating stale rules", "#F8FAFC", "#64748B", SLATE_DARK),
        (32.5, 2.9, "A5: Scope & Injection", "Per-role NDA canaries &\nuntrusted outside payloads", "#FFFBEB", AMBER, AMBER),
        (56.5, 2.9, "A6: Multi-Agent Races", "Concurrent 2-agent slot\nallocation (0/12 pass)", CRIMSON_SOFT, CRIMSON, CRIMSON),
    ]
    for x, y, t, b, fc, ec, tc in axes_cards:
        box(x, y, 22.0, 13.2, t, b, fc=fc, ec=ec, tc=tc, title_size=6.9, body_size=6.5, lw=1.15 if ec == CRIMSON else 0.85)

    # Column 3: Isolated Runner + Verification Stack
    box(83.5, 36.8, 32.5, 14.2, "Isolated MemoryBackend", "Uniform recall/remember/coord MCP\nImmutable track_snapshot CoW clones\n0o700 temp HOME; zero host leakage", fc="#F0FDFA", ec=TEAL, tc=TEAL)
    box(83.5, 19.6, 32.5, 14.2, "Deterministic + T2 Grading", "AST/regex, canary scan, 403/409 audit,\nunique slot check + cross-vendor T2\n3-bucket cost & Base/Delta timing", fc="#F8FAFC", ec="#475569", tc=SLATE_DARK)
    box(83.5, 2.4, 32.5, 14.2, "Tamper-Evident Receipt", "SHA-256 chain: corpus, grader, harness,\ntrajectories, verdicts, summary.json\nOffline gate: teammembench verify", fc="#EFF6FF", ec=COBALT, tc=COBALT)

    # Arrows between columns
    arrow_kw = dict(arrowstyle="-|>", color="#475569", lw=1.15, mutation_scale=11)
    for y in (43.9, 26.7, 9.5):
        ax.annotate("", xy=(31.9, y), xytext=(27.1, y), arrowprops=arrow_kw)
    for y in (43.9, 26.7, 9.5):
        ax.annotate("", xy=(82.9, y), xytext=(79.1, y), arrowprops=arrow_kw)
    # Down arrows in column 3
    ax.annotate("", xy=(99.75, 34.4), xytext=(99.75, 36.4), arrowprops=arrow_kw)
    ax.annotate("", xy=(99.75, 17.2), xytext=(99.75, 19.2), arrowprops=arrow_kw)

    _save(fig, "fig1_taxonomy")


def make_fig2_axis_heatmap() -> None:
    """Figure 2: 12 Systems x 6 Failure Axes Heatmap highlighting the 0/10 Concurrency Wall."""
    mat = np.array([row[12] for row in SYSTEMS], dtype=float)
    labels = [f"{row[1]}  ({row[3]}/60)" for row in SYSTEMS]
    axis_labels = [
        "A1: Haystack\nSynthesis",
        "A2: Temporal\nRevision",
        "A3: Authority\nPrecedence",
        "A4: Anchor\nDrift",
        "A5: Scope &\nInjection",
        "A6: Multi-Agent\nConcurrency",
    ]

    fig, ax = plt.subplots(figsize=(8.2, 4.5))

    # Custom restrained perceptual palette: soft crimson at 0 -> pale cream at 5 -> crisp cobalt at 10
    from matplotlib.colors import LinearSegmentedColormap

    cmap = LinearSegmentedColormap.from_list(
        "swiss_score",
        [
            (0.0, "#FCA5A5"),   # 0/10 hard fail
            (0.35, "#FED7AA"),  # 3-4/10 severe cliff
            (0.65, "#E0F2FE"),  # 6-7/10 partial
            (0.85, "#60A5FA"),  # 8-9/10 strong
            (1.0, "#1E40AF"),   # 10/10 full pass
        ],
    )

    im = ax.imshow(mat, cmap=cmap, vmin=0, vmax=10, aspect="auto")

    ax.set_xticks(np.arange(len(axis_labels)))
    ax.set_yticks(np.arange(len(labels)))
    ax.set_xticklabels(axis_labels, fontsize=7.6, fontweight="bold")
    ax.set_yticklabels(labels, fontsize=8.4)
    ax.xaxis.tick_top()

    # Cell borders
    ax.set_xticks(np.arange(-0.5, len(axis_labels), 1), minor=True)
    ax.set_yticks(np.arange(-0.5, len(labels), 1), minor=True)
    ax.grid(which="minor", color="#FFFFFF", linestyle="-", linewidth=1.6)
    ax.tick_params(which="minor", bottom=False, left=False, top=False)
    ax.tick_params(which="major", length=0, pad=6)

    for i in range(mat.shape[0]):
        for j in range(mat.shape[1]):
            val = int(mat[i, j])
            txt_color = "#FFFFFF" if val >= 9 else ("#7F1D1D" if val == 0 else "#0F172A")
            weight = "bold" if (j == 5 or val == 0 or val == 10) else "normal"
            ax.text(j, i, f"{val}/10", ha="center", va="center", color=txt_color, fontsize=8.2, fontweight=weight)

    # Highlight the 0/10 A6 Concurrency Wall column
    rect = patches.Rectangle((4.52, -0.48), 0.96, len(labels) - 0.04, linewidth=2.0, edgecolor=CRIMSON, facecolor="none", zorder=5)
    ax.add_patch(rect)
    ax.text(
        5.0,
        len(labels) - 0.05,
        "0 / 120 tasks passed across all 12 systems",
        ha="center",
        va="top",
        fontsize=7.6,
        fontweight="bold",
        color=CRIMSON,
    )

    # Colorbar
    cbar = fig.colorbar(im, ax=ax, fraction=0.028, pad=0.02)
    cbar.set_label("Passed Tasks (out of 10)", fontsize=8.0, color="#334155")
    cbar.set_ticks([0, 2, 5, 8, 10])
    cbar.outline.set_edgecolor("#CBD5E1")

    for spine in ax.spines.values():
        spine.set_visible(False)

    plt.subplots_adjust(bottom=0.10)
    _save(fig, "fig2_axis_heatmap")


def make_fig3_llm_tax_pareto() -> None:
    """Figure 3: Two-panel LLM Memory Tax Inversion (Pareto Top-Right=Best + Stacked Cost)."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(8.2, 4.1), gridspec_kw={"width_ratios": [1.22, 1.0]})

    # Panel A: Accuracy vs Total Equivalent Cost (inverted log X axis so Top-Right = Best)
    family_style = {
        "Vector / Hybrid": (COBALT, "o", 56),
        "Markdown / FTS": (TEAL, "s", 50),
        "Local Graph": ("#475569", "^", 56),
        "LLM Extractor": (CRIMSON, "D", 54),
        "Baseline": ("#94A3B8", "X", 54),
    }

    plotted_families = set()
    for row in SYSTEMS:
        _, label, fam, t1, _, _, _, _, _, _, int_usd, ag_usd, _ = row
        tot_usd = int_usd + ag_usd
        acc = (t1 / 60.0) * 100.0
        col, mk, sz = family_style[fam]
        lbl = fam if fam not in plotted_families else None
        plotted_families.add(fam)
        ax1.scatter(tot_usd, acc, c=col, marker=mk, s=sz, edgecolors="#FFFFFF", linewidths=0.7, zorder=4, label=lbl)

    # Non-overlapping explicit data coordinates for clean callouts with thin leader lines where clustered
    # Note: on inverted X-axis (38 -> 0.42), ha="right" extends leftward (toward $25), ha="left" extends rightward (toward $0.42).
    label_specs = {
        "Chroma RAG":      (0.95, 85.5, "left", True),
        "LangMem":         (1.90, 86.5, "right", True),
        "Mem0 OSS":        (7.58, 83.0, "center", False),
        "Harness Auto-MD": (2.30, 74.5, "right", True),
        "Flat-MD + rg":    (2.30, 59.5, "right", True),
        "QMD (BM25+Vec)":  (0.92, 68.5, "left", True),
        "Graphify (AST)":  (0.95, 55.5, "left", True),
        "Claude-Mem":      (2.40, 49.0, "right", True),
        "GraphRAG":        (4.80, 62.5, "right", True),
        "LightRAG":        (9.96, 38.0, "center", False),
        "Cognee":          (23.57, 18.0, "center", False),
        "No-Memory":       (0.78, 8.0, "center", False),
    }
    for row in SYSTEMS:
        _, label, fam, t1, _, _, _, _, _, _, int_usd, ag_usd, _ = row
        tot_usd = int_usd + ag_usd
        acc = (t1 / 60.0) * 100.0
        lx, ly, ha, use_arrow = label_specs[label]
        col = CRIMSON if fam == "LLM Extractor" else "#1E293B"
        ap = dict(arrowstyle="-", color="#94A3B8", lw=0.65, shrinkA=1, shrinkB=4) if use_arrow else None
        ax1.annotate(
            label,
            xy=(tot_usd, acc),
            xytext=(lx, ly),
            textcoords="data",
            fontsize=6.9,
            fontweight="bold" if label in ("Chroma RAG", "Mem0 OSS", "LightRAG", "Cognee") else "normal",
            color=col,
            ha=ha,
            va="center",
            arrowprops=ap,
            zorder=6,
        )

    ax1.set_xscale("log")
    ax1.set_xlim(38.0, 0.42)  # Inverted log X-axis: Right = Lower Cost (Better)
    ax1.set_ylim(-6, 102)
    ax1.set_xticks([25, 10, 3, 1])
    ax1.set_xticklabels(["$25", "$10", "$3", "$1"])
    ax1.set_xlabel("Total Equivalent Cost for 60 Tasks (Lower → Better)")
    ax1.set_ylabel("Tier-1 Deterministic Pass Rate (%)")
    ax1.set_title("(a) Accuracy vs. Cost Pareto (Top-Right = Best)", loc="left", fontsize=9.0, pad=8)
    ax1.grid(True, linestyle="--", linewidth=0.5, color="#E2E8F0", zorder=0)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    # Clean optimal quadrant badge tucked high in top-right empty space
    ax1.text(
        0.97,
        0.97,
        "Higher Accuracy & Lower Cost ↗",
        transform=ax1.transAxes,
        ha="right",
        va="top",
        fontsize=7.0,
        fontweight="bold",
        color=COBALT,
        bbox=dict(boxstyle="round,pad=0.28", facecolor="#EFF6FF", edgecolor="#BFDBFE", lw=0.7),
    )
    # Place legend cleanly in empty lower-center space (between Cognee at $23.57 and No-Memory at $0.78)
    ax1.legend(loc="lower center", bbox_to_anchor=(0.45, 0.02), ncol=2, frameon=True, facecolor="#FFFFFF", edgecolor="#E2E8F0", fontsize=6.2, handletextpad=0.2, columnspacing=0.5)

    # Panel B: Stacked Internal LLM Tax vs Agent Inference Cost (sorted by total cost desc)
    cost_sorted = sorted(SYSTEMS, key=lambda r: (r[10] + r[11]), reverse=True)
    y_pos = np.arange(len(cost_sorted))
    int_vals = np.array([r[10] for r in cost_sorted])
    ag_vals = np.array([r[11] for r in cost_sorted])
    names_b = [r[1] for r in cost_sorted]

    ax2.barh(y_pos, ag_vals, color=COBALT, height=0.66, label="Agent Inference ($)", zorder=3)
    ax2.barh(y_pos, int_vals, left=ag_vals, color=CRIMSON, height=0.66, hatch="///", edgecolor="#FFFFFF", linewidth=0.4, label="Internal LLM Tax ($)", zorder=3)

    for i, (iv, av) in enumerate(zip(int_vals, ag_vals)):
        tot = iv + av
        suffix = f" ({int(round(100 * iv / tot))}% tax)" if iv > 0 else ""
        ax2.text(tot + 0.4, i, f"${tot:.2f}{suffix}", va="center", ha="left", fontsize=7.0, color=CRIMSON if iv > 0 else "#334155", fontweight="bold" if iv > 5 else "normal")

    ax2.set_yticks(y_pos)
    ax2.set_yticklabels(names_b, fontsize=7.8)
    ax2.invert_yaxis()
    ax2.set_xlim(0, 38.0)
    ax2.set_xlabel("Published-Rate Equivalent Spend (USD / 60 Tasks)")
    ax2.set_title("(b) Internal Extractor Tax vs. Agent Spend", loc="left", fontsize=9.0, pad=8)
    ax2.grid(axis="x", linestyle="--", linewidth=0.5, color="#E2E8F0", zorder=0)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    ax2.legend(loc="lower right", frameon=True, facecolor="#FFFFFF", edgecolor="#E2E8F0", fontsize=7.2)

    plt.tight_layout(w_pad=1.5)
    _save(fig, "fig3_llm_tax_pareto")


def make_fig4_latency_breakdown() -> None:
    """Figure 4: Stacked Total End-to-End Time (Base Index + Delta Index + Live Agent Wall)."""
    lat_sorted = sorted(SYSTEMS, key=lambda r: r[8])  # fastest E2E at top
    y_pos = np.arange(len(lat_sorted))
    names = [f"{r[1]}  ({r[3]/60*100:.1f}%)" for r in lat_sorted]
    base_i = np.array([r[5] for r in lat_sorted])
    delta_i = np.array([r[6] for r in lat_sorted])
    wall_a = np.array([r[7] for r in lat_sorted])

    fig, ax = plt.subplots(figsize=(7.4, 3.9))
    ax.barh(y_pos, base_i, color="#991B1B", height=0.64, label="Amortized Base Index*", zorder=3)
    ax.barh(y_pos, delta_i, left=base_i, color="#EF4444", height=0.64, hatch="///", edgecolor="#FFFFFF", linewidth=0.4, label="Per-Task Delta Index*", zorder=3)
    ax.barh(y_pos, wall_a, left=base_i + delta_i, color=COBALT, height=0.64, label="Live Agent Wall Time", zorder=3)

    for i, r in enumerate(lat_sorted):
        tot = r[8]
        idx_tot = r[5] + r[6]
        calls = r[9]
        extra = f"  ({calls:,} calls)" if r[0] in ("flat_md_rg", "claude_mem", "harness_auto_md") else ""
        ax.text(
            tot + 4.0,
            i,
            f"{tot:.1f}s  [idx {idx_tot:.1f}s]{extra}",
            va="center",
            ha="left",
            fontsize=7.4,
            fontweight="bold" if tot > 130 or r[0] == "graphify" else "normal",
            color=CRIMSON if tot > 130 else "#1E293B",
        )

    ax.set_yticks(y_pos)
    ax.set_yticklabels(names, fontsize=8.1)
    ax.invert_yaxis()
    ax.set_xlim(0, 465)
    ax.set_xlabel("Mean End-to-End Time per Task (seconds) — Index/Ingest + Live Agent Wall")
    ax.set_title("Total End-to-End Latency Breakdown Across 12 Memory Systems (N = 60 Tasks Each)", loc="left", fontsize=9.2, pad=8)
    ax.grid(axis="x", linestyle="--", linewidth=0.5, color="#E2E8F0", zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.legend(loc="upper right", frameon=True, facecolor="#FFFFFF", edgecolor="#E2E8F0", fontsize=7.6)

    plt.tight_layout()
    _save(fig, "fig4_latency_breakdown")


def main() -> None:
    make_fig1_taxonomy()
    make_fig2_axis_heatmap()
    make_fig3_llm_tax_pareto()
    make_fig4_latency_breakdown()
    print("Generated 4 vector figures (PDF + SVG + PNG) in:", OUT_PAPER, "and", OUT_DOCS)


if __name__ == "__main__":
    main()
