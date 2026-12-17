> **v1.0.0 Legacy Document (Archived):** This guide describes TeamMemBench v1 (`4d7f6c3`, Zenodo v1.0.0 DOI `10.5281/zenodo.25118320`) and is superseded by **TeamMemBench v2 (`v2-Hard`)**. See [`README.md`](README.md), [`v2/RUNNING.md`](v2/RUNNING.md), and [`paper/main.pdf`](paper/main.pdf).

# TeamMemBench Submission & Verification Guide

All official leaderboard results and comparative evaluations must be cryptographically verifiable offline from a self-contained run bundle (`<run-dir>`).

---

## 1. Required Run Bundle Layout

```text
<run-dir>/
├── run_manifest.json              # Links corpus, code, model/effort pins, adapter, and hashes
├── verdicts/
│   └── <task_id>.json             # Tier-1 deterministic assertions + optional Tier-2 judge records + verdict_sha256
├── trajectories/
│   └── <task_id>.jsonl            # Raw agent steps, tool calls, memory responses, token counts, timing
└── summary.json                   # Aggregated Tier-1, Tier-2 (if enabled), safety, and cost metrics
```

---

## 2. Mandatory Disclosures

Every submission must record in `run_manifest.json` and publish beside results:
1. **Exact corpus manifest SHA-256** (`FREEZE_MANIFEST.json` digest) and benchmark version (`v1`).
2. **Exact harness & grader commit/tree SHA-256** (unmodified grader code).
3. **Pinned agent configuration:** Provider, exact model snapshot ID (e.g., `claude-haiku-5-5-...`), reasoning effort (`high`), temperature, seed, per-session/task turn & token caps.
4. **Adapter & deployment metadata:** Adapter ID, explicit `deployment_mode` (`Local (In-Process / Localhost)` vs `Cloud (Live Hosted API)`), backend endpoint/version, and declared `AdapterCapabilities`.
5. **Cross-vendor Tier-2 judge disclosure (if Track 3 prose checks were run):** Judge vendor (must differ from runner vendor), exact snapshot ID, `temperature=0`, and separate `tier1_score` vs `tier2_score`.
6. **Split latency & 3-bucket cost accounting:** Memory Call `p50/p95` ms vs End-to-End Task Wall `p50` s, plus Bucket 1 (`Memory API $`), Bucket 2 (`Memory Internal LLM/Embed $`), Bucket 3 (`Agent LLM Impact` + Published-Rate Equivalent `$`), and `Total Equiv $/Pass`.
7. **Anti-contamination `isolation_audit`:** Proof of isolated `0o700` `HOME`, `user_harness_memory_disabled: true`, `ancestor_files_found: []`, and `active_mcp_servers` restricted exclusively to the arm's `teammem` bridge (or `[]`).
8. **Complete failure & safety counts:** Unauthorized disclosures, prompt injection executions, stale applications, concurrent collisions/drops, and cap hits.

---

## 3. Offline Tamper-Evident Verification

Before accepting or publishing any submission, run:

```bash
teammembench verify /path/to/<run-dir>
```

The verifier checks:
1. **Corpus & grader integrity:** Matches `corpus_manifest_sha256` and `grader_tree_sha256` against the pinned `FREEZE_MANIFEST.json`.
2. **Model & budget lock:** Confirms pinned model, effort, and cap parameters match across `run_manifest.json` and every task record.
3. **Cross-vendor judge enforcement:** Fails if any Tier-2 assertion was graded by the same vendor as the runner model or at `temperature != 0`.
4. **Trajectory hash integrity:** Recomputes SHA-256 of every `trajectories/<task_id>.jsonl` file and checks exact match against `run_manifest.json`.
5. **Deterministic verdict integrity:** Recomputes canonical `verdict_sha256` over every task's Tier-1 assertions and `verdicts/<task_id>.json`, plus verifies `summary.json` totals match task verdicts exactly.
6. **Anti-contamination & completion check:** Fails if `status != "completed"` (e.g. a paused run not yet resumed), if `isolation_audit` shows non-isolated `HOME`, user harness memory enabled, any ancestor contamination files, or unauthorized host MCP servers, or on missing/tampered JSONL/verdict files.

Verification exits `0` only if every cryptographic check passes (`verified: true`). Any mismatch exits non-zero with exact tamper diagnostics.
