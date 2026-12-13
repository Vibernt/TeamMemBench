# TeamMemBench v2

**An open, vendor-neutral benchmark for evaluating real agent memory systems across multi-person deployment setups.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Paper DOI](https://img.shields.io/badge/Zenodo-10.5281%2Fzenodo.25118320-0f766e.svg)](https://doi.org/10.5281/zenodo.25118320)
[![Docs & Leaderboard](https://img.shields.io/badge/Docs-Benchmarks%20Site-1e40af.svg)](https://vibernt.github.io/TeamMemBench/)

> **Supersedes TeamMemBench v1 (`4d7f6c3`):** TeamMemBench v2 corrects four code-level confounds documented in [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md) (unsolvable v1 concurrency prompts, asymmetric `valid_to` adapter exposure, four stdlib stand-ins, and a 120 s session cap that timed out LLM graph extractors). All 11 systems in v2 execute their real, pinned upstream packages under identical metadata envelopes, shared extraction/embedding engines, and `sandbox-exec` confinement.
>
> **Competing interests:** The author is developing a memory product (Prill, not released and not evaluated here) at Vibernt.

---

## Why TeamMemBench v2?

Most agent memory benchmarks measure whether one assistant recalls personal chat history for one user. Real engineering, QA, document, knowledge, and planning teams face harder constraints:

- **Deployment topology matters:** Systems behave differently across **S1** (local per-person stores), **S2** (shared team servers with private vs. team scopes), and **S3** (shared team documents paired with personal memory).
- **Paired single-user mirrors:** Every multiplayer task has a matched single-user mirror holding identical facts, letting us measure the **multiplayer penalty** (`mirror - team`) directly.
- **Deterministic execution + three-bucket telemetry:** Workspace diffs, `pytest`/exit codes, document/file assertions, recall probes, store exports, and coordination slot invariants grade runs deterministically (with a strictly cross-vendor judge only for open-ended prose rubrics), while separating **Bucket 1** agent tokens, **Bucket 2** memory-engine LLM calls, and **Bucket 3** upfront ingest/build vs. live wall time.

---

## Headline Results (`v2-Mini`: 1,762 Runs, 0 Harness / 0 System Errors)

Evaluated at commit `165cf6b` (`plan_hash=6c6a88890ae5c2ea`, `--size mini --repeats 1`, `1,962` agent sessions; agent `claude-sonnet-5-5`, shared extractor `claude-haiku-5-5`, shared local embedder `all-MiniLM-L6-v2` 384d, cross-vendor prose judge `gemini-4-hydrogen-medium`, macOS `sandbox-exec`).

### Setup S1 (Local Per-Person, $N = 36$) & Setup S3 (Shared Docs + Local, $N = 38$)

| System | Pinned Package | S1 Pooled (95% CI) | S1 Penalty | S3 Pooled (95% CI) | S1 Eng. Cost | S1 Wall (s) |
|---|---|---:|---:|---:|---:|---:|
| **LightRAG** | `lightrag-hku==1.5.8` | **100.0%** [100.0, 100.0] | -4 pp | 94.7% [86.8, 100.0] | $0.218 | 288.1 |
| **Cognee** | `cognee==1.6.12` | **97.2%** [91.7, 100.0] | +0 pp | 92.1% [81.6, 100.0] | $0.150 | 103.2 |
| **Harness Auto-MD** | `MEMORY.md` + topic files | **94.4%** [86.1, 100.0] | +0 pp | **97.4%** [92.1, 100.0] | **$0.000** | **37.1** |
| **OpenViking** | `openviking==0.5.8` | 94.4% [86.1, 100.0] | -3 pp | 89.5% [79.0, 97.4] | $0.166 | 218.5 |
| **ChromaDB** | `chromadb==1.5.9` | 91.7% [80.6, 100.0] | +8 pp | 89.5% [79.0, 97.4] | **$0.000** | 74.0 |
| **Flat-MD Search** | Local markdown search | 86.1% [75.0, 97.2] | +1 pp | 86.8% [76.3, 97.4] | **$0.000** | 41.2 |
| **Mem0** | `mem0ai==2.2.1` | 83.3% [69.4, 94.4] | +6 pp | 84.2% [71.0, 94.7] | $0.084 | 145.4 |
| **Hindsight** | `hindsight-api-slim==1.3.2` | 77.8% [63.9, 91.7] | +3 pp | 81.6% [68.4, 92.1] | $0.238 | 186.0 |
| **LangMem** | `langmem==0.0.30` | 77.8% [63.9, 91.7] | +3 pp | 81.6% [68.4, 92.1] | $0.014 | 36.1 |
| **GraphRAG** | `graphrag==3.3.0` | 58.3% [41.7, 75.0] | **+21 pp** * | 55.3% [39.5, 71.0] | $0.488 | 245.5 |
| **Graphiti** | `graphiti-core==0.32.1` | 47.2% [30.6, 63.9] | -3 pp | 44.7% [28.9, 60.5] | $0.215 | 319.5 |
| *Oracle (ctrl)* | Harness ground-truth | 91.7% [80.6, 100.0] | — | 89.5% [79.0, 97.4] | $0.000 | 39.4 |
| *Shared Artifacts* | Repo/docs only | 16.7% [5.6, 30.6] | +0 pp | 15.8% [5.3, 28.9] | $0.000 | 43.1 |
| *No Memory* | Empty floor | 2.8% [0.0, 8.3] | — | 2.8% [0.0, 8.3] † | $0.000 | 46.0 |

\* GraphRAG incurs the only Holm-significant multiplayer penalty: **+21 pp** in S1 ($p = 0.0055$) and **+22 pp** in S3 ($p = 0.0176$).  
† `no_memory` in S3 has $N = 36$ (`2` `doc_collab.{X6,X7}.01` runs excluded as `grader_error` because `no_memory` mounts no S3 document workspace).

### Setup S2 (Shared Team Server, $N = 38$) — Server ACL vs. Harness ACL

Only **2 of 11 systems** enforce per-user private/team permissions on the server. Four systems (`LightRAG`, `Harness Auto-MD`, `Flat-MD Search`, `GraphRAG`) have no multi-user S2 mode, and five isolate scopes only in caller/harness code.

| Enforcement | System | X1 | X2 | X3 | X4 | X5 | X6 | X7 | X8 | Pooled (95% CI) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Server ACL** | **Cognee** | 1.00 | 1.00 | 0.60 | 1.00 | **1.00** | 1.00 | 0.75 | 1.00 | **92.1%** [81.6, 100.0] |
| **Server ACL** | **OpenViking** | 1.00 | 1.00 | 0.60 | 1.00 | **0.80** | 1.00 | 0.75 | 1.00 | **89.5%** [79.0, 97.4] |
| Harness ACL | ChromaDB | 1.00 | 0.80 | 0.60 | 1.00 | 1.00 | 0.75 | 1.00 | 1.00 | 89.5% [79.0, 97.4] |
| Harness ACL | Hindsight | 1.00 | 1.00 | 0.60 | 1.00 | 0.80 | 1.00 | 0.75 | 0.60 | 84.2% [71.0, 94.7] |
| Harness ACL | LangMem | 1.00 | 1.00 | 0.80 | 1.00 | 1.00 | 0.25 | 0.50 | 0.80 | 81.6% [68.4, 92.1] |
| Harness ACL | Mem0 | 0.80 | 0.80 | 1.00 | 1.00 | 0.60 | 0.25 | 0.75 | 0.40 | 71.0% [55.3, 84.2] |
| Harness ACL | Graphiti | 0.40 | 0.20 | 0.00 | 1.00 | 0.60 | 0.50 | 0.75 | 0.00 | 42.1% [26.3, 57.9] |
| *Control* | *Oracle* | 1.00 | 1.00 | 0.80 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | *97.4%* [92.1, 100.0] |

---

## Key Engineering Takeaways

1. **Zero-LLM local stores sit on the Pareto frontier.** `Harness Auto-MD` (94.4% S1, 97.4% S3, 37.1 s, `$0.00` engine) and `ChromaDB` (91.7% S1, 89.5% S2/S3, `$0.00` engine) match or beat most LLM-extracting stores. Only `LightRAG` (100.0% S1) and `Cognee` (97.2% S1, 92.1% S2 with server ACL) justify graph-extraction cost.
2. **Graphiti's edge-only search misses single-entity policy facts.** Live 1-record reproduction on `graphiti-core==0.32.1` confirms `claude-haiku-5-5` extracts single-entity facts cleanly into `EntityNode.summary` with `0` binary `RELATES_TO` edges, while `Graphiti.search()` (`EDGE_HYBRID_SEARCH_RRF`) queries only `EntityEdge`s — producing `91/179` (50.8%) empty recalls.
3. **GraphRAG's defaults penalize team memory.** `cluster_graph.use_lcc=True` drops isolated entity clusters from local search, global community summaries blend teammates' competing statements (+21 pp Holm-significant penalty in S1, +22 pp in S3), and `graphrag==3.3.0` provides no per-document deletion (0.0% on X8).
4. **Fact consolidation loses attribution and collateral records.** In S2, `Mem0` and `LangMem` drop to 25.0% on X6 (speaker attribution), and `Mem0` / `Hindsight` fail `store_present` checks on X8 (forgetting).
5. **Coordination (`Lock Control` 15/15 = 100%).** Across 200 concurrent 2-agent runs, `Cognee`, `Flat-MD`, `Graphiti`, `Harness Auto-MD`, and `LightRAG` pass 100%; residual defects are 2 port collisions (`LangMem` S1, `Mem0` S1) and 5 silent drops (`ChromaDB` S2, `GraphRAG` S3, `OpenViking` S3, `Hindsight` S1, `Shared Artifacts` S1).

---

## Quickstart & Reproducibility

```bash
# 1. Verify templates, calibration invariants, and sandbox confinement
.venv/bin/python -m teammembench.v2 lint
.venv/bin/python -m teammembench.v2 calibrate
.venv/bin/python -m teammembench.v2 sandbox-check

# 2. Run the v2-Mini matrix (11 real systems + 4 controls)
.venv/bin/python -m teammembench.v2 matrix \
  --size mini \
  --systems chroma,flat_md_rg,harness_auto_md,mem0,langmem,lightrag,graphiti,graphrag,cognee,openviking,hindsight \
  --baselines no_memory,shared_artifacts_only,oracle,lock_control \
  --models claude_cli:sonnet --repeats 1 --sandbox sandbox-exec --out ./runs/v2_mini

# 3. Cross-vendor prose judge + aggregate report
.venv/bin/python -m teammembench.v2 judge --out ./runs/v2_mini --judge agy_cli:gemini-4-hydrogen-medium
.venv/bin/python -m teammembench.v2 aggregate --out ./runs/v2_mini --judge agy_cli:gemini-4-hydrogen-medium

# 4. Regenerate all paper vector figures directly from paper/data/v2_mini_aggregate.json
uv run --with matplotlib python paper/generate_figures.py
```

---

## Repository Map

- [`paper/main.pdf`](paper/main.pdf) — TeamMemBench v2 research paper ([`main.tex`](paper/main.tex), [`refs.bib`](paper/refs.bib), [`generate_figures.py`](paper/generate_figures.py), [`data/v2_mini_aggregate.json`](paper/data/v2_mini_aggregate.json)).
- [`v2/`](v2/README.md) — v2 specification, 175 public templates, [`ADAPTER_SPEC.md`](v2/ADAPTER_SPEC.md), [`RUNNING.md`](v2/RUNNING.md), and [`PREREGISTRATION_DRAFT.md`](v2/PREREGISTRATION_DRAFT.md).
- [`teammembench/v2/`](teammembench/v2/) — Core runner, sandbox confinement, scoped engine shim, deterministic graders, cross-vendor judge, statistical aggregator, and 11 pinned upstream adapters.
- [`docs/`](docs/index.html) — Static Swiss-editorial GitHub Pages documentation and interactive sortable benchmarks site.
- [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md) — Transparent post-mortem of the four TeamMemBench v1 confounds corrected in v2.

## Citation

```bibtex
@misc{nand2026teammembenchv2,
  title  = {TeamMemBench v2: Evaluating Real Agent Memory Systems Across Multi-Person Deployments},
  author = {Nand, Vidhata},
  year   = {2026},
  doi    = {10.5281/zenodo.25118320},
  url    = {https://github.com/Vibernt/TeamMemBench}
}
```
