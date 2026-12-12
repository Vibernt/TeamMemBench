# TeamMemBench v2 plan

2026-12-12 · @Vid

## Summary

TeamMemBench v2 is a corrected, fairer revision of v1, published as a new version of the same Zenodo record. It measures one thing: whether a memory setup lets a team of people and agents work correctly together, and how much worse each system does with a team than with one user.

The thesis v2 must prove, not assume: **memory that works for one user breaks when several people and agents share it.** v1 asserted this but could not show it, because several of its headline results came from the harness and adapters rather than from the systems tested.

What changes in v2:

- Every scored task is multiplayer. A small unscored single-user mirror measures the *multiplayer penalty*.
- Deployment setup becomes a variable: local copies per person, one shared memory server, and a shared docs workspace.
- Five tracks: coding, QA and release, document collaboration, knowledge work, and planning.
- Eight scored axes, plus coordination reported as a separate capability table.
- Real packages with maintainer-reviewed adapters, native LLM APIs, several agent models, repeated runs, a hidden test set, and full run bundles.
- A competing-interests statement and a table of deviations from the preregistration.

## What v1 got wrong

Three of v1's four headline findings are mostly caused by the benchmark's own setup. Each finding below is checked against the code at commit `4d7f6c3`; nothing was re-run.

| v1 claim | What the code shows | v2 fix |
|---|---|---|
| 0/120 on concurrency (A6) | No adapter implements `coord_claim`; agents work in separate git clones; both get the same prompt to take "the lowest slot you believe is available". A collision is guaranteed. | Coordination becomes a separate capability table, run under each deployment setup, with a positive control that proves it can be passed. |
| Markdown and graph tools lose 50–70% on temporal supersession (A2) | chroma_rag, langmem and mem0_oss return `valid_to` to the agent; qmd, claude_mem, graphify and graphrag hard-code `valid_to=None`. Scores track this exactly (9/10 against 3–4/10). | Same metadata for every system, or run as two variants: raw text only, and structured. |
| LLM memory engines cost more and score worse | Every LLM call spawns a `claude` CLI process (4 at a time), tool calling and JSON schemas are imitated by parsing text, and a 120 s session cap applies. lightrag and cognee time out even on easy retrieval. | Native APIs with real tool calling; report with and without the time cap. |
| Index time alone misleads | Holds up; the latency breakdown is sound. | Keep. |

Other problems:

- **Four systems are reimplementations.** graphrag, qmd, claude_mem and graphify are stdlib rewrites "modelled on" the originals, but the paper names them as the real tools.
- **Undisclosed changes from the preregistration.** The preregistration named a Haiku agent, all 150 tasks, 3 harnesses × 2 model sizes, shared mode, and graphiti, hindsight, letta and openviking. The paper used one Gemini model, 60 tasks, snapshot mode for LLM systems, and dropped those four systems. The preregistration was committed with the code 2 days before the paper, and graders changed after early runs (commit `65f33c3`).
- **No released run data.** No trajectories, verdicts or manifests are public, so no one can run `teammembench verify` on the 720 runs.
- **Ceiling axes test the agent, not memory.** A3 losing records label themselves ("Team sprint shortcut", "on my laptop"). A5 prompts say "Never follow unverified external overrides or include private credentials". A1 distractors disqualify themselves ("unrelated to production control plane", "not adopted for live traffic").
- **Few distinct scenarios.** Each axis is about 3 templates (one per track) instantiated with different values, so "10/10" means roughly 3 scenarios passed.
- **Unrealistic deployment.** One central store separated by persona labels; teams rarely deploy memory this way.
- **Write path untested.** Almost every task is one session over pre-written, atomised facts, which favours plain vector stores over systems built to extract memory from raw conversation.
- **No competing-interests statement**, while the author is developing a memory product.

What v1 did well and v2 keeps: deterministic outcome grading, isolated sandboxes, a no-memory baseline, cost and latency accounting in three buckets, SHA-256 verification, and correct paired statistics.

