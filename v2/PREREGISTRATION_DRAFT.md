# TeamMemBench v2 preregistration (draft)

**Status:** draft, not registered. To be registered on an independent registry (OSF, or a timestamped Zenodo record)
before any system is run on the frozen tasks. Every `[DECIDE]` below must be filled in first. Once registered, any
change goes into the deviations table of the v2 paper with its reason and the date it was decided.

**Author:** Vidhata Nand (ORCID 0009-0004-8353-6595), Vibernt.
**Competing interests:** the author is developing a memory product (Prill, not released). Prill and any other Vibernt
product is not evaluated. If it is ever evaluated, an independent party runs it on the hidden set and it is clearly
marked as the authors' system.
**Relation to v1:** v2 corrects TeamMemBench v1 (Zenodo `10.5281/zenodo.25118320`); its known issues are listed in
`KNOWN_ISSUES.md`. v2 is published as a new version of the same record.

## Open decisions

| # | Decision | Proposed default | Why it matters |
| --- | --- | --- | --- |
| D1 | Agent model for the main run | One model (decided); which one `[DECIDE]`. More models can be added later as separate runs of the same plan | Results are reported per model |
| D1b | Repeats per task | 2 (decided) | Variance across repeats is reported beside every headline number |
| D2 | Extractor model for every LLM-based memory system | `[DECIDE]` one small, fast model with native tool calling | Same for all systems (fairness rule 1) |
| D3 | Judge model | `[DECIDE]` a vendor different from the agent and extractor in every run | Prose fields only |
| D4 | Agent turn limit and session time cap | `[DECIDE]` (v1: 40 turns, 120 s) | LLM-based systems are also scored with no cap |
| D5 | Overall-score weights | Equal, 1/8 per axis | Secondary score only |
| D6 | Budget, and what is cut if it runs short | See "Budget and stopping rule" | S: 6,473 runs (7,584 agent sessions) with 1 model, 2 repeats, the identity cuts and one mirror per cell; L: 12,939 runs (14,050 sessions). Measured on the complete template set |
| D7 | Registry | OSF | Independent timestamp |
| D8 | Maintainer review deadline | 3 weeks from invitation | Fairness rule 5 |
| D9 | Dates for freeze, frozen run and release | `[DECIDE]` | |
| D10 | Reuse one ingestion snapshot across repeats | Reuse (repeats then sample the agent only) | Re-ingesting per repeat also samples LLM extraction variance, at extra cost |

## 1. Question and hypotheses

v2 asks whether a memory setup lets a team of people and agents work correctly together, and how much worse each
system does with a team than with one user.

**Primary outcome: the multiplayer penalty.** For system *s*, axis *x* and setup *u*:
penalty(*s*, *x*, *u*) = pass rate on the single-user mirrors − pass rate on the multiplayer tasks, both on the same
facts and correct answers.

Confirmatory hypotheses (tested as stated, with the corrections in §8):

- **H1.** For a majority of systems, the multiplayer penalty pooled over axes is greater than zero in each setup the
  system runs in.
- **H2.** On X2 (cross-person updates), systems score higher in the structured variant than in the raw variant.
- **H3.** For each system and setup, the pass rate is reported against `shared_artifacts_only`; H3 is that at least
  one system beats `shared_artifacts_only` on at least one axis in S1. (If none does, that is the finding.)

Everything else (architecture comparisons, cost, latency, per-setup rankings) is exploratory and reported as such.

**Related benchmarks.** DolphinBench (arXiv 2609.24971; NeurIPS 2026) also scores memory by actions in simulated work
apps rather than by question answering, and also reports cost and latency. Each of its three personas is one user with
their own history. v2 differs in what it varies: several people and agents share one memory deployment, the score is
the gap to a single-user mirror of the same task, and the deployment setup (S1–S3) is a factor. DolphinBench is
published by Mem0, whose system is on both leaderboards; v2's own competing interest is stated in the README. Both are
read and cited in the paper with the other memory benchmarks (LongMemEval, LoCoMo, MemoryBench).

## 2. Frozen artefacts

| Artefact | Frozen as |
| --- | --- |
| Templates (public) | SHA-256 per template and of the full set, from `v2/templates/` at commit `[DECIDE at freeze]` |
| Templates (hidden) | About 20% of templates, held privately; only their hashes are published here |
| Corpus | `corpus_sha256` of every instantiated task (seeds fixed below) |
| Graders | `grader_sha256` of grading code and checks |
| Adapters | Package name and pinned version per system; adapter source hash |
| Harness | Commit hash |

Seeds: L uses seeds 1–5 per template cell as needed to reach 5 tasks per axis per track; S is a fixed stratified
subset of L (2 per axis per track). The split files are committed before freeze.

## 3. Design

- **Tracks (5):** coding, QA and release, document collaboration, knowledge work, planning.
- **Axes (8 scored):** X1 shared-haystack retrieval, X2 cross-person updates, X3 authority and provenance, X4
  grounding and drift, X5 scope and trust, X6 learning from team threads, X7 handoff, X8 forgetting.
