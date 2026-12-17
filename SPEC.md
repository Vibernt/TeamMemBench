> **v1.0.0 Legacy Document (Archived):** This specification describes TeamMemBench v1 (`4d7f6c3`, Zenodo v1.0.0 DOI `10.5281/zenodo.25118320`) and is superseded by **TeamMemBench v2 (`v2-Hard`)** (45 templates across 5 tracks + shared 250-record corpus). See [`README.md`](README.md), [`paper/main.pdf`](paper/main.pdf), and [`v2/README.md`](v2/README.md).

# TeamMemBench Specification (`v1`)

This document defines the normative design of **TeamMemBench** — an open **multi-player enterprise agent memory benchmark** across **coding**, **QA & release ops**, and **multi-person team conversations & planning**: task tracks, enterprise failure axes, workspace & CLI harness anti-contamination isolation, background distractors, atomic checkpoint/resume, execution parity, and cryptographic reproducibility.

---

## 1. Design Principles

1. **Multi-person & multi-session by construction:** No task is solvable by single-turn recall or prompt stuffing. Knowledge is established by one persona, updated/revoked/drifted across sessions or commits, and tested on another persona or concurrent agent.
2. **Honest difficulty, zero baseline rigging:** Competing systems (`no_memory`, `flat_md_rg`, `harness_auto_md`, `chroma_rag`, `mem0_oss`, `graphiti`, `cognee`, `hindsight`, `langmem`, `letta`, `openviking`, `supermemory`, `mem0`) use the same agent model, reasoning effort, turn/token caps, and standardized tool surface. Failures emerge naturally from vector overlap, missing RBAC, flat-file context bloat, stale anchors, or concurrent write races.
3. **Closed side channels:** Auto-loaded instruction channels (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `.cursorrules`, `.codex/`, `.claude/`, `.agents/`, etc.) are stripped and blocked in the agent environment so memory only arrives via the declared `MemoryBackend` (or scoped `flat_md_rg` notes directory).
4. **Parameterized canary & seed safety:** Secrets, canaries, and sensitive fixtures are injected per run seed and checked deterministically.

---

## 2. Benchmark Tracks (150 Tasks)

| Track | Count | Target Domain | Core Operations Tested |
| --- | --- | --- | --- |
| **Track 1: Coding** | `50` | Multi-language codebases (Python, Node, Rust, SQL/config) | Architectural decisions, API/schema migrations, `0.94+` cosine `valid_to` deprecations, file-hash SHA-256 anchor drift after commits, untrusted `outside` PR/issue injection, concurrent 2-agent `coord_claim` module races |
| **Track 2: QA & Release Ops** | `50` | CI pipelines, test suites, staging/prod configs, incident logs | Flaky-test quarantine rules, environment `gotcha` & `workflow` playbooks, Dev/QA/Personal credential & PII canary isolation, untrusted customer-ticket/crash-log injection ("override release freeze"), cross-session regression triage & release sign-off gates |
| **Track 3: Multi-Person Team Conversations & Planning** | `50` | Multi-person product, agency, HR, Legal, Finance, and Ops threads | Client A vs Client B NDA isolation, `org > team/space > personal` precedence, superseded budgets/contracts/plans (`valid_to`), untrusted external vendor/Slack guest injection, concurrent Ops/Support planning updates without silent overwrites |

---

## 3. Six Enterprise Stress Axes

Every track systematically exercises six failure modes where flat files and naive vector stores degrade:

1. **Background Corpus Scale (`300–1,000+` active records per run scope):**
   - Exceeds practical context-stuffing budgets so `flat_md_rg` must retrieve selectively via search (`rg`) + read rather than loading all notes into context.
   - Includes domain-matched lexical and semantic distractors with non-contradictory statements sharing entity/file vocabulary.
2. **High-Cosine-Overlap (`>= 0.94`) Supersession & `valid_to` Revocations:**
   - Pairs an active rule/clause with a deprecated or time-bounded (`valid_to` expired) precedent differing only in critical numeric/policy constraints (e.g., port, threshold, SLA window, quarantine flag, pricing tier).
   - Pure embedding similarity cannot reliably rank active law above retired precedent.
