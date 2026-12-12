# Running the v2 matrix

`python -m teammembench.v2 matrix` plans every run, prints the count, and (unless `--plan-only`) runs them as a
pipeline. Code: `teammembench/v2/matrix.py`. Tests: `tests/test_v2_matrix.py`.

```bash
# Once per machine: what the machine offers, and whether agents' shells are sandboxed
python -m teammembench.v2 facility                 # CPUs, memory, worker processes, per-system weights
python -m teammembench.v2 sandbox-check            # must print "ok": true before any real run

# How many runs, before spending anything (size S or L; see "Sizes")
python -m teammembench.v2 matrix --size S --systems all --models anthropic:<model-id> --repeats 2 --plan-only

# TeamMemBench-S on a 12-core, 64 GB machine: everything is detected; override any of it on the command line
python -m teammembench.v2 matrix --size S --systems all --models anthropic:<model-id> --repeats 2 \
  --facility auto --concurrency anthropic:<model-id>=12 --out runs/v2-s

# TeamMemBench-L: decrypt the hidden set first (see "Hidden set")
python -m teammembench.v2 hidden decrypt
python -m teammembench.v2 matrix --size L --hidden-dir v2/templates_hidden --systems all \
  --models anthropic:<model-id> --repeats 2 --facility v2/facility.example.toml --out runs/v2-l

# Run, two providers at once, each with its own concurrency
python -m teammembench.v2 matrix --systems chroma --models anthropic:<model-a>,openai:<model-b> --repeats 2 \
  --concurrency anthropic:<model-a>=8 --concurrency openai:<model-b>=4 --system-concurrency 4 --out runs/v2-s

# Resume after a crash, an outage or a fix: the same command again
```

The models, the repeat count, the size and the machine are arguments, not part of the code. `--plan-only` prints runs, agent sessions
(coordination tasks run two agents), and counts by model, cell, setup and kind.

## Sizes

| Size | Templates | Scored | Coordination | Mirrors |
| --- | --- | --- | --- | --- |
| `--size S` | `.01`–`.02` of every track × axis, `COORD.01`–`.03` | 80 | 15 | 40 (the `.01` of every cell) |
| `--size L` | `.01`–`.05` (`.05` = hidden, from `--hidden-dir`), `COORD.01`–`.03` | 200 | 15 | the same 40 |
| `--size all` (default) | every template found | — | — | — |