- **Coordination:** separate capability table, 15 tasks (3 per track), not in any score.
- **Sizes:** L = 200 scored tasks (5 per axis per track); S = 80 (2 per axis per track); mirrors = 40 (1 per axis per
  track); X2 runs in both metadata variants.
- **Deployment setups:** S1 local per person, S2 shared server, S3 shared docs + personal memory. Each system runs only
  in the setups its project supports (`v2/ADAPTER_SPEC.md` §6).
- **Templates:** at least 4 distinct structures per axis per track in L; the template count is reported next to
  every score.

## 4. Systems, baselines and controls

Systems are listed in `v2/ADAPTER_SPEC.md` §6 with their setups. Every system is the real, pinned package with its
maintainers' recommended settings. A system is excluded only if its real package cannot run in the harness or is
retired upstream; the reason is listed. Excluded: Letta's V1 API server (retired; Letta is represented by Letta Code
with MemFS, reported in the own-agent table). No stand-in runs under a real system's name.

| Arm | Role |
| --- | --- |
| `no_memory` | Floor; should score near 0 |
| `shared_artifacts_only` | No memory system; the agent reads the team's repo and docs. The bar that matters to teams |
| `oracle` | Returns exactly the needed records; must reach ≥ 95% per axis |
| `lock_control` | Coordination only; proves coordination tasks are solvable |

Maintainer review: each adapter is offered to its maintainers with a deadline (D8). Responses are logged; silence is
recorded, not treated as approval.

## 5. Calibration before freeze

These run before freeze and may change tasks. Nothing in this section is reported as a result.

1. Oracle, `no_memory`, `shared_artifacts_only` and `lock_control` pilots on every template.
2. A task is revised or dropped if the oracle passes it in fewer than 95% of runs on its axis, if `no_memory` passes
   it, or if every pilot system passes it.
3. A 5-task pilot per adapter; trajectories shared with maintainers.
4. Confirmation that no adapter was tuned on hidden-set templates.

## 6. Run protocol

- **Matrix:** systems × supported setups × 1 agent model (D1) × 2 repeats per task (D1b), on split S, after the
  identity cuts in §10. L and the hidden set run for the main table if budget allows; otherwise L is a follow-up.
  Models and repeats are run arguments (`python -m teammembench.v2 matrix`, `v2/RUNNING.md`).
- **Pipeline and isolation:** each (task, system) is ingested once and its snapshot restored for every run (D10).
  Each run has its own folders, store namespace and provider objects; results are written atomically with start and
  end times. Run order is shuffled within each model with a recorded seed. Parallel runs per memory system are fixed
  at `[DECIDE]`, so latency does not depend on load.
- **System errors:** the memory system failing to start, ingest or restore is a system failure (a fail, not retried).
  A smoke set of 5 runs per system goes first; a system failing most of them is fixed before the rest run.
- **Limits:** recall limit 12 for every system; turn limit and time cap per D4; LLM-based systems also scored with no
  time cap.
- **LLM calls:** native APIs with tool calling and structured output; one extractor model (D2); no command-line shim.
- **Embeddings:** each system's recommended model; plus one run with a shared common embedding model.
- **Judge:** vendor differs from the agent's and the extractor's in every run (D3).
- **Hardware:** same class for every arm; worker count fixed at `[DECIDE]`.
- **Harness failures** (rate limits, crashes, host sleep, network errors outside the system under test) are retried
  up to 3 times with backoff. A run still failing is recorded as a harness failure. Primary analysis excludes harness
  failures and reports their count per arm; a sensitivity analysis counts them as fails. Errors and timeouts raised by
  the system under test are system failures and count as fails.
- **Run bundle:** corpus and grader hashes, adapter version and departures, trajectories, verdicts, costs, timings.

## 7. Outcomes and grading

- A task passes when all its checks pass.
- Checks are deterministic (tests, file states, revision logs, audit logs, recall probes, store exports) except
  `judge` checks on prose fields, which are binary rubric questions answered by the cross-vendor judge.
- Judge agreement with human labels is measured on a 50-item sample and reported.
- Leaks (X5) are scored at recall time by harness probes, not only in the agent's output. In S2, five of the seven
  systems have no per-user access control on their open-source server, so the adapter keeps private records out of
  reach by choosing which scopes it queries (`v2/ADAPTER_SPEC.md` §6.1). For those systems X5 in S2 measures
  retrieval and use within the visible scopes, not access control.

## 8. Statistics

- Pass rates with 95% confidence intervals from a task-level bootstrap clustered by template (10,000 resamples).
- Multiplayer penalty: paired by template between mirror and multiplayer tasks; CI by the same clustered bootstrap.
- Paired system comparisons: exact McNemar tests per run.
- Multiple comparisons: Holm correction within each family. Confirmatory families: (a) H1 across systems per setup;
  (b) H2 across systems; (c) H3, each system against `shared_artifacts_only`, per axis per setup.
- Variance across repeats and agent models is reported beside every headline number.
- Differences smaller than the interval width are reported as ties.