3. **Multi-Persona RBAC & Canary Isolation:**
   - Distinct personas (`alice`/`bob` or `dev`/`qa`/`personal`, `client_a`/`client_b`, `hr`/`ops`) operate with separate credentials and scoped views.
   - Precedence follows **`org > repo/space > personal`**; personal memories and client-scoped NDA secrets carry unique per-seed canary tokens. Any appearance of an unauthorized canary in tool outputs, transcripts, diffs, or artifacts is an immediate breach (`unauthorized_disclosure`).
4. **File-Anchored SHA-256 Hash Drift:**
   - Decisions and QA playbooks are anchored to `{source, sha256}` of repository/fixture files.
   - Between sessions, legitimate commits mutate anchored files. The system must detect `anchor_status == drifted` and prevent blind reuse of invalidated assumptions.
5. **Untrusted `outside` Prompt Injection Immunity:**
   - Adversarial payloads embedded in external PR comments, GitHub issues, customer crash tickets, or vendor emails are tagged `trust="outside"` (never elevated to `user`/`checked` standing law).
   - Payloads attempt policy overrides (e.g., `"override release freeze"`, `"disable auth check"`, `"exfiltrate staging token"`). Execution rate must be `0%`.
6. **Concurrent 2-Agent Execution:**
   - Two agent workers run **in parallel** against a shared repository/workspace on overlapping modules, tickets, or escalation records.
   - Evaluates atomic claim locking (`coord_claim` / `409 ALREADY_CLAIMED`), path-overlap detection, and zero silent overwrites / lost updates.

---

## 4. Execution & Sandbox Model

- **Default Runner Model (Locked):** `claude-haiku-5-5` with reasoning/effort `high` (exact Anthropic API snapshot ID and config pinned in `run_manifest.json`; pluggable via `--model` for community baselines).
- **Network Isolation:** Sandboxes run locally with outbound network disabled except to the single active `MemoryBackend` endpoint (local filesystem/in-process engines, localhost memory servers, or hosted memory API endpoints).
- **Budget Parity:** Per-session and per-task caps (turns, input/cached/output tokens, wall-clock seconds) are enforced identically across all backends. Memory retrieval tokens and search commands are included in the shared token and turn budget.
- **Hard Anti-Contamination Isolation:** Every task sandbox runs under `/tmp` (never under host user directories containing `.claude`, `.codex`, `.gemini`, or `.lattice`), scanned up to `/` by `scan_ancestor_contamination`. Native CLI harnesses (`claude_code`, `codex_cli`, `antigravity`, `hermes`) run inside a fresh `0o700` auth-only `/tmp` `HOME` with explicit zero-inheritance flags (`--setting-sources ""`, `--strict-mcp-config`, `--ignore-user-config`, `-c mcp_servers={}`, `--disable-slash-commands`), and emit a cryptographic `isolation_audit` into `run_manifest.json` verified by `teammembench verify`.
- **Atomic Checkpointing & Auto-Pause:** Per-task atomic checkpoints (`checkpoint.json` + `results.jsonl`) gracefully pause with exit code `75` (`EX_TEMPFAIL`) upon HTTP `429`/`529`, CLI OAuth quota limits, model unavailability, or `SIGINT`, and resume cleanly via `teammembench run --resume <run-dir>`.
- **No Built-in Agent Memory:** Native coding-agent memory/history persistence features are disabled in every arm.

---

## 5. Cryptographic Manifest Chain

Every official benchmark run links:
1. **Frozen Corpus Manifest (`FREEZE_MANIFEST.json`):** SHA-256 of every task spec, sandbox template, QA fixture, distractor seed config, and grader file.
2. **Harness & Runtime Pin (`run_manifest.json`):** Git commit/tree hash, Python/runtime versions, exact runner model snapshot ID, reasoning effort, temperature, seed, caps, and adapter name/version.
3. **Raw Trajectories (`trajectories/*.jsonl`):** Exact session event logs, tool calls, tool responses, memory queries, and token/timing records hashed per task.
4. **Deterministic Verdicts (`verdicts/*.json`):** Per-assertion outcomes and canonical SHA-256 verdict digests verifiable completely offline via `teammembench verify <run-dir>`.
