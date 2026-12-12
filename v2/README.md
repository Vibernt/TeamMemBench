# TeamMemBench v2 work area

v2 is a corrected, fairer revision of v1, to be published as a new version of the same Zenodo record. It measures
whether a memory setup lets a team of people and agents work correctly together, and how much worse each system does
with a team than with one user. The v1 problems it fixes are listed in [`../KNOWN_ISSUES.md`](../KNOWN_ISSUES.md).

To pick this up on another machine, start with [`LOCAL_HANDOFF.md`](LOCAL_HANDOFF.md).

The work runs in five phases. Each phase ends at a gate that must pass before the next phase begins.

| Phase | Gate | Status |
| --- | --- | --- |
| 0. Contain v1 | No public page states v1's A2, A6 or cost claims without the note | Repo and docs edits done; Zenodo, vibernt.ai and investor notes pending ([texts](phase0/EXTERNAL_TEXTS.md)) |
| 1. Design and preregister | Preregistration public and timestamped | In progress (engineering started ahead of the Phase 0 gate; the Phase 1 gate is held until Phase 0 passes) |
| 2. Build and calibrate | Oracle ≥ 95% per axis, no_memory near 0, lock_control passes coordination | Harness, arms, runner and a reference Chroma adapter built ahead of the gate; static calibration clean; no live runs yet |
| 3. Maintainer review | Every adapter reviewed or the invitation logged as unanswered | Invitation text drafted ([review kit](phase3/MAINTAINER_REVIEW.md)) |
| 4. Frozen run and release | `teammembench verify` passes on every released bundle | Not started |

## Contents

| Path | What it is |
| --- | --- |
| [`LOCAL_HANDOFF.md`](LOCAL_HANDOFF.md) | Setup, commands, keys needed, phase status and open items for continuing locally |
| [`SYSTEMS_SETUP.md`](SYSTEMS_SETUP.md) | Install, status, ingestion cost and open decisions for each memory-system adapter |
| [`RUNNING.md`](RUNNING.md) | Running the matrix: pipeline stages, isolation, failures, run-count cuts |
| [`phase0/EXTERNAL_TEXTS.md`](phase0/EXTERNAL_TEXTS.md) | Notes to paste into Zenodo, vibernt.ai and investor updates |
| [`ADAPTER_SPEC.md`](ADAPTER_SPEC.md) | v2 tool contract, metadata every system receives, and deployment-setup mapping |
| [`PREREGISTRATION_DRAFT.md`](PREREGISTRATION_DRAFT.md) | Draft preregistration for an independent registry, with open decisions marked |
| [`templates/`](templates/) | v2 task templates (8 axes × 5 tracks, mirrors, coordination); two per cell so far (`<track>.json` is set 1, `<track>.set2.json` set 2) |
| [`phase3/MAINTAINER_REVIEW.md`](phase3/MAINTAINER_REVIEW.md) | Maintainer invitation text and review log |
| `../teammembench/docsws/` | Simulated docs workspace used by setup S3 and the document-collaboration track |
| `../teammembench/v2/` | Template schema, linter, materialiser, grader, arms, runner, providers, CLI (`python -m teammembench.v2`) |
| `../teammembench/v2/adapters/` | Real-package adapters (Chroma so far) |
