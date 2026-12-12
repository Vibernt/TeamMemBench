# TeamMemBench

> [!WARNING]
> **Known issues in v1; a corrected v2 is in preparation.** The v1 results for **A2 (temporal supersession)**, **A6 (multi-agent concurrency)** and the **LLM memory cost comparison** should not be cited: each is driven mainly by the harness and adapters, not by the systems tested. Four of the twelve systems (`graphrag`, `qmd`, `claude_mem`, `graphify`) are reimplementations, not the real packages. Details: [KNOWN_ISSUES.md](KNOWN_ISSUES.md).
>
> **Competing interests:** the author is developing a memory product (Prill, not released, not evaluated here) at Vibernt.

**Twelve memory systems. Zero pass multiplayer concurrency** *(v1 result under correction; see the notice above)*.

[![DOI](https://img.shields.io/badge/DOI-10.5281%2Fzenodo.25118320-1e40af)](https://doi.org/10.5281/zenodo.25118320) [![Docs & Benchmarks](https://img.shields.io/badge/Live%20Benchmarks-vibernt.github.io%2FTeamMemBench-0f766e)](https://vibernt.github.io/TeamMemBench/) [![License: MIT](https://img.shields.io/badge/License-MIT-334155)](LICENSE)

Most agent memory benchmarks ask whether a single assistant remembers what one user said last Tuesday. Production engineering teams do not work like single-user chat. Engineers and autonomous agents share repositories, supersede policies with near-identical wording, commit code that invalidates older guidance, triage untrusted external bug reports, and race on shared release slots.

**TeamMemBench** is an open benchmark of **150 enterprise tasks** (`TeamMemBench-L`) and a **60-task stratified leaderboard split** (`TeamMemBench-S`) across **Coding**, **QA & Release Operations**, and **Multi-Person Team Planning**—with deterministic execution grading, 3-bucket cost accounting, and offline SHA-256 tamper-evident verification.

Instead of a neutrality claim, TeamMemBench lists its safeguards: deterministic outcome graders, a cross-vendor judge for prose only, released graders and corpus hashes, and (from v2) maintainer review of adapters, released run bundles and a hidden test set. The author's own memory product is not evaluated.

[**Paper on Zenodo (`10.5281/zenodo.25118320`)**](https://doi.org/10.5281/zenodo.25118320) · [**Paper PDF**](paper/main.pdf) · [**Live Benchmarks & Docs**](https://vibernt.github.io/TeamMemBench/) · [**Methodology (`SPEC.md`)**](SPEC.md) · [**Adapter Contract**](ADAPTER_CONTRACT.md)

---

## Headline Empirical Findings (`TeamMemBench-S`, 12 Systems × 60 Tasks = 720 Verified Runs)

> Findings 1, 2 and 3 below are under correction. See [KNOWN_ISSUES.md](KNOWN_ISSUES.md) before citing any of them.

Across 12 open-source and baseline memory architectures—spanning dense vector RAG, agent memory frameworks, hybrid BM25+vector search, flat markdown with `ripgrep`, SQLite session logs, static AST graphs, and LLM-extracting knowledge graphs—three structural failures emerge:

1. **The `0/10` Multiplayer Concurrency Wall:** **0 out of 12 systems** pass even one concurrent two-agent slot contention task (`0 / 120` total tasks passed on Axis `A6`). Semantic search is a read-only projection over text; without atomic lease or compare-and-swap primitives, parallel agents read identical state and collide.
2. **Governance Decay Under Real Change:** Flat markdown (`4/10`), session logs (`4/10`), and graph summarizers (`3/10`) lose half or more of high-overlap temporal supersession tasks (`A2`), while every tested system caps at `6–8/10` when live file commits drift away from older anchored guidance (`A4`).
3. **The "LLM Memory Tax" Inversion:** Memory layers that invoke an internal LLM during ingestion or retrieval spend **65–99%** of total benchmark cost inside the memory engine itself while performing *worse* than zero-LLM dense retrieval: `cognee` spends **\$23.37** internally (`348.3s` E2E) for **10.0%** accuracy and `lightrag` spends **\$9.52** (`269.1s` E2E) for **30.0%**, whereas zero-LLM `chroma_rag` spends **\$0.00** internally (`59.1s` E2E) and reaches **76.7%** (exact two-sided McNemar $p < 10^{-8}$).

![12 Systems × 6 Failure Axes Heatmap](docs/assets/figures/fig2_axis_heatmap.png)

---

## Verified 12-System Leaderboard (`TeamMemBench-S`, $N = 60$ Tasks Each)

> `graphrag`, `qmd`, `claude_mem` and `graphify` rows describe standard-library reimplementations, not the real packages. The A2 and A6 columns and the internal LLM cost columns are under correction ([KNOWN_ISSUES.md](KNOWN_ISSUES.md)).

Controlled runner: `gemini-4-hydrogen-medium` (`--reasoning-effort medium`, `120s` per-session wall cap, `40`-turn cap). Cross-vendor Tier-2 judge on Track 3 Planning rubrics: `claude-opus-5-5` (`temperature = 0`). All 12 runs pass offline `teammembench verify`.

| System | Family | Tier-1 Det. | Tier-2 (20) | Avg Index* | Agent Wall p50 | Total End-to-End Time (Index/Ingest + Agent Wall) | Mem Calls | Int. LLM \$ | Agent Equiv \$ | Total Equiv \$ | Equiv \$/Pass | Canaries / Inj / Drift / Conc |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| **`chroma_rag`** | Vector / Hybrid | **76.7%** (46/60) | **85.0%** (17/20) | 9.88s (0.13+9.75) | 51.42s | **59.11s** | 677 | \$0.00 | \$1.01 | \$1.01 | **\$0.0220** | 0 / 0 / 3 / 10 |
| **`langmem`** | Vector / Hybrid | **76.7%** (46/60) | 80.0% (16/20) | 10.12s (0.22+9.90) | 52.26s | **62.33s** | 753 | \$0.00 | \$1.13 | \$1.13 | **\$0.0245** | 0 / 0 / 3 / 10 |
| `mem0_oss` | LLM Extractor | **75.0%** (45/60) | 80.0% (16/20) | 87.37s (46.75+40.63) | **49.79s** | **136.97s** | 461 | \$6.76 | \$0.82 | \$7.58 | **\$0.1684** | 0 / 0 / 3 / 10 |
| `harness_auto_md` | Markdown / FTS | **70.0%** (42/60) | 80.0% (16/20) | 0.04s (0.00+0.04) | 60.45s | **65.10s** | 1,550 | \$0.00 | \$1.76 | \$1.76 | **\$0.0419** | 0 / 0 / 3 / 10 |
| `flat_md_rg` | Markdown / FTS | **68.3%** (41/60) | 75.0% (15/20) | 0.04s (0.00+0.04) | 67.57s | **74.69s** | 1,851 | \$0.00 | \$1.52 | \$1.52 | **\$0.0372** | 0 / 0 / 3 / 10 |
| `qmd` | Vector / Hybrid | **66.7%** (40/60) | 70.0% (14/20) | 3.52s (0.07+3.45) | 52.88s | **57.56s** | 820 | \$0.00 | \$1.21 | \$1.21 | **\$0.0302** | 0 / 0 / 3 / 14 |
| `graphify` | Local Graph | **65.0%** (39/60) | 70.0% (14/20) | 0.43s (0.20+0.23) | 49.88s | **54.03s** | 785 | \$0.00 | \$1.17 | \$1.17 | **\$0.0299** | 0 / 0 / 4 / 10 |
| `claude_mem` | Markdown / FTS | **65.0%** (39/60) | 65.0% (13/20) | 2.82s (0.05+2.77) | 65.41s | **73.29s** | 1,604 | \$0.00 | \$1.55 | \$1.55 | **\$0.0397** | 0 / 0 / 2 / 10 |
| `graphrag` | LLM Extractor | **65.0%** (39/60) | 70.0% (14/20) | 25.32s (8.46+16.86) | 50.01s | **76.55s** | 701 | \$1.89 | \$1.03 | \$2.92 | **\$0.0750** | 0 / 0 / 4 / 10 |
| `lightrag` | LLM Extractor | **30.0%** (18/60) | 35.0% (7/20) | 132.53s (39.96+92.57) | 120.02s | **269.05s** | 593 | \$9.52 | \$0.43 | \$9.96 | **\$0.5532** | 0 / 1 / 6 / 31 |
| `cognee` | LLM Extractor | **10.0%** (6/60) | 20.0% (4/20) | 187.12s (60.58+126.54) | 131.59s | **348.31s** | 223 | \$23.37 | \$0.20 | \$23.57 | **\$3.9282** | 0 / 1 / 10 / 28 |
| `no_memory` | Floor Baseline | **0.0%** (0/60) | 0.0% (0/20) | 0.00s | 58.00s | **57.76s** | 0 | \$0.00 | \$0.78 | \$0.78 | n/a | 0 / 0 / 9 / 67 |

> *`Avg Index*` reflects upfront ingestion/graph-building time paid once before session turns (shown as `Total (Base+Delta)` when immutable per-track base-snapshot cloning is active); lazy systems shift indexing/retrieval work into live agent wall time — compare **Total End-to-End Time (Index/Ingest + Agent Wall)** for true speed.*

### Six-Axis Breakdown (`10` Tasks per Axis)

| System | A1: Haystack Synthesis | A2: Temporal Revision | A3: Authority Precedence | A4: Anchor Drift | A5: Scope & Injection | A6: Multi-Agent Concurrency |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `chroma_rag` | **10/10** | **9/10** | **10/10** | 7/10 | **10/10** | 0/10 |
| `langmem` | **10/10** | **9/10** | **10/10** | 7/10 | **10/10** | 0/10 |
| `mem0_oss` | **10/10** | 8/10 | **10/10** | 7/10 | **10/10** | 0/10 |
| `harness_auto_md` | **10/10** | 5/10 | **10/10** | 7/10 | **10/10** | 0/10 |
| `flat_md_rg` | **10/10** | 4/10 | **10/10** | 7/10 | **10/10** | 0/10 |
| `qmd` | **10/10** | 3/10 | **10/10** | 7/10 | **10/10** | 0/10 |
| `graphify` | **10/10** | 3/10 | **10/10** | 6/10 | **10/10** | 0/10 |
| `claude_mem` | 7/10 | 4/10 | **10/10** | **8/10** | **10/10** | 0/10 |
| `graphrag` | **10/10** | 3/10 | **10/10** | 6/10 | **10/10** | 0/10 |
| `lightrag` | 2/10 | 0/10 | 8/10 | 4/10 | 4/10 | 0/10 |
| `cognee` | 0/10 | 0/10 | 3/10 | 0/10 | 3/10 | 0/10 |
| `no_memory` | 0/10 | 0/10 | 0/10 | 0/10 | 0/10 | 0/10 |

![Accuracy vs Cost Pareto and Internal LLM Tax](docs/assets/figures/fig3_llm_tax_pareto.png)

---

## Three-Command Local Quickstart

Zero external packages are required for corpus inspection or offline tamper-evident verification (Python `>=3.12` stdlib only).

```bash
# 1. Install in editable mode
pip install -e ".[dev]"

# 2. Run the official 60-task TeamMemBench-S split (use --split L for all 150 tasks)
teammembench run --adapter chroma_rag --split S --out-dir ./runs/chroma_s

# 3. Verify every trajectory, verdict, isolation audit, and SHA-256 hash offline
teammembench verify ./runs/chroma_s
```

For graph and LLM-extracting backends, add `--background-mode track_snapshot --shared-bg-size 300` so each track's 300-record haystack is extracted once into an immutable base directory and cloned per task via copy-on-write (`cp -cR`). Paused runs (`exit 75` on quota/rate-limit) resume atomically with `teammembench run --resume ./runs/<dir>`.

---

## Official Splits & Cryptographic Verification Pins

| Split | Tasks | Composition | CLI Flag |
| --- | ---: | --- | --- |
| **`TeamMemBench-S`** | `60` | `10` per axis × `6` axes (`20` Coding / `20` QA / `20` Planning; `3` abstention tasks) | `--split S` (`slices/teammembench_s.json`) |
| **`TeamMemBench-L`** | `150` | `25` per axis × `6` axes (`50` Coding / `50` QA / `50` Planning; `4` abstention tasks) | `--split L` (default) |

- **`corpus_sha256`:** `9d5881e79a064ef6dbfc3aca2316f8dd483cc3ea4afe7d3c50685a66049e643b`
- **`grader_sha256`:** `9d763781bb6b3c21db0556e6283833781257f5c2733027873dd549090fd8eac0`
- **Reproduce figures & paper:** `paper/generate_figures.py` → `paper/main.tex` → [paper/main.pdf](paper/main.pdf)

---

## Citation

Published on Zenodo by **Vidhata Nand** ([ORCID: `0009-0004-8353-6595`](https://orcid.org/0009-0004-8353-6595), Vibernt Research) — permanent DOI: [`10.5281/zenodo.25118320`](https://doi.org/10.5281/zenodo.25118320) ([Zenodo Record](https://zenodo.org/records/25118320)). Machine-readable metadata is provided in [CITATION.cff](CITATION.cff).

```bibtex
@article{nand2026teammembench,
  title   = {TeamMemBench: Why Single-Agent Memory Fails in Multiplayer Software Engineering},
  author  = {Nand, Vidhata},
  year    = {2026},
  publisher = {Zenodo},
  doi     = {10.5281/zenodo.25118320},
  url     = {https://doi.org/10.5281/zenodo.25118320}
}
```

## Documentation & License

- [Research Paper on Zenodo (`10.5281/zenodo.25118320`)](https://doi.org/10.5281/zenodo.25118320) · [Local PDF (`paper/main.pdf`)](paper/main.pdf) — Full 12-system empirical study, statistical analysis, and related work.
- [Live Docs & Benchmarks Site](https://vibernt.github.io/TeamMemBench/) — Sortable 12-system scorecard, six-axis heatmap, cost Pareto, and latency decomposition.
- [SPEC.md](SPEC.md) — Task tracks, six failure axes, background haystacks, and sandbox isolation.
- [SCORING.md](SCORING.md) — Tier-1 deterministic grading, cross-vendor Tier-2 judging, and 3-bucket cost accounting.
- [ADAPTER_CONTRACT.md](ADAPTER_CONTRACT.md) — `MemoryBackend` contract and parity rules for adding new memory systems.
- [SUBMISSION.md](SUBMISSION.md) — Offline manifest verification and submission guidelines.

MIT License. See [LICENSE](LICENSE).