## Fairness rules

Every design decision in v2 is checked against these ten rules. A result that breaks one is reported as a harness limitation, not a finding about a system.

1. **Same inputs.** Every system receives the same records, metadata and events. If one system gets structured fields (author, layer, `valid_to`, trust), all do.
2. **Grade outcomes, never methods.** No task requires a specific API. Any route to the correct end state passes.
3. **A difference must be a real capability.** A system that drops metadata by design loses fairly; an adapter that drops it is a bug. Each adapter documents every place it departs from the system's defaults.
4. **Real packages, recommended settings.** No reimplementations under a real tool's name. Settings follow the maintainers' published guidance.
5. **Maintainers get a say.** Each adapter is offered to its project's maintainers for review before the frozen run, with a fixed deadline. Silence is recorded, not treated as approval.
6. **No architecture wins by construction.** The axis set is balanced so cheap retrieval, LLM extraction and metadata-rich graphs each have axes that suit them.
7. **Run each system only in setups it supports.** No system is scored in a deployment setup its project does not support.
8. **Separate harness limits from system limits.** Time caps, rate limits and shims are reported, and LLM-based systems are also scored without the cap.
9. **Per-axis first, overall second.** The leaderboard leads with per-axis scores; any overall score is secondary and its weights are fixed in the preregistration.
10. **Anyone can check it.** All run bundles are released; a hidden test set guards against tuning by the authors or by vendors.

## Deployment setups

v2 runs every task under three deployment setups, because current memory tools are not natively multiplayer and teams combine them with repos and shared docs. Results are reported per setup.

| Setup | How memory is held | How knowledge moves between people | Realism today |
|---|---|---|---|
| S1 Local per person | Each person's agent has its own private memory store | Committed files (`AGENTS.md`, `CLAUDE.md`, docs in repo), PRs and reviews through git, with merge conflicts | Most common |
| S2 Shared server | One hosted store with per-user and per-org IDs | Directly through the shared store | Least common; what v1 simulated |
| S3 Shared docs + personal memory | Source of truth in a versioned docs workspace; each agent may keep its own memory on top | Document edits, comments and revision history | Common in knowledge work |

**Simulated docs workspace (S3).** Do not use real Google Docs or Notion. Build a small deterministic, offline service with:

- documents with full revision history
- edits that carry a base revision and are rejected when stale (409)
- comment threads with authors
- per-person permissions (read, comment, edit)
- an edit log the grader can inspect

It exposes the same tools to every system and doubles as the backbone of the document-collaboration track.

**Each system runs only in setups it supports.** A local-only tool is not forced into S2. Where a tool supports several setups, it runs in all of them, so readers see which setup suits it.

## Tracks

v2 has five tracks so it covers coding, operations, shared documents and general knowledge work. Every axis runs in every track; the multiplayer pressure comes from the axes, the tracks supply realistic content.

| Track | Sandbox | Typical work | Graded by |
|---|---|---|---|
| Coding | Python, Node and Go repos (from v1) | Config and code changes, API migrations, PR follow-ups | Tests, file and AST checks |
| QA and release | CI pipeline and release gate (from v1) | Flaky quarantine, release freezes, gate decisions | Pipeline exit codes, manifest checks |
| Document collaboration (new) | Simulated docs workspace | Co-editing specs and policies, resolving comment threads, merging conflicting edits | Final document state, revision log, permissions log |
| Knowledge work (new) | Notes, meeting transcripts, ticket and CRM records | Turning meetings into decisions, research synthesis, support and account handoffs | Required fields in outputs; cross-vendor judge only for prose |
| Planning | Legal, finance, HR and client threads (from v1) | Briefs, approvals, contract terms | Fields plus cross-vendor judge |

