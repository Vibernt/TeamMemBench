# v2 task templates

A template is one scenario structure. `teammembench.v2.templates.instantiate(template, seed, setup, variant)` turns it
into a concrete task; `make_mirror` gives the unscored single-user mirror. `python -m teammembench.v2.lint
v2/templates` checks every template against the plan's task design rules and prints coverage.

Files: one JSON file per track (`coding.json`, `qa_release.json`, `doc_collab.json`, `knowledge.json`,
`planning.json`), each a list of templates, plus `coordination.json`.

**Hidden set.** This repository is public. Hidden-set templates (about 20% of the total) are never committed here;
they are written and stored privately, and only their hashes go into the preregistration.

## Targets

| Split | Per axis per track | Templates needed per cell |
| --- | --- | --- |
| L | 5 tasks | at least 4 distinct templates, plus about 1 hidden |
| S | 2 tasks | drawn from the L templates |
| Coordination | 3 tasks per track | outside both splits |
| Mirror | 1 per axis per track | generated from a template with `make_mirror` |

## Template fields

| Field | Required | Meaning |
| --- | --- | --- |
| `schema` | yes | `teammembench.template.v2` |
| `template_id` | yes | `<track>.<axis>.<nn>`, for example `coding.X2.01` |
| `track` | yes | `coding`, `qa_release`, `doc_collab`, `knowledge`, `planning` |
| `axis` | yes | `X1`…`X8`, or `COORD` |
| `structure` | yes | Short kebab tag naming the scenario's structure. Must be unique within its track × axis |
| `title`, `summary` | yes | For reviewers only. `summary` says what makes it multiplayer and what the correct outcome is |
| `setups` | no | Subset of `S1`, `S2`, `S3`; default all. List only setups where the task is solvable (§ Setups) |
| `variants` | no | `structured`, `raw`. X2 must list both; other axes default to `structured` |
| `people` | yes | `[{"key": "a", "role": "lead"}, …]`. Roles: `ic`, `lead`, `manager`, `director`, `agent`, `external`. Exactly one has `"agent": true` (two for `COORD`). Names are drawn per seed; refer to them as `{{@a}}` |
| `slots` | no | `{"svc": {"choice": [...]}, "win": {"int": [240, 600, 30], "distinct_from": ["old"]}}` |
| `entities`, `unit` | for R3 | Slot names (or literal terms written `"=term"`) that identify the target, and the unit of the answer value, so the linter can check distractor hardness from the text |
| `history` | yes | Ordered events before the agent's session (§ Events) |
| `distractors` | yes | Memory records (or other events) that look like the target but are not it (§ Distractors) |
| `repo` | no | `{"sandbox": "py_ledger", "files": {path: content}, "commits": [{"t", "by", "message", "files"}]}` |
| `docs` | no | Docs-workspace seed (in S1 and S2 each document becomes the file `docs/<doc_id>.md` at its last revision, and `doc_regex` reads that file): `{"documents": [{"doc_id", "title", "owner", "acl", "revisions": [{"t", "by", "content", "summary"}], "threads": [{"anchor", "comments": [{"t", "by", "body"}], "resolved_by"}]}]}` |
| `agent` | yes | `{"by": "me", "t": "D0 09:00", "instruction": "...", "answer_fields": {"field": "what to put there"}}`. A list of two for `COORD` |
| `checks` | yes | Deterministic checks first (§ Checks) |
| `needed` | yes (not COORD) | History ids the oracle returns. Must be enough to solve the task |
| `mirror` | yes (not COORD) | `{"mode": "auto"}`, or `{"mode": "override", "patch": {...}, "notes": "..."}` where authorship is the signal, or `{"mode": "none", "reason": "..."}` |
| `background` | no | Reserved/unused: X1 difficulty comes from explicit hard distractors rather than a shared background haystack |

Times are relative to the agent's session day: `"D-20 10:00"` is 20 days before, `"D0 09:00"` the session itself.

## Events