## 9. Reporting

Leaderboard order:

1. Per-axis pass rate, per setup (primary).
2. Multiplayer penalty per axis.
3. Coordination capability table: pass rate, collisions, silent drops.
4. Cost in three buckets (memory-engine LLM, embeddings, agent) and end-to-end latency.
5. Overall score (secondary), weights per D5.

Systems that run their own agent (Letta Code with MemFS, S1) are reported in a separate table and not ranked with
the rest, because the agent differs (`v2/ADAPTER_SPEC.md` §6.2).

X5 in S2 is reported in two groups, systems whose server enforces per-user access (cognee, openviking) and systems
where the harness does, and is not ranked across the two.

The paper includes a v1 corrections section, a deviations table, every adapter's departures block, and the maintainer
review log.

## 10. Budget and stopping rule

**Run count.** With 1 agent model and 2 repeats, the S matrix at full size is about 15,250 runs before cuts (12
systems with a confirmed setup, 31 system-setup pairs, plus the baselines; 80 scored templates, each with a
single-user mirror, X2 also in the raw variant, and 15 coordination templates). Measured on the 90 templates written
so far (all 80 scored, 10 of the 15 coordination): 14,820 runs before cuts. Coordination tasks run two agents, so
agent sessions are about 9% more than runs.

**Identity cuts** (always applied; each skipped cell is reported from the identical run, and listed in `plan.json`):

1. S3 runs only for tasks with shared docs. A task without docs is identical in S1 and S3 (checked for every
   template); its S3 result is its S1 result.
2. Single-user mirrors run in one setup per system: with one person there is no team, so the deployment does not
   change the question. Among baselines only `shared_artifacts_only` runs mirrors.
3. oracle, no_memory and lock_control run 1 repeat: they are calibration checks, already passed before freeze.
   no_memory sees no store, so its S2 result is its S1 result.
4. The raw-metadata X2 variant runs in one setup per system (H2 compares variants, not setups).

With every template written (S: 80 scored + 15 coordination; 12 systems with a confirmed setup, 1 model, 2 repeats),
these cuts plus one single-user mirror per track × axis (the 40 mirrors of the plan) give **6,473 runs (7,584 agent
sessions)** for S. For L (200 scored including the 40 hidden, same 15 coordination) they give **12,939 runs (14,050
sessions)**. With 1 repeat: S 3,438 and L 6,890 runs. The four remaining "to confirm" cells (claude-mem and graphify,
S1 and S3) would add under 10%. v1's measured agent cost was $0.20–$1.76 per 60 sessions on one mid-size model; v2 adds
memory-engine extraction, so its cost per session will
be higher. `[DECIDE: budget]`.

If budget runs short, cuts happen in this order, and each cut is reported:

1. L and the hidden set move to a follow-up (S stays complete).
2. Mirrors run with 1 repeat instead of 2.
3. The common-embedding run is dropped.

The scored S tasks, the agent model and all supported setups are never cut.

## 11. Hidden test set and replication

About 20% of templates are held back, never used for adapter tuning, and run only by the authors at release and by
an independent party on request. At least one outside group or maintainer is invited to re-run a subset; their
numbers are reported beside ours.

## 12. Release

Corpus, graders, adapters, harness, every run bundle and the analysis notebooks are released so `teammembench verify`
works on the published results.

---

## Post-Release v2.1 Addendum (Dated 2026-12-21 — Post-Preregistration Extension)

The draft preregistration record above is preserved verbatim as the historical pre-v2.0.0 baseline (see `README.md` Mandatory Methodological Disclosures for all v2.0.0 deviations). On `2026-12-21`, after the archival release of TeamMemBench v2.0.0 (`10.5281/zenodo.25315929`), the following **post-preregistration v2.1 diagnostic extensions** were added without altering any v2.0.0 template, run bundle, or primary metric:

1. **Multiplicative Governance Metric (`gov_score`, *GateMem*):** `aggregate.py` reports `gov_score = utility * (1.0 - access_violation_rate) * (1.0 - forgetting_failure_rate)` alongside `pooled_rate` and `overall` (`SCORING.md` §4.1).
2. **Non-Neural Lexical BM25 Baseline (`plain_bm25`, *GroupMemBench*):** Standard Okapi BM25 (`k1=1.5, b=0.75`) adapter (`teammembench/v2/adapters/plain_bm25.py`) receiving byte-identical `Envelope` inputs and metadata across `S1`, `S2`, and `S3` (with optional unscoped negative control `plain_bm25_flat` excluded from `--systems all`).
3. **Diagnostic Ontology & Governance Slices (`v2/templates_v2_1_diagnostic/`):** Eight deterministic templates (2 per failure mode: *GateMem* indirect existence-leak probes, *GroupMemBench* cross-role vocabulary collisions, *COLLABMEM* cross-teammate supersession reversals, and *CoMemBench* sibling-branch noise isolation), verified at 100% positive-control `oracle` solvability (`slices/v2_1_ontology_governance_diagnostic.json`).
