## Summary

<!-- Describe what this PR adds or changes (new adapter, benchmark/leaderboard run, hard task template, grader fix, or docs update). -->

## Type of Contribution

- [ ] New / updated memory-system adapter (`teammembench/v2/adapters/`)
- [ ] Benchmark run / leaderboard submission
- [ ] New hard task template or grader improvement (`v2/templates_hard/`, `teammembench/v2/`)
- [ ] Documentation / bug fix

## Verification & Fairness Gates Checklist

- [ ] **Gate 1 — Real Pinned Package:** Adapter imports and executes the real pinned upstream package (or is explicitly labeled as an in-harness baseline), with exact version and config recorded in `describe()`.
- [ ] **Gate 2 — Metadata & Sandbox Parity:** Identical `Envelope` metadata preserved across all arms; runs executed inside `sandbox-exec` / `bwrap` confinement with `0` `template_sha256` mismatches.
- [ ] **Gate 3 — Positive Controls & Deterministic Grading:** `0` LLM judge calls; new tasks pass `oracle` (`lock_control` for `COORD`) and score `0.0%` on `shared_artifacts_only`.
- [ ] **Gate 4 — Transparent Cost & Confound Accounting:** Separated base-corpus vs. incremental costs, billing rates, retries, index errors, and any adapter departures or shim overhead disclosed below.
- [ ] **Gate 5 — Raw-Log Reproducibility & Hygiene:** Scrubbed archival bundle link + `SHA256SUMS.txt` included (`plan.json`, `plan.jsonl`, `runs/*.json`, base `meta.json`); standalone `teammembench.v2 aggregate` reproduces `aggregate.json` with `0` diff; `0` local paths, hostnames, secrets, or macOS `._*` files.

## Submission Details (for Adapter / Benchmark PRs)

- **System & Pinned Package Version(s):**
- **Supported Setups & S2 ACL Layer (`Server` vs `Harness` vs `S1 only`):**
- **Agent / Extractor / Embedder Models & Billing Assumptions:**
- **Public Verification Bundle URL & `SHA256SUMS.txt`:**
- **Disclosures (departures, index errors, retries, competing interests):**

## Local Checks Run

- [ ] `.venv/bin/pytest -q tests/test_v2_*.py`
- [ ] `.venv/bin/python -m teammembench.v2 lint v2/templates_hard`
- [ ] `.venv/bin/python -m teammembench.v2 calibrate v2/templates_hard`
