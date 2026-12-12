# Memory systems: install, status and notes per adapter

All 12 systems that `--systems all` selects have a v2 adapter (`teammembench/v2/adapters/`, registered in
`factory()`). Each adapter file opens with a header block: package, settings source, every departure from the
system's documented defaults, isolation and snapshot approach. `describe()` repeats the departures in every bundle.

Not in the run: `claude_mem` and `graphify` (setup support `to_confirm`, see `ADAPTER_SPEC.md`), and
`letta_code_memfs`, which runs its own agent and needs its own runner (not built).

Every adapter was tested in the cloud session at three levels:
- **Offline:** fakes at the package boundary.
- **Live:** the real package, with a test-only engine. Chat goes through the Claude CLI and embeddings use MiniLM;
  see `teammembench/v2/engine_shim.py`.
- **End to end:** `matrix` with the CLI agent provider.

The test-only engine is marked `test_only` in `describe()` and must not be used for scored runs.

## 1. Status

| System | Package (tested) | Setups | Offline | Live | E2E | Where S2 scope is enforced |
| --- | --- | --- | --- | --- | --- | --- |
| chroma | chromadb 1.5.9 | S1 S2 S3 | yes | yes | smoke runs | harness |
| flat_md_rg | files + ripgrep | S1 S3 | yes | — | smoke runs | — |
| harness_auto_md | AGENTS.md / CLAUDE.md | S1 S3 | yes | — | smoke runs | — |
| mem0 | mem0ai 2.2.1 | S1 S2 S3 | 14 | 4 | 8/8 | harness |
| langmem | langmem 0.0.30, langgraph 1.3.3 | S1 S2 S3 | 14 | 5 + Postgres | 8/8, 8/8 on Postgres | harness |
| lightrag | lightrag-hku 1.5.8 | S1 S3 | 13 | 5 | 6/6 | — |
| graphiti | graphiti-core 0.32.1 | S1 S2 S3 | 17 | 4 | 8/8 | harness (group ids) |
| graphrag | graphrag 3.3.0 (own venv) | S1 S3 | 11 | 3 | 4/6 (see notes) | — |
| cognee | cognee 1.6.12 | S1 S2 S3 | 13 | 2 | 8/8 | cognee's own access control |
| qmd | @tobilu/qmd 2.9.0 (npm) | S1 S3 | 15 (3 need models) | needs models | 5/6, keyword-only test mode | — |
| openviking | openviking 0.5.8 server (own venv), openviking-sdk 0.1.23 | S1 S2 S3 | 16 | 6 | 8/8 | openviking server (ACL) |
| hindsight | hindsight-api-slim 1.3.2 server (own venv), hindsight-client 1.3.2 | S1 S2 S3 | 15 (+2 with a server) | 4 | 8/8 | harness (bank per scope) |

The E2E failures are agent outcomes or graphrag findings (below); none was a harness or adapter error.

## 2. Install on the local machine

In the main venv (after `pip install -e '.[dev]' networkx chromadb`):

```bash
pip install mem0ai==2.2.1 langmem==0.0.30 langgraph==1.3.3 'langgraph-checkpoint-postgres==3.3.0' 'psycopg[binary]' \
  lightrag-hku==1.5.8 'graphiti-core[relate]==0.32.1' cognee==1.6.12 openviking-sdk==0.1.23 hindsight-client==1.3.2
lightrag-download-cache            # tiktoken files for lightrag (or set TIKTOKEN_CACHE_DIR to a filled cache)
python -m pytest -q tests/test_v2_adapter_*.py
```

Systems that clash with the main environment get their own venv, all git-ignored (`.venv-*/`):

```bash
# graphrag pins litellm 1.100.1, openai<3, pyarrow~=25, lancedb~=0.38 (conflicts with cognee and the main env)
python3 -m venv --system-site-packages .venv-graphrag && .venv-graphrag/bin/pip install graphrag==3.3.0
#   then run its cell on that interpreter: --cell-python graphrag=.venv-graphrag/bin/python
#   (or python= under [systems.graphrag] in the facility TOML; see facility.example.toml)

# openviking server (AGPL; pins litellm/openai versions that conflict); the adapter talks to it over HTTP
python3 -m venv .venv-openviking && .venv-openviking/bin/pip install openviking==0.5.8
#   found via TMB_OPENVIKING_SERVER, PATH, then .venv-openviking/bin/openviking-server

# hindsight server (a main-env install would downgrade mcp 2.3 -> 1.30 and greenlet, and move protobuf 6 -> 7)
python3 -m venv .venv-hindsight && .venv-hindsight/bin/pip install 'hindsight-api-slim[embedded-db,local-ml]==1.3.2'
export TMB_HINDSIGHT_API=$PWD/.venv-hindsight/bin/hindsight-api

# qmd (Node >= 22) and its three local models (~2 GB, from huggingface.co)
npm install -g @tobilu/qmd@2.9.0 && qmd pull && qmd doctor
```

