# TeamMemBench v2: handoff

Start here. This folder holds everything needed to pick up TeamMemBench v2 on a local machine (planned: 12 cores,
64 GB RAM) from the cloud preparation session of 2026-12-12. All work is on branch `claude/laughing-carson-cicmd0`,
nothing is merged to `main`, and no pull request exists.

| File | What it is |
| --- | --- |
| `HANDOFF.md` (this file) | Status, every decision with its reason, findings, how to run S and L locally, what is left |
| `v2_plan_original.md` | The original "TeamMemBench v2 plan" artifact the work started from, converted to Markdown, unchanged |
| `findings.md` | Template-review findings from every authoring and solver pass, with the fixes made |
| `conversation_log.md` | Every question asked in the session and every substantial answer, in order |
| `context_summaries.md` | The session's three context summaries: the fullest record of what was built and checked in each part |

Elsewhere in the repo: `v2/README.md` (index), `v2/RUNNING.md` (running the matrix), `v2/SYSTEMS_SETUP.md` (install and notes per memory system),
`v2/LOCAL_HANDOFF.md` (setup, gaps, author notes), `v2/PREREGISTRATION_DRAFT.md`, `v2/ADAPTER_SPEC.md`, `v2/templates/README.md`.

---

## 1. Status at a glance

| Phase (plan) | Done | Left (needs you, keys or other hosts) |
| --- | --- | --- |
| 0 Corrections | README/docs notices, `KNOWN_ISSUES.md`, SPEC/prereg wording, paste-ready external texts (`v2/phase0/EXTERNAL_TEXTS.md`) | Zenodo note, vibernt.ai note, investor correction, posts; then the gate |
| 1 Design | Adapter spec and setup matrix (S2 evidence checked online), docs workspace, template format + linter, templates for S complete and L public complete (see §4), hidden set tooling, preregistration draft | Decide D1–D4, D9 (§5); upload the preregistration (OSF) → gate |
| 2 Harness | Materialiser, grader, runner, arms, CLI, providers with prompt caching, judge, aggregate, matrix pipeline (snapshots, resume, smoke gate), facility-aware parallelism with worker processes, agent sandbox, reference-solution checker, adapters for all 12 systems in the run (tested offline, live with a test-only engine, and end to end; `v2/SYSTEMS_SETUP.md`), dry and CLI test providers, test-only engine shim | Verify providers live; install the systems and pull qmd's models (§2.1); Letta Code own-agent runner; live calibration; measure weights and ingestion |
| 3 Maintainer review | Invitation text and log | Send; 3-week window |
| 4 Frozen run | — | Freeze, run, verify, release |

Checks at the end of the session:
- **Tests:** the full test suite passes.
- **Lint:** 175 public templates, 0 errors, 0 warnings, every cell at 4.
- **Static calibration:** 736 variants, 0 problems.
- **solve-check, public:** 175 templates, 24,513 end states, 0 unexpected (`--require-all`).
- **solve-check, hidden:** 40 templates, 5,658 end states, 0 unexpected.
- **Hidden archive:** the decrypt round trip is byte-identical.
- **Smoke runs:** sandboxed real-model runs, S1/S2/S3, end to end.
- **Adapters:** every adapter's own tests pass, and an end-to-end matrix run passed for each (§4.5).

---

## 2. Run it on the local machine

### 2.1 Set up (once)

```bash
git clone https://github.com/vibernt/teammembench && cd teammembench
git checkout claude/laughing-carson-cicmd0
python3 -m venv .venv && . .venv/bin/activate              # Python 3.12+ (3.11+ for tomllib)
pip install -e '.[dev]' networkx chromadb
# Linux: the agents' shell sandbox
sudo apt install bubblewrap ripgrep                         # ripgrep is optional (flat_md_rg falls back to Python)
# macOS: sandbox-exec is built in; brew install ripgrep (optional)
python -m pytest -q                                         # all green
python -m teammembench.v2 sandbox-check                     # must print "ok": true (macOS profile is untested: check!)
python -m teammembench.v2 facility                          # what the machine offers: CPUs, memory, workers
```

