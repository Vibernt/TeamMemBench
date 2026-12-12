# TeamMemBench v2 work area

v2 is a corrected, fairer revision of v1, to be published as a new version of the same Zenodo record. It measures
whether a memory setup lets a team of people and agents work correctly together, and how much worse each system does
with a team than with one user. The v1 problems it fixes are listed in [`../KNOWN_ISSUES.md`](../KNOWN_ISSUES.md).

The work runs in five phases. Each phase ends at a gate that must pass before the next phase begins.

| Phase | Gate | Status |
| --- | --- | --- |
| 0. Contain v1 | No public page states v1's A2, A6 or cost claims without the note | Repo and docs edits done; Zenodo, vibernt.ai and investor notes pending ([texts](phase0/EXTERNAL_TEXTS.md)) |
| 1. Design and preregister | Preregistration public and timestamped | In progress (engineering started ahead of the Phase 0 gate; the Phase 1 gate is held until Phase 0 passes) |
| 2. Build and calibrate | Oracle ≥ 95% per axis, no_memory near 0, lock_control passes coordination | Not started |
| 3. Maintainer review | Every adapter reviewed or the invitation logged as unanswered | Not started |
| 4. Frozen run and release | `teammembench verify` passes on every released bundle | Not started |

## Contents

| Path | What it is |
| --- | --- |
| [`phase0/EXTERNAL_TEXTS.md`](phase0/EXTERNAL_TEXTS.md) | Notes to paste into Zenodo, vibernt.ai and investor updates |
| [`ADAPTER_SPEC.md`](ADAPTER_SPEC.md) | v2 tool contract, metadata every system receives, and deployment-setup mapping |
| [`PREREGISTRATION_DRAFT.md`](PREREGISTRATION_DRAFT.md) | Draft preregistration for an independent registry, with open decisions marked |
| [`templates/`](templates/) | v2 task templates (8 axes × 5 tracks, mirrors, coordination) |
| `../teammembench/docsws/` | Simulated docs workspace used by setup S3 and the document-collaboration track |
| `../teammembench/v2/` | v2 template schema, task-design linter and instantiation code |
