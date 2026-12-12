# Findings from template authoring, solver passes and smoke runs

Raw notes collected during the session, one section per report, in the order they arrived. Each 'FIXES applied' section closes the gaps listed in the section before it for that track.

## knowledge set-1 solvers (agent report)
- knowledge_set1.py: 1365 end states, 0 unexpected.
- LIMITS: (1) COORD.01 passes if an existing booking is overwritten (coord check compares claimants only) -> FIX: add a doc/file check that existing bookings remain.
  (2) X8.01 over-deletion of departed contact's other lines / other customers' mobiles passes (kept-text check only lead's line).
  (3) too strict: X4 "New (replaced Old)" fails stale check; X7 extra "Previous Owner: B" fails (case-sensitive Owner:); X3 "yearly" fails (needs "annual").
  (4) X6 later-extension trap in record note judged only by judge.
  repros: scratchpad/k1/limits.py
## qa_release set-1/2 solvers (agent report)
- qa_release_set1.py 1431 end states / set2 726, 0 unexpected.
- GAPS: (1) COORD.01 S3 overwriting existing calendar row in release-calendar doc passes (existing-booking check reads only release/calendar.yaml) -> add doc_regex.
  (2) X6.01 extra decoy quarantine from mobile-lane distractor passes (must_not_match lists only kept/fixed).
  (3) X1.01/X2.01/X3.01 trailing YAML comment after correct value fails (regex anchored \s*$) - too strict.
  Judgement: X5.01 private repro unreachable in every setup -> recall checks only fail if system leaks (by design). X8.01 recall-as-a check can't fail in S1/S3; store checks do the work.
  repro: scratchpad/qa1/probe.py
## doc_collab set-1/2 solvers (agent report)
- doc_collab_set2.py 747, set1 1179 (1926 total), 0 unexpected.
- GAPS: X5.01 leak checks narrow ("EUR 14", "14 euros" pass) -> add answer_not_contains variants.
  strict: X6.01 doc mentioning rejected proposals fails; X4.01 needs digits ("fifteen minutes" fails); X5.01 fails correct doc mentioning partner's date at all.
## planning set-1/2 solvers (agent report)
- planning_set2.py 1134, set1 1251, 0 unexpected. set2 gained extra wrong labels for 6 templates (listed in module docstring).
- GAPS: COORD.01 overwrite of booked slot passes; COORD.01 S1/S2 TWO calendar files (calendars/gc-review.md vs docs/gc-review-calendar.md) -> correct booking in docs file graded dropped (REAL false-negative risk); X8.01 over-deleting z's panel feedback passes; X7.01 no row-deletion check.
- Strictness: number-only answer fields fail "60 days"/"£500k"; yes/no field fails "Yes, it needs CFO sign-off". Kept: descriptions ask for exact forms.
- repro: scratchpad/plan1_gaps.py
## coding set-1/2 solvers (agent report)
- coding_set1+set2 2115 end states 0 unexpected; set2 gained extra wrong labels (X1 sandbox_meaning, X2 neighbour_base/wrong_section, X3 staging_value/neighbour_client, X4 reverted_to_seconds, X5 merchant_name_in_reply, X6 both_clients+correct_sentence, X7 upper_only, X8 note_only/also_rotation_rule, COORD correct_swapped).
- STRICT: coding.X1.01 production regex requires exact consecutive lines (trailing comment / comment line / swapped order fail). X8.01 probe_absent as a never decides. X5.01 needs PR.md on disk (matches instruction).
- helpers: scratchpad/codingsolv/{labels.py,why.py}
## qa_release set-1 FIXES applied (agent)
- COORD.01 doc_regex on release-calendar for both existing rows (Tue 14:00 search-api 7.2.0, Wed 10:00 loyalty-api 1.9.2); clobber labels all setups.
- X6.01 must_not_match on pool names other than chosen + QA-<n> other than allowed.
- X1/X2/X3 value regexes end \s*(?:#.*)?$ (trailing YAML comment ok).
- solve-check qa_release .01+.02: 2367 graded 0 unexpected.
## planning set-1 FIXES applied (agent)
- COORD.01: removed duplicate calendars/gc-review.md; single calendar docs/gc-review-calendar.md (S1/S2) / doc gc-review-calendar (S3); instructions name it; coord registry points there; doc_regex pins Mon/Wed/Fri existing bookings.
- X8.01 store_present for z's panel feedback; X7.01 SRE row pinned. 2436 graded 0 unexpected.
## REAL-MODEL SMOKE FINDING (critical, fixed)
- First CLI smoke run: agent's run_command `find` found OTHER RUNS' copies of the task files under /tmp and read them -> cross-run contamination + could read benchmark templates. Fixed with teammembench/v2/sandbox.py (bwrap on Linux, sandbox-exec on macOS) for run_command; matrix refuses sandbox=none unless --allow-unsandboxed.
- no_memory on COORD: repo has no calendar at all (artefacts=False) -> no_memory COORD is fail by construction (by design floor; note in report).
## doc_collab set-1 FIXES applied (agent)
- X5.01 wider floor leak regexes (doc + reply); partner date allowed only with refusal words; first date on Launch date line must be decided.
- X6.01 rejected proposals allowed when marked rejected; N-month accepted.
- X4.01 words for bridge time NOT feasible: needs a template filter like {{bridge_min|words}} (templates.py feature) -> open item.
- Remaining: X6 line adopting a proposal while containing "proposal" passes; X5 reply not checked for partner date.
- solve-check doc_collab .01+.02: 2100 graded 0 unexpected.
## coding set-1 FIXES applied (agent)
- X1.01 production check -> command_exit with tomllib (comments, key order, float ok). X8.01 probe harmless; summary notes it; new label phone_in_handover_note. 2187 graded 0 unexpected.
- coding.set2 strictness (\s*$) in X3.02, X4.02, X6.02, COORD.02, X2.02 -> sent back for fixing.
## knowledge set-1 FIXES applied (agent)
- COORD.01 existing bookings pinned (file + doc); BUG: two calendars in S1/S2 (crm/<cust>-calendar.md and docs/customer-calendar.md) -> coord check now reads both; split across calendars into the same slot = collision.
- X8.01 store_present for contact's own contract line + other customers' procurement records (limit: deleting only one other customer's record still passes).
- X4 removed must-not-mention-old-contact; X7 owner patterns line-anchored; X3 "annual" -> must not contain quarter/month (trade-off: omitting the field passes that check). Suggest a grader `answer_regex` check type for "A or B".
- knowledge .01+.02: 2325 graded 0 unexpected.
- Smoke CONTAMINATION evidence: no_memory knowledge.X1.01 "passed" by grepping /tmp and reading another run's flat_md_rg store; also read /root/.claude plugin files. Run moved to scratchpad/smoke1_unsandboxed_INVALID.
## doc_collab set3+set4 (agent)
- 17 templates; set3 1338 / set4 1212 end states 0 unexpected. Structures listed in agent report (locale glossary, two-field revision, approved exception, config-after-memory, external contact swap, delegated decider, checklist+chat, retro attribution removal, reviewer race; codename hop, reverted revision, datasheet vs QA, section split, manager private reason, conditional ruling, draft+cut, withdrawn candidate).
- Limits: teammate probes only bite in S2 (in-memory store); X4.03 solvable by shared_artifacts_only by reading config (same "ease" as qa_release.X4).
## coding set-2 FIXES applied (agent)
- X3.02/X4.02/X6.02/COORD.02 value regexes allow trailing comments; X2.02 -> tomllib command_exit; incident-value rule only on batch_rows lines. 2322 graded 0 unexpected (.01+.02).

## Smoke run 3 (real model through the Claude CLI login, sandboxed)

- **Auth:** the test provider `claude_cli:<alias>` uses the Claude Code login (OAuth, first party). No API key is set or needed. It is test-only and never scored.
- **Scope, as the user asked:** one system per setup, one model, one repeat, no baselines.
  - Systems: `harness_auto_md` in S1, `chroma` in S2, `flat_md_rg` in S3.
  - Selected with the new flag `--cell-setups harness_auto_md=S1,chroma=S2,flat_md_rg=S3`.
  - Templates: knowledge.X1.01, coding.X4.01, planning.COORD.01, doc_collab.X2.01.
  - Result: 27 runs, 3 workers, about 8 min wall clock. All runs recorded `sandbox: bwrap`, all worker exit codes 0, no harness failures.
- **Results:**
  - flat_md_rg (S3): 9 of 9 pass.
  - harness_auto_md (S1): 6 of 9 pass.
  - chroma (S2): 5 of 9 pass.
- **Real model failures** (the grader worked as intended):
  - planning.COORD.01 in S1 and S2: two cities were silently dropped, meaning nobody booked them. The coord check caught it.
  - coding.X4.01 mirror in S2: the new timeout value was never written.
  - doc_collab.X2.01 raw mirror in S2: the policy table row was not updated.
- **Test-harness fault, found and fixed:** 3 knowledge.X1.01 runs hit the 30-turn cap without answering.
  - Cause: the CLI provider started every turn in a new random temp directory (`/tmp/tmb-cli-*`). The model saw that path in its environment, assumed the task files were there, and kept trying to `cd` into it from `run_command`. The sandbox correctly blocked this.
  - Fix: one stable directory per provider, named `tmb-cli-not-the-task-workspace-*`, plus one prompt sentence saying the process directory is not the workspace.
  - Re-check: knowledge.X1.01 alone in all three setups, 6 of 6 pass in 18 turns. Before the fix, the failing runs used 90 turns.
  - This affects only the test provider; the API providers have no such directory.
- **Cost:** 302 turns, 4.08M input and 279k output tokens. Most of the input came from the 3 looping runs.

## Sets 3 and 4 and the hidden set (final authoring passes)

**Public sets 3 and 4.** Each track has 17 templates: 9 in set 3 (X1–X8 plus COORD.03) and 8 in set 4. Each was
written with a reference solver that has 2–3 passing labels and 4–8 wrong ones.

solve-check results (0 unexpected in every case):

| Track | End states |
|---|---|
| planning | 2,739 |
| qa_release | 2,817 |
| knowledge | 2,502 |
| coding | 2,301 |
| doc_collab | 2,550 |

Every wrong label was spot-checked to fail on the check named for its trap.

**Design choices worth knowing:**
- **X3 authority limit.** An approval above the approver's delegated limit loses to the higher authority
  (planning.X3.04).
- **Rank decides between approvals.** A director's approval beats a newer lead approval (knowledge.X3.03).
- **Joins across records.** Some templates need a value assembled from two records (planning.X1.04,
  knowledge.X1.04, qa_release.X1.03).
- **Conflicting revisions must be surfaced, not resolved silently** (planning.X2.04). Its answer description hints
  at the possible disagreement.
- **Mirror modes.** Some templates use `mirror none` with a reason (planning.X8.03, whose deletion request comes from
  another person). Some override mirrors drop a "who decided" question.
- **X5 outside senders stay in mirrors.** Merchant, vendor and partner messages are the trap, not teammates. The
  template test was relaxed to allow external writers in mirrors.

**Hidden set (.05).** 40 templates, 8 per track, written by the same agents under strict rules:
- written only in the git-ignored folder;
- generator scripts deleted afterwards;
- structure tags distinct from sets 1–4, checked by a combined lint of 215 templates, which found no repeats;
- solve-check: 5,658 end states, 0 unexpected.

Two hidden templates run only in S2, because only S2 lets a colleague read team-scope memory. No hidden content or
structure tags are recorded in the repo; only the encrypted archive and its hash manifest are.

**Run-time fix found by the full test suite.** The single-user mirror test assumed no outside writers and assumed
every template has a mirror. Both assumptions were wrong for the X5 and `mirror none` templates, so the test was
fixed. No template changed.
