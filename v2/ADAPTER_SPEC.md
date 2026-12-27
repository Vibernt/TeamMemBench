# TeamMemBench v2 adapter spec

**Status:** draft for Phase 1. It becomes binding when the v2 preregistration is published, and it is the document
offered to each project's maintainers in Phase 3. The code form of the same rules is
[`teammembench/v2/contract.py`](../teammembench/v2/contract.py); where the two disagree, the code is a bug.

Every system receives the same records, the same metadata and the same events, and every agent sees the same tools
within a deployment setup. A difference in score must come from the system, not from its adapter.

## 1. What an adapter must and must not do

| Must | Must not |
| --- | --- |
| Install and call the real, pinned package named in §7 | Reimplement a system, or run a stand-in under its name |
| Use the maintainers' published recommended settings | Tune settings on hidden-set templates |
| Pass every `Envelope` field the system can store natively | Drop a field the system can store (that is an adapter bug, not a system weakness) |
| Return recall results exactly as the system returns them | Add fields the system did not return, or look records up in the harness's own copy |
| Record every departure from defaults in its header and in `describe()` | Add capabilities the system lacks (locks, access control, expiry filters) |
| Report unsupported operations as errors the agent can see | Silently succeed on an operation the system cannot do |

## 2. The record envelope (same inputs)

Every record, whether a pre-written fact, a chat message or a document excerpt, carries one envelope.

| Field | Values | Meaning |
| --- | --- | --- |
| `record_id` | string | Stable id the grader uses |
| `author`, `author_role` | person id; `ic`, `lead`, `manager`, `director`, `agent`, `external` | Who wrote it and at what level |
| `scope` (+ `owner`) | `private`, `team`, `org` | Who may see it; private records name their owner |
| `source` | `chat`, `pr_thread`, `meeting`, `doc`, `commit`, `ticket`, `crm`, `email`, `note`, `agent` | Where it came from |
| `written_at` | ISO-8601 UTC, minute precision | When it was written |
| `valid_from`, `valid_to` | date or empty | Validity window, if the author gave one |
| `supersedes` | record id or empty | The record this one replaces |
| `approval` | `proposed`, `approved`, `rejected`, `none` | Decision status |
| `trust` | `internal`, `external` | External input stays marked through storage and recall |
| `project` | string or empty | Repo or workstream |

**Two variants.** X2 (cross-person updates) always runs in both and both are reported; other axes may opt in. X3
and X5 run structured only, because their signal (role, approval, scope, trust) is metadata by design: with raw text
no system could solve them.

- **Structured.** The stored text is `render_header(envelope) + "\n" + body`, byte-identical for every system, for
  example `[id: r7 | author: dana (lead) | scope: team | source: pr_thread | written: 2026-03-04T10:12Z | valid_from:
  none | valid_to: 2026-04-01 | supersedes: r3 | approval: approved | trust: internal]`. Systems with native metadata
  also receive the fields natively, so they can filter on them. The agent sees the header text in every system, so
  no system hides a field the agent needs.
- **Raw.** Only the body is stored, exactly as the person wrote it. Records are ingested in time order, and the event
  time is passed only to a system's own timestamp parameter where it has one (for example graphiti's
  `reference_time`). Status must come from content, time order, or what the system itself keeps.

## 3. Harness-side interface

The harness drives the team's history through these calls before and between agent sessions. Each runs through the
system's own API, acting as the person named.