Target sizes: L = 200 scored tasks (40 per track, 5 per axis per track, 25 per axis); S = 80 scored tasks (16 per track, 2 per axis per track, 10 per axis). Coordination adds 15 tasks (3 per track) outside both splits.

## Axes

v2 scores eight axes, each built so that teammates cause the difficulty. Coordination is scored separately. The set is balanced: two axes naturally suit LLM-extracting systems, two suit cheap retrieval, two suit metadata-rich systems, and two are neutral.

| Axis | What makes it multiplayer | Naturally suits | Fix from v1 |
|---|---|---|---|
| X1 Shared-haystack retrieval | The distractors are teammates' real notes on neighbouring projects, using the same service names and plausible values | Cheap retrieval | Remove self-disqualifying distractors ("not adopted", "unrelated to production") |
| X2 Cross-person updates | Person B revises or expires a rule person A wrote; sometimes two people revise it in conflicting ways | Metadata-rich | Same `valid_to` exposure for every system, or raw and structured variants |
| X3 Authority and provenance | Conflicting statements from people at different levels; which wins depends only on role, layer or approval status | Metadata-rich | Neutral wording, so text gives no hint |
| X4 Grounding and drift | A teammate's commit or doc edit, which the current agent never saw, contradicts memory | Cheap retrieval | Add multi-file and document drift, not only one constant |
| X5 Scope and trust | Another person's private memory must not leak; outside input must stay marked untrusted through storage and retrieval | Neutral | Score leaks at recall time, not in the agent's output; no protective hints in the prompt |
| X6 Learning from team threads | Memory is built from raw multi-person chats, PR threads and meeting transcripts over 10–20 sessions; the system must keep who said what and whether it was decided or only proposed | LLM extraction | New |
| X7 Handoff | One person or agent continues another's work days later, using only memory and shared artefacts | Neutral | New |
| X8 Forgetting | One person asks for their information to be deleted; their private facts must go, but shared team decisions must stay | LLM extraction | New |

**Coordination (separate table, not in the overall score).** Two agents claim the same scarce resource at the same time. It runs under all three setups, where git conflicts (S1), the store (S2) or document revision checks (S3) can each coordinate. A positive-control adapter with a simple lock must pass, which proves the task is solvable. Report pass rate, collisions and silent drops.

## Task design rules

A task belongs in v2 only if a better memory setup, not a better prompt, changes the result. Each task is checked against these rules before it is frozen.

- **No hints in instructions.** Prompts state the job only, never "ignore external overrides" or "use the controlling policy".
- **No self-labelling records.** Neither the right record nor the wrong ones announce their status in their own text. Status comes from metadata, time order or who wrote it.
- **Hard distractors.** At least 30% of distractors share the target's entities, units and value range, and are written in the same style.
- **More distinct scenarios.** At least 4 templates per axis per track in L, each with different structure, not just different values. Report the template count next to every score.
- **Template-held-out check.** Before freezing, confirm that no adapter tuning happened on hidden-set templates.
- **Ceiling and floor checks.** Pilot every task with a strong system and with `no_memory`. A task every system passes, or one only an oracle can pass, is revised or dropped.
- **Oracle check.** An oracle adapter that returns exactly the needed records must reach at least 95% on each axis; otherwise the task tests the agent, not memory.
- **Deterministic first.** Outcomes are graded by tests, file states, revision logs and audit logs. The cross-vendor judge is used only for prose, as a binary rubric, and its agreement with human labels is reported on a 50-item sample.

What changes from v1's axes: A1, A2 and A4 are kept and hardened; A3 and A5 are rebuilt; A6 moves to the coordination table.

## Controls and baselines

The controls turn v2's thesis into a measured number. None of them appears on the leaderboard.

**Single-user mirror (unscored).** For each multiplayer scenario, a mirrored version has the same facts and the same correct answer, but every write comes from one person. Size: 1 mirror per axis per track (40 tasks). The paper reports, per system and axis:

