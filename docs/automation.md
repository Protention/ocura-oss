# Scripts and AI agents

Version 0.11.0.

Version 0.8 renamed stored IDs and JSON keys; the [naming guide](naming-migration.md)
maps the names used before 0.8.

Ocura OSS can be called from a shell, a Python program, or an AI agent's existing
command tool. Use it when you want a durable record connecting a baseline to later
variations, with reasons, outputs, and verification.

An agent whose client speaks the Model Context Protocol can also read the ledger
through [`ocura-oss mcp`](cli.md#mcp), which offers `runs`, `show`, `logs`, `compare`,
`verify`, and `attempts` as tools, and keep a run's [note and tags](cli.md#note-and-tag)
with `note` and `tag`. It can record runs only if the server was started with
[`--allow-run`](cli.md#let-a-client-record-runs). Otherwise, use the commands below.

## Decide what a job may save

In an initialized project, choose the least detail the job needs. Ordinary
runs save arguments and output. `--json-errors` keeps child output out of the
response but still saves logs by default.

For a status check on the unlabeled default pathway, mask the entire command
and skip logs, streaming, labels, context and observations.

```console
ocura-oss run --minimal --json-errors -- python check.py
```

When a job needs mapped values, review the matching `ocura-oss.toml` section,
including any `!` overrides. Replace `DIGEST` below with the SHA-256 of the
reviewed file from separately controlled configuration. Recomputing it from
the current checkout on every invocation defeats the check.

```console
ocura-oss run --observe --observe-sha256 DIGEST --no-capture --json-errors -- python train.py
```

With this command, arguments and mapped values remain on disk. A changed file
or missing section stops the job before launch. An unavailable reading within
a valid section can still accompany a successful command. Check
`observation_counts.unavailable` before relying on the result. The digest
covers neither the workload nor its inputs.

When using `runs --observed` or the MCP `runs` tool, check the optional
[`mixed_sources` and `mixed_types` lists](cli.md#runs-and-show) before grouping
matches. They cover one page. If you need to pool pages, compare each
reading's `source` and `type` in `show` or use `runs --all` from the CLI.

Treat `show`, `logs` and branch comparisons as potential disclosures to the
caller, including through MCP. `--archive` still permits reads. If an agent
only needs a comparison, consider sharing the reviewed two-ID summary
without `--command`. Check even the names, file paths and IDs before sharing.

## Command workflow

1. Call `init --json` once and retain the project root and default pathway ID.
2. Execute the baseline through `run --json`; retain its branch point ID, returned
   under the JSON key `branch_point_id`.
3. Call `run --from ID --reason TEXT --json-errors` with the proposed parameter
   labels and `-- COMMAND`. This creates a child pathway and runs there; retain
   its `pathway_id` and the usual run result.
4. Read `verify --json` and `compare --json --from ID` before using the results.
5. Consume output through `Store.open_verified_log()` for bounded excerpts, or
   `Store.read_verified_log()` when the complete bytes fit in memory. Interpret
   metrics in the caller and cite the evidence used.

For example, with the baseline's branch point ID:

```console
ocura-oss run --root ./experiment --from <branch-point-id> --reason "increase batch" --param batch=4 --json-errors -- python train.py --batch 4
```

`--from` requires a nonblank `--reason` and cannot be combined with `--pathway`.
Its `--param` values override the new child's inherited source-pathway labels;
labels declared only on the source run are not inherited. Ordinary `run --pathway`
overrides still apply only to that run. With neither selection option, `run` uses
the default pathway as before. Python offers the same combined operation through
`run(..., source_branch_point_id=ID, reason=TEXT)` and returns the usual
`RunExecution`.

To plan a variation before executing it, keep the two-step workflow: call
`branch --json --from ID --reason TEXT --param batch=4`, then pass its returned
`id` to `run --pathway ID --json -- COMMAND`. That run inherits the child's
labels; repeat a `--param` only for a run-specific override.

All invocations must use the intended `--root`. The returned IDs connect the steps
without scraping text. Pass them in full: the shortened IDs the CLI accepts are for
typing by hand, and a prefix that matches one record now can match two later.
Parameters label the record; set actual command arguments
separately, or pass `--substitute` and write `{KEY}` in the command so one
declaration does both. A program that builds the argument list itself needs no
quoting; a PowerShell command line must quote the placeholder. Handle nonzero exits: `run` still returns a recorded result for a failed
command, interruption, or launch failure. See [CLI](cli.md).

Keep captured workloads in the foreground. Wait for children that inherit stdout
or stderr before the command returns. Launch any child that must keep running with
both streams redirected elsewhere.
JSON output does not change this requirement; see
[when the command finishes](state-and-verification.md#when-the-command-finishes).

To stop a run early, send the `run` process `SIGTERM`, or Ctrl+Break on Windows:
it stops the command and still returns a recorded `interrupted` result. If a `run`
process is killed instead, its attempt remains unfinished. `attempts --json` lists it, `verify --json` reports it as a problem, and
`recover --json` closes it as `abandoned` once the command itself has stopped.

On the `examples/0.11` branch, the [CI-report example](https://github.com/Protention/ocura-oss/blob/examples/0.11/examples/ci_report/README.md) demonstrates a failed test
run, a reasoned fix through the combined operation, and later inspection without
rerunning the work. The [autoregressive example](https://github.com/Protention/ocura-oss/blob/examples/0.11/examples/autoregressive/README.md) is an executable
client of this interface, with PyTorch/JAX choices and an optional Ray Core executor.
See [use cases](use-cases.md) for the separate checkout and requirements.
The [Python API](python-api.md) provides the same operations with typed results.

### From a run result to the next command

Version 0.8 uses these JSON fields. Earlier field names are no longer returned;
the [naming guide](naming-migration.md) lists the replaced names and ID prefixes.

| Returned field | Meaning | Use it for |
| --- | --- | --- |
| `run_id` | This run record | `logs ID`, `show ID` or `compare ID OTHER_RUN_ID` |
| `branch_point_id` | This run's terminal branch point | `run --from ID --reason TEXT` or `compare --from ID` |
| `pathway_id` | The pathway containing this run | A later `run --pathway ID` on that same line of work |
| `outcome` | The recorded execution outcome | Decide what evidence to inspect before continuing |

With JSON output enabled, workload output is retained in logs. For example,
Python's unittest runner writes its results to stderr:

```console
ocura-oss logs <run-id> --root ./experiment --stream stderr
ocura-oss show <run-id> --root ./experiment --command --json
```

A nonzero workload exit can still return a complete run result with these IDs.
Retain that result and inspect the logs. When Ocura OSS returns an error envelope,
check its execution state and known IDs before deciding whether it is safe to retry.

## Consume saved output

A Python caller can read verified bytes directly from a retained run record ID:

```python
import json

from ocura_oss import Store

store = Store("experiment")
raw = store.read_verified_log(run_id="run-<id>")
metrics = json.loads(raw.decode("utf-8"))  # For a workload that emits UTF-8 JSON.
```

The default stream is `stdout`; pass `stream="stderr"` to read diagnostics, including
output from a failed attempt. The method validates the stored run record and its lineage,
then checks containment, byte count, and SHA-256 for the exact bytes it returns.
Missing, unreadable, or inconsistent evidence raises `StoreError`.

This method reads the whole selected log into memory. It does not parse metrics,
verify the other stream, or verify the complete ledger. Keep the workflow's full
`verify` step; see [state and verification](state-and-verification.md) for the distinction.

## Example instruction for a caller

> Run a baseline and one proposed variation in the selected project. Record both
> through Ocura OSS, with matching command inputs and parameter labels. Branch from
> the baseline branch point and explain the change. Verify the evidence, compare the
> attempts, and cite the output logs used to interpret the result. Report failed
> attempts and missing evidence explicitly.

An AI agent can follow that instruction inside its existing execution environment.
The caller supplies command permissions and isolation. Ocura OSS records and checks
local evidence. Its checksums detect inconsistency without authenticating the writer.
When the caller must be able to tell whether records were rewritten afterward, save
`manifest` output outside the agent's reach and check it with `verify --against`.

## Revisiting an experiment

Records persist beyond a script or conversation. A fresh caller need not know
private paths or retain IDs from an earlier chat:

```console
ocura-oss pathways --root ./experiment --json-errors
ocura-oss runs --root ./experiment --all --json-errors
ocura-oss attempts --root ./experiment --json-errors
ocura-oss show <run-id> --root ./experiment --json-errors
ocura-oss logs <run-id> --root ./experiment --offset 0 --length 256
```

`runs --all` keeps every finalized attempt, including failed retries. Add `--command`
to see what each one ran. `pathways`
also exposes planned variations with no run. `show` returns the selected run,
its pathway, branch point, and child pathways. Discovery verifies records and
lineage, not log contents. A bounded log read verifies the entire selected stream
before returning the requested original-byte window; bounded output does not
mean bounded verification I/O. Use `verify` for a whole-ledger check.

To compare two attempts, pass their full run IDs to `compare RUN_A RUN_B --json-errors`
or the MCP `compare` tool's `runs` array. Check `left.id` and `right.id` in order.
For changed files, `context.changed` now contains entries such as `file:settings.json`
in place of the single `files` entry. Each `output` stream has a `changed` flag. Treat `null` as unknown. Use `logs`
with those same IDs to inspect the actual evidence.

To review planned variations, pin the baseline with `compare --from BRANCH_POINT_ID`.
It returns the latest run on each child pathway. Bare `compare` selects the newest
source with children, which may belong to a different experiment. A successful
exit can still mean `no_branch` or `partial`. Check `state` and the selected run IDs.

For a large history, `runs --limit N --after ID` pages back from the newest run. To
pick up runs that finish later, resume with `--oldest-first --after ID`; the
[CLI reference](cli.md#runs-and-show) explains how unfinished attempts affect a walk.
In Python, pass `oldest_first=True` to keep following new runs. MCP still lists oldest
first by default. For newest first, pass `"newest_first": true` on every MCP page.
Keep the same order for the entire walk. New runs can appear between reads.
For a stable copy with no writers or unfinished attempts, pass `--archive` to read
without creating ledger locks.

The executable [history example](../examples/history/README.md) implements this
workflow using public Python readers. It accepts only a root, lists all pathways
and runs, preserves unfinished attempts, and returns exact byte references
(`ledger_id`, `run_id`, stream, digest, offset, length). Those references survive
raw/gzip representation changes. A readable UTF-8 preview is separate from exact
base64 bytes. An unavailable stream remains an error rather than an empty success.

## Handle uncertain execution without duplicate work

`--json-errors` opts into the [structured error contract](cli.md#structured-errors).
It implies JSON results. Existing `--json` callers keep their original behavior.
Inspect the error's execution state and known IDs before deciding what to do next;
the recovery field describes an inspection or recovery step, not permission to
execute a workload again.

An error, caller timeout, lost terminal, or failed JSON parse does not prove that
the workload never ran. Use `runs`, `show`, and `attempts` at the same root to
reconcile evidence first. Retain a finalized failure as an attempt, and make any
retry a deliberate new run. Wait for a running attempt. Recover an abandoned one
only after its command has stopped; `recover` closes evidence and never restarts
the workload. Ocura OSS supplies no idempotency key or exactly-once execution guarantee.

A combined `run --from` call checks its input, creates the child, then records the
command. A later storage failure can therefore leave an empty child even when
`error.execution` is `not_started`. Structured errors preserve the known child
`pathway_id` and `source_branch_point_id` in `error.ids`; Python exposes the same
fields through `StoreError`. Inspect `pathways`, `runs --pathway CHILD_ID --all`,
and `attempts` at that root, and `show RUN_ID` when a run ID is known. If the
evidence supports a deliberate continuation on that child, use
`run --pathway CHILD_ID -- COMMAND` (Python: `run(..., pathway_id=child_id)`).
Repeating `run --from` creates a new child; it does not resume the prior child or
automatically retry its workload. A known child ID alone does not prove that the
command never ran.

Several processes may record runs under one root at the same time, and `verify` and
`compare --from ID` work while they do. Ocura OSS keeps its own records apart; the
commands still share the project root as their working directory, so keep their
workload files apart or give independent experiments separate roots. Ray workers in
the supplied example return their metrics to one recorded driver command.
