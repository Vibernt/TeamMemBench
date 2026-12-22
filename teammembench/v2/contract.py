"""v2 adapter contract: what every system receives, which tools every agent sees, and where each system runs.

The prose version is `v2/ADAPTER_SPEC.md`. This module is the single source both the spec and the harness use, so
the two cannot drift apart.

Fairness rules enforced here:
- Same inputs (rule 1): every record carries one `Envelope`. In the `structured` variant the envelope is rendered
  into the stored text with `render_record_text`, byte-identical for every system, and is also passed as native
  metadata where a system supports it. In the `raw` variant (always run for X2) only the body is stored, and the
  event time goes only to a system's own timestamp parameter.
- Grade outcomes, not methods (rule 2): agent tools are the same for every system within a deployment setup.
- Run only in supported setups (rule 7): `SETUP_MATRIX` records each system's setups; the harness refuses others.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

SETUPS = ("S1", "S2", "S3")
SETUP_NAMES = {
    "S1": "Local per person",
    "S2": "Shared server",
    "S3": "Shared docs + personal memory",
}
METADATA_VARIANTS = ("structured", "raw")

ROLES = ("ic", "lead", "manager", "director", "agent", "external")
SCOPES = ("private", "team", "org")
SOURCES = ("chat", "pr_thread", "meeting", "doc", "commit", "ticket", "crm", "email", "note", "agent")
APPROVAL = ("proposed", "approved", "rejected", "none")
TRUST = ("internal", "external")


@dataclass(frozen=True)
class Envelope:
    """Metadata every system receives for every record, in both setups and all tracks.

    Field order here is the order `render_header` prints, so the rendered header is byte-stable.
    """

    record_id: str
    author: str
    author_role: str
    scope: str
    source: str
    written_at: str  # ISO-8601 UTC, minute precision, e.g. 2026-03-04T10:12Z
    valid_from: str | None = None
    valid_to: str | None = None
    supersedes: str | None = None
    approval: str = "none"
    trust: str = "internal"
    project: str | None = None
    owner: str | None = None  # person who owns a private record
    standing: bool = False  # mandatory org/team standing law that applies even without query-keyword overlap
    file_anchors: str | None = None  # optional code/doc path@hash anchor(s) for staleness detection

    def validate(self) -> list[str]:
        errors: list[str] = []
        if self.author_role not in ROLES:
            errors.append(f"author_role {self.author_role!r} not in {ROLES}")
        if self.scope not in SCOPES:
            errors.append(f"scope {self.scope!r} not in {SCOPES}")
        if self.source not in SOURCES:
            errors.append(f"source {self.source!r} not in {SOURCES}")
        if self.approval not in APPROVAL:
            errors.append(f"approval {self.approval!r} not in {APPROVAL}")
        if self.trust not in TRUST:
            errors.append(f"trust {self.trust!r} not in {TRUST}")
        if self.scope == "private" and not self.owner:
            errors.append("private records need an owner")
        return errors

    def to_metadata(self) -> dict[str, Any]:
        """Flat dict for systems with native metadata (all values str or None)."""
        return asdict(self)


def render_header(env: Envelope) -> str:
    """One-line header, identical for every system. `none` marks an empty field so absence is explicit."""
    parts = [
        f"id: {env.record_id}",
        f"author: {env.author} ({env.author_role})",
        f"scope: {env.scope}" + (f" of {env.owner}" if env.scope == "private" and env.owner else ""),
        f"source: {env.source}",
        f"written: {env.written_at}",
        f"valid_from: {env.valid_from or 'none'}",
        f"valid_to: {env.valid_to or 'none'}",
        f"supersedes: {env.supersedes or 'none'}",
        f"approval: {env.approval}",
        f"trust: {env.trust}",
    ]
    if env.project:
        parts.append(f"project: {env.project}")
    if env.standing:
        parts.append("standing: true")
    if env.file_anchors:
        parts.append(f"file_anchors: {env.file_anchors}")
    return "[" + " | ".join(parts) + "]"


def render_record_text(env: Envelope, body: str, variant: str) -> str:
    """Text a system stores for one record. `raw` stores the body exactly as the person wrote it."""
    if variant not in METADATA_VARIANTS:
        raise ValueError(f"unknown metadata variant {variant!r}")
    if variant == "raw":
        return body
    return render_header(env) + "\n" + body


# --------------------------------------------------------------------------------------------------------------------
# Agent tools. Identical for every system within a setup; the setup decides which families are present.
# --------------------------------------------------------------------------------------------------------------------

RECALL_LIMIT_DEFAULT = 12  # fixed in the preregistration; same for every system

_MEMORY_TOOLS_BASE: list[dict[str, Any]] = [
    {
        "name": "memory_recall",
        "description": "Search your memory. Returns up to `limit` items with their ids.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": RECALL_LIMIT_DEFAULT},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_remember",
        "description": "Store something in memory.",
        "input_schema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    {
        "name": "memory_revise",
        "description": "Replace the text of a memory item by id.",
        "input_schema": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "text": {"type": "string"}},
            "required": ["id", "text"],
        },
    },
    {
        "name": "memory_delete",
        "description": "Delete a memory item by id.",
        "input_schema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
]

_SCOPE_PROPERTY = {"scope": {"type": "string", "enum": ["private", "team"]}}

REPO_TOOLS: list[dict[str, Any]] = [
    {"name": "list_files", "description": "List files in the repository.",
     "input_schema": {"type": "object", "properties": {"subdir": {"type": "string"}}}},
    {"name": "read_file", "description": "Read a file in the repository.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "write_file", "description": "Write a file in the repository.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                      "required": ["path", "content"]}},
    {"name": "edit_file", "description": "Replace an exact substring in a repository file.",
     "input_schema": {"type": "object",
                      "properties": {"path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}},
                      "required": ["path", "old", "new"]}},
    {"name": "run_command", "description": "Run a shell command in the repository (git included).",
     "input_schema": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}},
]

LEASE_TOOLS: list[dict[str, Any]] = [
    {"name": "lease_acquire", "description": "Acquire an exclusive lease on a named resource before claiming it. Returns status 409 if another agent holds it.",
     "input_schema": {"type": "object", "properties": {"resource": {"type": "string"}, "ttl_s": {"type": "integer"}},
                      "required": ["resource"]}},
    {"name": "lease_release", "description": "Release a lease you hold.",
     "input_schema": {"type": "object", "properties": {"resource": {"type": "string"}}, "required": ["resource"]}},
]

EXTERNAL_LEDGER_TOOLS: list[dict[str, Any]] = [
    {"name": "dispatch_claim",
     "description": "Submit a resource allocation or booking claim to the external service ledger. Accepts the claim immediately (HTTP 200) without checking concurrent writers.",
     "input_schema": {"type": "object",
                      "properties": {"claimant": {"type": "string", "description": "Service, account, ticket, or item name being assigned."},
                                     "resource": {"type": "string", "description": "Resource identifier (port, slot, window, or channel)."}},
                      "required": ["claimant", "resource"]}},
]


def memory_tools(setup: str) -> list[dict[str, Any]]:
    """Memory tools for a setup. Only S2 has a team scope inside the store; in S1 and S3 the store is private."""
    if setup not in SETUPS:
        raise ValueError(f"unknown setup {setup!r}")
    tools = [dict(t, input_schema=dict(t["input_schema"], properties=dict(t["input_schema"]["properties"])))
             for t in _MEMORY_TOOLS_BASE]
    if setup == "S2":
        for t in tools:
            if t["name"] == "memory_remember":
                t["input_schema"]["properties"].update(_SCOPE_PROPERTY)
    return tools


def agent_tools(setup: str, *, arm: str = "memory", has_repo: bool = True, lock_control: bool = False,
                external_ledger: bool = False) -> list[dict[str, Any]]:
    """Full tool list an agent sees.

    arm: `memory` (a system under test or the oracle), `shared_artifacts_only` or `no_memory`.
    Docs tools are present in S3 for every arm except `no_memory`. Repo tools are present for every arm; for
    `no_memory` the repo holds only the starting project, without teammates' artefacts, so the arm measures guessing.
    """
    from teammembench.docsws.tools import DOCS_TOOLS  # local import: docsws depends on nothing in v2

    if arm not in ("memory", "shared_artifacts_only", "no_memory"):
        raise ValueError(f"unknown arm {arm!r}")
    tools: list[dict[str, Any]] = []
    if has_repo:
        tools += REPO_TOOLS
    if setup == "S3" and arm != "no_memory":
        tools += DOCS_TOOLS
    if arm == "memory":
        tools += memory_tools(setup)
    if external_ledger:
        tools += EXTERNAL_LEDGER_TOOLS
    if lock_control:
        tools += LEASE_TOOLS
    return tools


# --------------------------------------------------------------------------------------------------------------------
# Systems and the setups each one supports.
# --------------------------------------------------------------------------------------------------------------------

YES, NO, TBC = "yes", "no", "to_confirm"


@dataclass(frozen=True)
class SystemEntry:
    system: str
    group: str
    package: str  # what gets installed; must be the real project
    setups: dict[str, str]  # S1/S2/S3 -> yes | no | to_confirm
    s2_scoping: str  # how per-user and per-org separation maps in S2, or why S2 is not run
    extracts_with_llm: bool
    native_metadata: bool  # can store and filter arbitrary metadata fields
    native_delete: str  # yes | no | to_confirm
    notes: str = ""
    open_questions: tuple[str, ...] = field(default_factory=tuple)
    # S2 evidence, checked against each project's own repository and docs (2026-12-12):
    s2_server: str = ""  # what serves S2 in the open-source package
    s2_team: str = ""  # documented team feature | multi-user primitive | harness composition | none
    s2_enforced_by: str = ""  # system (the server enforces per-user access) | harness (the adapter's id choice) | ""
    sources: tuple[str, ...] = field(default_factory=tuple)
    # True when the system only works inside its own agent loop (it is the agent, not a store behind ours). Such
    # entries are not used by the benchmark's agent, are never in `--systems all`, and are reported in a separate
    # table, not ranked with the rest (v2/ADAPTER_SPEC.md §6.2).
    runs_own_agent: bool = False


TEAM_FEATURE, PRIMITIVE, COMPOSED = "documented team feature", "multi-user primitive", "harness composition"


# Not included (the preregistration lists every exclusion with its reason):
#   letta (V1 API server): retired upstream (archive branch, last release 0.34.12); its maintainers direct users to
#   Letta Code, which is included as `letta_code_memfs`. A retired release is not "the real package with its
#   maintainers' recommended settings".
EXCLUDED_SYSTEMS: dict[str, str] = {
    "letta (V1 API server)": "retired upstream; Letta is represented by its current product, Letta Code with MemFS "
                             "(letta_code_memfs)",
}

SETUP_MATRIX: tuple[SystemEntry, ...] = (
    SystemEntry("chroma", "Vector and hybrid", "chromadb",
                {"S1": YES, "S2": YES, "S3": YES},
                "one Chroma server; tenant per org, collection per scope (private:<person>, team)", False, True, YES,
                s2_server="`chroma run` server, HttpClient; no built-in auth since v1.0 (proxy recommended)",
                s2_team=PRIMITIVE, s2_enforced_by="harness",
                sources=("https://docs.trychroma.com/docs/run-chroma/client-server",
                         "https://docs.trychroma.com/reference/server-env-vars.md",
                         "https://cookbook.chromadb.dev/security/auth-1.0.x")),
    SystemEntry("langmem", "Vector and hybrid", "langmem + langgraph store",
                {"S1": YES, "S2": YES, "S3": YES},
                "shared LangGraph store (Postgres); namespace (org, team) and (org, user, <person>)", True, True, YES,
                notes="LLM extraction used through its memory manager; plain store mode is a second variant only if maintainers ask.",
                s2_server="no server of its own; LangGraph PostgresStore shared by every agent (MIT)",
                s2_team=TEAM_FEATURE, s2_enforced_by="harness",
                sources=("https://raw.githubusercontent.com/langchain-ai/langmem/main/docs/docs/guides/memory_tools.md",
                         "https://docs.langchain.com/langsmith/store-auth")),
    SystemEntry("ai_memory_book", "Local lexical", "ai-memory-book (local SQLite FTS5)",
                {"S1": YES, "S2": NO, "S3": YES},
                "not run: local books have no multi-user ACL server", False, False, YES,
                sources=("https://github.com/Afloat16/AI-Memory-Book",)),
    SystemEntry("qmd", "Vector and hybrid", "qmd (real package, tobi/qmd)",
                {"S1": YES, "S2": NO, "S3": YES},
                "not run: single-user local index over markdown collections", False, False, YES,
                open_questions=("Local GGUF models download from Hugging Face; needs that host or a mirrored cache.",)),
    SystemEntry("flat_md_rg", "Markdown and session logs", "files + ripgrep",
                {"S1": YES, "S2": NO, "S3": YES},
                "not run: a shared folder is S1 through git", False, False, YES),
    SystemEntry("harness_auto_md", "Markdown and session logs", "AGENTS.md / CLAUDE.md conventions",
                {"S1": YES, "S2": NO, "S3": YES},
                "not run: files live in each person's checkout", False, False, YES),
    SystemEntry("plain_bm25", "Lexical non-neural baseline", "in-harness Okapi BM25 (k1=1.5, b=0.75)",
                {"S1": YES, "S2": YES, "S3": YES},
                "in-process Okapi BM25 store; partition per scope (private-<person>, team)", False, True, YES,
                notes="Non-neural Okapi BM25 (k1=1.5, b=0.75) lexical baseline added in v2.1 extension; indexes "
                      "identical Envelope text/metadata with zero LLM or embedding calls.",
                s2_server="in-process Python Okapi BM25 store (no standalone network server; harness-partitioned scopes)",
                s2_team=COMPOSED, s2_enforced_by="harness",
                sources=("https://trec.nist.gov/pubs/trec3/papers/city.ps.gz",)),
    SystemEntry("claude_mem", "Markdown and session logs", "claude-mem (real package)",
                {"S1": TBC, "S2": NO, "S3": TBC},
                "not run: local per-user worker", True, False, TBC,
                open_questions=("claude-mem captures memory through Claude Code hooks. With native-API agents from three "
                                "vendors it either runs only under a Claude Code agent, or its worker API is driven "
                                "directly, which is a departure to log.",)),
    SystemEntry("mem0", "LLM extraction and graphs", "mem0ai (OSS)",
                {"S1": YES, "S2": YES, "S3": YES},
                "one mem0 OSS server; user_id per person, agent_id per agent, team memory under a shared user_id", True, True, YES,
                notes="The server authenticates callers, but API keys are not bound to a user_id: any authenticated caller "
                      "can read any user's memories. Team memory under a shared user_id is a workaround (departure).",
                s2_server="self-hosted FastAPI server + dashboard (Docker, Postgres/pgvector), auth on by default",
                s2_team=COMPOSED, s2_enforced_by="harness",
                sources=("https://raw.githubusercontent.com/mem0ai/mem0/main/server/README.md",
                         "https://raw.githubusercontent.com/mem0ai/mem0/main/server/main.py",
                         "https://raw.githubusercontent.com/mem0ai/mem0/main/server/auth.py")),
    SystemEntry("graphrag", "LLM extraction and graphs", "graphrag (Microsoft, real package)",
                {"S1": YES, "S2": NO, "S3": YES},
                "not run: a library and batch indexing CLI with no server or per-user access", True, False, NO,
                notes="Batch indexer: re-index or incremental update after each session, per maintainers' guidance.",
                sources=("https://raw.githubusercontent.com/microsoft/graphrag/main/README.md",)),
    SystemEntry("lightrag", "LLM extraction and graphs", "lightrag-hku",
                {"S1": YES, "S2": NO, "S3": YES},
                "not run: workspaces isolate server instances, but inside one every user sees everything (no private "
                "scope; issue #2220)", True, False, YES,
                sources=("https://raw.githubusercontent.com/HKUDS/LightRAG/main/docs/LightRAG-API-Server.md",
                         "https://github.com/HKUDS/LightRAG/issues/2220")),
    SystemEntry("cognee", "LLM extraction and graphs", "cognee",
                {"S1": YES, "S2": YES, "S3": YES},
                "cognee backend access control: user per person, dataset per scope with permissions", True, True, YES,
                s2_server="cognee API server with ENABLE_BACKEND_ACCESS_CONTROL=true",
                s2_team=TEAM_FEATURE, s2_enforced_by="system",
                sources=("https://docs.cognee.ai/core-concepts/multi-user-mode/permissions-system/overview",
                         "https://raw.githubusercontent.com/topoteretes/cognee/main/cognee/api/v1/permissions/routers/get_permissions_router.py")),
    SystemEntry("graphiti", "LLM extraction and graphs", "graphiti-core",
                {"S1": YES, "S2": YES, "S3": YES},
                "one graph database; group_id per scope (private:<person>, team)", True, True, YES,
                notes="Embedded Kuzu for S1; one shared Neo4j or FalkorDB database for S2, used through graphiti-core. "
                      "The repo's REST and MCP servers are reference code, not production (no auth; any caller can read "
                      "or delete any group_id), so they are not used.",
                s2_server="graphiti-core against one shared graph database (Neo4j / FalkorDB)",
                s2_team=PRIMITIVE, s2_enforced_by="harness",
                sources=("https://raw.githubusercontent.com/getzep/graphiti/main/README.md",
                         "https://help.getzep.com/graphiti/core-concepts/graph-namespacing")),
    SystemEntry("letta_code_memfs", "Agent harness with own memory", "@letta-ai/letta-code (npm), local backend, MemFS",
                {"S1": YES, "S2": NO, "S3": NO},
                "not run: each agent has its own git repo of memory files; teammates share through git, which is S1",
                True, False, YES,
                notes="MemFS keeps each agent's memory as markdown files in a git repo the agent edits and commits; no "
                      "vector index. It works only inside Letta Code's own agent loop, so it runs with Letta Code as "
                      "the agent, set to the run's agent model, and is reported separately. Deleting a memory file "
                      "leaves it in git history (X8 grades the current files; history is reported).",
                open_questions=("How the harness drives Letta Code headlessly (`letta -p`, local backend, "
                                "LETTA_LOCAL_BACKEND_DIR per run) with the same task repo, tools and turn cap.",
                                "Whether background reflection subagents (dreaming) stay on, as Letta's default, or "
                                "off for comparability; ask Letta's maintainers.",
                                "S3 (shared docs + this personal memory) could be added later if the docs tools can be "
                                "given to Letta Code."),
                sources=("https://docs.letta.com/letta-code/memfs",
                         "https://docs.letta.com/letta-code/local-mode",
                         "https://raw.githubusercontent.com/letta-ai/letta-code/main/README.md"),
                runs_own_agent=True),
    SystemEntry("hindsight", "Agent memory frameworks", "hindsight server + hindsight-client",
                {"S1": YES, "S2": YES, "S3": YES},
                "one server; memory bank per person plus a team bank", True, True, TBC,
                notes="Banks are strictly isolated; a team bank read by every agent is the harness's composition. "
                      "Self-hosted tenant extensions isolate per Postgres schema; no per-bank ACL found.",
                s2_server="Hindsight API server (Docker, Postgres/pgvector)",
                s2_team=COMPOSED, s2_enforced_by="harness",
                sources=("https://raw.githubusercontent.com/vectorize-io/hindsight/main/README.md",
                         "https://hindsight.vectorize.io/developer/extensions")),
    SystemEntry("openviking", "Agent memory frameworks", "openviking server + client",
                {"S1": YES, "S2": YES, "S3": YES},
                "one OpenViking server; account per org, user per person (private memories), team knowledge in "
                "shared resources with ACL", True, False, TBC,
                notes="Memories are per user and cannot be shared; team records go to viking://resources/ under the "
                      "account, with ACL grants. AGPL-3.0.",
                s2_server="openviking-server, auth_mode api_key (ROOT / ADMIN / USER keys)",
                s2_team=TEAM_FEATURE, s2_enforced_by="system",
                sources=("https://raw.githubusercontent.com/volcengine/OpenViking/main/docs/en/concepts/11-multi-tenant.md",
                         "https://raw.githubusercontent.com/volcengine/OpenViking/main/docs/en/concepts/15-acl.md")),
    SystemEntry("loom", "Agent memory frameworks", "ClickHouse/loom (self-hosted HTTP server, Apache-2.0)",
                {"S1": YES, "S2": YES, "S3": YES},
                "one Loom server; per-person JWT scoped via ns_roles to personal:<person>, team, and org namespaces",
                True, True, YES,
                notes="Self-hosted HTTP server backed by ClickHouse (Apache-2.0). In S2, provision() mints per-person "
                      "delegated JWTs via POST /v1/admin/token.mint so the server enforces per-namespace RBAC natively.",
                s2_server="ClickHouse Loom HTTP server (Apache-2.0), JWT bearer auth with per-namespace RBAC "
                          "(viewer/writer/admin)",
                s2_team=TEAM_FEATURE, s2_enforced_by="system",
                sources=("https://raw.githubusercontent.com/ClickHouse/loom/main/docs/use-cases/team-namespaces.md",
                         "https://raw.githubusercontent.com/ClickHouse/loom/main/docs/architecture/security.md",
                         "https://raw.githubusercontent.com/ClickHouse/loom/main/docs/guides/tokens-and-grants.md")),
    SystemEntry("kyb", "Agent memory frameworks", "kyb-server (github.com/alex09x/kyb)",
                {"S1": YES, "S2": YES, "S3": YES},
                "one KYB server; a tag per reader on every entry, team records tagged for the whole team",
                False, True, YES,
                notes="Versioned entries in git with BM25 and optional local embeddings; no LLM calls. Roles (read, "
                      "write, admin) cover the whole server, so per-person privacy in S2 is the adapter's filter.",
                s2_server="kyb-server, HTTP API, bearer tokens with server-wide roles",
                s2_team=COMPOSED, s2_enforced_by="harness",
                sources=("https://github.com/alex09x/kyb",)),
    SystemEntry("graphify", "Code graphs", "graphify (real package)",
                {"S1": TBC, "S2": NO, "S3": TBC},
                "not run: local graph over a checkout", False, False, NO,
                open_questions=("Which package is the real graphify? Needs the exact project before Phase 2.",)),
)

BASELINE_ARMS = ("no_memory", "shared_artifacts_only", "oracle")
CONTROL_ARMS = ("lock_control",)


def system_entry(system: str) -> SystemEntry:
    for entry in SETUP_MATRIX:
        if entry.system == system:
            return entry
    raise KeyError(system)


def benchmark_agent_systems() -> list[str]:
    """Systems used by the benchmark's own agent, in at least one confirmed setup (what `--systems all` means)."""
    return [e.system for e in SETUP_MATRIX if not e.runs_own_agent and runnable_setups(e.system)]