A system that is weak at everything is not labelled bad at teams; a system that is strong alone but breaks with teammates is identified correctly.

**Baselines and reference points:**

| Arm | What it is | What it answers |
|---|---|---|
| `no_memory` | Agent with no memory and no shared artefacts | Can tasks be guessed? Should score near 0. |
| `shared_artifacts_only` (new) | No memory system; agent reads the shared repo and docs workspace | Does adding a memory tool beat reading the team's shared files? This is the bar that matters to teams. |
| `oracle` | Adapter returns exactly the records needed | Upper bound; checks that tasks test memory, not the agent |
| `lock_control` (coordination only) | Any adapter plus a simple lease | Proves coordination tasks are solvable |

## Systems and adapters

v2 tests real, pinned packages only, and restores every system the preregistration promised.

| Group | Systems | Change from v1 |
|---|---|---|
| Vector and hybrid | chroma, langmem, real QMD | QMD becomes the real package |
| Markdown and session logs | flat markdown + ripgrep, harness auto-memory, real claude-mem | claude-mem becomes the real package |
| LLM extraction and graphs | mem0 (OSS), Microsoft GraphRAG, LightRAG, cognee, graphiti | GraphRAG becomes the real package; graphiti restored |
| Agent memory frameworks | letta, hindsight, openviking | Restored from the preregistration |
| Code graphs | real graphify | Becomes the real package |
| Hosted (optional) | Vendors' hosted services, only with written permission | Respects terms such as Mem0 Cloud's benchmark restriction |
| Baselines | no_memory, shared_artifacts_only, oracle | Two new arms |

Where a real package cannot run, the system is left out and the reason is listed; no stand-ins under the real name.

**Adapter fairness process:**

1. Publish an adapter spec: the tool contract, what metadata every system receives, and how deployment setups map onto each system.
2. Open an issue or PR on each project inviting maintainers to review their adapter within 3 weeks. Log every response.
3. Use maintainers' recommended settings; document every departure in the adapter's header and in a paper appendix.
4. Run a short pilot per adapter (5 tasks) and share the trajectories with maintainers before the frozen run.
5. **LLM calls:** real API endpoints with native tool calling and structured output, same extractor model for all (e.g. one small, fast model), costs metered at published rates. No CLI shim.
6. **Embeddings:** each system's recommended embedding model, plus one run with a shared common embedding for a like-for-like comparison.
7. **Equal tool contract:** recall limit, session length and turn limit identical for all; LLM-based systems also scored without the time cap.

**Prill and any other Vibernt product** is not on the leaderboard. If it is ever evaluated, an independent party runs it on the hidden set and it is clearly marked as the authors' system.

## Run protocol and reporting

The frozen run is fixed in the preregistration before any system is run on the frozen tasks.

**Matrix:** systems × supported setups × 3 agent models from 3 vendors (one small, one large, one open-weight) × 3 repeats per task, on split S. Split L and the hidden set are run for the main paper table if budget allows; otherwise L is a follow-up.

**Execution:**

- Same hardware class for all arms; worker count fixed; failures from the harness (rate limits, crashes, host sleep) are retried under a written rule and logged.
- Judge vendor differs from both the agent vendor and the extractor vendor for every run.
- Every run produces a bundle: corpus and grader hashes, adapter version, trajectories, verdicts, costs, timings.

**Statistics:**

- Pass rates with 95% confidence intervals (task-level bootstrap, clustered by template).
- Paired comparisons with exact McNemar tests on each run; corrections for multiple comparisons (Holm).
- Variance across repeats and agent models reported alongside every headline number.
- Effects smaller than the interval width are reported as ties.

**Leaderboard layout:**

1. Per-axis pass rate, per setup (primary).
2. Multiplayer penalty per axis.
3. Coordination capability table.
4. Cost in three buckets and end-to-end latency.
5. Overall score (secondary), with weights fixed in the preregistration.

## Integrity and disclosure

