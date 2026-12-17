# TeamMemBench v2 (`v2-Hard`) Work Area

**Status:** All **1,605 runs** (`1,725` agent sessions, `3,239` deterministic assertions, `0` LLM judge calls, `0` agent-session harness failures) of **TeamMemBench v2 (`v2-Hard`)** are complete and published as **Version 2.0.0** — executed through commit `837eade`, aggregated and released on `main` / `v2-hard` (`v2.0.0`, Zenodo v2.0.0 DOI [`10.5281/zenodo.25315929`](https://doi.org/10.5281/zenodo.25315929); Concept DOI [`10.5281/zenodo.25118319`](https://doi.org/10.5281/zenodo.25118319)).

For full results, methodology, and disclosures, see the root [`README.md`](../README.md), the paper [`paper/main.pdf`](../paper/main.pdf), and [`KNOWN_ISSUES.md`](../KNOWN_ISSUES.md).

## Phase Status (Actual Record)

| Phase | Original Draft Plan | Actual v2-Hard Outcome |
| --- | --- | --- |
| 0. Contain v1 | Flag deprecated v1 claims across repo and docs | Complete in repo (`KNOWN_ISSUES.md`, legacy banners on root v1 docs); v1.0.0 remains archived at Zenodo v1.0.0 DOI `10.5281/zenodo.25118320`. |
| 1. Design & draft preregistration | Freeze and register publicly before runs | **Deviation disclosed:** [`PREREGISTRATION_DRAFT.md`](PREREGISTRATION_DRAFT.md) remained an unfrozen draft (not publicly registered). All deviations are listed in Section 7.2 of [`paper/main.pdf`](../paper/main.pdf). |
| 2. Build & calibrate | 9 upstream packages + 2 in-harness baselines + controls; Oracle ≥ 95%/axis; `no_memory` arm | **Complete with disclosed deviations:** 9 pinned upstream open-source packages (`chroma`, `cognee`, `graphiti`, `graphrag`, `hindsight`, `langmem`, `lightrag`, `mem0`, `openviking`) + 2 in-harness zero-LLM markdown baselines (`flat_md_rg`, `harness_auto_md`) + 3 controls (`oracle`, `lock_control`, `shared_artifacts_only`). Letta Code MemFS, `qmd`, and `no_memory` were omitted (`shared_artifacts_only` scores `0.0%` across 140 runs); Oracle achieved `97.5%` S1 / `100.0%` S2 (X7 S1 = `80.0%`, `qa_release.X7.01` retained). |
| 3. Maintainer review | Invite maintainers of each upstream package | **Not conducted** prior to v2-Hard ([`phase3/MAINTAINER_REVIEW.md`](phase3/MAINTAINER_REVIEW.md) log is empty; disclosed in Section 7.2 of the paper). |
| 4. v2-Hard execution & release | Run matrix, independent audit, publish bundle | **Published (`v2.0.0`):** 1,605 runs across 45 public `templates_hard` templates (no hidden ~20% split or external replication round); standalone SHA-256-verified archival bundle archived at Zenodo v2.0.0 DOI [`10.5281/zenodo.25315929`](https://doi.org/10.5281/zenodo.25315929). |

## Contents

| Path | What it is |
| --- | --- |
| [`build_hard_suite.py`](build_hard_suite.py) | Generates the 45-template `v2/templates_hard/` suite atop the shared 250-record `enterprise_v1` corpus |
| [`templates_hard/`](templates_hard/) | The 45 public v2-Hard task templates (5 tracks × 8 axes + 5 external-ledger `COORD` races) |
| [`facility.hard.toml`](facility.hard.toml) | Machine concurrency and setup configuration used for the v2-Hard matrix |
| [`ADAPTER_SPEC.md`](ADAPTER_SPEC.md) | v2 tool contract, uniform `Envelope` metadata, and S1/S2 deployment mapping |
| [`RUNNING.md`](RUNNING.md) | Pipeline stages, macOS `sandbox-exec` isolation, and matrix cuts |
| [`SYSTEMS_SETUP.md`](SYSTEMS_SETUP.md) | Environment setup notes for pinned upstream packages (including isolated `graphrag` and `hindsight` venvs) |
| [`PREREGISTRATION_DRAFT.md`](PREREGISTRATION_DRAFT.md) | Unfrozen draft preregistration (retained verbatim; all deviations disclosed in paper §7.2) |
| [`phase3/MAINTAINER_REVIEW.md`](phase3/MAINTAINER_REVIEW.md) | Maintainer review kit (log empty; review not conducted prior to v2-Hard) |
| [`../teammembench/v2/`](../teammembench/v2/__init__.py) | Harness, `sandbox-exec` isolation, `engine_shim.py`, deterministic grader, `aggregate.py`, and all adapters |