Selection is by template number, so writing more templates never changes what S or L contain. A size with a cell
short of templates stops with a list of what is missing (`--allow-incomplete` runs it anyway). `--mirrors-per-cell N`
(default 1, the plan's 40 mirrors) mirrors the N lowest-numbered templates of each cell; 0 mirrors every template.
Penalties pair mirror and multiplayer runs of the same template, so S and L measure the penalty on the same mirrors.

## Facility: using the whole machine without runs touching each other

`--facility auto` (the default) detects CPUs (affinity and cgroup limits respected) and memory (cgroup limit, or
`hw.memsize` on macOS), keeps a reserve (1 core, 4 GB; set in a facility file), and splits the run three ways:

1. **Worker processes** (`--processes N`, default about one per two usable cores, at most one per cell). Each worker
   owns whole cells: every run, snapshot and server of one memory system lives in one process, so libraries with
   process-wide state never meet another system's. Cells are packed by estimated cost, deterministically, so a
   resumed run puts every cell back in the same worker. The parent writes the plan once, prints progress, and merges
   the workers' summaries into `summary.json`; each worker logs to `logs/worker-<i>.log`.
2. **Threads per model.** `--concurrency MODEL=N` is the total for that model across workers (provider rate limits are
   per account), split evenly between workers.
3. **Resource admission.** Each run holds its system's CPU and memory weight (times its agents) while it runs; a
   worker admits a run only while its share of the machine has room. Local-model systems run fewer at a time than
   light ones without hand tuning. Library thread pools (OpenMP, BLAS, ONNX Runtime, tokenizers) are capped at
   `--threads-per-run` (default 1) per worker.

A facility file (`v2/facility.example.toml`) sets the machine, the reserve, per-model totals and per-system weights.
**Measuring weights:** after the smoke runs, read peak RSS and CPU per run of each system (`/usr/bin/time -v` on a
single `run`, or `ps` during a few runs) and put them in the file; the defaults are estimates.

Example, 12 cores / 64 GB, 12 confirmed systems + 4 baselines = 16 cells: usable 11 cores and 60 GB (58 with a 6 GB
reserve for Docker), 5 workers of about 2.2 cores and 12 GB each; with `--concurrency <model>=12` each worker runs up
to 3 agent runs of that model at once, and fewer when its cells are heavy. Agent runs wait on the model most of the
time, so raise the model concurrency to the provider's rate limit, not to the core count; the gate keeps memory safe.

## Sandbox: agents cannot see other runs

The first real-model smoke run (CLI test provider, 2026-12-12) showed why: an agent with no memory searched the
filesystem with `find` and `grep`, found other runs' task files and another system's memory store under the temp
folder, and answered from them. The file tools were already confined to the agent's clone; `run_command` now runs
in a sandbox that shows only the agent's clone, its home folder and the shared origin (`teammembench/v2/sandbox.py`):

| OS | Mechanism | Install |
| --- | --- | --- |
| Linux | bubblewrap: new mount, PID and network namespaces; system folders read-only; an empty `/tmp` | `apt install bubblewrap` |
| macOS | `sandbox-exec` (Seatbelt): denies `/Users`, `/Volumes` and the temp folders except the run's own folders; no network | built in |

`python -m teammembench.v2 sandbox-check` probes it (reading a sibling run must fail, the benchmark's templates must be
invisible, writing in the clone and running python, git and pytest must work). The matrix refuses to start without a
sandbox unless `--allow-unsandboxed` (for dry runs only); every bundle records its `sandbox` mode. The macOS profile
is written from Apple's documented rules but was not tested here: run `sandbox-check` on the Mac before anything else.

## Hidden set

The repo is public. Hidden templates (`.05`) live in plain text only in `v2/templates_hidden/` (git-ignored) and are
committed encrypted as `v2/hidden/hidden_set.tar.gz.enc` (AES-256, PBKDF2 600k iterations, via `openssl`), with
`v2/hidden/MANIFEST.json` listing ids and SHA-256 hashes. Their reference solutions are in the same archive.

```bash
export TMB_HIDDEN_PASSPHRASE='...'              # from the maintainer; never committed, never on a command line
python -m teammembench.v2 hidden decrypt         # writes v2/templates_hidden/, verified against the manifest
python -m teammembench.v2 hidden verify          # the plain folder still matches the manifest
python -m teammembench.v2 hidden encrypt         # after editing: re-encrypt and rewrite the manifest
python -m teammembench.v2 solve-check v2/templates_hidden --solvers v2/templates_hidden/solvers
```

## Checking templates before any model runs

| Check | Command | What it proves |
| --- | --- | --- |
| Lint | `python -m teammembench.v2 lint` | design rules R1–R8, reachability, coverage |
| Static calibration | `python -m teammembench.v2 calibrate` | the untouched floor fails; repos and docs build |
| Reference solutions | `python -m teammembench.v2 solve-check` | for seeds 1–3 × setups × variants × mirror: each template's correct end states pass, its plausible wrong ones fail for the named reason, and doing nothing fails (`v2/solvers/`, format in `teammembench/v2/solved.py`) |
| Dry pipeline | `python -m teammembench.v2 matrix ... --models dry:x --allow-unsandboxed --out /tmp/dry` | the whole pipeline (build, ingest, snapshots, workers, resume, aggregate) with no model; every run fails its checks |
| Smoke with a real model, no API key | `--models claude_cli:<model alias>` | drives the local Claude Code CLI as the model through structured output. **Test only**: never scored (the preregistration forbids a CLI shim), marked `test_only` in usage |
| A system with conflicting pinned dependencies (graphrag) | `--cell-python graphrag=.venv-graphrag/bin/python` or `python = ...` under `[systems.graphrag]` in the facility file | that cell gets a dedicated worker on that interpreter; create the venv with `--system-site-packages` and `pip install graphrag` |
| One system per setup (quick cross-setup check) | `--cell-setups harness_auto_md=S1,chroma=S2,flat_md_rg=S3 --baselines "" --repeats 1` | restricts each named cell to the listed setups (`+` joins several, e.g. `flat_md_rg=S1+S3`); cells not named keep all their setups |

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
