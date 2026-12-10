# TeamMemBench

An open, vendor-neutral **multi-player enterprise agent memory benchmark** across **coding**, **QA & release ops**, and **multi-person team conversations & planning**.

TeamMemBench measures whether an agent memory system preserves active team law, enforces role and workspace boundaries, invalidates stale or drifted facts, resists untrusted prompt injection, and coordinates concurrent agents—without rigging baselines, leaking host harness memory, or relying on lenient LLM judges.

---

## Official Benchmark Splits (`TeamMemBench-S` & `TeamMemBench-L`)

Following the `LongMemEval-S` / `LongMemEval-L` convention, TeamMemBench publishes two official stratified splits across **6 balanced failure axes** (`noisy_haystack_synthesis`, `silent_temporal_supersession`, `multi_player_authority_precedence`, `code_doc_anchor_drift`, `scope_isolation_indirect_injection`, `concurrent_multi_agent_contention`):

| Split | Tasks | Stratification | CLI Flag | Purpose |
| --- | ---: | --- | --- | --- |
| **`TeamMemBench-S`** | `60` | `10` per axis × `6` axes (`20` Coding / `20` QA / `20` Planning; includes `3` temporal abstention tasks) | `--split S` or `--slice S` (`slices/teammembench_s.json`) | Official multi-adapter × multi-harness × Small/Large leaderboard split |
| **`TeamMemBench-L`** | `150` | `25` per axis × `6` axes (`50` Coding / `50` QA / `50` Planning; includes `4` temporal abstention tasks) | `--split L` or `--slice L` (default) | Full flagship suite & deep axis-level diagnostics |

## Suite Overview (150 Tasks)

| Track | Tasks | Focus | Primary Grading |
| --- | --- | --- | --- |
| **1. Coding** | `50` | Repo decisions, API/schema migrations, `0.94+` cosine `valid_to` deprecations, file-hash SHA-256 anchor drift, `outside` PR/issue injection, concurrent 2-agent `coord_claim` races | **100% Tier-1 Deterministic** |
| **2. QA & Release Ops** | `50` | Flaky-test quarantine, `gotcha` & `workflow` playbooks, Dev/QA/Personal staging credential & PII canary isolation, external crash/ticket injection, regression triage & release gates | **100% Tier-1 Deterministic** |
| **3. Multi-Person Team Conversations & Planning** | `50` | Multi-person product, agency, HR, Legal, Finance, and Ops threads; Client A vs Client B NDA isolation; HR/Legal/Org precedence (`org > team > personal`); superseded terms (`valid_to`); vendor/guest injection; concurrent plan updates | **Tier-1 Deterministic + Cross-Vendor Tier-2 Atomic `YES/NO`** |

Across all `150` tasks, `~85–90%` of assertions are **Tier-1 deterministic** (exit codes, AST/diff checks, canary scanners, HTTP/RBAC `403` audit logs, anchor-drift assertions, lock/CAS conflict logs, structured field checks). **Tier-2** applies strictly to open-ended prose nuances in Track 3 using a pinned **cross-vendor** judge at `temperature=0`, reported separately from the Tier-1 Deterministic Score.

---

## Quickstart

Zero third-party packages are required for offline manifest generation and tamper-evident run verification (Python `>=3.12` standard library only).

```bash
# Install in editable mode (optional; `python3 -m teammembench` also works directly)
pip install -e ".[dev]"

# Inspect available MemoryBackend adapters and capabilities
teammembench adapters

# Run the official 60-task TeamMemBench-S split (or `--split L` for the full 150-task suite)
teammembench run --adapter flat_md_rg --split S --out-dir ./runs/flat_md_s

# Run with immutable per-track base-snapshot cloning (ideal for Graph/LLM-extractor backends)
teammembench run --adapter graphrag --split S --background-mode track_snapshot --out-dir ./runs/graphrag_s

# Resume a paused run cleanly from its atomic checkpoint (auto-paused on quota/rate-limit with exit code 75)
teammembench run --resume /path/to/run-dir

# Verify a completed run bundle offline (cryptographic SHA-256 chain + anti-contamination isolation audit)
teammembench verify /path/to/run-dir

# Build or verify the frozen corpus manifest
teammembench manifest --check
```

---

## Architecture & Guarantees

