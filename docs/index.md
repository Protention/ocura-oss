# Ocura OSS

Version 0.9.0.

A local execution ledger for recording, branching, and comparing command runs.

Record a baseline, explain the next variation, and keep its result connected to the
original run. Ocura OSS stores command arguments, outcomes, timing, output logs,
declared parameters, and branch lineage in your project. It verifies the relevant
records and logs before branching or comparing them.

Use it from your terminal, Python scripts, or an AI agent with a shell. The CLI
provides JSON output throughout the workflow; the Python API returns typed results.

## New in 0.9.0

Version 0.9 reads a ledger written by 0.8 and records into it without changing its
format, so both versions can use the same project. Moving a ledger to the new record
format is a choice: `ocura-oss settings upgrade=overwrite`. `verify` names records
and logs written by a later version and leaves them alone, where it used to report
damage. `run` shows output as the command writes it, and
`ocura-oss settings compress=on` compresses large logs for every run in a project.
See [ledgers written by 0.8](state-and-verification.md#ledgers-written-by-08).

[`ocura-oss mcp`](cli.md#mcp) is a Model Context Protocol server: an agent
client reads the ledger through it and can keep a run's note and tags, but cannot
record or change a run. [`note` and `tag`](cli.md#note-and-tag) keep editable
text and tags beside a finished run, and `runs --tag` lists the runs carrying a tag.
`runs` and `show` keep an [index](state-and-verification.md#the-index) at
`.ocura-oss/index.sqlite`, so they open only the records they return. None of these
adds a dependency.

Version 0.8 uses the names ledger, run, and branch point throughout, including
stored IDs, directories, and JSON keys, and removes the older names. It does not
read state written by 0.7 or earlier; the [naming guide](naming-migration.md) maps the old names.

Version 0.7 added `runs` and `show` for history
discovery, bounded verified log reads, opt-in [log compression](autocompression.md), and
opt-in `--json-errors` for structured failures. It also adds
`run --from ID --reason TEXT` to create and execute a variation in one call. The
[history example](../examples/history/README.md) starts with only a project root, retains failed
retries and empty variations, and returns verified excerpts with stable references.

## Why use it

Ocura OSS is built to just work. It aims to be the easiest way to start recording
runs in a new project, especially for local development:

- **Dependency free.** It needs Python 3.11 or later and nothing else. Installing
  it adds no runtime dependencies to your project.
- **Easy setup.** `pip install ocura-oss`, then `ocura-oss init`. There is no
  server, database, or account, and nothing to configure. Every command accepts `--json`
  and returns a documented exit code, so an AI agent with a shell can do the setup
  and run the whole workflow.
- **Easy to inspect and adapt.** Records are plain JSON files, and the typed
  Python API is available alongside the CLI. The Apache-2.0 license permits
  modifications without requiring you to publish them.

To remove the ledger, delete `.ocura-oss/` in your project. That directory holds
all ledger records and captured logs.

## New in 0.6.0

- **Apache-2.0 license.** Version 0.6.0 and later are released under the Apache
  License 2.0. Versions 0.5.0 and earlier remain under MPL-2.0.
- **IDs can be shortened.** `branch --from`, `compare --from`, and `run --pathway`
  accept the first four or more hexadecimal characters of an ID when they match
  one record.
- **A run on a branch records the branch's parameters.** The child `run` no longer
  repeats them. A `--param` on the run still replaces the value for its key.
- **Stopping the recorder stops the command.** `ocura-oss run` handles `SIGTERM`,
  `SIGHUP`, and Ctrl+Break like Ctrl+C and records the run as `interrupted`. If
  the recorder is killed outright, Windows and Linux end the command; on macOS it
  keeps running.
- **The first error says what to do.** A command run where there is no state names
  `ocura-oss init`, or the directory above that already holds state.

## New in 0.5.0

- **Unfinished runs stay visible.** Each run is journaled before its command starts.
  If the recording process is interrupted twice or killed, `ocura-oss attempts` shows
  the attempt and `ocura-oss recover` closes it as `abandoned` without inventing an outcome.
- **Several runs can share one root.** Concurrent `run` processes are supported, and
  `verify` and `compare` work while runs are in flight.
- **Sensitive values can stay out of records.** `run --no-capture` writes no output
  to disk, and `run --mask-arg` stores a placeholder for a chosen command token.
- **One declaration can label and configure a run.** `run --substitute` fills `{KEY}`
  in the command from the declared parameters and records what it used.
- **Launch context is available on request.** `run --context` records the platform and
  git revision; `--context-file` records a file's digest.
- **Later rewrites can be detected.** `ocura-oss manifest` prints checksums to keep
  elsewhere, and `verify --against` checks the state against them.
- **Verification is stricter.** Every run record must have exactly one branch point.

The core runtime still uses only the standard library. See
[state and verification](state-and-verification.md) for the format, attempts,
concurrent use, and the limits of each option.

## Install and try

Python 3.11 or later is required. Ocura OSS uses only the standard library at runtime.

Install from [PyPI](https://pypi.org/project/ocura-oss/) in a virtual environment:

```console
python -m pip install ocura-oss
ocura-oss demo --root ./ocura-oss-demo
```

The demo runs the complete workflow and retains a new directory for inspection.
Its destination must not already exist. To install a repository checkout instead,
run `python -m pip install .` from its root.

## Compare two runs

```console
ocura-oss init --name example --json
ocura-oss run --json --param count=1 -- python -c "print(1)"
ocura-oss branch --json --from <branch-point-id> --reason "try count 2" --param count=2
ocura-oss run --json --pathway <child-pathway-id> -- python -c "print(2)"
ocura-oss verify --json
ocura-oss compare --json
```

Use the baseline's `branch_point_id` to branch and the branch result's `id` for the
child run. When typing an ID by hand, its first four or more hexadecimal characters
are enough if they match one record.

Without `--json`, `compare` prints:

```text
comparison: ready
source branch point: branch-point-eb61ef56491042ae94e61d1387f3f0d5
source pathway: pathway-1378d1d28cb54987b9e80d59d61aec74
source run: passed 0.056063s
child pathway: pathway-ce4c71137dd449398fe2b4e0198c83c3
  reason: try count 2
  parameters: added count=2
  source run: passed 0.056063s
  child run: passed 0.061312s
  run parameters: changed count (1 -> 2)
  command: changed (--command shows how)
  context: not recorded
```

`compare` reports each variant's relationship to its source, parameter changes,
outcomes, and timing. `parameters` is how the branch differs from the pathway it
came from; `run parameters` is how the labels the two runs recorded differ, and
`command` is whether the recorded commands differ. A changed label whose value is
missing from the command is listed as `not in the command`, so a run labeled
`batch=4` that ran with `--batch 8` is visible. With no `--from`, `compare` uses the
newest baseline that has a branch. Read the recorded output logs for
workload-specific metrics, such as validation loss or accuracy.

**Parameters are recorded labels.** Set actual inputs in your command as well:
`--param batch=4 -- python train.py --batch 4`. A run on a branch records the
branch's parameters without repeating them, and can add or replace labels with its
own `--param`. To declare a value once, add `--substitute` and write `"{batch}"` in
the command.

**Values can be read from your project instead.** Say where they live in an
`ocura-oss.toml` beside the code, and each run of that script records what it found,
with no `--param`:

```toml
["train.py"]
batch = "arg:--batch"
lr = "file:config.toml:train.lr"
seed = "env:SEED"
dropout = "var:settings.DROPOUT"
epochs = "argparse:epochs"
```

`var:` and `argparse:` are reported by a Python program as it ends: a variable's last
value, and what `argparse` returned. `compare` reports how the observed values differ and any label that contradicts one.
Your scripts need no changes, import nothing, and never read this file. See [observed values](state-and-verification.md#observed-values).

**What a run ran against is recorded on request.** `--context` records the operating
system, the git revision, and whether the work tree had uncommitted changes.
`--context-file PATH` records a file's size and SHA-256, for example a lock file:

```console
ocura-oss run --context --context-file requirements.lock -- python train.py
```

`show <run-id> --json` returns both under the run's `context`. Apart from
values you map, nothing about the surroundings is recorded without these options,
and they describe the launch without snapshotting files or installed packages. See [launch context](state-and-verification.md#optional-launch-context).

Omit `--json` for terminal output. By default, `run` streams the command's output
while retaining stdout and stderr logs; `--json` or `--quiet` keeps that output in
the logs without streaming. Output appears as the command writes it. Python holds
`print()` output back when it is not writing to a terminal, so run it as `python -u`
or set `PYTHONUNBUFFERED=1` to see it live. A first Ctrl+C, or a `SIGTERM` sent to
`ocura-oss run`, stops the command and records an interrupted attempt; a second
Ctrl+C exits immediately and leaves the attempt for `ocura-oss recover` to close.

Logs stay raw unless you ask for lossless gzip storage: `run --compress` stores
that run's logs of at least 1 MiB as gzip when this saves at least 10%,
`ocura-oss settings compress=on` does so for every run in the project, and
`compress --dry-run` previews a pass over older logs; `decompress` restores raw
files. `ocura-oss logs <run-id>` prints the verified original bytes either way,
and `--info` shows sizes, the storage path, and a readable fingerprint. See [log compression](autocompression.md).

## When to use something else

Ocura OSS records what ran, how runs relate, and whether those records are still
intact. It stops there on purpose:

- **You want dashboards, metric charts, or a tracking server shared by a team.**
  Use an experiment tracker such as [MLflow](https://mlflow.org/). Ocura OSS has no
  server and no user interface, and it keeps your output as logs without reading
  metrics from it.
- **You need to version datasets or model files, or rebuild a pipeline.** Use a
  tool such as [DVC](https://dvc.org/). A branch here is lineage metadata; it does
  not snapshot files.
- **You run one command and keep its output.** A log file is enough.

Ocura OSS sits between these: more structure than loose log files, and far less to
adopt than a tracking platform.

## Primary example: record and inspect

The inspection script lives in the repository and is not installed with the package.
With Ocura OSS installed, clone the repository, create a small demonstration, and
inspect its retained history:

```console
git clone https://github.com/Protention/ocura-oss.git
ocura-oss demo --root ./ocura-oss-demo
python ocura-oss/examples/history/inspect_history.py --root ./ocura-oss-demo --archive
```

Use a new destination for the demo; if it already exists from an earlier run,
skip that command. The [history guide](../examples/history/README.md)
explains the JSON report and how to inspect your own ledger. No optional dependencies
are needed.

The fuller CI-report, autoregressive, and Dream demonstrations live on the
semi-permanent [`examples/0.9` branch](https://github.com/Protention/ocura-oss/tree/examples/0.9).
See [use cases](use-cases.md) for their requirements and checkout instructions.

## Python and automation

```python
import sys
from ocura_oss import branch, compare, initialize, run, verify

root = initialize("experiment", name="example").root
baseline = run([sys.executable, "-c", "print(1)"], root=root, parameters={"count": "1"})
child = branch(baseline.branch_point.id, root=root, reason="try count 2", parameters={"count": "2"})
run([sys.executable, "-c", "print(2)"], root=root, pathway_id=child.id)
assert verify(root).ok
comparison = compare(source_branch_point_id=baseline.branch_point.id, root=root)
```

Use `Store(root).read_verified_log(run_id=baseline.record.id, stream="stdout")` to consume verified
output bytes. The method also accepts `stream="stderr"`; use `verify(root)` for a
complete state check. See the [Python API](python-api.md#storeread_verified_log).

An agent can use the same CLI or Python workflow inside its existing execution
environment. The [automation guide](automation.md) explains JSON results,
exit codes, parameter labels, and how to inspect earlier attempts.

## Documentation

- [Scripts and AI agents](automation.md): JSON workflows and verified output consumption
- [CLI reference](cli.md): every command, JSON fields, and exit codes
- [Python API](python-api.md): functions, typed results, and `Store`
- [State and verification](state-and-verification.md): records and checks
- [Log compression](autocompression.md): opt-in gzip storage, verified reading, fingerprints, and compatibility
- [Examples](use-cases.md): the primary walkthrough and demonstrations on `examples/0.9`
- [Migration tool](https://github.com/Protention/ocura-oss/blob/main/tools/migrations/README.md): optional import of 0.4 ledgers, downloaded separately

The documentation for the published release is at [protention.dev](https://protention.dev/).
The repository's `docs/` directory follows `main`.

## Local state and operating model

State lives under `.ocura-oss/` in the project root. A **ledger** identifies that
state; a **pathway** groups runs in a lineage; a **run record** retains one command
attempt; a **branch point** identifies terminal evidence from which a branch can
be created.

Each branch records its source and reason. It represents a new line of work;
workspace files, process state, and model weights are managed by the workload.
Several processes may record runs under one state root at once. Delete `.ocura-oss/`
to discard that project's records.

Commands run with `shell=False` in the project root and inherit the invoking
environment's permissions. Use trusted, owner-authorized workloads. For generated
or otherwise untrusted commands, provide isolation and permissions through your
execution environment; Ocura OSS itself does not sandbox or restrict them.

Records retain command arguments, parameter labels, reasons, and output. Keep secrets
out of these fields; `run --mask-arg` and `run --no-capture` cover a command token or
output that cannot be avoided. SHA-256 checksums detect local inconsistencies; they do not
authenticate authorship or prevent a writer from replacing records and checksums.

## Project status

Ocura OSS is research software under the [Apache License 2.0](../LICENSE).
Versions 0.5.0 and earlier were released under MPL-2.0. The 0.x interface and record
format may change before 1.0, and there is no production support commitment.

Bug reports and focused pull requests are welcome. See [Contributing](../CONTRIBUTING.md)
and the [security policy](../SECURITY.md).

## Command help

The installed command also provides command-specific usage:

```console
ocura-oss --help
ocura-oss run --help
```
