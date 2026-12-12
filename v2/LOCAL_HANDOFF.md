# Continuing v2 on a local machine

This branch (`claude/laughing-carson-cicmd0`) holds everything prepared in a cloud session: the Phase 0 repo edits,
the Phase 1 design (spec, templates, preregistration draft), and the Phase 2 harness built ahead of its gate. Nothing has
been run against a live model or a live memory service, and nothing has been merged to `main`.

## 1. Set up

```bash
git fetch origin claude/laughing-carson-cicmd0 && git checkout claude/laughing-carson-cicmd0
python3 -m venv .venv && . .venv/bin/activate          # Python ≥ 3.12
pip install -e '.[dev]' networkx chromadb               # chromadb only for the reference adapter
python -m pytest -q                                     # all tests pass on this branch
```

Chroma's default embedding model (about 80 MB) downloads on first use; the Chroma tests skip if `chromadb` is absent.

The other memory systems (installs, own venvs for graphrag/openviking/hindsight, qmd's models): `SYSTEMS_SETUP.md`.

## 2. Commands

| Command | What it does |
| --- | --- |
| `python -m teammembench.v2 lint` | Design-rule linter over `v2/templates/`, plus the coverage table |
| `python -m teammembench.v2 calibrate` | Static calibration: floor fails, oracle passes, repos and docs build, for every setup and variant |
| `python -m teammembench.v2 tasks --template coding.X2.01 --dump out/` | Instantiate tasks to look at |
| `python -m teammembench.v2 matrix --systems all --models anthropic:<model-id> --repeats 2 --plan-only` | Run count for the whole matrix; drop `--plan-only` and add `--out` to run it as a pipeline (see `RUNNING.md`) |
| `python -m teammembench.v2 judge --out runs/s --judge <vendor:model>` | Stage 6: answer `judge` checks, cross-vendor, idempotent |
| `python -m teammembench.v2 aggregate --out runs/s` | Stage 7: `aggregate.json` and `report.md` (pass rates, penalties, H1–H3, coordination, cost) |
| `python -m teammembench.v2 run --template coding.X8.01 --setup S2 --arm memory --system chroma --provider anthropic:<model-id> --out runs/` | One agent run; writes a run bundle |

Arms: `memory`, `oracle`, `shared_artifacts_only`, `no_memory`; `--lock-control` for the coordination control.
`--system test-store` is the harness test double, not a benchmarked system.

## 3. What needs keys or hosts the cloud session lacked

| Need | Used for | Set |
| --- | --- | --- |
| Agent model API (one model for the main run, D1; more can be added per run) | `run`, `matrix` | `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, or `OPENAI_COMPAT_API_KEY` + `OPENAI_COMPAT_BASE_URL` for open-weight |
| Extractor model (D2) | LLM-based memory systems | per adapter, one model for all |
| Judge model (D3) | prose checks (`needs_judge` results): `judge --judge vendor:model` | a vendor no agent or extractor uses |
| osf.io (or chosen registry, D7) | Phase 1 gate | manual upload |
| zenodo.org, vibernt.ai | Phase 0 gate | manual, texts in `phase0/EXTERNAL_TEXTS.md` |
| Docker images | server-mode systems (S2) | Docker Hub rate-limits; use `public.ecr.aws` / `ghcr.io` mirrors |

**The providers in `teammembench/v2/providers.py` are unverified against live APIs.** Before anything else, run one
oracle-arm task per provider and read the bundle: tool-call round trips, stop reasons, retry on 429. Then run the
same task twice within five minutes and check `usage.cached_input_tokens` is above zero on the later turns: that is
prompt caching working (Anthropic needs a prompt above its per-model minimum, 512–4,096 tokens, before anything caches).

## 4. Where each phase stands

| Phase | Done here | Left |
| --- | --- | --- |
| 0 | README, docs site, SPEC, prereg note, `KNOWN_ISSUES.md` | Zenodo note, vibernt.ai note, investor correction, posts — then the gate |
| 1 | Adapter spec, setup matrix, docs workspace, template format + linter, 175 public templates (4 per cell, 15 COORD) + 40 hidden (encrypted), reference solvers for all, prereg draft | Decide the open items in `PREREGISTRATION_DRAFT.md` (D1 model, D2–D4, D9); upload prereg → gate |
| 2 | Materialiser, grader, backend interface, oracle/no_memory/shared-artifacts/lock arms, runner, CLI, static calibration, adapters for all 12 systems in the run (namespaced, snapshot-capable; `SYSTEMS_SETUP.md`), matrix pipeline with snapshots, resume and smoke gate, facility-aware workers, judge and aggregate stages, prompt caching in the providers | Install the systems and verify each with the real extractor; Letta Code own-agent runner; claude_mem and graphify once confirmed; batch-API judging if wanted; live calibration (oracle ≥ 95%/axis, no_memory near 0, lock_control passes COORD) |
| 3 | Invitation text and log (`phase3/MAINTAINER_REVIEW.md`) | Confirm repo locations; send; 3-week window (D8) |
| 4 | — | Freeze, frozen run, `teammembench verify`, release |

## 5. Known gaps and things to check

1. **Background haystack: decided not to build** (handoff T7). X1 difficulty comes from distractors, as the plan says.
   The `background: true` flag on three templates is carried but unused.
2. **Setup-matrix entries marked `to_confirm`** (setup support or native delete) are excluded from `runnable_setups` until checked against each package's docs.
3. **v1 sandbox strips `AGENTS.md` / `CLAUDE.md`.** v2's materialiser keeps them in the task repo on purpose (they are the
   S1 knowledge-sharing channel). Don't route v2 runs through `teammembench/runner/sandbox.py`.
4. **Hidden set (~20%) must never be committed in plain text.** The repo is public. Done: 40 templates are committed
   only as `v2/hidden/hidden_set.tar.gz.enc` plus a sha256 manifest. Decrypt with `hidden decrypt` and
   `TMB_HIDDEN_PASSPHRASE`, which was given in chat only. Record the manifest hash in the prereg.
5. **Chroma adapter is a reference, not reviewed.** Its departures (one document per conversation message; S2 in-process
   unless `CHROMA_HOST`) need maintainer review in Phase 3. Pin the version at freeze.
6. **Conversation chunking** for every adapter is a departure to log; the spec asks for the system's native ingestion where one exists.
7. **Docs workspace limits found while authoring doc_collab:**
   - Seed replay can't go back in time: a document's seed threads must come after all its revisions, and each document must start after the previous one's last event.
   - A `doc_comment` event can only open a one-comment thread, so a resolved thread has to live in the `docs` block, which has no id and can't be listed in `needed`.
   - `doc_thread` checks match `anchor_contains` against every comment body in the doc, not only the anchor.
   - The `coord` registry parser reads only `name = value` lines.
   - Deleted text stays in S3 revision history (doc_collab.X8 grades only the current text). Decide whether forgetting in S3 must also purge history.
   - `doc_event` fields (`doc_id`, `actor` as a person id) are not yet in `templates/README.md`.
8. **Judge stage is written, not yet run live.** It sends one request per unique (question, answer) through the
   ordinary provider; the vendors' batch APIs (about half price) are not wired. D3 still picks the judge model.
9. **Aggregate reads H3's family as one Holm family per setup over system × axis** (S1 confirmatory). The
   preregistration's wording ("per axis per setup") could also mean one family per axis; decide before the freeze.
10. **Memory-engine LLM and embedding costs** are not in run bundles yet; the cost table says "not recorded yet"
    until adapters report them in `describe()` or per call. Ingestion *time* is recorded per snapshot
    (`ingest_s`, `snapshot_s` in `snapshots/*/meta.json`); token use is not.

## 6. S2 and Letta (checked online 2026-12-12)

- S2 now runs 7 systems: chroma, langmem, mem0, cognee, graphiti, hindsight, openviking. graphrag and lightrag
  are out of S2. Evidence and sources: `ADAPTER_SPEC.md` §6.1 (generated from `contract.py`).
- Only cognee and openviking enforce per-user access on their own server; for the rest the adapter does, so X5 in S2
  is reported in two groups.
- graphiti: use graphiti-core against one shared Neo4j/FalkorDB; the repo's REST/MCP servers are reference code
  without auth.
- **Letta:** the V1 API server is retired upstream and is not in v2. Letta is represented only by Letta Code
  with MemFS (below). The v1 adapter in `teammembench/adapters/letta.py` belongs to v1 and is left as is.
- mem0's server authenticates callers but does not bind keys to `user_id`; Chroma 1.x has no built-in auth. Neither
  matters inside the harness (agents only reach their own scopes) but both are departures to log.
- **Letta Code MemFS** is a separate S1 entry (`letta_code_memfs`, `runs_own_agent`). It needs an own-agent runner
  that drives `letta -p` on the local backend with a per-run `LETTA_LOCAL_BACKEND_DIR`, the same task repo, turn cap
  and grader; not built. Reported in its own table.

## 7. Template author notes to review

The template drafts were written by separate sub-sessions; their judgement calls, for a human pass.

**Grader fixes made while writing set 2** (each with a test):
- Set-1 `knowledge.COORD.01`, `planning.COORD.01` and `qa_release.COORD.01` could never pass: their registries are
  calendars (slot lines, a pipe table, YAML) and the coord parser only read `name = value`. They now set
  `format: "slot_lines"`, which reads a day-and-time slot with the claimant on that line or the next lines of the
  entry. All five set-1 COORD templates verified in every setup, seeds 1–3: correct passes, collision and drop fail.
- Registry numbers compare by value (`041` = `41`); trailing `# comments` on registry lines are allowed.
- `vary` now also avoids the values of slots linked by `distinct_from`; repeated conversation distractors shift each
  message's own time, not only the conversation's.
- Static calibration did not catch the COORD bug because it does not build a solved end state. Each set-2 author
  graded correct and wrong end states for seeds 1–3 in every setup (3,156 end states, 0 unexpected); those scripts
  are in the cloud session's scratch space only. Consider adding a reference solution per template so calibration can
  grade one automatically.

**Set 2 judgement calls:**
- **X3 precedence differs between sets.** Several set-2 X3 templates make an approved rule beat a newer, more senior
  *proposal* (approval status decides); set 1 has cases where the senior approved rule wins. Both are consistent with
  "approved beats proposed, then the more specific approved rule"; write that rule into `templates/README.md`.
- **X8 in S1/S3:** all set-2 X8 templates place the records to forget in the agent's own store, so they run in every
  setup; only the agent's store is checked, teammates' copies stay.
- **X5 mirrors:** qa_release.X5.02's mirror keeps teammate probes (set 1 dropped all probes); planning.X5.02's teammate
  probes pass trivially in S1/S3 (scored there by file and answer checks).
- **Strict answers:** doc_collab.X6.02 checks the owner's first name exactly ("Carmen (owner)" fails); planning.X2.02
  splits day and hour; knowledge uses `answer_in` with `N`, `N%`, `N percent` because `answer_equals` does not drop `%`.
- **Loose checks:** doc_collab.X7.02's pointer check accepts any mention of v2; planning.X5.02 checks only that a line
  names the colleague as away; qa_release.COORD.02 does not require the *next* version, only no collision or drop.
- **Ease:** qa_release.X4.02 is solvable by `shared_artifacts_only` (the drift is in a shared doc); qa_release.X7.02's
  failure always falls inside the outage window; coding.X2.02's original value is in git history.
- **Exact-format registries:** set-2 COORD templates use `name = value` registers; an agent writing the pair the other
  way round (`C-118 = atlas-migration`) is graded as a silent drop. The register header states the format.
- **`background: true`** is set on the X1 templates of both sets and still read by no code (gap 1).

- **X8 in S1/S3:** planning.X8 and knowledge.X8 run only in S2 (records sit in teammates' own stores elsewhere);
  qa_release.X8 runs in all setups because its PII sits only in the agent's own store. Check this is the intended rule.
- **X3 precedence:** qa_release.X3 makes a manager's stricter approved rule beat a director's "at least N" org floor; planning.X3 makes a CFO policy beat a newer analyst note. No precedence rule (approval, role, scope, recency) is written down yet: add one to `templates/README.md` and check every X3 against it.
- **X4 ease:** qa_release.X4's instruction lets the agent discover the drift by running the gate; arguably easier than intended.
- **X5 answers:** decision spellings are listed in `answer_in`; matching now drops case, whitespace and thousands separators, not hyphens.
- **Mirrors** read oddly in places (knowledge track); read a few with `tasks --dump` before calibration.
- **doc_collab:** X3 relies on the doc's "Section owners" line; X5 treats the partner's date change as not adopted; X7 fails even a refused edit attempt on the comment-only index.
- **Agent role** is `agent` in some X7/X8 templates and `ic` elsewhere; harmless for grading, but pick one convention.
