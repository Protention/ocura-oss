# Ocura OSS

Keep the original error after you fix a failing command. Ocura OSS records
runs in your project so you can compare two attempts, see which recorded inputs changed,
and reopen the verified output without running the command again.

Ocura OSS is a standalone Python package. Use it from the terminal, Python,
or a coding agent. It requires Python 3.11 or later and has no runtime
dependencies, accounts, or servers to set up.

## New in 0.10.0

- **Compare any two runs.** [`compare RUN_A RUN_B`](https://github.com/Protention/ocura-oss/blob/main/docs/cli.md#two-specific-runs) works
  on runs already recorded, including retries. It reports the relationship, which
  labels changed, and whether the command, launch context, and verified output differ.
- **Observe project values.** After you review an `ocura-oss.toml` mapping,
  `run --observe` records values the program used, such as a flag, a configuration
  key, or what `argparse` returned. [`runs --observed`](https://github.com/Protention/ocura-oss/blob/main/docs/cli.md#runs-and-show) finds
  runs by them. See [observed values](https://github.com/Protention/ocura-oss/blob/main/docs/state-and-verification.md#observed-values).
- **Record less.** [`run --minimal`](https://github.com/Protention/ocura-oss/blob/main/docs/cli.md#run) keeps a run's outcome and timing and
  leaves out its arguments, labels, and output.
- **Record from an MCP client.** [`mcp --allow-run COMMAND`](https://github.com/Protention/ocura-oss/blob/main/docs/cli.md#let-a-client-record-runs)
  lets an agent client start the commands you name, then wait for or stop them.
- **Run commands from other packages.** [`ocura-oss ext NAME`](https://github.com/Protention/ocura-oss/blob/main/docs/cli.md#ext) runs a
  command that another installed package registers. Such a command can record
  outside facts with a run, such as the machine's hardware. Experimental.
- **New ledgers stay out of Git.** `init` and `demo` write `.ocura-oss/.gitignore`.

## Install and try

In a virtual environment, install [Ocura OSS from PyPI](https://pypi.org/project/ocura-oss/)
and choose a new directory for the demo.

```console
python -m pip install ocura-oss
ocura-oss demo --root ./ocura-oss-demo
ocura-oss compare --root ./ocura-oss-demo
```

Both runs pass. The comparison keeps the reason for the second run and the
change in the `batch` label from 1 to 4. You can come back to this directory later.

To install a repository checkout instead, run `python -m pip install .` from its
root.

## Compare two attempts

Use an **empty scratch directory**. This example writes
`settings.json` twice. The first check fails on a trailing comma. The second
runs the same command against the corrected file. `--context-file` records
the file's size and SHA-256 so a change is visible without storing the file.

### Bash

```bash
ocura-oss init
run_id() { python -c 'import json, sys; print(json.load(sys.stdin)["run_id"])'; }
printf '%s\n' '[1,2,]' > settings.json
failed=$(ocura-oss run --json --context-file settings.json -- python -m json.tool settings.json | run_id) || test "$?" = 1
printf '%s\n' '[1,2]' > settings.json
fixed=$(ocura-oss run --json --context-file settings.json -- python -m json.tool settings.json | run_id)
ocura-oss compare "$failed" "$fixed"
ocura-oss logs "$failed" --stream stderr --tail 3
```

### PowerShell

```powershell
ocura-oss init
Set-Content -Encoding ascii settings.json '[1,2,]'
$failed = ocura-oss run --json --context-file settings.json -- python -m json.tool settings.json | ConvertFrom-Json
Set-Content -Encoding ascii settings.json '[1,2]'
$fixed = ocura-oss run --json --context-file settings.json -- python -m json.tool settings.json | ConvertFrom-Json
ocura-oss compare $failed.run_id $fixed.run_id
ocura-oss logs $failed.run_id --stream stderr --tail 3
```

### What changed?

Your IDs, elapsed times, and byte counts will vary.

```text
comparison: two runs (same pathway)
left run:  failed 0.413377s  exit 1  run-2bbd802c3adc40668bfddb89b5dd84e2
right run: passed 0.249236s  exit 0  run-d02efcea1e444061827dfe1c9da075a5
  labels: (none)
  command: unchanged
  context: changed files
  stdout: changed (0 -> 21 bytes)
  stderr: changed (70 -> 0 bytes)
```

The last command reopens the original error even though the file is now valid.
Both commands check the captured bytes before returning a result. A stream
recorded with `--no-capture` has an unknown change. An empty captured stream
has a known size of zero.

## Choose what to keep

**Ordinary runs save arguments and output.** Keep secrets out of command lines,
labels, reasons and notes. If you only need the outcome and timing, try this
in an initialized scratch project.

```console
ocura-oss run --minimal -- python -c "print(42)"
```

`--minimal` saves IDs, timing, status and one placeholder per command token.
It skips logs and terminal streaming. Use the unlabeled default pathway without
branching, substitutions, context or observations. Your shell, operating system
and the program itself can still see the arguments.

`--mask-arg` hides a token in the recorded command. If the program prints it,
the log still has it. `--no-capture --quiet` skips logs and streaming while
keeping arguments and labels. Review history before sharing it or connecting
an agent. New ledgers include `.ocura-oss/.gitignore`. For older ones, ignore
`.ocura-oss/` and check already tracked files.

## Choose the comparison

- **Two runs you already made.** Find them with `ocura-oss runs`, which lists the
  newest first. Pass the two run IDs to `ocura-oss compare RUN_A RUN_B` in the
  order you want. Unique prefixes of at least four hexadecimal characters work
  too. This also lets you pick an earlier retry.
- **A planned variation.** Use a run's `branch_point_id` to record a reason.
  In the example below replace `POINT` with that ID and supply your command.

```console
ocura-oss run --from POINT --reason "try a larger batch" --param batch=4 --substitute -- python train.py --batch "{batch}"
ocura-oss compare --from POINT
```

A branch keeps the reason and the source. You manage your working files.
`compare --from` shows the newest run on each branch. Bare `compare` chooses
the newest source with branches, which may be older than your most recent runs.
With no branches it reports `no_branch`. Both forms show the selected IDs.
[Check the result before retrying a failed recording](https://github.com/Protention/ocura-oss/blob/main/docs/automation.md#handle-uncertain-execution-without-duplicate-work).
Repeating `run --from` creates another branch.

## Record what changed

**A label records intent.** Runs inherit branch labels. `--param batch=4`
adds or replaces a label. Pass `--batch 4` too, or use `--substitute`
with `--batch "{batch}"` as above.

**Project values are opt-in.** Review the sources in `ocura-oss.toml` before
running `ocura-oss run --observe -- python train.py`. This requires a matching
section and saves mapped values even with `--no-capture`. The summary shows
counts. `show` and connected MCP clients can read the values.

```toml
["train.py"]
batch_arg = "arg:--batch"
requested_batch = "argparse:batch"
applied_batch = "var:applied_batch"
lr = "file:config.toml:train.lr"
seed = "env:SEED"
```

If you omit `--batch`, `batch_arg` is unavailable. The parser can still return
its default of 8 and the script can cap `applied_batch` at 4. `var:` reads a
module variable at Python exit. The script needs no Ocura OSS import.
`runs --observed` flags different sources or types for a filtered key on the
same page. See [observed values](https://github.com/Protention/ocura-oss/blob/main/docs/state-and-verification.md#observed-values).

**Launch context is optional.** `--context` records the OS, Git revision and
whether there are uncommitted changes. `--context-file` saves a size and SHA-256.

```console
ocura-oss run --context --context-file requirements.lock -- python train.py
```

`show RUN_ID --json` includes this [context](https://github.com/Protention/ocura-oss/blob/main/docs/state-and-verification.md#optional-launch-context).
You keep the files and installed packages yourself.

**Output streams by default.** `--json` and `--quiet` suppress streaming
but keep logs. Use `python -u` for live Python output. Ctrl+C or SIGTERM
records an interruption. A second Ctrl+C leaves the attempt for
`ocura-oss recover`.

For large logs, `run --compress` enables [lossless gzip storage](https://github.com/Protention/ocura-oss/blob/main/docs/autocompression.md).
Logs of at least 1 MiB are compressed when this saves at least 10%.
`ocura-oss logs RUN_ID` verifies the original bytes with either storage format.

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

Use a new destination for the demo; if you already ran it above, skip that
command. The [history guide](https://github.com/Protention/ocura-oss/blob/main/examples/history/README.md) explains the
JSON report and how to inspect your own ledger. No optional dependencies are needed.

The fuller CI-report, autoregressive, and Dream demonstrations live on the
semi-permanent [`examples/0.10` branch](https://github.com/Protention/ocura-oss/tree/examples/0.10).
See [use cases](https://github.com/Protention/ocura-oss/blob/main/docs/use-cases.md) for their requirements and checkout instructions.

## Python and automation

### Did the program use the label?

Run this in a directory where `batch-demo` does
not exist. Both runs pass and both are labeled `batch=4`. The first omits
`--batch`, so its Python parser returns the default of 8. The second passes
the label to the command with `substitute=True`.

```python
import sys
from pathlib import Path

from ocura_oss import compare_runs, initialize, run

root = Path("batch-demo")
root.mkdir()
initialize(root)
(root / "check.py").write_text(
    "import argparse\n"
    "parser = argparse.ArgumentParser()\n"
    "parser.add_argument('--batch', type=int, default=8)\n"
    "print(parser.parse_args().batch)\n",
    encoding="utf-8",
)
(root / "ocura-oss.toml").write_text('["check.py"]\nbatch = "argparse:batch"\n', encoding="utf-8")

command = [sys.executable, "check.py"]
labels = {"batch": "4"}
first = run(command, root=root, parameters=labels, observe=True)
fixed = run(
    [*command, "--batch", "{batch}"],
    root=root,
    source_branch_point_id=first.branch_point.id,
    reason="pass the labeled value to the parser",
    observe=True,
    parameters=labels,
    substitute=True,
)
pair = compare_runs(first.record.id, fixed.record.id, root=root)
print(pair.observed["left_mismatch"])  # ('batch',)
print(pair.observed["changed"])        # ('batch',)
print(pair.output["stdout"].changed)   # True
```

`ocura-oss runs --root batch-demo --observed batch=8` finds the first run.
`ocura-oss compare --root batch-demo` shows the recorded reason and the change
from 8 to 4. A parser reading describes what the parser returned. The program
can still change the value later.

For verified bytes, use [`Store.read_verified_log`](https://github.com/Protention/ocura-oss/blob/main/docs/python-api.md#storeread_verified_log).
The [automation guide](https://github.com/Protention/ocura-oss/blob/main/docs/automation.md) covers JSON results, exit codes, and retries.
An agent with a shell can use the same commands. An MCP client can start
[`ocura-oss mcp`](https://github.com/Protention/ocura-oss/blob/main/docs/cli.md#mcp) to inspect runs, compare two IDs, and edit notes
or tags. It launches only the commands you name with [`--allow-run`](https://github.com/Protention/ocura-oss/blob/main/docs/cli.md#let-a-client-record-runs), and none by default.

A package of your own can add a command with [`ocura-oss ext`](https://github.com/Protention/ocura-oss/blob/main/docs/cli.md#ext)
(experimental). One use is to [record facts from outside the project](https://github.com/Protention/ocura-oss/blob/main/docs/cli.md#record-facts-from-outside-the-project)
with each run, such as the hardware it ran on, so that `runs --observed` finds runs by
machine.

## Documentation

- [Overview](https://github.com/Protention/ocura-oss/blob/main/docs/index.md): installation, concepts, and the complete workflow
- [CLI reference](https://github.com/Protention/ocura-oss/blob/main/docs/cli.md): every command, JSON fields, and exit codes
- [Python API](https://github.com/Protention/ocura-oss/blob/main/docs/python-api.md): functions, typed results, and `Store`
- [Scripts and AI agents](https://github.com/Protention/ocura-oss/blob/main/docs/automation.md): JSON workflows and verified output consumption
- [State and verification](https://github.com/Protention/ocura-oss/blob/main/docs/state-and-verification.md): records and checks
- [Log compression](https://github.com/Protention/ocura-oss/blob/main/docs/autocompression.md): opt-in gzip storage, verified reading, fingerprints, and compatibility
- [Examples](https://github.com/Protention/ocura-oss/blob/main/docs/use-cases.md): the primary walkthrough and demonstrations on `examples/0.10`
- [Known issues](https://github.com/Protention/ocura-oss/blob/main/docs/known-issues.md): open bugs in the current release, and how to avoid them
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

Keep `.ocura-oss/` private. Its optional SQLite index can cache observed values.
SHA-256 checksums detect local inconsistencies in records and logs.
Anyone with write access can replace both records and checksums.

## Existing projects

The [changelog](https://github.com/Protention/ocura-oss/blob/main/CHANGELOG.md)
lists release changes. A [ledger shared with 0.8](https://github.com/Protention/ocura-oss/blob/main/docs/state-and-verification.md#ledgers-written-by-08)
stays in schema 3 by default. Leave `--observe` off until the project can
move to schema 4. Read the
[migration guide](https://github.com/Protention/ocura-oss/blob/main/docs/naming-migration.md) for 0.7 and earlier.

## Project status

Ocura OSS is research software under the [Apache License 2.0](https://github.com/Protention/ocura-oss/blob/main/LICENSE).
Versions 0.5.0 and earlier were released under MPL-2.0. The 0.x interface and record
format may change before 1.0, and there is no production support commitment.

Bug reports and focused pull requests are welcome. See the [known issues](https://github.com/Protention/ocura-oss/blob/main/docs/known-issues.md),
[Contributing](https://github.com/Protention/ocura-oss/blob/main/CONTRIBUTING.md)
and the [security policy](https://github.com/Protention/ocura-oss/blob/main/SECURITY.md).