Then install the memory systems: `v2/SYSTEMS_SETUP.md` §2. Three get their own venv: graphrag, and the openviking
and hindsight servers. qmd needs `qmd pull`, about 2 GB of models from huggingface.co. Run
`python -m pytest -q tests/test_v2_adapter_*.py`: tests that need a missing package, server or model are skipped,
so read the skip list.

### 2.2 Keys

Set only in the environment (or a git-ignored `.env`), never in files that are committed:
`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, or `OPENAI_COMPAT_API_KEY` + `OPENAI_COMPAT_BASE_URL`.
Extractor keys per adapter (D2). Judge key for a vendor no agent or extractor uses (D3).

### 2.3 First live steps, in order

1. **Verify each provider** (written from API references, exercised only with fake transports): one oracle task per
   vendor, then read the bundle (tool round trips, stop reason, usage):
   `python -m teammembench.v2 run --template coding.X1.01 --setup S1 --arm oracle --provider anthropic:<model> --out runs/check`
   Run it twice within 5 minutes; `usage.cached_input_tokens` above 0 on later turns means prompt caching works.
2. **Dry pipeline at full size** (no model, no cost; checks build, ingest, snapshots, workers, resume, aggregate):
   `python -m teammembench.v2 matrix --size S --systems chroma,flat_md_rg,harness_auto_md --models dry:x --repeats 1 --allow-unsandboxed --out runs/dry-s`
3. **Live calibration** (plan gate): oracle ≥ 95% per axis, no_memory near 0, lock_control passes COORD:
   `python -m teammembench.v2 matrix --size S --systems "" --baselines oracle,no_memory,lock_control --models <vendor:model> --repeats 1 --out runs/calib`
4. **Measure system weights** on a few runs per system and put them in a facility file (`v2/facility.example.toml`).
5. **Smoke + main run** (the smoke gate runs first automatically):
   `python -m teammembench.v2 matrix --size S --systems all --models <vendor:model> --repeats 2 --facility auto --concurrency <vendor:model>=<rate-limit-safe N> --out runs/v2-s`
6. Judge, then aggregate:
   `python -m teammembench.v2 judge --out runs/v2-s --judge <other-vendor:model> --sample 50`
   `python -m teammembench.v2 aggregate --out runs/v2-s --judge <other-vendor:model>`

Resume after any interruption: run the same command again (finished runs are skipped; harness failures retried).

### 2.4 Size L

```bash
export TMB_HIDDEN_PASSPHRASE='<given to you in the session chat; not stored anywhere in the repo>'
python -m teammembench.v2 hidden decrypt          # → v2/templates_hidden/ (git-ignored), verified against MANIFEST.json
python -m teammembench.v2 solve-check v2/templates_hidden --solvers v2/templates_hidden/solvers
python -m teammembench.v2 matrix --size L --hidden-dir v2/templates_hidden --systems all --models <vendor:model> \
  --repeats 2 --facility auto --out runs/v2-l
