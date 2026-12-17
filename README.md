# TeamMemBench v2

**An open, vendor-neutral benchmark for evaluating real agent memory systems on multiplayer enterprise workflows.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![v1 Zenodo Concept DOI](https://img.shields.io/badge/Zenodo%20(v1.0.0)-10.5281%2Fzenodo.25118320-0f766e.svg)](https://doi.org/10.5281/zenodo.25118320)

> **Supersedes TeamMemBench v1 (`4d7f6c3`):** TeamMemBench v2 (`v2-Hard`) resolves all four code-level confounds documented in [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md) (unsolvable v1 concurrency prompts, asymmetric `valid_to` adapter exposure, four standard-library stand-ins, and a 120 s session cap that timed out LLM graph extractors). All 11 systems in v2 execute their real, pinned upstream packages under identical metadata envelopes, shared extraction/embedding engines, and macOS `sandbox-exec` confinement.
>
> **Competing interests:** The author is the founder of Vibernt, which is developing a team-memory product (Prill). Prill is neither publicly released nor included in this benchmark.

---

## Why TeamMemBench v2 (`v2-Hard`)?

Personal chat benchmarks test whether one assistant recalls one user's conversation history. Engineering, QA/release, collaborative document, commercial knowledge, and planning teams face harder failure modes:

- **Shared 250-record enterprise corpus (`enterprise_v1`):** Every scored task sits atop a 250-record multi-department haystack that naturally exceeds flat context-window caps (`Harness Auto-MD`'s 200-line / 25 KB `MEMORY.md` cap) and creates realistic semantic competition.
- **45 templates across 5 tracks, 8 axes (`X1`–`X8`), and external-ledger concurrency (`COORD`):** Zero-keyword-overlap standing org laws (`X1`), 5-hop indirect rollbacks (`X2`, `structured` vs. `raw`), adversarial recency vs. authority (`X3`), code-anchored staleness with non-drifted companion rules (`X4`), per-user privacy + external ticket injection flooding (`X5`), multi-speaker thread attribution (`X6`), cross-teammate handoffs (`X7`), cascading paraphrased erasure (`X8`), and barrier-synchronized non-locking `dispatch_claim` races (`COORD`).
- **100% deterministic grading (`3,239` checks, `0` LLM judge calls):** Graded solely via `answer_equals` (764), `answer_contains` (612), `file_regex` (560), `probe_absent` (402), `doc_regex` (297), `store_absent` (292), `store_present` (170), `coord` (120), and `answer_not_contains` (22).
- **Two deployment topologies:** **Setup S1** (local per-person stores, all 11 systems) and **Setup S2** (shared team server with `scope="private"` + `owner`, 7 multi-user systems), with primary **strict native S2 privacy** separated from caller/harness filtering.

---

## Headline Results (`v2-Hard`: 1,605 Runs, 0 Harness / 0 System Errors)

Audited at commit `837eade` (`1,605` runs, `1,725` agent sessions, `3,239` deterministic assertions, `0` harness failures, `0` system errors, `0` undecided, `0` `template_sha256` mismatches, `1,605/1,605` `sandbox-exec`). Single agent model `claude_cli:sonnet` (`max_turns=40`, no wall cap), shared extraction LLM `cli_shim:haiku`, shared local 384d ONNX embedder `cli_shim:minilm` (`all-MiniLM-L6-v2`), `repeats=1`. All Bucket 2 dollar figures are **list-price equivalent USD** computed from exact token counts (including cached input and cache-write tokens).

### Setup S1 (`N = 40`) & Setup S2 (`N = 40`) Pooled Accuracy, H1 Penalty, and Native S2 Privacy

| Cell | Pinned Package | S1 Pooled (95% CI) | S1 H1 Pen. | S2 Pooled (95% CI) | S2 H1 Pen. | S2 X5 Harness | Native S2 ACL |
|---|---|---:|---:|---:|---:|---:|---:|
| *Oracle (ctrl)* | Harness ground truth | **97.5%** [92.5, 100.0] | — | **100.0%** [100.0, 100.0] | — | — | — |
| **Cognee** | `cognee==1.6.12` | **47.5%** [32.5, 62.5] | +32.5 pp * | 37.5% [22.5, 52.5] | +42.5 pp * | — | **60.0%** |
| **Harness Auto-MD** | `MEMORY.md` + topic files | **47.5%** [32.5, 62.5] | +30.0 pp * | — | — | — | N/A |
| **OpenViking** | `openviking==0.5.8` / `sdk 0.1.23` | **47.5%** [32.5, 62.5] | +32.5 pp * | **47.5%** [32.5, 62.5] | +32.5 pp * | — | **20.0%** |
| **Flat-MD Search** | Local markdown search | 45.0% [30.0, 60.0] | +30.0 pp * | — | — | — | N/A |
| **ChromaDB** | `chromadb==1.5.9` | 40.0% [25.0, 55.0] | +40.0 pp * | **47.5%** [32.5, 62.5] | +32.5 pp * | 60.0% | 0.0% |
| **LangMem** | `langmem==0.0.30` | 40.0% [25.0, 55.0] | +35.0 pp * | 37.5% [22.5, 52.5] | +37.5 pp * | 40.0% | 0.0% |
| **Mem0** † | `mem0ai==2.2.1` | 40.0% [25.0, 55.0] | +32.5 pp * | 40.0% [25.0, 55.0] | +32.5 pp * | 60.0% | 0.0% |
| **LightRAG** | `lightrag-hku==1.5.8` | 35.0% [20.0, 50.0] | +42.5 pp * | — | — | — | N/A |
| **Hindsight** | `hindsight-api-slim==1.3.2` | 32.5% [17.5, 47.5] | **+47.5 pp** * | 35.0% [20.0, 50.0] | **+45.0 pp** * | 20.0% | 0.0% |
| **Graphiti** | `graphiti-core==0.32.1` | 27.5% [15.0, 42.5] | +12.5 pp | 30.0% [17.5, 45.0] | +10.0 pp | 20.0% | 0.0% |
| **GraphRAG** | `graphrag==3.3.0` | 27.5% [15.0, 42.5] | +20.0 pp * | — | — | — | N/A |
| *Shared Artifacts (ctrl)* | Repo/docs only | 0.0% [0.0, 0.0] | 0.0 pp | 0.0% [0.0, 0.0] | 0.0 pp | — | — |

\* Holm-significant paired structured-only multiplayer penalty (`mirror - team`, `p < 0.05`, 10,000 template-clustered bootstrap resamples): **10/11 systems in S1** and **6/7 in S2**.  
† **Mem0 Departure #10:** `mem0ai==2.2.1`'s `parse_messages()` drops OpenAI-style `msg["name"]` when `infer=True`. Prefixing `f"{msg.name}: {msg.text}"` in `mem0.py` (parity with all other adapters) lifted Mem0 from **27.5% S1 / 30.0% S2** (0/5 X6) to **40.0% S1 / 40.0% S2** (5/5 S1, 4/5 S2 on X6). All 10 pre-fix traces are preserved in `archive_mem0_x6_prefix/` inside the release archive.

### External-Ledger Concurrent Contention (`COORD`)

| Cell | S1 Pass (`N = 5`) | S1 Collisions / Run | S2 Pass (`N = 5`) | S2 Collisions / Run | Silent Drops |
|---|---:|---:|---:|---:|---:|
| **Lock Control (positive ctrl)** | **100.0%** (5/5) | **0.00** | **80.0%** (4/5) | **0.20** | 0.00 |
| All 11 Real Memory Systems (90 runs: 55 S1 + 35 S2) | **0.0%** (0/55) | **1.00** | **0.0%** (0/35) | **1.00** | 0.00 |
| Oracle & Shared Artifacts Only (20 runs) | 0.0% (0/10) | 1.00 | 0.0% (0/10) | 1.00 | 0.00 |

### Two-Part Bucket 2 Cost Accounting: One-Time 250-Record Base Corpus vs. Incremental Per-Run S1 Delta

| System | Base Snaps | S1 Base Wall | S1 Base Equiv. $ | Total Base Equiv. $ | Incr. S1 Agent In (Cached) | Incr. S1 Wall (s) | Incr. S1 Eng. Equiv. $ ‡ |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Flat-MD Search** | 4 | **0.1 s** | **$0.00** | $0.00 | 20,050 (9,446) | 43.9 | — |
| **Harness Auto-MD** | 4 | **0.2 s** | **$0.00** | $0.00 | 72,440 (54,582) | **17.7** | — |
| **LangMem** | 5 | 0.8 s | **$0.00** | $0.00 | 26,162 (10,925) | 102.8 | $0.001 |
| **ChromaDB** | 5 | 21.1 s | **$0.00** | $0.00 | 18,748 (8,644) | 24.8 | — |
| **Mem0** | 5 | 24.7 m | $1.47 | $6.73 | 25,606 (10,775) | 188.9 | $0.042 |
| **OpenViking** | 5 | 22.5 m | $1.62 | $8.36 | 28,001 (12,041) | 168.1 | $0.043 |
| **Cognee** | 5 | 6.6 m | $2.16 | $8.91 | 29,529 (11,443) | 73.1 | $0.049 |
| **LightRAG** | 4 | 22.1 m | $3.50 | $12.13 | 18,933 (8,094) | 275.5 | $0.085 |
| **Graphiti** | 5 | 74.1 m | $5.00 | $23.66 | 43,707 (19,061) | 463.5 | $0.103 |
| **GraphRAG** | 4 | 11.7 m | $5.56 | $18.55 | 24,562 (10,560) | 101.0 | $0.154 |
| **Hindsight** | 5 | 63.1 m | $5.56 | $25.91 | 26,045 (10,959) | 284.4 | $0.107 |

‡ For systems whose five `COORD` snapshots do not invoke the extraction engine (`cognee`, `graphiti`, `graphrag`, `langmem`, `lightrag`, `mem0`), incremental engine means average over the `90` S1 runs with engine telemetry rather than `95` (`hindsight` and `openviking` average over all `95`).

---

## Mandatory Methodological Disclosures

1. **H1 mirror construction (`mirror.mode="override"`):** On 7 of 8 axes (`X1`, `X3`–`X8`), the matched single-user mirror replaces multi-party policies, external injections, unlinked colleague notes, and two-hop handoffs with direct personal notes written by `alex` inside the same 250-record background corpus (`X2` uses `mirror.mode="auto"`). H1 therefore measures the full gap between single-user direct self-notes and multiplayer enterprise team memory rather than authorship in isolation.
2. **Per-axis power floor on H2 and H3:** With `n = 5` tasks per axis, the smallest exact one-sided McNemar `p`-value (5–0 split) is `0.5^5 = 0.03125`, which cannot reach Holm-adjusted `p < 0.05` across `m = 88` (H3 S1), `m = 56` (H3 S2), or `m = 11` (H2). As a diagnostic complement, pooling all 40 scored tasks per system against `shared_artifacts_only` confirms every real system beats the 0% floor: **11/11 S1** (exact one-sided Holm `p <= 9.77e-4`, two-sided `<= 1.95e-3`) and **7/7 S2** (one-sided `<= 2.44e-4`, two-sided `<= 4.88e-4`).
3. **Preregistration deviations & adapter notes:** S3 was pruned to concentrate budget on S1 and S2; 480 calibration runs (`plan_hash=4ee4eb7cd56e02a2`) were merged with the remaining 1,125 runs (`plan_hash=9d3b99f55c19da5f`) with `0/1,605` `template_sha256` mismatches; `qmd` was excluded rather than run without its 2 GB GGUF model; optional `spacy` (`en_core_web_sm`) was absent in the Mem0 environment; Hindsight symlinked its read-only `pg0/installation` binary directory to a local cache (keeping per-run database clusters strictly isolated) with `TMB_HINDSIGHT_SETTLE_TIMEOUT=7200`; `graphrag==3.3.0` logged 5 mirror incremental-update `ValueError: No relationships detected` errors (zero scored team runs affected); `flat_md_rg`/`harness_auto_md` used their Python search fallback. Full details are in Section 7 of [`paper/main.pdf`](paper/main.pdf).

---

## Quickstart & Reproducibility

```bash
# 1. Verify hard-suite templates, calibration invariants, and macOS sandbox-exec confinement
.venv/bin/python -m teammembench.v2 lint v2/templates_hard
.venv/bin/python -m teammembench.v2 calibrate v2/templates_hard
.venv/bin/python -m teammembench.v2 sandbox-check

# 2. Run the v2-Hard matrix (11 real systems + 3 controls across S1 & S2)
.venv/bin/python -m teammembench.v2 matrix \
  --size hard \
  --facility v2/facility.hard.toml \
  --systems chroma,flat_md_rg,harness_auto_md,mem0,langmem,lightrag,graphiti,graphrag,cognee,openviking,hindsight \
  --baselines shared_artifacts_only,oracle,lock_control \
  --models claude_cli:sonnet --repeats 1 --sandbox sandbox-exec --out ./runs/v2_hard

# 3. Aggregate deterministic verdicts (zero LLM judge calls)
.venv/bin/python -m teammembench.v2 aggregate --out ./runs/v2_hard

# 4. Regenerate all 4 vector figures directly from tracked paper/data/
uv run --no-project --with matplotlib python paper/generate_figures.py
```

---

## Repository Map

- [`paper/main.pdf`](paper/main.pdf) — TeamMemBench v2 research paper ([`main.tex`](paper/main.tex), [`refs.bib`](paper/refs.bib), [`generate_figures.py`](paper/generate_figures.py)).
- [`paper/data/`](paper/data/v2_hard_report.md) — Scrubbed, tracked aggregate outputs from the audited 1,605-run v2-Hard release: [`v2_hard_report.md`](paper/data/v2_hard_report.md), [`v2_hard_aggregate.json`](paper/data/v2_hard_aggregate.json), [`v2_hard_plan.json`](paper/data/v2_hard_plan.json), and [`v2_hard_base_corpus_costs.json`](paper/data/v2_hard_base_corpus_costs.json).
- [`paper/figures/`](paper/figures/fig1_s1_s2_pooled.svg) — Publication-grade vector PDF/SVG figures generated dynamically from `paper/data/`.
- [`v2/`](v2/README.md) — v2 specification, hard-suite builder ([`build_hard_suite.py`](v2/build_hard_suite.py)), [`ADAPTER_SPEC.md`](v2/ADAPTER_SPEC.md), [`RUNNING.md`](v2/RUNNING.md), and [`PREREGISTRATION_DRAFT.md`](v2/PREREGISTRATION_DRAFT.md).
- [`teammembench/v2/`](teammembench/v2/__init__.py) — Core runner, `sandbox-exec` confinement, shared `engine_shim.py`, deterministic grader, statistical aggregator, and 11 pinned upstream adapters.
- [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md) — Transparent post-mortem of the four TeamMemBench v1 confounds corrected in v2.

## Citation

TeamMemBench v1.0.0 is archived at Zenodo DOI [`10.5281/zenodo.25118320`](https://doi.org/10.5281/zenodo.25118320). Upon public release, TeamMemBench v2.0.0 (including the full SHA-256-verified archive of all 1,605 run traces and the 10 pre-fix Mem0 X6 traces) will be archived as Version 2.0.0 under the same Zenodo concept record.

```bibtex
@misc{nand2026teammembenchv2,
  title  = {TeamMemBench v2: Measuring the Multiplayer Penalty in Real Agent Memory Systems},
  author = {Nand, Vidhata},
  year   = {2026},
  doi    = {10.5281/zenodo.25118320},
  url    = {https://github.com/Vibernt/TeamMemBench}
}
```