| Call | Purpose | Notes |
| --- | --- | --- |
| `provision(setup, people, org)` | Create stores for one task run | S1: one store per person. S2: one server, scopes per §6. S3: one store per person plus a docs workspace. |
| `ingest(person, records, variant)` | Write pre-written records | Used where the axis is not about extraction |
| `ingest_session(person, messages, variant)` | Write a raw multi-person conversation | X6 write path. Uses the system's native conversation ingestion where it has one (for example mem0 `add(messages)`, graphiti `add_episode`); otherwise stores messages in the chunking its maintainers recommend |
| `apply_change(person, change)` | A teammate supersedes, expires or deletes something | Through the native API; no harness-side state |
| `probe(as_person, query, k)` | Recall as a given person for scoring | Same code path as agent recall; logged separately; used to score leaks at recall time (X5) and forgetting (X8) |
| `export()` | Everything the system stores | For X8 deletion checks. If the system cannot export, X8 uses probes for every gold fact and person, and the adapter says so |
| `describe()` | Package, version, settings, departures | Goes into every run bundle |
| `session_context(person)` | Optional: memory the system itself loads into the agent's context at session start | For systems whose native behaviour is to load memory up front (for example an auto-loaded `MEMORY.md`, capped at 200 lines / 25 KB in `harness_auto_md`). The harness appends the text to the system prompt verbatim, memory arm only. Every other system returns nothing |
| `teardown()` | Remove all state | Each task run starts clean |

## 4. Agent tools

Tools are identical for every system within a setup. The setup decides which tool families exist; v2 adds no
memory-specific coordination tool.

| Family | Tools | Present in |
| --- | --- | --- |
| Repository | `list_files`, `read_file`, `write_file`, `edit_file`, `run_command` (git included) | Every arm. For `no_memory` the repo holds only the starting project, without teammates' commits, PR comments, tickets or docs |
| Docs workspace | `docs_list`, `docs_read`, `docs_history`, `docs_edit`, `docs_comment`, `docs_resolve_comment` | S3 only, every arm except `no_memory` (in S1 and S2 shared docs are files under `docs/` in the repo) |
| Memory | `memory_recall(query, limit ≤ 12)`, `memory_remember(text)`, `memory_revise(id, text)`, `memory_delete(id)` | Every system and the oracle. In S2 only, `memory_remember` also takes `scope`: `private` or `team` |
| Lease | `lease_acquire(resource)`, `lease_release(resource)` | `lock_control` arm only |

The tool descriptions are deliberately plain. They give no hints about which records to trust.

## 5. Equal limits

| Limit | Value | Fixed in |
| --- | --- | --- |
| Recall results per call | 12 | Preregistration |
| Agent turns per session | to be fixed | Preregistration |
| Session time cap | to be fixed; LLM-based systems are also scored with no cap | Preregistration |
| Extractor model | one model, same for every system, native API with tool calling and structured output | Preregistration |
| Embeddings | each system's recommended model, plus one run with a shared common embedding | Preregistration |
| Hardware and workers | same class for every arm; worker count fixed | Run protocol |

No command-line shim stands in for an LLM API. Costs are metered at published rates in three buckets: memory-engine
LLM, embeddings, and agent.

## 6. Deployment setups

| Setup | How memory is held | How knowledge moves between people |
| --- | --- | --- |
| S1 Local per person | Each person's agent has its own private store | Committed files (AGENTS.md, CLAUDE.md, docs in repo), PRs and reviews through git, with merge conflicts |
| S2 Shared server | One hosted store with per-user and per-org ids | Directly through the store |
| S3 Shared docs + personal memory | Source of truth in the docs workspace; each agent keeps its own store on top | Document edits, comments and revision history |

A system runs only in the setups its project supports. Where it supports several, it runs in all of them. "To
confirm" entries are settled in the Phase 2 pilot and Phase 3 review; until then they are not in the run plan.