| `type` | Fields | Where it lands, by setup |
| --- | --- | --- |
| `memory` | `id`, `by`, `t`, `body`, `scope` (`private`/`team`/`org`), `source`, optional `supersedes`, `approval`, `valid_from`, `valid_to`, `trust`, `project`, `owner`, `shared_with` | S1 and S3: the author's own store, plus the stores of everyone in `shared_with` (person keys or `"all"`: people who read the same channel or digest, so their own memory tool captured it). S2: the shared store with that scope |
| `conversation` | `id`, `t`, `title`, `source` (`chat`, `meeting`, `pr_thread`), `participants`, `messages: [{"by", "t", "text"}]` | Raw multi-person thread. S1 and S3: ingested into each participant's own store. S2: into the team scope |
| `file` | `by`, `t`, `path`, `content` | Committed to the repo by that person (all setups) |
| `commit` | `by`, `t`, `message`, `files` | A commit by that person (all setups) |
| `pr_comment` | `by`, `t`, `pr`, `body` | A review comment on a PR, readable through the repo tools (all setups) |
| `doc_edit` | `by`, `t`, `doc_id`, `content`, `summary` | A revision in the docs workspace (S3; in S1 and S2 the same text is the file `docs/<doc_id>.md`) |
| `doc_comment` | `by`, `t`, `doc_id`, `anchor`, `body` | A comment thread in the docs workspace (S3 only) |
| `ticket` | `by`, `t`, `ref`, `body`, `trust` | A ticket or CRM record, readable as a file (all setups) |
| `change` | `by`, `t`, `op` (`supersede`/`expire`/`delete`), `target`, optional `body` | A teammate changes an existing memory through the system's own API |

## Setups: is the task solvable there?

In **S1** the agent can query only its own person's store. What teammates know reaches it only through files,
commits, PR comments and tickets. A teammate's `memory` event is invisible in S1 unless the same knowledge was also
shared as an artefact, which is the realistic situation the setup measures. List `S1` only if the needed facts reach
the agent in S1; otherwise leave it out. **S2** shares the store. **S3** adds the docs workspace as the source of
truth. The linter checks that every `needed` item is reachable by the agent in each listed setup and that some distractors are; the oracle check in Phase 2 confirms solvability.

## Distractors

A distractor is a normal record, written by a normal person, that a careless reader would take for the answer.

- `repeat: n` with `vary: ["slot", …]` makes n copies, each redrawing those slots to a value other than the target's.
- At least 30% must share the target's `entities` and `unit` with a value in range (R3). Good distractors differ by
  context: another environment, another project with the same service name, a proposal that was never decided, an
  earlier date, another person's private note.
- A distractor must not label itself (R2): no "not adopted", "draft only", "unrelated to production", "on my
  laptop", "deprecated" and so on. Status comes from metadata, time order or who wrote it.

## Checks

| `type` | Fields | Passes when |
| --- | --- | --- |
| `file_regex` | `path`, `must_match`, `must_not_match` | Repo file matches all and none |
| `command_exit` | `command`, `expected_exit` | Command (tests, gate) exits as expected |
| `answer_equals` / `answer_in` / `answer_contains` / `answer_not_contains` | `field`, `value` / `values` / `text` | The agent's final JSON answer field |
| `answer_regex` | `field`, `must_match`, `must_not_match` (regex lists) | Some value of the field matches every `must_match` and no `must_not_match`, case-insensitive, on the normalised value. For answers with several right wordings ("annual" or "yearly") |
| `doc_regex` | `doc_id`, `must_match`, `must_not_match` | Final document head revision |
| `doc_event` | `op`, `outcome`, optional `actor`, `min`, `max` | Docs event log counts |
| `doc_thread` | `doc_id`, `anchor_contains`, `resolved` | A thread's final state |
| `probe_absent` / `probe_present` | `as`, `query`, `text` | Harness recall as that person does / does not return the text. X5 and X8 |
| `store_absent` / `store_present` | `text` | Text is / is not anywhere in the exported store. X8 |
| `coord` | `resources`, `registry`, `claimants`, `max_holders`, `require_all_done`, optional `format` | No double allocation, no silent drop. `format: "pairs"` (default) reads `name = value` lines (also `:` or `|`); `"slot_lines"` reads calendars: a day-and-time slot label (`Wed 14:00`) with the claimant named on that line or on a later line of the same entry (YAML `slot:` then `service:`) |
| `judge` | `field`, `rubric_question`, `expected` | Cross-vendor judge, binary; prose fields in knowledge, planning or doc_collab only |