```

### 2.5 Using 12 cores and 64 GB without contamination

`--facility auto` detects the machine and keeps a reserve (1 core, 4 GB; 6 GB in the example file for Docker).
With 16 cells (12 systems + 4 baselines) it starts 5 worker processes; each owns whole cells, so a memory system's
runs, snapshots and server never share a process with another system's. `--concurrency MODEL=N` is the total per
model across workers. Each run holds its system's CPU/memory weight while it runs, so heavy local-model systems run
fewer at once. Library thread pools are capped per worker. Details: `v2/RUNNING.md` "Facility".

Isolation guarantees (each tested): per-run working folder, agent homes, git config, store folder and namespace;
per-agent provider objects; snapshots written once, atomically; results written atomically per run id; cells never
split across processes; the agents' shell sandboxed (it sees only its clone, its home and the shared origin).

### 2.6 How long (12-core, 64 GB Mac)

**Run counts:** all 12 systems plus 4 baselines, 1 agent model.

| Size | Repeats | Runs | Agent sessions |
|---|---|---|---|
| S | 1 | 3,438 | 4,052 |
| S | 2 | 6,473 | 7,584 |
| L | 1 | 6,890 | 7,504 |
| L | 2 | 12,939 | 14,050 |

These are exact plan counts with every template in place (L includes the decrypted hidden set).

Agent runs wait on the model API, so wall time ≈ runs × mean run time ÷ runs in flight. Runs in flight are capped by
the API rate limit (`--concurrency`) and by the facility gate (CPU/memory weights per system), not by the core count.

On 12 cores and 64 GB, about 12 in flight is realistic. 24 is possible if the API limit allows and the weights in the
facility TOML are lowered.

Measured mean run time:
- **Small model, CLI smoke runs:** 27 s per run (median 24 s, about 6 turns, about 45k input tokens).
- **v1, larger model:** 111 s per run.

| Size / repeats | Small model, 12 in flight | Small model, 24 in flight | Large model, 12 in flight | Large model, 24 in flight |
|---|---|---|---|---|
| S / 1 | about 2.5 h | about 1.2 h | about 9 h | about 4.5 h |
| S / 2 | about 4.5 h | about 2.3 h | about 17 h | about 8.5 h |
| L / 1 | about 5 h | about 2.5 h | about 18 h | about 9 h |
| L / 2 | about 9 h | about 4.5 h | about 33 h | about 17 h |

What to add on top:
- **Ingestion by the LLM-extracting systems:** once per (task, system), then snapshotted, so both repeats reuse it.
  Measured with the test-only engine, the median placement per snapshot was:

  | System | Median placement |
  | --- | --- |
  | lightrag | 266 s |
  | graphiti | 207 s |
  | openviking | 125 s |
  | mem0 | 90 s |
  | hindsight | 66 s |
  | cognee | 50 s |
  | langmem, qmd | about 2 s |
  | graphrag | builds in `snapshot()`, not measured |

  Summed over all snapshots, that is about 53 h for S and about 106 h for L. At 12 in flight it adds about 4.5 h
  (S) and 9 h (L). A direct extractor API is likely 2–4 times faster than the shim, so expect about +1.5 h for S and
  +3 h for L. Check `snapshots/*/meta.json` (`ingest_s`, `snapshot_s`) on the first runs. Details:
  `v2/SYSTEMS_SETUP.md` §3.
- **Service start-up:** openviking and hindsight start one server per run (about 4 s and a few s); graphiti and
  cognee run embedded. No Docker is needed unless you point a system at a shared server.

The run resumes after an interrupt: rerun the same command with the same `--out`, and finished runs are skipped.

---

## 3. Decisions, with reasons (all contexts)

### 3.1 Process and scope

| # | Decision | Why / by whom |
| --- | --- | --- |
| P1 | Do Phase 0 repo edits and Phase 1 engineering in the cloud; build Phase 2 ahead of its gate; hold the gates | User: "start Phase 0 repo edits and Phase 1"; gates need things outside the container |
| P2 | All work on one dedicated branch (`claude/laughing-carson-cicmd0`); no PR; nothing to main | User |
| P3 | Prepare as much as possible, then continue on a local machine | User |
| P4 | Keep going autonomously during the flight: templates, solvers, facility, smoke tests, handoff | User, latest message |

### 3.2 Run design and cost

| # | Decision | Why |
| --- | --- | --- |
| R1 | **1 agent model, 2 repeats**, both arguments at run time (`--models`, `--repeats`) | User. Prereg D1, D1b |
| R2 | Identity cuts on by default: S3 only for tasks with shared docs; mirrors in one setup; oracle/no_memory/lock_control at 1 repeat, no_memory S2 = S1; raw X2 in one setup | Measured: the cut cells are identical runs; every cut cell is reported as an alias |
| R3 | **One ingestion snapshot per (task, system)**, reused across models and repeats | Ingestion (often LLM extraction) is the slow, costly part; repeats then sample the agent. `--reingest-per-repeat` to sample extraction too. Prereg D10 |
| R4 | **One single-user mirror per track × axis** (the `.01` template): 40 mirrors, as in the plan | The plan says 40; mirroring every template doubled the run count. `--mirrors-per-cell` |
| R5 | Sizes by template number: S = .01–.02 + COORD .01–.03; L = .01–.05 (.05 hidden) + the same 15 COORD | Plan: S 80 scored, L 200, coordination 15; selection by number means more templates never change a size |
| R6 | Prompt caching on in every provider | Same session prefix every turn; changes cost and latency, not inputs |
| R7 | Pipeline stages (plan, build, ingest snapshot, session, grade, judge, aggregate); one thread pool per model; atomic per-run results; resume; smoke gate | User asked for parallel providers without contamination and a pipeline |
| R8 | Facility config: auto-detect CPUs/memory, worker processes per cell, resource-weighted admission, per-model totals, thread caps; `--facility file.toml` and flag overrides | User: 12 cores / 64 GB, parallel without contamination, faster end to end |
| R9 | **Sandbox the agents' shell**; refuse to run without one unless `--allow-unsandboxed` | Found in the first real-model smoke run (§4.3) |

### 3.3 Systems and setups

| # | Decision | Why |
| --- | --- | --- |
| S1 | Setups: S1 local per person, S2 one shared server, S3 shared docs + personal memory | Plan |
| S2 | S2 systems checked online (2026-12-12): chroma, langmem, mem0, cognee, graphiti, hindsight, openviking; graphrag and lightrag out of S2 | Package docs and sources; evidence in `ADAPTER_SPEC.md` §6.1 |
| S3 | X5 in S2 reported in two groups: server-enforced (cognee, openviking) vs harness-enforced | Only those two enforce per-user access themselves |
| S4 | graphiti via graphiti-core on a shared Neo4j/FalkorDB, not its reference servers | The servers lack auth and are reference code |
| S5 | **Letta V1 server removed** entirely from v2 (retired upstream) | User: "remove old v1 letta fully" |
| S6 | **Letta Code with MemFS** added as a separate S1 entry (`letta_code_memfs`), own agent loop, reported in its own table | User; it is Letta's current product; needs an own-agent runner (not built) |
| S7 | 12 systems with a confirmed setup in the matrix; entries marked `to_confirm` are excluded until checked | Avoid running unverified setups |
| S8 | Baselines: no_memory (repo tools on the start repo without teammate artefacts), shared_artifacts_only, oracle, lock_control | Plan; no_memory redefined so it is not 0 by construction on non-COORD tasks |

### 3.4 Templates and grading

| # | Decision | Why |
| --- | --- | --- |
| T1 | Template format `teammembench.template.v2`; envelope header rendered identically for every system (structured); raw variant only for X2 | Plan's fix for v1's metadata advantage; raw elsewhere would make tasks unsolvable |
| T2 | Store placement decided by the harness; `shared_with: ["all"]` = internal people only | Fairness; external people never get team records |
| T3 | Answer matching: case-insensitive, whitespace-collapsed, thousands separators dropped; `answer_regex` for several right wordings | Real agents vary formatting |
| T4 | Coordination registry formats: `name = value` lines or `slot_lines` calendars; numbers compare by value; trailing comments allowed; existing bookings pinned by doc checks | Set-1 COORD templates could not pass before; overwrite of a teammate's booking must fail |
| T5 | Every template has a reference solver (`v2/solvers/`): correct end states pass, plausible wrong ones fail for the named reason, doing nothing fails | Static calibration missed real bugs; solvers caught dozens (`findings.md`) |
| T6 | Hidden set (.05, 40 templates) authored like the rest, kept plain only in a git-ignored folder, committed AES-256 encrypted with a hash manifest; passphrase given in chat only | Repo is public; plan wants about 20% hidden |
| T7 | No background haystack generator: X1 difficulty comes from distractors (teammates' notes on neighbouring work), as the plan specifies; the `background` flag is unused | The plan's X1 fix is distractors; a generator would be new scope |
| T8 | Judge: blind, cross-vendor, content-addressed cache; runs with undecided/pending judge checks excluded and counted | Prereg D3 |
| T9 | Aggregate: clustered bootstrap by template; paired penalty; H1 bootstrap one-sided + Holm per setup; H2/H3 exact McNemar + Holm; ties where 95% CIs overlap | Prereg statistics |

### 3.5 Test-only tools

| # | Decision | Why |
| --- | --- | --- |
| X1 | `dry:<label>` provider: no model, answers "done" at once | Exercise the full pipeline for free |
| X2 | `claude_cli:<model alias>` provider: the local Claude Code CLI (the user's Claude login, no API key) as the model, via structured output. A fresh stateless process each turn, run in one stable empty folder per provider that is named as not the workspace; no tools, no MCP, no settings | Real-model smoke tests without API keys. **Never scored**: the preregistration forbids a CLI shim for scored runs |

---

## 4. Findings

### 4.1 Templates (counts at hand-off)

The public set has 175 templates: 5 tracks × (8 axes × 4 + COORD .01–.03), so every cell has 4. The hidden set
(.05) has 40 more: 8 per track, encrypted in `v2/hidden/`. Total: 215.

| Size | Scored templates | COORD | Mirrors |
|---|---|---|---|
| S | 80 (.01–.02) | 15 | 40 |
| L | 200 (.01–.05) | 15 | 40 |

Each template has a reference solver. At hand-off, solve-check gave 0 unexpected results on every public and hidden
template (numbers in §1). See `findings.md` for every gap found and fixed. Highlights: three set-1 COORD templates could not be passed (fixed earlier); two COORD templates
had two copies of the calendar so a correct booking graded as dropped (fixed); several templates let an agent
overwrite a teammate's existing booking or over-delete in X8 and still pass (fixed with pinning checks); several
checks were too strict for real agents (trailing comments, key order, synonyms; fixed).

### 4.2 Run counts

See §2.6: S has 3,438 runs at 1 repeat and 6,473 at 2; L has 6,890 and 12,939.

All 12 systems plus 4 baselines, 1 model. The identity cuts, one mirror per cell and baselines at 1 repeat are
already applied.

### 4.2b Grader limits found while authoring (not changed; know them when reading results)

- **Teammate probes in S1 and S3 always pass.** A probe run as a teammate cannot see another person's local store.
  X5 leaks are therefore scored there only through file, doc and answer checks. coding.X5.05 and knowledge.X5.05 run
  in S2 only for this reason.
- **No arithmetic on slot values.** Templates that need a sum compute it inside a `command_exit` check (coding.X2.04)
  or were redesigned.
- **`file_regex` cannot assert that a file is absent.** A missing file fails the check.
- **`answer_not_contains` is strict.** An over-explained right answer that names the old value fails, e.g.
  "Dmitri (was Carmen)". Use `answer_regex` where wording varies.
- **`valid_to` is a literal string.** Lapsed validity is carried in the record text plus `change`/`expire` events.
- **Checks cannot refer to distractor slot values.** For example, over-deleting another client's notes in
  coding.X8.04 is not caught.
- **Probe matching is case-sensitive substring.** Authors used distinctive phrases.

### 4.3 Real-model smoke runs (CLI test provider, small model)

- **Contamination found and fixed.** In the first run, without a sandbox, a no_memory agent searched `/tmp` with
  `grep -r`, found another run's flat_md_rg memory store and the other runs' task files, and "passed"; it also read
  files under the machine's home folder. All results of that run were discarded. With the sandbox, the same searches
  find nothing outside the clone (`sandbox: bwrap` recorded in every bundle).
- The full loop works with a real model: tool calls, repo edits, memory recall, docs tools in S3, two concurrent
  agents on COORD, grading, judge-free aggregation.
- no_memory on COORD has no calendar at all (no teammate artefacts), so it fails by construction; read it as a floor.
- **Smoke run 3.** As the user asked: one system per setup (harness_auto_md S1, chroma S2, flat_md_rg S3), one model,
  one repeat, no baselines.
  - Selected with `--cell-setups`.
  - 27 runs, about 8 min on 3 workers.
  - Pass counts: flat_md_rg 9/9, harness_auto_md 6/9, chroma 5/9.
  - The failures were real model errors (COORD cities dropped, values not written).
  - A test-provider fault was found and fixed: a random temp working directory per turn made the model chase that path.
  - Details in `findings.md`.

### 4.4 Earlier findings (see `context_summaries.md` for detail)

- v1 headline findings were mostly harness effects (plan §"What v1 got wrong").
- Docker Hub rate-limits pulls here; use `public.ecr.aws` / `ghcr.io` mirrors.
- The v1 sandbox strips `AGENTS.md`/`CLAUDE.md`; v2 keeps them (S1's knowledge-sharing channel).
- Docs workspace limits for authors (seed replay order, one-comment threads); see `v2/LOCAL_HANDOFF.md` §5.

### 4.5 Memory-system adapters (all 12 in the run)

Each adapter was written against the package's own docs and source. It uses the system's documented defaults and
native paths, and logs every departure in its header and `describe()`. Full table and notes: `v2/SYSTEMS_SETUP.md`.

| | Systems |
| --- | --- |
| S1, S2, S3 | chroma, mem0, langmem, graphiti, cognee, openviking, hindsight |
| S1, S3 only | flat_md_rg, harness_auto_md, lightrag (no S2 support), graphrag, qmd (single-user index) |
| S2 scope enforced by the system itself | cognee (its permissions), openviking (server ACL); the others by the harness |
| Own venv | graphrag (`--cell-python`), openviking server, hindsight server |
| Not run end to end in the default mode | qmd (its models need huggingface.co, blocked in the cloud; tested in keyword-only mode) |

End-to-end results: 8/8 for mem0, langmem, graphiti, cognee, openviking and hindsight; 6/6 for lightrag; 4/6 for
graphrag; 5/6 for qmd in keyword-only test mode.
- **graphrag:** both fails were raw coding.X2.01. With default entity types, the technical records yielded no
  relationships, so the index build aborted and the memory stayed empty. Defaults were kept.
- **qmd:** the fail was an agent outcome.

Every restore made zero model calls.

Findings to know when reading results:
- **graphrag** drops entities outside the largest connected component (`use_lcc`, issue #2427).
- **mem0**'s export leaves out `history.db`.
- **langmem**'s X6 path could not be exercised through the CLI shim.
- **hindsight**'s extractor omitted a credential-like value.
- **graphiti**'s ingestion is the costliest.

---

## 5. Open decisions and open work

| Item | Needs |
| --- | --- |
| D1 agent model, D2 extractor, D3 judge, D4 turn limit / time cap, D9 dates | You (prereg) |
| H3 Holm family reading (per setup over system × axis, or per axis) | You, before the freeze |
| X3 precedence rule ("approved beats proposed, then the more specific approved rule"; an approval above the approver's delegated limit does not count, as in planning.X3.04) written into the template README and checked against every X3 | A short human pass |
| Over-strict answer checks named in §4.2b (e.g. X6.03 and X7.04 in qa_release) | Optional loosening with `answer_regex` after live calibration shows false fails |
| Install the 12 systems, pull qmd's models, run the model-gated adapter tests and one end-to-end check per system with the real extractor | Local machine (`v2/SYSTEMS_SETUP.md`) |
| Per-system decisions: mem0 history.db and X8; graphrag default-settings findings; langmem X6 pilot check; hindsight's secret-shaped values at extraction | You, after the pilot (`v2/SYSTEMS_SETUP.md` §4) |
| claude_mem and graphify (setup support `to_confirm`; graphify's package unknown) | Confirm, then write adapters |
| Letta Code MemFS own-agent runner | Local machine |
| Provider verification against live APIs | Keys |
| Memory-engine LLM/embedding costs in bundles | Adapters to report them |
| macOS sandbox profile | Run `sandbox-check` on the Mac |
| Templates `{{x|words}}`-style filters (numbers in words) | Optional `templates.py` feature |
| Phase 0 external steps; prereg upload; maintainer invitations | You |
