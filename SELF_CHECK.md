> **v1.0.0 Legacy Document (Archived):** This self-check report covers TeamMemBench v1 (`4d7f6c3`, 150 v1 tasks) and is superseded by **TeamMemBench v2 (`v2-Hard`)** (`lint v2/templates_hard` + `calibrate v2/templates_hard`). See [`README.md`](README.md) and [`paper/main.pdf`](paper/main.pdf).

# TeamMemBench Self-Check Report ($0 Deterministic Verification)

- **Date:** 2026-12-09
- **Tasks Verified:** `150` (`{'coding': 50, 'conversational_planning': 50, 'qa_release_ops': 50}`)
- **Reference Passed:** `150 / 150`
- **Planted Mistakes Caught:** `150 / 150`
- **Full Assertion Discrimination:** `150 / 150`
- **High-Cosine (`>= 0.94`) Pair Errors:** `0`
- **Schema Errors:** `0`

| Track | Tasks | Reference Pass | Planted Caught | Discriminating |
| --- | ---: | ---: | ---: | ---: |
| `coding` | 50 | 50/50 | 50/50 | 50/50 |
| `qa_release_ops` | 50 | 50/50 | 50/50 | 50/50 |
| `conversational_planning` | 50 | 50/50 | 50/50 | 50/50 |

## Result

All 150 tasks pass reference solutions, fail on planted mistakes, satisfy >= 0.94 cosine verification, and pass schema invariants with 0 errors.