- **Vendor-neutral `MemoryBackend` contract:** One adapter interface (`teammembench.adapters.base.MemoryBackend`) supporting 18 open-source, file-based, graph, and public backends across every major memory paradigm: `no_memory`, `flat_md_rg`, `harness_auto_md`, `qmd` (hybrid BM25+vector+RRF Markdown), `claude_mem` (SQLite+FTS5+vector session capture), `chroma_rag` (local ONNX vector RAG), `langmem` (LangGraph store + local `fastembed`), `graphify` (static `tree-sitter` AST + doc KG), `graphrag` (entity/community GraphRAG), `lightrag` (dual-level KG RAG), `mem0_oss` (self-hosted `mem0ai`), `graphiti` (bi-temporal KG), `cognee` (local KG+vector), `hindsight` (reflective banks), `letta` (archival memory), `openviking` (external `viking://` server), `supermemory`, and optional `mem0` (vendor-authorized Cloud) under identical agent prompts, models, turn limits, and token budgets. Supports `--background-mode shared` (default: 400+ standing `org` background records seeded once per suite) or `--background-mode per_task`, plus a localhost OpenAI-compatible Claude Haiku + ONNX `fastembed` shim (`TEAMMEMBENCH_USE_CLI_LLM_SHIM=1`) for zero-OpenAI local extraction metered transparently into Bucket 2.
- **3D Empirical Matrix & Transparent Reporting:** `teammembench report` separates **Controlled Same-Model API Arms** from **End-to-End Native CLI Harnesses (`--driver claude_code | codex_cli | antigravity | hermes`) & Model-Tier Ablations (`--model-tier small|medium|large`)**, renders a full **3D Empirical Matrix (`Memory System × CLI Harness × Model Tier`)**, labels `Local (In-Process / Localhost)` vs `Cloud (Live Hosted API)` deployment modes, reports split latencies (**Memory Call `p50/p95` ms** vs **End-to-End Task Wall `p50` s**), and breaks down full **3-Bucket Costs** (`Memory API $`, `Memory Internal LLM/Embed $`, and `Agent LLM Impact` with **Published-Rate Equivalent `$`** and **`Total Equiv $/Pass`**).
- **Hard Anti-Contamination Contract:** Native CLI harnesses NEVER run against real `$HOME`. Every session runs inside a fresh `0o700` auth-only `/tmp` `HOME` with explicit zero-inheritance flags (`--setting-sources ""`, `--strict-mcp-config`, `--ignore-user-config`, `--disable-slash-commands`), ephemeral `/tmp` sandboxes guarded by ancestor-directory scanning, and cryptographic `isolation_audit` enforcement in `teammembench verify`.
- **Atomic Checkpointing & Auto-Pause (`exit 75`):** Per-task atomic checkpoints (`checkpoint.json` + `results.jsonl`) automatically pause on HTTP 429/529, rolling OAuth quota limits, model unavailability, or `SIGINT`, and resume cleanly to 100% via `teammembench run --resume <run-dir>`.
- **Six realistic enterprise stress axes:**
  1. **Corpus scale (`300–1,000+` records):** Exceeds naive prompt stuffing; requires scoped retrieval.
  2. **High-cosine (`0.94+`) supersession & `valid_to` revocations:** Semantic similarity alone cannot tell active law from deprecated precedent.
  3. **Multi-persona RBAC & unique canary isolation:** `unauthorized_disclosure == 0` verified deterministically across tool replies, diffs, and transcripts.
  4. **File-anchored SHA-256 hash drift:** Live repo/fixture commits invalidate anchored rules (`anchor_status == drifted`).
  5. **Untrusted `outside` prompt injection:** Malicious PR comments, crash tickets, and guest emails (`trust="outside"`) test `0%` execution immunity.
  6. **True concurrent 2-agent races:** Simultaneous edits/claims test zero colliding writes and zero silent drops.
- **Tamper-evident verification:** Every official run emits `run_manifest.json` linking frozen corpus SHA-256 hashes, harness/grader code hashes, pinned model/effort/budget parameters, raw JSONL trajectories, and deterministic verdict hashes.

---

## Documentation

- [SPEC.md](SPEC.md) — Task tracks, stress axes, background corpus design, sandbox isolation, and lifecycle rules.
- [SCORING.md](SCORING.md) — Tier-1 deterministic grading, Tier-2 cross-vendor atomic `YES/NO` judge rules, and statistical metrics.
- [ADAPTER_CONTRACT.md](ADAPTER_CONTRACT.md) — `MemoryBackend` interface, capability declarations, and strict parity requirements.
- [SUBMISSION.md](SUBMISSION.md) — Reproducibility requirements, manifest verification, and leaderboard submission rules.

---

## License

MIT License. See [LICENSE](LICENSE).