**Network needed on first use:**
- huggingface.co, for qmd's models, mem0's BM25 (fastembed), hindsight's local reranker, and Chroma's default
  embedding model.
- openaipublic.blob.core.windows.net, for tiktoken, if `lightrag-download-cache` was not run.

**Install side effects seen:**
- cognee downgrades huggingface_hub, tokenizers, SQLAlchemy and websockets. All adapter tests still pass afterwards.
- langdetect, a cognee dependency, may need `pip install --use-pep517 langdetect`.

**Optional servers:**
- `TMB_LANGMEM_PG_URI` (Postgres + pgvector) makes langmem's S2 a real shared PostgresStore. Use one database per
  embedding size.
- graphiti: `NEO4J_*` or `FALKORDB_*` env points every store at one server. Without it, each store is an embedded
  Relate database. The FalkorDB path is tested; Neo4j is untested.
- hindsight: runs an embedded Postgres (pg0) per run by default. pg0 refuses to run as root, which is fine on a Mac.
  `TMB_HINDSIGHT_PG_URL` uses one Postgres server instead, with one database per run. `HINDSIGHT_URL` points at a
  shared server, with no snapshots.
- openviking: `OPENVIKING_URL` + `OPENVIKING_ROOT_API_KEY` uses an existing server, with namespaced accounts.

## 3. Ingestion cost (measured, test-only engine)

**How placement works:**
- A task's records are placed in the store once per (task, system), then snapshotted. Every arm and repeat restores
  the snapshot.
- Every adapter's restore makes zero model calls (each was checked).
- `meta.json` of each snapshot records `ingest_s` (placement) and `snapshot_s` (the snapshot itself). graphrag and
  qmd build their index here, on the first read.

Median placement time per snapshot in the E2E tests:

| System | Median | Range | Notes |
| --- | --- | --- | --- |
| lightrag | 266 s | 219–638 s | about 25 chat requests per 12 documents |
| graphiti | 207 s | 78–539 s | about 4 LLM calls per episode; 933 requests for 8 runs |
| openviking | 125 s | 51–229 s | about one call per file plus directory overviews |
| mem0 | 90 s | 37–171 s | |
| hindsight | 66 s | 27–179 s | plus observation consolidation before the snapshot |
| cognee | 50 s | 11–77 s | 203 requests for 8 runs |
| graphrag | not measured | — | builds its index in `snapshot()`; use `snapshot_s` locally |
| langmem, qmd, chroma, flat_md_rg, harness_auto_md | about 2 s | — | no LLM at placement (langmem extracts only from agent writes and sessions) |

These times go through the CLI shim, where each chat request is a fresh `claude -p` process taking several seconds.
A direct extractor API is likely 2–4 times faster. Measure on the first local runs: `snapshots/*/meta.json`.

**Snapshots per system** (≈ runs per system at repeats 1):
- Size S: 270 for S1+S2+S3 systems, 175 for S1+S3 systems.
- Size L: 548 and 333.

**Ingestion total:**
- At the shim's speed, the six measured LLM systems need about 53 h of placement for S and about 106 h for L, summed
  over all snapshots. At 12 in flight that is about 4.5 h for S and 9 h for L.
- With a direct extractor API, expect roughly a third of that: about 1.5 h for S and 3 h for L.
- graphrag adds more on top.

Ingestion is shared by both repeats.

## 4. Notes and open decisions per system

**mem0**
- Records go in through `add(infer=True)`, as its docs show. Conversations use the native `add(messages)`.
- BM25 needs huggingface.co (fastembed). It was off in the cloud and is on locally if huggingface.co is reachable.
- *Decide:* export leaves out mem0's `history.db`, which keeps old texts of updated or deleted memories and the last
  raw messages. X8 reads the export. Should history count as "still stored"?