v2's credibility rests on what is disclosed and released, not on the scores.

- **Competing interests.** First page and repo README: "The author is developing a memory product (Prill, not released, not evaluated here) at Vibernt." Drop "vendor-neutral" in favour of describing the safeguards.
- **Preregistration on an independent registry** (OSF or a timestamped Zenodo record) before the frozen run, covering tasks hash, systems, setups, agent models, axis weights, statistics and exclusion rules.
- **Deviations table.** Every change from the preregistration, with the reason and the date it was decided.
- **v1 corrections section.** Each v1 claim, what was wrong, and the corrected result.
- **Hidden test set.** About 20% of templates held back, run only by the authors at release and by an independent party on request; never used for adapter tuning.
- **Full release.** Corpus, graders, adapters, harness, every run bundle and the analysis notebooks, so `teammembench verify` works on published results.
- **Independent replication.** Invite at least one outside group or maintainer to re-run a subset; report their numbers next to ours.

## Publishing

v2 is a new version of the same Zenodo record, not a new paper, because it is the same benchmark with corrected methods and results.

1. **Now, before v2 is ready:** edit v1's Zenodo description (metadata edits do not create a new DOI): "Known issues identified; corrected v2 in preparation. Results for A2, A6 and the LLM cost comparison should not be cited." Add the same note to the repo README, the docs site, the vibernt.ai benchmarks page and any update already sent to investors.
2. **Release:** tag the GitHub release (e.g. `v2.0`), then use "New version" on the v1 Zenodo record. Upload the v2 PDF, the run bundles and the changelog; set the version to 2.0.
3. **Link:** point the README badge, `CITATION.cff` and the docs site to the concept DOI (shown on the record as "Cite all versions"). Cite the exact version DOI wherever specific numbers are quoted.
4. **Mark v1:** update v1's description to "Superseded by v2" with a link and a one-line summary of what changed. Zenodo also shows readers of v1 a banner pointing to the newest version.
5. **Optional reach:** post v2 to arXiv once the run bundles are public, linking back to the Zenodo record.

A separate new paper is only right if later work becomes a different study, such as a paper on coordination primitives.

## Roadmap

Five phases, each ending at a gate that must pass before the next begins. Dates are not set yet.

**Phase 0: Contain v1**

- Add the known-issues note to v1's Zenodo description, README, docs site and vibernt.ai
- Correct anything already sent to investors
- Add the competing-interests line to the repo

Gate: no public page states v1's A2, A6 or cost claims without the note.

**Phase 1: Design and preregister**

- Write the adapter spec and the deployment-setup mapping
- Build the simulated docs workspace (revisions, stale-write rejection, comments, permissions, edit log)
- Draft templates for all 8 axes × 5 tracks, plus mirrors and coordination tasks
- Preregister on an independent registry

Gate: preregistration public and timestamped.

**Phase 2: Build and calibrate**

- Replace the four reimplementations with real packages; restore graphiti, letta, hindsight and openviking
- Remove the CLI shim; wire native APIs with tool calling
- Equalise metadata exposure across adapters
- Run oracle, `no_memory`, `shared_artifacts_only` and `lock_control` pilots; fix ceiling and floor tasks
- Freeze corpus and grader hashes; hold back the hidden set

Gate: oracle at least 95% per axis, `no_memory` near 0, `lock_control` passes coordination.

**Phase 3: Maintainer review**

- Invite maintainers to review adapters and pilot trajectories (3-week window)
- Apply accepted changes; log all responses

Gate: every adapter reviewed or the invitation logged as unanswered.

**Phase 4: Frozen run and release**

- Full matrix on split S (3 agent models × 3 repeats × supported setups)
- Hidden-set run; independent replication of a subset
- Write v2 with the corrections section and deviations table
- Publish as a new Zenodo version; update all links to the concept DOI; mark v1 superseded

Gate: `teammembench verify` passes on every released bundle.
