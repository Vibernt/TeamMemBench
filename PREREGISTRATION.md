> **v1.0.0 Legacy Document (Archived):** This file is the historical TeamMemBench v1 draft preregistration (`4d7f6c3`) and is superseded by **TeamMemBench v2 (`v2-Hard`)**. See [`v2/PREREGISTRATION_DRAFT.md`](v2/PREREGISTRATION_DRAFT.md), [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md), and Section 7.2 of [`paper/main.pdf`](paper/main.pdf).

# TeamMemBench Pre-Registration (DRAFT — NOT FROZEN)

> **Deviations not disclosed in v1.** The v1 paper departed from this preregistration (agent model, task count, harness and model matrix, background mode, and four dropped systems), and graders changed after early runs. These deviations are listed in [KNOWN_ISSUES.md](KNOWN_ISSUES.md). v2 will be preregistered on an independent registry before its frozen run; this file is kept unchanged below as the historical v1 record.

> **STATUS: DRAFT / NOT FROZEN.** Per benchmark governance, this file remains unlocked until:
> 1. All 150 tasks (`50` Coding, `50` QA & Release Ops, `50` Conversational & Planning) pass self-check and static validation.
> 2. Exact Anthropic API snapshot ID for `claude-haiku-5-5` (`effort="high"`) and exact cross-vendor Tier-2 judge snapshot ID (`gpt-5.6-luna` / `gpt-5.4` at `temperature=0`) are confirmed and pinned by the Owner.
> 3. `FREEZE_MANIFEST.json` is generated over the locked corpus, sandboxes, and grader code.

## Locked Scope Parameters (Owner-Approved 2026-12-09)

- **Benchmark Name:** `TeamMemBench` (`https://github.com/Vibernt/TeamMemBench`, MIT licensed)
- **Suite Split:** `150` tasks total (`50` Track 1 Coding + `50` Track 2 QA & Release Ops + `50` Track 3 Multi-Person Team Conversations & Planning)
- **Default Runner Model (Pin-Ready):** `claude-haiku-5-5` (Anthropic dateless API ID `claude-haiku-5-5`, `output_config: {"effort": "high"}`, `temperature: 0.0`), `--model` pluggable
- **Cross-Vendor Tier-2 Judge (Pin-Ready):** OpenAI `gpt-5.6-luna` (default, released `2026-07-09`, `temperature: 0.0`) or `gpt-5.4-2026-03-05` (exact date-pinned snapshot of `gpt-5.4`, `temperature: 0.0`), atomic `YES`/`NO` only, Track 3 open-ended prose only, reported separately from Tier-1 Deterministic Score
- **Stratified Pilot Slice:** [`slices/pilot_15.json`](slices/pilot_15.json) (`15` tasks — `1` per subcategory across `5` Coding / `5` QA / `5` Conversational & Planning)
- **Backends Under Test (Table 1 — Controlled Same-Model Matrix, `claude-haiku-5-5`):** `no_memory`, `flat_md_rg`, `harness_auto_md` (built-in 200-line `MEMORY.md` auto-injection default), `chroma_rag` (Apache-2.0 pure local vector RAG), `mem0_oss` (Apache-2.0 self-hosted `mem0ai`; avoids Mem0 Cloud ToS §2.3 competitive-benchmark restriction), `graphiti` (Apache-2.0 bi-temporal KG), `cognee` (Apache-2.0 local KG+vector), `hindsight` (MIT reflective banks), `langmem` (MIT LangGraph store), `letta` (Apache-2.0 archival passages), `openviking` (external `viking://` context DB), `supermemory` (with optional `mem0` cloud adapter available for vendor-authorized submissions)
- **Pre-Launch Neutral 3D Baseline Matrix (`Memory System × CLI Harness × Small vs Large Model`):** 11 OSS/local memory systems (`no_memory`, `flat_md_rg`, `harness_auto_md`, `chroma_rag`, `mem0_oss`, `graphiti`, `cognee`, `hindsight`, `langmem`, `letta`, `openviking`) across 3 CLI harnesses (`antigravity`, `codex_cli`, `claude_code`) × 2 model tiers (`small`, `large`), with strict `0o700` auth-only `/tmp` isolation, atomic checkpoint/resume (`exit 75`), split latency reporting, and 3-bucket published-rate equivalent cost accounting.
- **Background Seeding Mode:** `--background-mode shared` (`400` deterministic standing `org` enterprise records seeded once per suite, SHA-256 pinned in `run_manifest.json`, searched symmetrically by every adapter alongside task-scoped `repo`/`personal` records)
- **Grading:**
  - **Tier 1:** 100% deterministic programmatic grader (`~85–90%` of assertions; 100% of Track 1, Track 2, ACL, Canary, Drift, Injection, Concurrency)
  - **Tier 2:** Cross-vendor OpenAI (`gpt-5.6-luna` / `gpt-5.4` pending exact snapshot pin) at `temperature=0`, atomic `YES`/`NO` only, Track 3 open-ended prose only, reported separately from Tier-1 Deterministic Score
- **Bootstrap:** `10,000` stratified resamples over the 3 tracks (`50 / 50 / 50`), fixed seed `20261209`

---

## Post-Preregistration Addendum — TeamMemBench v2.1 Ontology & Governance Extension (2026-12-21)

> **Historical integrity note:** All historical v1 draft claims above and v2.0.0 (`v2-Hard`, Zenodo `10.5281/zenodo.25315929`) primary metrics are retained verbatim without modification. On `2026-12-21`, three post-preregistration v2.1 diagnostic extensions were added alongside the unchanged primary metrics (see [`SCORING.md` §4](SCORING.md) and [`v2/ADAPTER_SPEC.md`](v2/ADAPTER_SPEC.md)):
> 1. **GateMem Multiplicative Governance Score (`gov_score`):** `gov_score = utility * (1.0 - access_violation_rate) * (1.0 - forgetting_failure_rate)`, reported alongside `pooled_rate` and `overall` so leaky or non-forgetting systems cannot score high via unscoped recall.
> 2. **Mandatory Non-Neural Lexical Baseline (`plain_bm25`):** In-harness standard Okapi BM25 (`k1=1.5, b=0.75`) baseline with strict input/metadata parity across `S1`, `S2`, and `S3` (plus optional diagnostic-only unscoped negative control `plain_bm25_flat`).
> 3. **Four Multiplayer Failure-Mode Diagnostic Slices (`v2/templates_v2_1_diagnostic/`):** Deterministic evaluation templates (`0` LLM judge calls, `100%` `oracle` positive-control solvability) covering Indirect Existence-Leak Probes (*GateMem*), Cross-Role Vocabulary Collisions (*GroupMemBench*), Cross-Teammate Supersession Reversals (*COLLABMEM*), and Sibling-Branch / Unverified Noise Isolation (*CoMemBench*).
