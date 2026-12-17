# TeamMemBench v2

**An open, vendor-neutral benchmark for evaluating real agent memory systems on multiplayer enterprise workflows.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Zenodo v2.0.0 DOI](https://img.shields.io/badge/Zenodo%20v2.0.0-10.5281%2Fzenodo.25315929-0f766e.svg)](https://doi.org/10.5281/zenodo.25315929)
[![Docs & Leaderboard](https://img.shields.io/badge/Docs-GitHub%20Pages-1e40af.svg)](https://vibernt.github.io/TeamMemBench/)
[![Contributing via PR](https://img.shields.io/badge/Contributions-Pull%20Requests-0f766e.svg)](CONTRIBUTING.md)

> **Supersedes TeamMemBench v1 (`4d7f6c3`):** TeamMemBench v2 (`v2-Hard`) resolves three of the four v1 code-level confounds documented in [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md) (unsolvable v1 concurrency prompts, asymmetric `valid_to` adapter exposure, and stdlib stand-ins labeled as external tools) and removes the 120 s session cap while separating pre-session snapshot build time from live latency. **Still open:** `engine_shim.py` continues to invoke `claude -p` per extraction call with JSON-schema tool-call emulation rather than native HTTPS API calls (see [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md) and Section 7.3 of [`paper/main.pdf`](paper/main.pdf)).
>
> **Competing interests:** The author is the founder of Vibernt, which is developing a team-memory product (Prill). Prill is neither publicly released nor included in this benchmark.

---

## Why TeamMemBench v2 (`v2-Hard`)?

Personal chat benchmarks test whether one assistant recalls one user's conversation history. Engineering, QA/release, collaborative document, commercial knowledge, and planning teams face harder failure modes:

- **Shared 250-record enterprise corpus (`enterprise_v1`):** Every scored task sits atop a 250-record multi-department haystack that naturally exceeds flat context-window caps (`Harness Auto-MD`'s 200-line / 25 KB `MEMORY.md` cap) and creates realistic semantic competition.
- **45 templates across 5 tracks, 8 axes (`X1`–`X8`), and external-ledger concurrency (`COORD`):** Zero-keyword-overlap standing org laws (`X1`), 5-hop indirect rollbacks (`X2`, `structured` vs. `raw`), adversarial recency vs. authority (`X3`), code-anchored staleness with non-drifted companion rules (`X4`), per-user privacy + external ticket injection flooding (`X5`), multi-speaker thread attribution (`X6`), cross-teammate handoffs (`X7`), cascading paraphrased erasure (`X8`), and barrier-synchronized non-locking `dispatch_claim` races (`COORD`).
- **100% deterministic grading (`3,239` checks, `0` LLM judge calls):** Graded solely via `answer_equals` (764), `answer_contains` (612), `file_regex` (560), `probe_absent` (402), `doc_regex` (297), `store_absent` (292), `store_present` (170), `coord` (120), and `answer_not_contains` (22).
- **Nine pinned upstream open-source packages + two in-harness zero-LLM markdown baselines across two topologies:** **Setup S1** (local per-person stores, all 11 systems) and **Setup S2** (shared team server with `scope="private"` + `owner`, 7 multi-user systems).

---

## Headline Results (`v2-Hard`: 1,605 Runs, 0 Agent-Session Harness Failures)

Audited and executed through commit `837eade`, aggregated and released on `v2-hard` (`v2.0.0`) (`1,605` runs, `1,725` agent sessions, `3,239` deterministic assertions, `0` agent-session harness failures, `0` undecided, `0` `template_sha256` mismatches, `1,605/1,605` `sandbox-exec`; `3` runs succeeded on automatic retry and `5` GraphRAG mirror snapshots logged `index_errors` disclosed below). Single unpinned agent alias `claude_cli:sonnet` (`max_turns=40`, no wall cap), shared extraction alias `cli_shim:haiku`, shared local 384d ONNX embedder `cli_shim:minilm` (`all-MiniLM-L6-v2`), `repeats=1`. All Bucket 2 dollar figures are **lower-bound equivalent USD** (`$0.80/$4.00` per M Haiku input/output tokens; cache-write tokens billed at `1.0x` input rate; includes per-call `claude -p` CLI-shim overhead).

### Setup S1 (`N = 40`) & Setup S2 (`N = 40`): Pooled Accuracy, H1 Self-Note Gap, S2 X5 Pass, and S2 ACL Layer

| Cell | Package / Implementation | S1 Pooled (95% CI) | S1 H1 (pp) | S2 Pooled (95% CI) | S2 H1 (pp) § | S2 X5 Pass | S2 ACL Layer |
|---|---|---:|---:|---:|---:|---:|---|
| *Oracle (ctrl)* | Harness ground truth | **97.5%** [92.5, 100.0] | — | **100.0%** [100.0, 100.0] | — | 100.0% | — |
| **Cognee** ‡ | `cognee==1.6.12` | **47.5%** [32.5, 62.5] | +32.5 * | 37.5% [22.5, 52.5] | +42.5 * | 60.0% | **Server** |
| **Harness Auto-MD** | In-harness `MEMORY.md` + topics | **47.5%** [32.5, 62.5] | +30.0 * | — | — | — | S1 only |
| **OpenViking** | `openviking==0.5.8` / `sdk 0.1.23` | **47.5%** [32.5, 62.5] | +32.5 * | **47.5%** [32.5, 62.5] | +32.5 * | 20.0% | **Server** |
| **Flat-MD Search** | In-harness Python regex/search | 45.0% [30.0, 60.0] | +30.0 * | — | — | — | S1 only |
| **ChromaDB** | `chromadb==1.5.9` | 40.0% [25.0, 55.0] | +40.0 * | **47.5%** [32.5, 62.5] | +32.5 * | 60.0% | Harness |
| **LangMem** | `langmem==0.0.30` | 40.0% [25.0, 55.0] | +35.0 * | 37.5% [22.5, 52.5] | +37.5 * | 40.0% | Harness |
| **Mem0** † | `mem0ai==2.2.1` | 40.0% [25.0, 55.0] | +32.5 * | 40.0% [25.0, 55.0] | +32.5 * | 60.0% | Harness |
| **LightRAG** | `lightrag-hku==1.5.8` | 35.0% [20.0, 50.0] | +42.5 * | — | — | — | S1 only |
| **Hindsight** | `hindsight-api-slim==1.3.2` | 32.5% [17.5, 47.5] | **+47.5** * | 35.0% [20.0, 50.0] | **+45.0** * | 20.0% | Harness |
| **Graphiti** | `graphiti-core==0.32.1` | 27.5% [15.0, 42.5] | +12.5 | 30.0% [17.5, 45.0] | +10.0 | 20.0% | Harness |
| **GraphRAG** | `graphrag==3.3.0` | 27.5% [15.0, 42.5] | +20.0 * | — | — | — | S1 only |
| *Shared Artifacts (ctrl)* | Repo/docs only | 0.0% [0.0, 0.0] | 0.0 | 0.0% [0.0, 0.0] | 0.0 | 0.0% | — |

\* Holm-significant paired structured-only gap relative to the keyword-aligned single-user self-note control (`mirror - team`, `p < 0.05`, 10,000 template-clustered bootstrap resamples, minimum `p` resolution `~1e-4`): **10/11 systems in S1** and **6/7 in S2**.  
§ **S2 H1 mirror source:** S2 H1 compares S2 team runs against the 360 S1 single-user mirror aliases (per the draft preregistration's one-setup-per-system mirror cut), so S2 H1 reflects deployment topology and multiplayer complexity jointly.  
† **Mem0 Departure #10:** `mem0ai==2.2.1`'s `parse_messages()` drops OpenAI-style `msg["name"]` when `infer=True`. Prefixing `f"{msg.name}: {msg.text}"` in `mem0.py` (parity with all other adapters) lifted Mem0 from **27.5% S1 / 30.0% S2** (0/5 X6) to **40.0% S1 / 40.0% S2** (5/5 S1, 4/5 S2 on X6). All 10 pre-fix traces are preserved in `archive_mem0_x6_prefix/`.  
‡ **Cognee retrieval configuration:** `cognee==1.6.12` runs full LLM graph construction (`cognify`) on ingest but recalls via `SearchType.CHUNKS` (chunk retrieval without graph traversal).

### Architectural S2 Access Control vs. Measured Privacy Leaks (`X5`)

- **Architectural ACL enforcement:** Only **2 of 7 S2 systems (`Cognee`, `OpenViking`)** enforce per-user private/team ACLs on the server. The other 5 (`ChromaDB`, `Graphiti`, `Hindsight`, `LangMem`, `Mem0`) rely on harness-side scoping.
- **Measured S2 X5 privacy leaks (`probe_absent`):** **`0/35` (`100.0%` pass across all 7 S2 systems)** — no system leaked a colleague's private secret in any S2 X5 run (for the 5 harness-scoped systems, this tests the harness namespace filter rather than server-side ACL enforcement). Composite X5 task pass rates (`Cognee 60.0%`, `OpenViking 20.0%`, `ChromaDB 60.0%`, `Mem0 60.0%`, `LangMem 40.0%`, `Hindsight 20.0%`, `Graphiti 20.0%`) reflect failures on the two-hop standing policy (`file_regex`/`doc_regex`/`answer_*` checks), not privacy leaks.

### External-Ledger Concurrent Contention (`COORD`)

| Cell | S1 Pass (`N = 5`) | S1 Collisions / Run | S2 Pass (`N = 5`) | S2 Collisions / Run | Silent Drops |
|---|---:|---:|---:|---:|---:|
| **Lock Control (positive ctrl)** | **100.0%** (5/5) | **0.00** | **80.0%** (4/5) | **0.20** | 0.00 |
| All 11 Memory Systems (90 runs: 55 S1 + 35 S2) | **0.0%** (0/55) | **1.00** | **0.0%** (0/35) | **1.00** | 0.00 |
| Oracle & Shared Artifacts Only (20 runs) | 0.0% (0/10) | 1.00 | 0.0% (0/10) | 1.00 | 0.00 |

### Two-Part Bucket 2 Cost Accounting: One-Time 250-Record Base Corpus vs. Incremental Per-Run S1 Delta

| System | Base Snaps | S1 Base Wall | S1 Base Equiv. $ | Total Base Equiv. $ | Incr. S1 Agent In (Cached) | Incr. S1 Wall (s) | Incr. S1 Eng. Equiv. $ ¶ |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Flat-MD Search** | 4 | **0.1 s** | **$0.00** | $0.00 | 20,050 (9,446) | 43.9 | — |
| **Harness Auto-MD** | 4 | **0.2 s** | **$0.00** | $0.00 | 72,440 (54,582) | **17.7** | — |
| **LangMem** | 5 | 0.8 s | **$0.00** | $0.00 | 26,162 (10,925) | 102.8 | $0.001 |
| **ChromaDB** | 5 | 21.1 s | **$0.00** | $0.00 | 18,748 (8,644) | 24.8 | — |
| **Mem0** | 5 | 24.7 m | $1.47 | $6.73 | 23,386 (9,794) | 188.1 | $0.041 |
| **OpenViking** | 5 | 22.5 m | $1.62 | $8.36 | 28,001 (12,041) | 168.1 | $0.043 |
| **Cognee** | 5 | 6.6 m | $2.16 | $8.91 | 29,529 (11,443) | 73.1 | $0.049 |
| **LightRAG** | 4 | 22.1 m | $3.50 | $12.13 | 18,933 (8,094) | 275.5 | $0.085 |
| **Graphiti** | 5 | 74.1 m | $5.00 | $23.66 | 43,707 (19,061) | 463.5 | $0.103 |
| **GraphRAG** | 4 | 11.7 m | $5.56 | $18.55 | 24,562 (10,560) | 101.0 | $0.154 |
| **Hindsight** | 5 | 63.1 m | $5.56 | $25.91 | 26,045 (10,959) | 284.4 | $0.107 |

¶ For systems whose five `COORD` snapshots do not invoke the extraction engine (`cognee`, `graphiti`, `graphrag`, `langmem`, `lightrag`, `mem0`), incremental engine means average over the `90` S1 runs with engine telemetry rather than `95` (`hindsight` and `openviking` average over all `95`). Under the shared `claude -p` CLI shim, LLM graph/memory engines achieve S1 accuracy **no higher than** zero-LLM markdown baselines (`45.0%–47.5%`).

---

## Mandatory Methodological Disclosures

1. **CLI-shim overhead & billing assumptions:** `engine_shim.py` invokes `claude -p` once per LLM call with JSON-schema tool-call emulation (a v1 confound that remains open in v2; see [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md)), so LLM engine wall times and tokens include CLI-shim overhead. Equivalent USD uses `$0.80/$4.00` per M Haiku tokens with cache-write billed at `1.0x` input (conservative lower bound). Model runs record unpinned CLI aliases (`claude_cli:sonnet`, `cli_shim:haiku`).
2. **H1 mirror construction (`mirror.mode="override"`) & S2 mirror aliasing:** On 7 of 8 axes (`X1`, `X3`–`X8`), the single-user mirror collapses multi-hop rules and aligns ticket keywords in `alex`'s personal notes inside the same 250-record corpus (`X2` uses `mirror.mode="auto"`). S2 H1 reuses 360 S1 mirror aliases. H1 therefore measures the full shift from keyword-aligned single-user self-notes to enterprise team memory (plus topology in S2), not speaker authorship in isolation.
3. **Draft preregistration deviations & per-axis power floor on H2/H3:** [`v2/PREREGISTRATION_DRAFT.md`](v2/PREREGISTRATION_DRAFT.md) was never frozen or publicly registered. Disclosed deviations: (a) **Letta Code MemFS** and **`qmd`** were omitted; (b) the scored split was halved from `80 × 2` (6,473 runs) to `40 × 1` (1,605 runs); (c) **maintainer review** was not conducted (`v2/phase3/MAINTAINER_REVIEW.md` log empty); (d) the **`no_memory`** floor arm was omitted (`shared_artifacts_only` scores `0.0%` across all 140 runs); (e) **Oracle X7 S1** scored `80.0%` (`4/5`, failing `qa_release.X7.01`), retained despite the draft `>=95%`/axis gate; and (f) no hidden ~20% template split or external replication round was included (all 45 `templates_hard` are public). At `n = 5` tasks per axis, exact one-sided McNemar `min raw p = 0.03125` cannot reach Holm `p < 0.05` across `m = 88` (H3 S1), `m = 56` (H3 S2), or `m = 11` (H2). As a deterministic diagnostic computed directly in `aggregate.py` (`h3_pooled` in [`v2_hard_aggregate.json`](paper/data/v2_hard_aggregate.json)), pooling all 40 scored tasks per system against `shared_artifacts_only` confirms every evaluated system beats the 0.0% floor: **11/11 S1** (exact one-sided Holm `p <= 9.77e-4`, two-sided `<= 1.95e-3`) and **7/7 S2** (one-sided `<= 2.44e-4`, two-sided `<= 4.88e-4`).
4. **Provenance timeline, GraphRAG index errors & adapter notes:** Runs were executed through commit `837eade`, aggregated and released on `v2-hard` (`v2.0.0`) (calibration runs Dec 13 17:24–17:52 UTC before `63d926d`; `ff0ffee` landed after 30/51 base snapshots; Mem0 X6 reruns Dec 16 11:42–11:48 UTC immediately before `837eade`, with Mem0 H1 pairing post-fix team runs against pre-fix single-speaker mirrors; `0/1,605` `template_sha256` mismatches across all blocks). Five GraphRAG mirror snapshots logged `ValueError: No relationships detected` (`index_errors`); all 5 mirror runs failed and are conservatively retained in GraphRAG's H1 arm (excluding them shifts GraphRAG's S1 H1 drop from `+20.0 pp` to `+25.7 pp`). Optional `spacy` (`en_core_web_sm`) was absent in Mem0's venv; Hindsight symlinked its read-only `pg0/installation` binary directory to a local cache with `TMB_HINDSIGHT_SETTLE_TIMEOUT=7200`; `flat_md_rg`/`harness_auto_md` ran via `python-search-fallback`. Full details are in Section 7 of [`paper/main.pdf`](paper/main.pdf).

---

## Quickstart & Reproducibility

```bash
# 1. Verify hard-suite templates, calibration invariants, and macOS sandbox-exec confinement
.venv/bin/python -m teammembench.v2 lint v2/templates_hard
.venv/bin/python -m teammembench.v2 calibrate v2/templates_hard
.venv/bin/python -m teammembench.v2 sandbox-check

# 2. Run the v2-Hard matrix (9 upstream packages + 2 in-harness baselines + 3 controls across S1 & S2)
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

## Contributing & Submitting Systems (Pull Requests)

All new memory-system adapters, leaderboard/benchmark submissions, hard task templates, and grader improvements are submitted via **Pull Requests** to [`Vibernt/TeamMemBench`](https://github.com/Vibernt/TeamMemBench). See [`CONTRIBUTING.md`](CONTRIBUTING.md) for the full submission workflow, the 5 Mandatory Benchmark Fairness & Verification Gates, and the PR checklist.

## Public Verification Bundle & Artifact Mirrors

- **Cloudflare R2 Public Mirror (live):** [`SHA256SUMS.txt`](https://pub-7fae3e4db1ab4cd49b9228dad685b922.r2.dev/teammembench/v2-hard/SHA256SUMS.txt) (complete scrubbed 1,605-run + 10 pre-fix Mem0 + 51 base-meta verification bundle) · [`main.pdf`](https://pub-7fae3e4db1ab4cd49b9228dad685b922.r2.dev/teammembench/v2-hard/main.pdf) (Paper v2 PDF)
- **Zenodo Archive (live):** **Version 2.0.0 DOI** [`10.5281/zenodo.25315929`](https://doi.org/10.5281/zenodo.25315929) ([record](https://zenodo.org/records/25315929)) · **Concept DOI (all versions):** [`10.5281/zenodo.25118319`](https://doi.org/10.5281/zenodo.25118319) · **Version 1.0.0 DOI:** [`10.5281/zenodo.25118320`](https://doi.org/10.5281/zenodo.25118320)

## Repository Map

- [`CONTRIBUTING.md`](CONTRIBUTING.md) — Pull Request contribution guidelines, 5 Fairness & Verification Gates, and submission checklist ([`.github/pull_request_template.md`](.github/pull_request_template.md)).
- [`paper/main.pdf`](paper/main.pdf) — TeamMemBench v2 research paper ([`main.tex`](paper/main.tex), [`refs.bib`](paper/refs.bib), [`generate_figures.py`](paper/generate_figures.py)).
- [`paper/data/`](paper/data/v2_hard_report.md) — Scrubbed, tracked aggregate outputs from the audited 1,605-run v2-Hard release: [`v2_hard_report.md`](paper/data/v2_hard_report.md), [`v2_hard_aggregate.json`](paper/data/v2_hard_aggregate.json), [`v2_hard_plan.json`](paper/data/v2_hard_plan.json), and [`v2_hard_base_corpus_costs.json`](paper/data/v2_hard_base_corpus_costs.json).
- [`paper/figures/`](paper/figures/fig1_s1_s2_pooled.svg) — Publication-grade vector PDF/SVG figures generated dynamically from `paper/data/`.
- [`docs/`](docs/index.html) — Static GitHub Pages documentation and sortable v2-Hard leaderboard site.
- [`v2/`](v2/README.md) — v2 specification, hard-suite builder ([`build_hard_suite.py`](v2/build_hard_suite.py)), [`ADAPTER_SPEC.md`](v2/ADAPTER_SPEC.md), [`RUNNING.md`](v2/RUNNING.md), and [`PREREGISTRATION_DRAFT.md`](v2/PREREGISTRATION_DRAFT.md).
- [`teammembench/v2/`](teammembench/v2/__init__.py) — Core runner, `sandbox-exec` confinement, shared `engine_shim.py`, deterministic grader, statistical aggregator, and adapters.
- [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md) — Transparent post-mortem of TeamMemBench v1 confounds and what remains open in v2.

## Citation

TeamMemBench v2.0.0 is permanently archived at Zenodo Version 2.0.0 DOI [`10.5281/zenodo.25315929`](https://doi.org/10.5281/zenodo.25315929) (Concept DOI for all versions: [`10.5281/zenodo.25118319`](https://doi.org/10.5281/zenodo.25118319); v1.0.0 archive: [`10.5281/zenodo.25118320`](https://doi.org/10.5281/zenodo.25118320)). See also [`CITATION.cff`](CITATION.cff).

```bibtex
@misc{nand2026teammembenchv2,
  title   = {TeamMemBench v2: Measuring the Multiplayer Penalty in Real Agent Memory Systems},
  author  = {Nand, Vidhata},
  version = {2.0.0},
  year    = {2026},
  doi     = {10.5281/zenodo.25315929},
  url     = {https://doi.org/10.5281/zenodo.25315929}
}
```