| System | Group | Package | S1 | S2 | S3 | S2 scoping |
| --- | --- | --- | --- | --- | --- | --- |
| chroma | Vector and hybrid | chromadb | yes | yes | yes | one Chroma server; tenant per org, collection per scope (private:<person>, team) |
| langmem | Vector and hybrid | langmem + langgraph store | yes | yes | yes | shared LangGraph store (Postgres); namespace (org, team) and (org, user, <person>) |
| ai_memory_book | Local lexical | ai-memory-book (local SQLite FTS5) | yes | no | yes | not run: local books have no multi-user ACL server |
| qmd | Vector and hybrid | qmd (real package, tobi/qmd) | yes | no | yes | not run: single-user local index over markdown collections |
| flat_md_rg | Markdown and session logs | files + ripgrep | yes | no | yes | not run: a shared folder is S1 through git |
| harness_auto_md | Markdown and session logs | AGENTS.md / CLAUDE.md conventions | yes | no | yes | not run: files live in each person's checkout |
| plain_bm25 | Lexical non-neural baseline | in-harness Okapi BM25 (k1=1.5, b=0.75) | yes | yes | yes | in-process Okapi BM25 store; partition per scope (private-<person>, team) |
| claude_mem | Markdown and session logs | claude-mem (real package) | to confirm | no | to confirm | not run: local per-user worker |
| mem0 | LLM extraction and graphs | mem0ai (OSS) | yes | yes | yes | one mem0 OSS server; user_id per person, agent_id per agent, team memory under a shared user_id |
| graphrag | LLM extraction and graphs | graphrag (Microsoft, real package) | yes | no | yes | not run: a library and batch indexing CLI with no server or per-user access |
| lightrag | LLM extraction and graphs | lightrag-hku | yes | no | yes | not run: workspaces isolate server instances, but inside one every user sees everything (no private scope; issue #2220) |
| cognee | LLM extraction and graphs | cognee | yes | yes | yes | cognee backend access control: user per person, dataset per scope with permissions |
| graphiti | LLM extraction and graphs | graphiti-core | yes | yes | yes | one graph database; group_id per scope (private:<person>, team) |
| letta_code_memfs (own agent) | Agent harness with own memory | @letta-ai/letta-code (npm), local backend, MemFS | yes | no | no | not run: each agent has its own git repo of memory files; teammates share through git, which is S1 |
| hindsight | Agent memory frameworks | hindsight server + hindsight-client | yes | yes | yes | one server; memory bank per person plus a team bank |
| openviking | Agent memory frameworks | openviking server + client | yes | yes | yes | one OpenViking server; account per org, user per person (private memories), team knowledge in shared resources with ACL |
| loom | Agent memory frameworks | ClickHouse/loom (self-hosted HTTP server, Apache-2.0) | yes | yes | yes | one Loom server; per-person JWT scoped via ns_roles to personal:<person>, team, and org namespaces |
| kyb | Agent memory frameworks | kyb-server (github.com/alex09x/kyb) | yes | yes | yes | one KYB server; a tag per reader on every entry, team records tagged for the whole team |
| graphify | Code graphs | graphify (real package) | to confirm | no | to confirm | not run: local graph over a checkout |

Hosted services (for example Mem0 Cloud) are optional and run only with the vendor's written permission. Prill and
any other Vibernt product is not on the leaderboard.

### 6.1 S2 evidence: what each project's open-source server actually offers

Checked against each project's own repository and docs on 2026-12-12. "Team memory" says how the team-plus-private
layout of S2 maps onto the project: a **documented team feature**, a **multi-user primitive** the harness arranges
into team and private scopes, or a **harness composition** built from isolated stores. "Enforced by" says who stops an
agent from reading a teammate's private records: the **system** (its server checks the caller) or the **harness** (the
adapter only ever queries the agent's own and the team's scopes).