- Supersede with new text updates the first derived memory and deletes the rest. No current template uses it.

**langmem**
- Pre-written records are store puts. Conversations go through `create_memory_store_manager`.
- *Pilot check:* under the CLI shim, the CLI model refuses trustcall's PatchDoc prompt once a namespace already holds
  memories, so X6 (update) could not be smoke-tested. Check it with the real extractor API.

**lightrag**
- No S2 (issue #2220). Recall uses `aquery_data`, which is retrieval only, in mode `mix`.
- Export includes the extraction-cache rows, because they hold record content. A deletion passes
  `delete_llm_cache=True` so that forgetting is complete.

**graphiti**
- `add_episode` keeps only name, source, reference_time and group_id; there is no metadata field.
- Recall is `EDGE_HYBRID_SEARCH_RRF`, using a copied recipe. Its `search()` mutates a module-level config, which
  races between threads.
- Snapshots work in embedded mode only.
- It has the most expensive ingestion (§3).

**graphrag**
- graphrag has no delete or revise, so those raise `UnsupportedOperation`. Supersede adds a new document.
- Recall uses the local-search context builder, which makes no chat calls.
- *Findings, with defaults kept:*
  - (1) `use_lcc=true` clusters only the largest connected component, so some records become unreachable
    (issue #2427).
  - (2) Raw technical records with the default entity types can yield no relationships. The build then aborts and the
    memory stays empty; raw coding.X2.01 failed 2/2.
  - Tuning prompts on the templates would be tuning on the test, so it was not done.

**cognee**
- Its configuration is process-global, so there is one worker subprocess per store.
- In S2, cognee's own permissions enforce scope (`PermissionDeniedError`).
- S1 runs with many people need about 0.7 GB per person's store.

**qmd**
- Uses its own three local models, not the engine extractor or embedder. This follows "each system's recommended
  model".
- Recall is `qmd query --json --full`: hybrid search with query expansion and reranking.
- `TMB_QMD_SEARCH=search` is a keyword-only test mode, marked `test_only`. It needs every query term to match, so
  natural-language queries mostly miss.
- *Local:* after `qmd pull`, the 3 model tests run automatically. Then run one E2E check in the default mode.
- Each recall starts a `qmd query` process that loads all three models. If that is too slow, qmd's MCP HTTP daemon
  could keep them warm (not built).
- The weight stays at cpu 2.0 / 3 GB until measured.

**openviking**
- Records are files with the envelope as tags. Tags are lower-cased and cannot contain "=".
- S1/S3 use native session commit, which runs memory extraction. In S2, OpenViking sessions are per user, so
  conversations become a shared team transcript resource.
- An OVPack snapshot does not carry tags or ACLs, so a manifest re-applies them.
- Each instance runs its own server: about 4 s to start, 0.55 GB RSS, about 1 core at peak.

**hindsight**
- Recall is retrieval only, never reflect. In S2, banks are merged by Hindsight's final score.
- Agent delete removes the source document, including sibling facts. Observations cannot be revised.
- The reranker is Hindsight's default cross-encoder with the `local-ml` extra. Without it, the adapter uses `rrf`,
  which `describe()` records. Scored runs should use the default.
- *Pilot watch:* the live extractor left a credential-like token value out of a fact. X5/X7 items whose values look
  like secrets may be lost at extraction.
- After a restore, the fused order can differ slightly through tie-breaks and recency; the score components are
  identical.

## 5. Weights

The weights are defaults in `teammembench/v2/facility.py`, overridable in the facility TOML:

| System | cpu | memory_gb | service_gb | Basis |
| --- | --- | --- | --- | --- |
| langmem | 0.25 | 0.5 | — | measured |
| lightrag | 0.5 | 0.75 | — | measured |
| graphiti | 0.5 | 0.75 | 2.0 | measured |
| graphrag | 0.5 | 1.0 | — | measured |
| cognee | 1.0 | 2.5 | 1.0 | measured |
| openviking | 1.0 | 1.5 | 1.0 | measured |
| mem0 | 0.5 | 1.0 | — | measured |
| hindsight | 0.75 | 1.5 | 1.0 | estimate: pg0 per run not measured; its server alone used 0.5 cpu / 0.6 GB |
| qmd | 2.0 | 3.0 | — | estimate: models not measured |

Re-measure on the Mac with a few runs per system, step 4 of `handoff/HANDOFF.md` §2.3.
