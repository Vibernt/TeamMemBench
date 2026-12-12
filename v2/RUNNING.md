# Running the v2 matrix

`python -m teammembench.v2 matrix` plans every run, prints the count, and (unless `--plan-only`) runs them as a
pipeline. Code: `teammembench/v2/matrix.py`. Tests: `tests/test_v2_matrix.py`.

```bash
# How many runs, before spending anything
python -m teammembench.v2 matrix --systems all --models anthropic:<model-id> --repeats 2 --plan-only

# Run, two providers at once, each with its own concurrency
python -m teammembench.v2 matrix --systems chroma --models anthropic:<model-a>,openai:<model-b> --repeats 2 \
  --concurrency anthropic:<model-a>=8 --concurrency openai:<model-b>=4 --system-concurrency 4 --out runs/v2-s

# Resume after a crash, an outage or a fix: the same command again
```

The models and the repeat count are arguments, not part of the code. `--plan-only` prints runs, agent sessions
(coordination tasks run two agents), and counts by model, cell, setup and kind.

## Pipeline

| Stage | What | Reused across | Limited by |
| --- | --- | --- | --- |
| 1 Plan | List runs; run id = hash of template and its hash, seed, setup, variant, mirror, cell, arm, model, repeat, limits | — | nothing |
| 2 Build | Instantiate the task; repo and docs built from the same seed inside each run | — | CPU |
| 3 Ingest | For each (task, system): ingest once, save a read-only snapshot. Each run restores a copy | every model and repeat | extractor rate limit, embedding CPU |
| 4 Session | The agent run | — | one thread pool per model (`--concurrency`) |
| 5 Grade | Deterministic checks, right after the run | — | CPU |
| 6 Judge | `judge` checks over result files: one call per unique (question, answer), blind to the expected value, cross-vendor (D3) | identical answers across runs | judge provider (`--concurrency`) |
| 7 Aggregate | Pass rates, penalties, H1–H3, coordination, cost tables → `aggregate.json`, `report.md` | — | CPU (about 20 s at full size with 10,000 resamples) |

After the matrix:

```
python -m teammembench.v2 judge --out runs/s --judge <vendor:model> --sample 50   # stage 6, plus 50 items for human labels
python -m teammembench.v2 judge --out runs/s --judge <vendor:model> --agreement labels.jsonl   # judge vs human labels
python -m teammembench.v2 aggregate --out runs/s --judge <vendor:model>           # stage 7
```

Both are idempotent and only read the run files. A run is excluded from the primary numbers, and counted, when it is
a harness failure, a grader error (a broken check), or has a judge check that is not yet judged or that the judge
could not answer. Runs that fail a deterministic check are final without the judge. See the module docstrings of
`teammembench/v2/judge.py` and `aggregate.py` for every statistic and how H3's Holm families are drawn.

**Prompt caching** is on in every provider (`cache=True`): Anthropic gets an automatic cache breakpoint, OpenAI a
per-session `prompt_cache_key`, Gemini caches implicitly. Each bundle's `usage` reports uncached, cached and
cache-write tokens separately so cost can be priced per vendor. Caching changes cost and latency, not what the model sees.

Snapshots hold what the system stored (texts, metadata, vectors), so restoring skips the system's own ingestion work.
Systems without snapshot support ingest per run. With snapshots, repeats sample the agent's variance only;
`--reingest-per-repeat` also samples the system's ingestion variance (LLM extraction), at the cost of re-ingesting.

## Isolation

- Each run has its own working folder, per-agent home folders and git config, store folder, and store namespace (its
  run id). Each agent gets its own provider object.
- Shared servers: the Chroma adapter prefixes every collection with the run's namespace and only lists, reads, exports
  and deletes its own. Tested with four runs writing to one server at once and with a run tearing down next to a live one.
- Snapshots are written once (atomically, under a per-snapshot lock) and never written to again.
- Results are written atomically to `runs/<run_id>.json`, each with its plan hash, attempt, start and end time (UTC),
  wall time, order index and snapshot id.
- A future adapter that keeps state in the home folder must run as a subprocess with `HOME` set to its run folder;
  in-process adapters take an explicit store folder.

## Fairness under load

- Run order is shuffled within each model (seeded by `--order-seed`) and models are interleaved, so no system runs
  entirely at one time of day.
- `--system-concurrency` fixes how many runs share a memory server at once, so latency (and any time cap) does not
  depend on load. The turn limit is the primary cap; wall time is recorded.

## Failures

| Kind | Example | Counted as | Retried |
| --- | --- | --- | --- |
| Harness failure | provider unreachable, rate limit after retries, crash outside the system | excluded from primary analysis; counted per arm | yes, `--retries` (default 2 more attempts); again on resume |
| System error | the memory system fails to start, ingest or restore | fail | no; `--rerun-system-errors` on resume after a fix |
| Tool error | the system returns an error to the agent mid-run | part of the run; the agent sees it | no |

Smoke gate: the first `--smoke` runs (default 5) of each system and model go first. If more than half fail to start
or hit harness failures, that system on that model is blocked and the rest of its runs wait. Fix, then resume.

## Run-count cuts

On by default; each can be switched off. Every skipped cell is listed under `aliases` in `plan.json` with the run it is
reported from.

| Cut | Switch off | What it does |
| --- | --- | --- |
| S3 only with docs | `--no-s3-docs-only` | A task with no shared docs is identical in S1 and S3 (checked for every template), so S3 reports S1's run |
| Mirrors in one setup | `--no-mirror-one-setup` | Single-user mirrors run in each system's first setup; among baselines only `shared_artifacts_only` |
| Light calibration arms | `--no-calib-light` | oracle, no_memory and lock_control at 1 repeat; no_memory's S2 reports its S1 |
| Raw X2 in one setup | `--no-raw-one-setup` | The raw-metadata X2 variant runs in each system's first setup |
| Mirror repeats | `--mirror-repeats N` | Off unless set |

On the current 90 templates, the 12 systems with a confirmed setup, 1 model and 2 repeats: 14,820 runs without the cuts, 7,263 with them (7,994 agent sessions).
