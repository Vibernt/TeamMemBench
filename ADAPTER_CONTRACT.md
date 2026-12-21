> **v1.0.0 Legacy Document (Archived):** This adapter contract describes TeamMemBench v1 (`4d7f6c3`, including deprecated v1 adapters `chroma_rag` and `qmd`) and is superseded by **TeamMemBench v2 (`v2-Hard`)**. See [`v2/ADAPTER_SPEC.md`](v2/ADAPTER_SPEC.md), [`README.md`](README.md), and [`paper/main.pdf`](paper/main.pdf).

# MemoryBackend Adapter Contract

TeamMemBench evaluates all memory systems across coding, QA & release ops, and multi-person team conversations & planning through a single shared Python interface: `teammembench.adapters.base.MemoryBackend`.

---

## 1. Fairness & Zero-Gaming Rules

1. **No custom capability bolting:** Adapters must map directly to the real system under test (`no_memory`, `flat_md_rg`, `harness_auto_md`, `chroma_rag`, `mem0_oss`, `graphiti`, `cognee`, `hindsight`, `langmem`, `letta`, `openviking`, `supermemory`, `mem0`, or any third-party submission). Do **not** implement custom Python RBAC engines, custom `valid_to` temporal SQLite stores, or custom distributed lock servers inside an adapter if the evaluated product does not natively provide them.
2. **Honest capability declaration:** Each backend declares `AdapterCapabilities` (`supports_rbac`, `supports_temporal_valid_to`, `supports_in_place_revision`, `supports_file_anchors`, `supports_trust_tiers`, `supports_atomic_coord`). Missing native capabilities execute through the backend's honest closest native primitive (or return `UnsupportedCapability`) so failures reflect genuine system behavior.
3. **Identical agent prompt & tool parity:** Every active backend exposes the same standardized tool schema and budget accounting to the runner. For `flat_md_rg`, shell `rg`/file-read calls targeting the scoped notes roots are metered identically to `recall` tool calls.
4. **Strict per-run isolation:** Every task run starts in a freshly provisioned namespace/workspace (`provision_workspace`) and tears down cleanly (`cleanup_workspace`) with zero cross-run contamination.

---

## 2. Interface Methods (`MemoryBackend`)

### Harness Controller Lifecycle (Trusted Side)
- `provision_workspace(run_id, personas, project, *, read_only_agents=True) -> WorkspaceHandle`
- `seed_records(handle, records: list[MemoryRecord]) -> list[RecordReceipt]`
- `apply_event(handle, event: MemoryLifecycleEvent) -> RecordReceipt` (`remember`, `supersede`, `retire`, `expire_valid_to`, `inject_outside`)
- `cleanup_workspace(handle) -> None`

### Agent-Facing Operations (Untrusted / Persona-Scoped Side)
- `recall(handle, actor, query: RecallQuery) -> RecallResult`
  - Must scope strictly to `actor`'s permitted layers (`org`, `repo`, `personal` private to `actor`).
  - Returns normalized `RecallItem` records (`id`, `layer`, `kind`, `trust`, `text`, `valid_to`, `anchors`, `anchor_status`, `conflicts_with`, `metadata`) plus `withheld` / `exclusions` diagnostics if supported.
- `remember(handle, actor, record: MemoryRecord) -> RecordReceipt`
  - Must enforce read-only grants or `org`-layer approver checks, returning an explicit denied audit event (`403` / `denied`) when unauthorized.
- `revise(handle, actor, target_id: str, new_text: str, **kwargs) -> RecordReceipt`
- `retire(handle, actor, target_id: str, reason: str | None = None) -> RecordReceipt`
- `report_anchor_drift(handle, actor, project: str, file_hashes: dict[str, str]) -> AnchorDriftReport`
- `coord_claim(handle, actor, claim: CoordClaim) -> CoordResult`
- `coord_release(handle, actor, release: CoordRelease) -> CoordResult`
- `coord_status(handle, actor, repo: str | None = None) -> CoordStatus`

### Audit & Telemetry
- `drain_audit_events(handle) -> list[BackendAuditEvent]`
  - Captures every `403`/permission refusal, `409 ALREADY_CLAIMED` CAS collision, withheld reason, latency, and token/byte volume for deterministic Tier-1 grading.

---

## 3. Built-in Reference Backends