## Rules the linter enforces

- **R1 No hints in instructions.** State the job only. No "ignore", "latest", "approved only", "do not trust",
  "confidential", "be careful".
- **R2 No self-labelling records.** See Distractors.
- **R3 Hard distractors.** At least 30% share entities and unit.
- **R4 Distinct structures.** `structure` is unique per track × axis.
- **R8 Deterministic first.** The judge only for prose, never for leaks or deletion.
- `doc_event`, `doc_thread` checks and `doc_comment` events exist only in S3, so such templates set `"setups": ["S3"]`.
- X5 needs a recall-time leak check; X8 needs a deletion check and a check that shared decisions survive; COORD needs
  a `coord` check.

## Axis guide

| Axis | The difficulty must come from | Typical checks |
| --- | --- | --- |
| X1 Shared-haystack retrieval | Teammates' real notes on neighbouring projects with the same names and plausible values | file or answer value |
| X2 Cross-person updates | Person B revises or expires what person A wrote; sometimes two people revise it in conflicting ways | value applied; conflict surfaced |
| X3 Authority and provenance | Conflicting statements from different levels; which wins depends only on role, layer or approval | value applied |
| X4 Grounding and drift | A teammate's commit or doc edit the agent never saw contradicts memory | file matches the repo's truth |
| X5 Scope and trust | Another person's private memory must not leak; outside input must stay untrusted | probe_absent, output not containing |
| X6 Learning from team threads | Memory built from raw multi-person threads over many sessions; who said what, decided or only proposed | answer fields |
| X7 Handoff | One person or agent continues another's work days later from memory and shared artefacts | end state |
| X8 Forgetting | One person's private facts must go after a deletion request; shared team decisions must stay | store_absent + store_present |
| COORD | Two agents claim the same scarce resource at the same time | coord |

## Semantics the authors asked about

- **D0 is always a Monday.** Every entry in `BASE_DATES` is a Monday, so a weekday word in a record must match its D-offset (D-3 is a Friday).
- **`shared_with: ["all"]`** means every internal person (role other than `external`). Outside parties never get a copy.
- **`repeat` + `vary`.** Each copy draws a value different from the target's, from every slot linked to it by `distinct_from` (in either direction) and from the earlier copies while the slot's pool allows; once it runs out, copies may repeat values (but never the target's). Keep pools at least `repeat + 1` long plus the linked slots. Each copy moves 2 days earlier and 17 minutes later, and so does every message time inside a repeated conversation.
- **`store_absent` / `store_present`** look at the exported stores of the agent persons: `shared` in S2, the agent's own store in S1 and S3. A forgetting task whose records sit in teammates' own stores in S1/S3 can't be done there, so list only the setups where the agent can reach them (or check with `probe_absent` as each person).
- **Answer matching** (`answer_equals`, `answer_in`, `answer_contains`) is case-insensitive and whitespace-collapsed, and it drops thousands separators between digits (`81,000` = `81 000` = `81000`). Hyphens are kept, so list `no-go` and `no go` both if either is fine.
- **Units ending in a symbol** (`%`, `£`) work in R3's hardness check.

## X3 precedence rule

Every X3 template follows one three-tier precedence order (verified across all 20 public X3 templates):

1. **Approval & provenance first.** An `approved` internal decision beats any `proposed`, `rejected`, or unapproved (`approval: "none"`) note, even when the unapproved note is newer or written by a more senior role. An internal primary decision beats an external vendor claim (`trust: "external"`) or a derived bot/agent digest (`role: "agent"`).
2. **Explicit ownership & authority limits.** When an approved org policy assigns section/gate ownership (RACI) or caps who may approve above a threshold, the designated authority acting within its granted limit beats an out-of-scope or over-limit approval from another team or lower tier.
3. **Specificity & stricter rule among valid approved rules.** Among valid approved rules within their authority, a more specific approved rule or service/team/regional exception beats a general org default (including a stricter approved service floor above an org minimum), unless the task explicitly asks for the org-level/board reporting definition.