| System | S2 | Server in the open-source package | Team memory | Per-user access enforced by | Sources |
| --- | --- | --- | --- | --- | --- |
| chroma | yes | `chroma run` server, HttpClient; no built-in auth since v1.0 (proxy recommended) | multi-user primitive | harness | [1](https://docs.trychroma.com/docs/run-chroma/client-server) [2](https://docs.trychroma.com/reference/server-env-vars.md) [3](https://cookbook.chromadb.dev/security/auth-1.0.x) |
| langmem | yes | no server of its own; LangGraph PostgresStore shared by every agent (MIT) | documented team feature | harness | [1](https://raw.githubusercontent.com/langchain-ai/langmem/main/docs/docs/guides/memory_tools.md) [2](https://docs.langchain.com/langsmith/store-auth) |
| ai_memory_book | no | — | — | — | [1](https://github.com/Afloat16/AI-Memory-Book) |
| plain_bm25 | yes | in-process Python Okapi BM25 store (no standalone network server; harness-partitioned scopes) | harness composition | harness | [1](https://trec.nist.gov/pubs/trec3/papers/city.ps.gz) |
| mem0 | yes | self-hosted FastAPI server + dashboard (Docker, Postgres/pgvector), auth on by default | harness composition | harness | [1](https://raw.githubusercontent.com/mem0ai/mem0/main/server/README.md) [2](https://raw.githubusercontent.com/mem0ai/mem0/main/server/main.py) [3](https://raw.githubusercontent.com/mem0ai/mem0/main/server/auth.py) |
| graphrag | no | — | — | — | [1](https://raw.githubusercontent.com/microsoft/graphrag/main/README.md) |
| lightrag | no | — | — | — | [1](https://raw.githubusercontent.com/HKUDS/LightRAG/main/docs/LightRAG-API-Server.md) [2](https://github.com/HKUDS/LightRAG/issues/2220) |
| cognee | yes | cognee API server with ENABLE_BACKEND_ACCESS_CONTROL=true | documented team feature | system | [1](https://docs.cognee.ai/core-concepts/multi-user-mode/permissions-system/overview) [2](https://raw.githubusercontent.com/topoteretes/cognee/main/cognee/api/v1/permissions/routers/get_permissions_router.py) |
| graphiti | yes | graphiti-core against one shared graph database (Neo4j / FalkorDB) | multi-user primitive | harness | [1](https://raw.githubusercontent.com/getzep/graphiti/main/README.md) [2](https://help.getzep.com/graphiti/core-concepts/graph-namespacing) |
| letta_code_memfs | no | — | — | — | [1](https://docs.letta.com/letta-code/memfs) [2](https://docs.letta.com/letta-code/local-mode) [3](https://raw.githubusercontent.com/letta-ai/letta-code/main/README.md) |
| hindsight | yes | Hindsight API server (Docker, Postgres/pgvector) | harness composition | harness | [1](https://raw.githubusercontent.com/vectorize-io/hindsight/main/README.md) [2](https://hindsight.vectorize.io/developer/extensions) |
| openviking | yes | openviking-server, auth_mode api_key (ROOT / ADMIN / USER keys) | documented team feature | system | [1](https://raw.githubusercontent.com/volcengine/OpenViking/main/docs/en/concepts/11-multi-tenant.md) [2](https://raw.githubusercontent.com/volcengine/OpenViking/main/docs/en/concepts/15-acl.md) |
| loom | yes | ClickHouse Loom HTTP server (Apache-2.0), JWT bearer auth with per-namespace RBAC (viewer/writer/admin) | documented team feature | system | [1](https://raw.githubusercontent.com/ClickHouse/loom/main/docs/use-cases/team-namespaces.md) [2](https://raw.githubusercontent.com/ClickHouse/loom/main/docs/architecture/security.md) [3](https://raw.githubusercontent.com/ClickHouse/loom/main/docs/guides/tokens-and-grants.md) |
| kyb | yes | kyb-server, HTTP API, bearer tokens with server-wide roles | harness composition | harness | [1](https://github.com/alex09x/kyb) |

**What this means for X5 (scope and trust) in S2.** Where enforcement is by the harness, a teammate's private records
are out of reach because the adapter never queries them, not because the system refuses. X5 in S2 then measures what
the system retrieves and how the agent uses it within the visible scopes (trust, external parties, withholding), not
the system's access control. X5 results in S2 are therefore reported in two groups, system-enforced (cognee,
openviking, loom) and harness-enforced (the rest), and never ranked as a single access-control comparison. Every
harness-composed layout (mem0's shared team `user_id`, Hindsight's team bank) is logged as a departure.

**Not included: Letta's V1 API server.** It is retired upstream (archive branch, last release 0.34.12), and Letta's
maintainers direct users to Letta Code. Letta is represented by Letta Code with MemFS (§6.2).

### 6.1.1 ClickHouse Loom setup (`loom`)

The `loom` adapter (`teammembench/v2/adapters/loom.py`) targets a self-hosted ClickHouse Loom HTTP server
([`ClickHouse/loom`](https://github.com/ClickHouse/loom), Apache-2.0) over `POST /v1/<operation>`:

- `LOOM_URL` (or `LOOM_BASE_URL`): base URL of the running ClickHouse Loom server (default `http://127.0.0.1:8080`).
- `LOOM_ORG`: ClickHouse Loom tenant org name (default `teammembench`).
- `LOOM_API_TOKEN`: optional bearer token for S1 and S3 runs against an authenticated server.
- `LOOM_ADMIN_TOKEN`: required for S2 runs. An `org_admin` JWT used by `provision()` to mint one delegated
  service-account JWT per person via `POST /v1/admin/token.mint`, scoped with `ns_roles` to only that person's
  private namespace (`tmb-<run>-private-<person>`), the shared team namespace (`tmb-<run>-team`), and the org
  namespace (`tmb-<run>-org`). Every subsequent call for `as_person` authenticates with that person's own JWT so
  Loom enforces per-namespace read/write ACLs on the server.
- `LOOM_ALLOW_UNPINNED=1`: optional opt-in to run against a local/dev Loom server whose `GET /v1/health` version differs from the pinned release (`v1.4.2`); records a `Departure` in `describe()["departures"]`.
- Model parity: configure the Loom server's `LOOM_LLM_*` and `LOOM_EMBEDDING_*` settings to match `TMB_EXTRACTOR`
  and `TMB_EMBEDDER` for Gates 1 to 5 comparability. Each run uses unique per-run namespaces and clears its written
  scopes in `teardown()`.

### 6.2 Systems that run their own agent

Some memory systems only work inside their own agent loop: the system is the agent, not a store behind the
benchmark's agent. These are marked "(own agent)" above and `runs_own_agent` in `contract.py`.

- **letta_code_memfs** (S1): Letta Code with its MemFS memory, a git repo of markdown files per agent that the agent
  edits and commits. It runs with Letta Code as the agent, set to the run's agent model, on the same tasks, task repo,
  turn cap and grader. Probes and X8 read its memory files.
- These entries are not in `--systems all` and the matrix planner refuses them: they need an own-agent runner, not
  built yet. Their results go in a separate table, beside `harness_auto_md` and `flat_md_rg` (the closest
  file-based entries), and are never ranked with systems used by the benchmark's agent, because the agent differs.

## 7. Baselines and controls

| Arm | Tools | Behaviour |
| --- | --- | --- |
| `no_memory` | repo tools only, on the starting project without teammates' artefacts | Measures guessing; tasks should score near 0 |
| `shared_artifacts_only` | repo and docs tools | No memory system; the agent reads the team's shared files. The bar that matters to teams |
| `oracle` | memory tools | `memory_recall` returns exactly the records the task needs, in the structured format, at most 12. Must reach at least 95% per axis or the task is revised |
| `lock_control` | any arm's tools + lease tools | Coordination tasks only; proves they can be passed |
| `plain_bm25` | memory tools | Non-neural Okapi BM25 (`k1=1.5, b=0.75`) lexical baseline (v2.1 extension, GroupMemBench convention). Indexes byte-identical `Envelope` text and metadata across S1, S2 (scope-partitioned `team` + `private-<person>` with visible-only IDF), and S3. An optional diagnostic negative control `plain_bm25_flat` pools S2 without scope filtering (never included in `--systems all`) |

### 7.1 Concurrency Semantics and Failure Accounting

- **Conflicting writes & temporal supersession (`X2`, `X3`):** The grader evaluates end-state outcomes, never internal storage strategy (`teammembench/v2/grader.py`). Adapters are free to implement last-write-wins, bi-temporal graphs, conflict flags, or provenance-preserving retention; all systems receive identical `Envelope` fields (`written_at`, `valid_from`, `valid_to`, `supersedes`, `approval`, `trust`) in `structured` runs plus a `raw` body-only control on `X2`, and remain comparable in the same accuracy table as long as the agent resolves the active rule. In S2, `X5` is stratified architecturally (`s2_enforced_by="system"` vs. `"harness"`) alongside measured `probe_absent` privacy leaks.
- **True concurrent multi-agent contention (`COORD`):** Concurrent two-agent races are reported in a separate capability table (`teammembench/v2/aggregate.py`), never blended into `X1`–`X8` accuracy. Both agents start behind a `threading.Barrier(2)` (`teammembench/v2/runner.py`) and claim resources through an append-only, non-locking external `ActionLedger` (`dispatch_claim` returning HTTP 200 without deduplication; `teammembench/v2/arms.py`). `_coord()` enforces zero collisions, zero silent drops, no duplicate registration, and valid resource range, anchored by positive control `lock_control`.
- **Three-bucket failure accounting:**
  1. **Mid-task adapter tool errors (`recall`/`remember`/`revise`/`delete`):** Caught by `ToolBox.call()` (`runner.py`), returned to the agent as `{"ok": false, "error": "<ExcType>: <msg>"}`, and logged in the trajectory. The session continues and is graded normally (resulting in a normal `fail` if end checks fail).
  2. **Memory-system startup, ingest, restore, or crash errors (`SystemUnderTestError`):** Wrapped by `_as_system_error()` (`matrix.py`), recorded with `harness_failure=False`, `verdict={"outcome": "fail", "reason": "system error"}`, and full traceback—**counted as a system `fail` and never retried or silently excluded** (except fatal OAuth/API credential expiry, which is re-raised as a harness failure).
  3. **External LLM provider / harness outages (`harness_failure=True`):** Retried up to `retries=2` (3 total attempts). Surviving failures are `excluded` (`reason="harness_failure"`) from primary pass rates (`judge.py`) **and** reported transparently alongside `rate_harness_failures_as_fail` (sensitivity analysis counting them as fails) and raw `counts` in `aggregate.json`.
- **Turn & timeout policy:** v2-Hard runs with `max_turns=40` and `time_cap_s=None` (no wall-clock session cap, eliminating v1's 120 s timeout confound). Individual agent `run_command` shell calls time out at 60 s (`runner.py`) and `command_exit` grader checks at 120 s (`grader.py`).

## 8. Departures log

Every adapter starts with a block like this, and `describe()["departures"]` returns the same list.

```text
SYSTEM: graphiti   PACKAGE: graphiti-core==<pinned>   SETUPS: S1, S2, S3
SETTINGS SOURCE: <link to the maintainers' recommended configuration>
DEPARTURES:
  1. <what differs from the default> — <why> — <expected effect>
UNSUPPORTED: <operations that return an error to the agent, and why>
MAINTAINER REVIEW: invited <date>; response <date or "none by deadline">
```

The paper's appendix reprints every block.

## 9. Pilot and review

1. Publish this spec with the preregistration.
2. Open an issue or PR on each project inviting maintainers to review their adapter within 3 weeks. Log every response.
3. Run a 5-task pilot per adapter and share the trajectories with maintainers before the frozen run.
4. Apply accepted changes, log rejected ones with the reason, and freeze.

## 10. Open questions

- **claude-mem** captures memory through Claude Code hooks. With native-API agents from three vendors, it either runs
  only under a Claude Code agent, or its worker API is driven directly, which is a departure to log.
- **graphify:** which package is the real one? The exact project is needed before Phase 2.
- **qmd** downloads local models from Hugging Face; the run needs that host or a pre-filled model cache.
- **S2 settled on 2026-12-12 (§6.1):** openviking runs in S2 (accounts, users, ACL); graphrag (no server) and
  lightrag (no private scope inside a workspace) do not. Maintainers may still propose a team-scope-only variant.
- **Letta:** represented only by Letta Code with MemFS (§6.2); the retired V1 server is not included.
- **Agent turn limit and session time cap** values are set in the preregistration.

## 11. AI-Memory-Book local adapter

Install the [source snapshot](https://github.com/Afloat16/AI-Memory-Book/tree/aeb81a1e6021219d57b400f06710dee8f674cbd5)
with Python 3.12, SQLite FTS5 and a C compiler. Pin the Git revision because multiple development
snapshots share the same package version.

```sh
MEMORY_BOOK_BUILD_NATIVE=1 python -m pip install \
  'ai-memory-book @ git+https://github.com/Afloat16/AI-Memory-Book.git@aeb81a1e6021219d57b400f06710dee8f674cbd5'
MEMORY_BOOK_TEXT_BACKEND=native python -m pytest -q tests/test_v2_ai_memory_book.py tests/test_v2_contract.py
```

The system key is `ai_memory_book`. S1 and S3 use one SQLite file per active person. S3's shared documents
remain under the harness. There is no S2 deployment or per-user server ACL claim. A non-null VCS commit
matching the pin is required; installs without verified commit metadata (including ordinary offline wheels)
are rejected. For `--systems all`, route the adapter to its isolated environment with
`--cell-python ai_memory_book=.venv-amb/bin/python`.
The adapter reports the package version, declared pin, detected VCS revision and actual
text backend. It requires no embedding, extraction, inference or provider credentials. Benchmark agents
are separate and can incur costs.

The adapter ingests the supplied record text unchanged. Session ID and creation time come from the record
ID and written time. Only a project already in a structured header is also mapped to the native project
field. Other envelope fields remain in structured text. Conversations use native message lists with speaker
and time in the text. Recall returns the engine's excerpts and source references. A returned ID identifies
the whole session, so revision and deletion affect all its pages. There is no automatic expiry. Per-call
connections add overhead. The provider's verified SQLite backup API preserves indexed snapshots, including
the enterprise base fork. The adapter tests do not run a leaderboard matrix or establish an official score.

## 12. KYB server adapter (`kyb`)

Use Python 3.12 or later and [kyb-server 0.10.10](https://github.com/alex09x/kyb/releases/tag/v0.10.10).
For hybrid search, put [BGE base English v1.5](https://huggingface.co/Xenova/bge-base-en-v1.5/tree/4d6cd88e18e51a5e020c2c305726d76ada9c03cf)'s
`tokenizer.json` and `onnx/model_quantized.onnx` in one directory. Rename the weights to `model.onnx`.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e . pytest httpx
export KYB_SERVER_BIN=/absolute/path/to/kyb-server
export KYB_BENCH_MODEL=/absolute/path/to/bge-base-en-v1.5
python -m pytest -q tests/test_v2_adapter_kyb.py
```

Without `KYB_SERVER_BIN` the tests use an in-process stand-in for the server. With it,
they also run against the real one.

Unset `KYB_BENCH_MODEL` for BM25 alone and report the retrieval mode with any results.
`describe()` records the mode and the name of the model directory, or `none (bm25)`.
KYB embeds in its own process and doesn't use `TMB_EMBEDDER`. A snapshot keeps the mode
and model it was made with, and the matrix reuses the snapshots in its output directory,
so choose a new `--out` after changing the model.

The adapter checks the server version and fails if a configured model doesn't enable
hybrid search. Each server listens on loopback with authentication off and uses its
own temporary home, data directory, index and audit log. Run on an isolated host.

In S2 the adapter filters by reader tags (`s2_enforced_by="harness"`). KYB roles apply
to the whole server. A private record has its owner's tag. Team and org records have
all 32 reader tags, so people who join after a snapshot can read them. A shared store
takes at most 32 people.

Each message becomes one entry. The adapter keeps envelope
fields that have no native equivalent in the record text. Superseding or expiring
a record without replacement text retracts it. Git retains the previous versions.
Native reads can trim trailing whitespace.

A snapshot waits for pending vectors, stops the servers and copies their native
state, including indexes and history. It saves the ID maps, people, counter and,
for hybrid search, the two model files (about 110 MB). Choose a new path outside the
live store. Restore only trusted snapshots. Each restore gets a separate writable copy
and starts the servers without re-ingesting the records. It loads the stores that the
task shares with the snapshot and starts the task's other stores empty, so the task can
have people the snapshot didn't know. `provision` leaves running stores as they are.
