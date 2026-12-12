# Phase 3: maintainer review

Each project's maintainers are invited to review the adapter for their system before the frozen run. They get 3
weeks (preregistration D8). Every response is logged below; silence is recorded, not treated as approval. The gate
passes when every row has a response or the deadline has passed with the invitation logged.

Posting an invitation speaks for the author, so the author (or someone they name) posts it. Check each project's
contribution guide first: some prefer a discussion over an issue.

## Invitation text

Replace the bracketed parts. Keep it short; maintainers are busy.

> **Title:** Review request: [SYSTEM] adapter in the TeamMemBench v2 memory benchmark
>
> Hi! We maintain TeamMemBench, an open benchmark of whether memory setups let a *team* of people and agents work
> correctly together (shared repos, shared docs, a shared memory server). We're preparing v2 and want your adapter
> to reflect how [SYSTEM] is meant to be used before we run anything.
>
> v1 had real problems, including adapters that hid metadata from some systems and stand-ins for four tools; we've
> published them here: [link to KNOWN_ISSUES.md]. v2 uses real, pinned packages, maintainers' recommended settings,
> and a public departures log for every adapter.
>
> Could you, or someone on the team, look at:
>
> 1. The adapter: [link to file at a fixed commit]. Its header lists every place it departs from your defaults.
> 2. How we map [SYSTEM] onto our deployment setups (local per person / shared server / shared docs):
>    [link to ADAPTER_SPEC.md §6]. We only run [SYSTEM] in setups you support.
> 3. Five pilot trajectories: [link].
>
> We'll apply changes you recommend, or note in the paper why we couldn't. If we don't hear back by [DATE, 3 weeks
> out], we'll record that the invitation went unanswered and run with the adapter as is. Results go to you before
> publication.
>
> Disclosure: the author is developing a memory product (Prill) at Vibernt. It is not part of the benchmark.
>
> Thanks for your time.

## Review log

Project locations must be confirmed against each project's own documentation before posting.

| System | Where to post (confirm) | Adapter commit | Invited | Deadline | Response | Changes applied |
| --- | --- | --- | --- | --- | --- | --- |
| chroma | chroma-core/chroma | | | | | |
| langmem | langchain-ai/langmem | | | | | |
| qmd | tobi/qmd | | | | | |
| claude_mem | claude-mem project (confirm owner) | | | | | |
| mem0 | mem0ai/mem0 | | | | | |
| graphrag | microsoft/graphrag | | | | | |
| lightrag | HKUDS/LightRAG | | | | | |
| cognee | topoteretes/cognee | | | | | |
| graphiti | getzep/graphiti | | | | | |
| letta_code_memfs | letta-ai/letta-code | | | | | |
| hindsight | vectorize-io/hindsight (confirm) | | | | | |
| openviking | volcengine/OpenViking (confirm) | | | | | |
| graphify | to be identified (open question in ADAPTER_SPEC §10) | | | | | |
| flat_md_rg | no upstream (files + ripgrep) | n/a | n/a | n/a | n/a | n/a |
| harness_auto_md | no upstream (AGENTS.md / CLAUDE.md conventions) | n/a | n/a | n/a | n/a | n/a |