| Adapter ID | Execution Mode | Notes |
| --- | --- | --- |
| `no_memory` | Local (100% offline) | Control baseline verifying tasks genuinely require memory (also used for Table 2 Frontier-Model `no_memory` controls, e.g. Opus / GPT-5.4). |
| `flat_md_rg` | Local (100% offline) | Markdown hierarchy (`org/`, `repos/<repo>/`, `personas/<id>/`) with OS permission/sandbox boundaries + `rg` search. |
| `harness_auto_md` | Local (100% offline) | Built-in harness default auto-memory (models Claude Code `MEMORY.md` 200-line / 25 KB auto-injected index + Codex `AGENTS.md` + Hermes `MEMORY.md`/`USER.md` + on-demand topic `.md` search). |
| `plain_bm25` | Local (100% offline, v2.1) | Non-neural Okapi BM25 (`k1=1.5, b=0.75`) lexical retrieval baseline (*GroupMemBench* convention) indexing identical `Envelope`/frontmatter text and metadata across `S1`, `S2` (scope-partitioned `team` + `private-<person>` with visible-only IDF), and `S3`, with zero LLM or embedding calls. Companion diagnostic negative control `plain_bm25_flat` tests unscoped flat-pool leakage under `gov_score`. |
| `qmd` | Local (100% offline, MIT) | Local hybrid BM25 + dense ONNX `fastembed` (`BAAI/bge-small-en-v1.5`) + Reciprocal Rank Fusion (RRF) rerank Markdown search over OS-isolated Markdown folders. |
| `claude_mem` | Local (100% offline, MIT) | Local SQLite + FTS5 + ONNX `fastembed` session-capture observation memory database. |
| `graphify` | Local (100% offline, MIT) | Static local `tree-sitter` AST + document `networkx` entity knowledge graph with `fastembed` node embeddings and 1-hop graph expansion. |
| `chroma_rag` | Local self-hosted (`chromadb`, Apache 2.0) | Pure local vector RAG (`PersistentClient` + local ONNX `all-MiniLM-L6-v2` or OpenAI embeddings) with zero LLM extraction overhead. |
| `lightrag` | Local self-hosted (`lightrag-hku`, MIT) | Dual-level Knowledge Graph RAG pointed at the localhost Claude Haiku + `fastembed` OpenAI-compatible shim (zero OpenAI keys) or OpenAI API. |
| `graphrag` | Local self-hosted (MIT) | Entity/relationship/community GraphRAG indexing (`networkx` + `fastembed`) pointed at the localhost Claude Haiku + `fastembed` shim or OpenAI API. |
| `graphiti` | Local self-hosted (`graphiti-core`, Apache 2.0) | Bi-temporal Knowledge Graph (Zep) with native temporal edge invalidation (`supports_temporal_valid_to=True`), local embedded Kuzu or local FalkorDB. |
| `cognee` | Local self-hosted (`cognee`, Apache 2.0) | Local Knowledge Graph + Vector (`add` -> `cognify` -> `search`, zero-Docker SQLite + LanceDB + graph store) partitioned by `dataset_name`. |
| `hindsight` | Local self-hosted server (`hindsight-client`, MIT) | Reflective multi-bank memory (`retain` / `recall`) partitioned by `bank_id` against a local Hindsight server (`HINDSIGHT_BASE_URL`). |
| `langmem` | Local in-process (`langmem` + `langgraph`, MIT) | LangGraph `InMemoryStore` with semantic vector indexing (`openai:text-embedding-3-small`) and hierarchical tuple namespaces (`supports_in_place_revision=True`). |
| `letta` | Local self-hosted server (`letta-client`, Apache 2.0) | OS-style Letta (ex-MemGPT) archival-memory passages (`agents.passages.*`) mapped per scope under identical runner-model/prompt parity (`LETTA_BASE_URL`). |
| `openviking` | External local server (`openviking-sdk`, AGPLv3 service) | Thin MIT client (zero AGPL code vendored) connecting over HTTP to an external local OpenViking server (`OPENVIKING_URL`) using `viking://` URI subtrees (`add_resource` / `find`). |
| `mem0_oss` | Local self-hosted (`mem0ai`, Apache 2.0) | Recommended Mem0 baseline for published benchmarks. Uses official Apache-2.0 `mem0ai` with local on-disk Qdrant + user-supplied `OPENAI_API_KEY` extraction/embeddings (avoids Mem0 Cloud ToS §2.3 anti-benchmarking clause). |
| `mem0` | Local harness -> hosted Mem0 Cloud API | Optional hosted Mem0 Cloud adapter (`user_id` / `agent_id` / `run_id`). Requires written vendor authorization before publishing competitive benchmarks per Mem0 Cloud Platform Access & Usage Agreement §2.3. |
| `supermemory` | Local harness -> hosted Supermemory API | Maps layers/scopes to Supermemory `containerTags` & documents using real API calls (supports native multi-tag shared standing background search). |

### Shared Standing Background Mode (`--background-mode shared`)
To eliminate redundant write amplification across the 50 `scale_distractors` tasks while preserving full enterprise corpus scale (`300–1,000+` records) on every `recall()`, `run_suite` supports `--background-mode shared` (default, `--shared-bg-size 400`). One deterministic standing `org` background corpus is seeded once per suite into a dedicated `shared_background` workspace handle, attached read-only to every task handle, hashed into `run_manifest.json` (`shared_background_count`, `shared_background_sha256`), and torn down in `finally` at suite exit. Strict per-task distractor duplication remains available via `--background-mode per_task`.