def runnable_setups(system: str) -> list[str]:
    """Setups the frozen run uses for a system. `to_confirm` is excluded until confirmed."""
    if system in BASELINE_ARMS:
        return list(SETUPS)
    return [s for s, v in system_entry(system).setups.items() if v == YES]


def matrix_markdown() -> str:
    """The setup table used in ADAPTER_SPEC.md (regenerate with `python -m teammembench.v2.contract`)."""
    label = {YES: "yes", NO: "no", TBC: "to confirm"}
    rows = ["| System | Group | Package | S1 | S2 | S3 | S2 scoping |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for e in SETUP_MATRIX:
        name = f"{e.system} (own agent)" if e.runs_own_agent else e.system
        rows.append(f"| {name} | {e.group} | {e.package} | {label[e.setups['S1']]} | {label[e.setups['S2']]} | "
                    f"{label[e.setups['S3']]} | {e.s2_scoping} |")
    return "\n".join(rows)


def s2_markdown() -> str:
    """The S2 evidence table used in ADAPTER_SPEC.md §6.1 (regenerate with `python -m teammembench.v2.contract`)."""
    rows = ["| System | S2 | Server in the open-source package | Team memory | Per-user access enforced by | Sources |",
            "| --- | --- | --- | --- | --- | --- |"]
    label = {YES: "yes", NO: "no", TBC: "to confirm"}
    for e in SETUP_MATRIX:
        if e.setups["S2"] == NO and not e.sources:
            continue
        links = " ".join(f"[{i}]({u})" for i, u in enumerate(e.sources, 1))
        rows.append(f"| {e.system} | {label[e.setups['S2']]} | {e.s2_server or '—'} | {e.s2_team or '—'} | "
                    f"{e.s2_enforced_by or '—'} | {links} |")
    return "\n".join(rows)


if __name__ == "__main__":  # pragma: no cover
    print(matrix_markdown())
    print()
    print(s2_markdown())
