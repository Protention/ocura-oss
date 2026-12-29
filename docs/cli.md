# Command-line reference

Version 0.11.0.

Version 0.7 adds opt-in compression and the `logs`, `compress`, and
`decompress` commands. See [log compression](autocompression.md).

A ledger contains run records and pathways; a branch point identifies terminal
evidence for a variation. Version 0.8 renamed stored IDs and JSON keys and removed
the `chokepoints` command and `--atom` option; the [naming guide](naming-migration.md)
maps the names used before 0.8.

The `ocura-oss` command records trusted local command attempts, creates metadata branches, compares runs, and verifies project-local state.

```text
ocura-oss COMMAND [OPTIONS]
```

Commands run against one project root. Unless `--root PATH` is supplied, the root is the current working directory. State is stored below that root in `.ocura-oss/`.

## Command summary

| Command | Purpose |
| --- | --- |
| `init` | Create one ledger and its default pathway |
| `run` | Run one command and retain a run record, logs, and a branch point |
| `runs` | Page recorded run metadata, including failed retries |
| `show` | Inspect one run, its branch point, and its branches without reading logs |
| `note` | Show, set, or clear a finished run's editable note |
| `tag` | Add tags to a finished run, or remove them |
| `pathways` | List pathway lineage and evidence status |
| `branch-points` | List terminal evidence boundaries |
| `branch` | Create a metadata-only child pathway |
| `compare` | Compare two finished runs or a source with its branches |
| `verify` | Recheck records, relationships, and referenced logs |
| `manifest` | Print one checksum line per verified record, to keep elsewhere |
| `attempts` | List runs that have started and are not yet finalized |
| `recover` | Close attempts whose recording process stopped |
| `settings` | Show or change this project's settings |
| `logs` | Read verified original log bytes or inspect storage metadata |
| `compress` | Compress eligible finalized captured logs losslessly |
| `decompress` | Restore finalized compressed logs to their original bytes |
| `mcp` | Serve the ledger to an AI agent over the Model Context Protocol |
| `ext` | Run a command that another installed package adds |
| `demo` | Run the complete workflow in a new retained directory |

Run `ocura-oss COMMAND --help` for command-specific help, and `ocura-oss --version` to print the installed version.

## Conventions

### Project root

`--root PATH` identifies the directory that contains `.ocura-oss/`. Relative paths and `~` are resolved before use. The command does not change the parent process working directory.

`init` and `demo` create state. All other commands require initialized state. Without it they exit with status 2 and name `ocura-oss init`. When a directory above the root already holds state, the message names that directory, so that a command run from a subdirectory is not answered by creating a second ledger.

### Identifiers

Every record has an identifier made of its kind and 32 hexadecimal characters, such as `branch-point-447ca3002f0b4d7c9a1e5b6c7d8e9f01`. Output, JSON results, and records always carry the full identifier.

`branch --from`, `compare --from`, `run --from`, `run --pathway`, `logs ID`, `compress --run`, and `decompress --run` also accept a prefix: at least four of the identifier's leading hexadecimal characters, with or without the kind word, such as `447c` or `branch-point-447ca3`. A prefix must match exactly one stored record of that kind. One that matches several is rejected with the matching identifiers listed, and one that matches none is rejected, both with exit status 2 and before anything is written or run.

Prefixes are for typing by hand. A script or agent already holds the full identifier and should pass it, because a prefix that is unique today can match a second record later.

### Declared parameters

`--param KEY=VALUE` records a string label. The option is repeatable. Keys must begin with a letter or underscore and may then contain letters, digits, underscores, periods, or hyphens. Keys and values must not be empty. A key may appear only once in one invocation.

A run records its pathway's effective parameters together with its own declarations. A run on a branch therefore carries the branch's parameters without repeating them; a `--param` on the run replaces the pathway's value for the same key in that run's record and adds any other key. A pathway's parameters are fixed when it is created.

With `run --from`, `--param` instead supplies overrides for the new child pathway,
which the run then inherits. The child inherits the source pathway's parameters;
labels declared only on the source run are not inherited.

Declared parameters do not configure the child process. Pass process arguments after `--` in `run`. To declare a value once and also pass it, use `run --substitute` and write `{KEY}` in the command, quoted in PowerShell.

### JSON output

Every command accepts `--json`. JSON mode writes one result document to standard output, with Unicode escaped so it also works on legacy Windows encodings. Diagnostic messages go to standard error.

A command that prints a `note:` line on standard error, as `run`, `branch`, `recover`, and `verify` do in a [ledger written by 0.8](state-and-verification.md#ledgers-written-by-08), also returns those messages in a `notices` array in its result document. The key is absent when there are none.

`run --json` retains child stdout and stderr in their logs without streaming them. A recorded command failure, interruption, or launch failure still returns a JSON result with its existing nonzero exit status. Invalid input or a state error returns no result document.

### Structured errors

Pass `--json-errors` before the command or among its options to opt into structured
failures. This flag also enables normal JSON results, so it replaces `--json` for
callers adopting this contract. `logs` still prints log bytes; add `--json` there
for metadata. Existing `--json` output and error behavior are
unchanged. A failed workload that was successfully recorded still returns its
normal run result and nonzero exit status; it is not a recorder error.

An operation error is one JSON document with this shape:

```json
{"error":{"code":"state_not_found","message":"no initialized state","execution":"not_started","ids":{},"recovery":"initialize_state"}}
```

The example message is illustrative. Branch on `code` and `execution`, not message
wording. `ids` carries identifiers known when the error occurs and may be empty.
It does not guarantee that every referenced record was finalized.

| `execution` | Meaning for the requested workload |
| --- | --- |
| `not_started` | The workload was not launched |
| `recorded` | A terminal execution record exists; inspect it |
| `unknown` | Work may have started; reconcile attempts and runs before deciding whether to retry |
| `not_applicable` | The operation did not request workload execution |

These states do not describe whether ledger files changed. A lost caller response
or timeout has no error envelope and leaves execution uncertain. No state is a
promise of idempotency or authorization to repeat a command.

| `code` | Default `recovery` hint |
| --- | --- |
| `invalid_input` | `correct_input` |
| `state_not_found` | `initialize_state` |
| `record_not_found`, `ambiguous_id` | `select_record` |
| `unsupported_schema` | `use_supported_reader` |
| `integrity_error`, `invalid_state` | `verify_state` |
| `permission_denied` | `check_permissions` |
| `io_error` | `check_storage` |

`unknown` execution takes precedence and returns `inspect_attempts_and_runs`;
`recorded` returns `inspect_recorded_run`. Recovery hints are actions for the
caller to consider, not automatic operations. Inspect an unexpected root before
initializing it. Recovery closes abandoned evidence without rerunning a workload.
See the [fresh caller workflow](automation.md#revisiting-an-experiment).

### Summary data

The `run` summary leaves out command tokens, output and [observed values](state-and-verification.md#observed-values). Child output streams to the terminal by default. Use `--quiet` or `--json` to suppress streaming. The `show` command and branch comparisons can reveal saved values.

Text reports escape control characters in reasons, labels and notes to keep each
entry on one line. JSON retains the original text when decoded. Streamed command
output and raw logs can contain terminal control sequences. Only display output
from workloads you trust.

`logs ID` explicitly reads log contents as verified original bytes. Its `--info`
and `--json` modes emit metadata only.

Ordinary runs save arguments and output. Keep secrets out of arguments, labels, reasons, notes and output. When you only need the outcome and timing, use `run --minimal`. See [keeping sensitive values out of records](state-and-verification.md#keeping-sensitive-values-out-of-records).

## `init`

Create one ledger and one default pathway.

```text
ocura-oss init [--root PATH] [--name NAME] [--json]
```

#### Options

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `--root PATH` | path | current directory | Project root in which `.ocura-oss/` is created |
| `--name NAME` | string | `ocura-oss` | Nonblank name stored in the ledger record |
| `--json` | flag | false | Emit project paths and identifiers as JSON |

#### Behavior

`init` creates `.ocura-oss/`, one ledger record, and one unbranched default pathway. Initialization fails if `.ocura-oss/` already exists, including when the directory contains incomplete state.

The text response identifies the ledger, default pathway, and state directory.

#### JSON output

| Field | Type | Description |
| --- | --- | --- |
| `root` | string | Resolved project root |
| `state_dir` | string | Resolved `.ocura-oss` directory |
| `ledger_id` | string | Persisted ledger identifier |
| `default_pathway_id` | string | Persisted default pathway identifier |

#### Exit status

| Status | Meaning |
| --- | --- |
| 0 | State was initialized |
| 2 | Input was invalid, state already existed, or a filesystem operation failed |

#### Example

```console
ocura-oss init --root ./experiment --name "batch study"
```

## `run`

Run one trusted local command and record terminal evidence.

```text
ocura-oss run [--root PATH] [--pathway ID | --from BRANCH_POINT_ID --reason TEXT]
              [--param KEY=VALUE] [--quiet] [--json] [--json-errors]
              [--minimal] [--no-capture] [--mask-arg POSITION] [--substitute]
              [--observe | --no-observe] [--observe-sha256 DIGEST]
              [--compress | --no-compress] [--compress-min-bytes N]
              [--context] [--context-file PATH] -- COMMAND...
```

The `--` separator is required. Ocura OSS options belong before it. Every token after it is passed to the child command as one argument token.

#### Arguments and options

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `--root PATH` | path | current directory | Project root containing initialized state |
| `--pathway ID` | pathway ID or unique prefix | ledger default when `--from` is absent | Existing pathway that receives the run; mutually exclusive with `--from` |
| `--from BRANCH_POINT_ID` | branch point ID or unique prefix | none | Create a child from this verified source and run there; requires `--reason` |
| `--reason TEXT` | string | none | Nonblank explanation stored on the new child pathway; requires `--from` |
| `--param KEY=VALUE` | string pair | none | Override or add a label for this run; with `--from`, set the new child pathway's labels instead; repeatable |
| `--quiet` | flag | false | Suppress terminal streaming without changing output retention |
| `--json` | flag | false | Emit one result as JSON and suppress terminal streaming without changing log retention |
| `--json-errors` | flag | false | Emit JSON results and structured errors with execution state and known IDs |
| `--no-capture` | flag | false | Retain no stdout or stderr. Mapped values can still be recorded |
| `--minimal` | flag | false | Mask all tokens and disable output logs and streaming on the unlabeled default pathway |
| `--observe` | flag | false | Require a matching section and record its values even when output capture is off |
| `--no-observe` | flag | default | Skip `ocura-oss.toml` entirely |
| `--observe-sha256 DIGEST` | hex | none | Require `--observe` and check the mapping file against a reviewed digest |
| `--compress`, `--no-compress` | flag | the project's [`compress` setting](#settings) | Store this run's captured logs as gzip after finalization when that saves at least 10%, or keep them raw |
| `--compress-min-bytes N` | nonnegative integer | `1048576` | Minimum original log size to compress; implies `--compress` |
| `--mask-arg POSITION` | integer | none | Record `<masked>` in place of the `COMMAND` token at this zero-based position; repeatable |
| `--substitute` | flag | false | Replace `{KEY}` in `COMMAND` tokens with that parameter's value |
| `--context` | flag | false | Record the platform and the git revision and dirty state at launch |
| `--context-file PATH` | path | none | Record the size and SHA-256 of this file at launch; repeatable |
| `COMMAND...` | argument tokens | required | Executable and arguments placed after `--` |

#### Create and run a variation

Use an explicit source branch point and reason to create a child pathway and
record its first command in one call:

```console
ocura-oss run --from branch-point-<id> --reason "increase batch" --param batch=4 --json-errors -- python train.py --batch 4
```

This verifies the source using the same checks as `branch`, creates the child,
and runs the command there. It returns the usual run result, with `pathway_id`
identifying the new child; there is no additional result type or JSON field.
`--from` and `--pathway` cannot be combined. A source and a nonblank reason must
be supplied together. Without either option, `run` still uses the default pathway.

The child's parameters inherit from the source pathway and apply this call's
`--param` overrides. Labels declared only on the source run are not copied. These
parameters persist on the new pathway and are recorded by its runs; ordinary `run --pathway`
parameters still affect only that individual run. Actual command inputs remain
explicit unless `--substitute` is used.

The run's input is checked before the child is created. A later storage or
execution failure can leave the child in place, including an empty child if no run
began. With `--json-errors`,
known `pathway_id` and `source_branch_point_id` are included in `error.ids`;
`error.execution` describes the workload, so `not_started` does not mean that no
pathway was created. Inspect the retained attempts and runs before continuing
explicitly with `run --pathway CHILD_ID`. Repeating `run --from` creates another
child; it never resumes or retries the previous operation automatically. See
[uncertain-execution recovery](automation.md#handle-uncertain-execution-without-duplicate-work).

The separate `branch` followed by `run --pathway` remains available when planning
a variation before executing it.

#### Execution

The command runs with `shell=False` in the project root and inherits the invoking process environment. The recorder skips `ocura-oss.toml` unless you request `--observe`.

A bare program name is looked up on `PATH`, so `python` is the active virtual environment's. `uvx ocura-oss` puts its own environment first there; name the Python you want by its path instead. On Windows, a name can also stand for a `.bat` or `.cmd` file, as `npm` does. Windows runs such a file through `cmd.exe`, which gives characters such as `&` and `%` in its arguments a meaning.

`--minimal` records identifiers, timing, status and one masked placeholder per token. It turns off output streaming and recording. It rejects labels, child branches, other pathways, substitution, context and observations. It cannot limit what the program does with its arguments or environment.

With `--observe`, review all [sources](state-and-verification.md#observed-values) first. A missing, empty or unmatched mapping stops the run before launch. Mapping requires [schema 4](state-and-verification.md#earlier-releases). The JSON result reports `observation_counts` with `recorded` and `unavailable`. Read `show RUN_ID --json` to access `run.observed`. A connected MCP client can retrieve those values.

For automation, pass `--observe --observe-sha256 DIGEST` with the SHA-256 of the exact mapping file you reviewed, stored separately. A byte change, even a change of line endings, stops the request before parsing the file. Computing the digest automatically from the current checkout on every run defeats this check. The digest covers the mapping file alone. It does not cover the values, scripts or referenced files.

By default, stdout and stderr are captured as separate files under `.ocura-oss/logs/` and streamed to the terminal. Any of `--quiet`, `--json`, `--json-errors` and `--minimal` suppresses streaming. For immediate output when Python buffers `print()`, run `python -u` or set `PYTHONUNBUFFERED=1`.

Captured logs stay raw unless `--compress` or `--compress-min-bytes N` is given, or
the project's [`compress` setting](#settings) is `on`; `--no-compress` keeps one
run's logs raw under that setting.
Then, after finalization, logs of at least 1 MiB (or `N`) are considered once for
lossless gzip compression. Each must save at least 10%; small and incompressible
logs remain raw. No older runs are scanned. Compression errors emit storage
warnings on stderr without changing the command's recorded outcome. See
[log compression](autocompression.md) for costs and compatibility.

`--no-capture` skips the logs. Output still streams to the terminal unless you also suppress streaming.

`--mask-arg POSITION` counts `COMMAND` tokens from zero, so position 0 is the executable. The command receives the real token; the attempt and run records store `<masked>` there and list the position. Masking does not alter output, so a command that prints the value still writes it to a captured log. A position outside `COMMAND` is rejected before anything runs.

With `--substitute`, each `{KEY}` in a `COMMAND` token is replaced by that parameter's value before the command launches. A value comes from this run's `--param` declarations first and then from the pathway's effective parameters, so a run on a branch can use the branch's values without restating them. These are the same labels the run records, and the recorded command is the substituted one. Write `{{` or `}}` for a literal brace. A placeholder with no value, or an unbalanced brace, is rejected before anything runs. Without `--substitute`, braces are passed through untouched. Quote a placeholder, as in `"{batch}"`, when the shell is PowerShell: it reads bare braces as a script block and does not pass them to the command.

`--context` and `--context-file` add an optional `context` object to the record; see [optional launch context](state-and-verification.md#optional-launch-context). Neither runs or reads anything unless it is present.

One run produces:

- one run record containing timing, outcome, the pathway's and the run's declared parameters, command arguments, and log metadata
- one stdout log and one stderr log, unless `--no-capture` or `--minimal` is present
- one branchable terminal branch point

The attempt is journaled under `.ocura-oss/attempts/` before the command launches, and that entry is removed once the run record and branch point are written. If a log cannot be written in full, as on a full disk, the command still runs to its end, but `run` exits with status 2 and leaves the attempt for [`recover`](#recover). With `--quiet` or `--json` the command writes its logs itself, and gets such an error itself.

A passing command records `passed`. A nonzero return code records `failed`. A launch error records `launch_failed`. The first Ctrl+C stops the command and records `interrupted`, retaining any captured output. A request to stop the `run` process does the same (`SIGTERM` or `SIGHUP` on Linux and macOS, Ctrl+Break on Windows). A second Ctrl+C or a killed `run` process leaves the attempt unfinished until [`recover`](#recover) closes it as `abandoned`. The operating system ends the command on Windows and Linux. On macOS the command keeps running. See [when the recorder stops](state-and-verification.md#when-the-recorder-stops).

#### Text output

Ocura OSS writes its own lines to stderr. Stdout holds only what the command
printed, so a recorded command still works in a pipe, as in
`ocura-oss run -- python list.py | head`. A reader that stops early, as `head` does,
stops neither the command nor the recording. A slow one, such as a pager, can hold up the
command, as in any pipe, but its logs stay complete. In PowerShell, except version 7 on
Windows, `Select-Object -First` ends the program itself, which leaves the attempt to
[`recover`](#recover). If showing the output fails, as on a full disk, `run` says so and
exits with status 2, with the run and its logs recorded. After a failure of the command,
the lines end like this:

```text
run: failed 0.413377s  exit 1  run-2bbd802c3adc40668bfddb89b5dd84e2
branch point: branch-point-9d41c07e5b8a4f3c86e2ab170f5d3c64
read: ocura-oss logs run-2bbd802c3adc40668bfddb89b5dd84e2 --stream stderr
```

The last line names the stream to read, and repeats `--root` if you used it. The stream
is stderr when the command failed and wrote to it, or wrote nowhere else. The line is
`output: none` when nothing was printed, `output: not captured` without logs, and
`launch error: CATEGORY` when the command did not start. With `--observe`, another line
counts the values that were recorded and those that were unavailable. Use `show RUN_ID`
to inspect them privately, and for the pathway and each log's current file.

The run record keeps a log's logical path, which never changes; compressed physical
storage appends `.gz`. Use `logs ID` to read either representation or
`logs ID --info` to find its current backing path.

Windows PowerShell 5.1 turns each stderr line into an error record under `2>&1`, for
any program. In a script there, use `--json` instead.

#### JSON output

| Field | Type | Description |
| --- | --- | --- |
| `run_id` | string | Recorded command attempt |
| `branch_point_id` | string | Terminal evidence for branching |
| `pathway_id` | string | Pathway containing the run |
| `outcome` | string | `passed`, `failed`, `interrupted`, or `launch_failed` |
| `duration_seconds` | number | Recorded elapsed command time |
| `return_code` | integer or null | Child exit status when available |
| `launch_error_category` | string or null | Error category or `interrupted` |
| `output_capture` | string | `full`, or `none` with `--no-capture` or `--minimal` |
| `observation_counts` | object, optional | With `--observe`, counts of `recorded` and `unavailable` readings |
| `stdout_log` | string or null | Project-relative recorded stdout log path; null without capture. A compressed log is not at this path, so open files through `log_files` |
| `stderr_log` | string or null | Project-relative recorded stderr log path; null without capture. A compressed log is not at this path, so open files through `log_files` |
| `log_files` | object | Each captured stream's current file: the recorded path, plus `.gz` when stored as gzip; empty without capture or when lookup fails |
| `storage_warnings` | array of strings, optional | Post-finalization compression errors or stop requests, or log-file lookup errors, present only when nonempty; also printed on stderr |

If log-file lookup fails, `run --json` preserves the recorded result, IDs, and exit
status, returns empty `log_files`, and reports a storage warning. The recorded
logical paths remain in the result.

Use returned IDs to continue the [automated workflow](automation.md). The [training example](https://github.com/Protention/ocura-oss/blob/examples/0.11/examples/autoregressive/README.md) provides an executable client on the separate `examples/0.11` branch.

#### Exit status

| Status | Meaning |
| --- | --- |
| 0 | The child command returned 0 and `passed` evidence was recorded |
| 1 | The child returned nonzero or the attempt was interrupted; evidence was recorded |
| 2 | Input or state was invalid, or evidence could not be persisted |
| 3 | The child process could not be launched; `launch_failed` evidence was recorded |

#### Examples

```console
ocura-oss run -- python script.py --epochs 4
```

```console
ocura-oss run --pathway pathway-<id> --quiet -- python script.py --batch 4
```

Declare a value once and pass it to the command:

```console
ocura-oss run --param batch=4 --substitute -- python train.py --batch "{batch}"
```

Record the revision, the platform, and the digest of a lock file with the run:

```console
ocura-oss run --context --context-file requirements.lock -- python train.py
```

Keep the result without retaining command text or output on the default pathway.

```console
ocura-oss run --minimal -- python check.py
```

Keep the rest of the command, mask the value after `--sample` at position 3 and skip both logs and streaming.

```console
ocura-oss run --mask-arg 3 --no-capture --quiet -- python check.py --sample trial-a
```

## Stable archives

`--archive` is available on `pathways`, `branch-points`, `runs`, `show`,
`compare`, `verify`, `manifest`, `attempts`, and `logs`. It reads without creating
ledger lock files and refuses every change. Stop all writers and finalize or recover
unfinished attempts before making the archive. The mode rejects archives containing
attempt records, saying how to list and recover them, and assumes the storage
remains unchanged while reading; it does not coordinate with active writers.

Normal mode takes a lock for each log it reads. When the storage is write-protected
or refuses file locks, it reads without one, as 0.6.0 did; every byte is still
verified, so a concurrent change makes the read fail rather than return wrong data.
`compress` and `decompress` still require the lock, so do not run them against such
storage from another machine. Unlike archive mode, this also reads ledgers with
unfinished attempts and lists them.

Content snapshots may need writable OS temporary storage outside the archive.
Archive mode does not introduce an export format or snapshot an active ledger.

## `logs`

Read one finalized run record's verified original log bytes or inspect its metadata.

```text
ocura-oss logs ID [--stream stdout|stderr] [--offset N] [--length N]
                [--tail N] [--search TEXT]
                [--info] [--json] [--archive] [--root PATH]
```

| Name | Default | Description |
| --- | --- | --- |
| `ID` | required | Full run record ID or unique prefix |
| `--stream` | `stdout` | Select `stdout` or `stderr` |
| `--info` | false | Emit verified metadata instead of contents |
| `--json` | false | Emit metadata as JSON; implies `--info` |
| `--root PATH` | current directory | Project root containing initialized state |

`--offset` starts at an original-byte position (default 0); `--length` returns at
most that many bytes (default the remaining stream). Values must be nonnegative,
and an offset beyond the recorded size is rejected. An offset at EOF or a zero
length returns empty output after verification. Ranges cannot be combined with
metadata modes. Verification still checks the complete selected stream, including
bytes outside the range, before releasing any output.

Only the returned window is retained. Windows of at most 1 MiB stay in memory;
larger windows use OS temporary storage, removed on close. RAM stays bounded for
large content reads, with one decoding pass. A short range still scans the entire
original stream for SHA-256 verification. A complete read of a large log needs free
temporary space about that size; set `TMPDIR` to choose where, or read a range.

`--tail N` prints only the last `N` lines. `--search TEXT` prints only the lines
containing `TEXT`, each after its line number and a colon; the match is exact and
case-sensitive. Together they print the last `N` matching lines. Both verify and read
the complete stream first, and neither combines with a byte range.

```console
$ ocura-oss logs run-<id> --stream stderr --search Error --tail 1
212:ValueError: batch must be positive
```

The default writes the exact original bytes, with no summary or added newline,
only after the byte count and SHA-256 verify. Gzip storage is decoded
transparently. A missing log, damaged evidence, or a run recorded without
capture returns status 2 without printing log contents. Success returns 0, as does
a reader that closes the pipe early, as `head` does; the output simply stops there.

Metadata fields in both `--info` and `--json` are `run_id`, `stream`, `outcome`,
`started_at`, `encoding` (`raw` or `gzip`), `original_bytes`, `stored_bytes`,
`sha256`, `fingerprint`, and `path`. The path is the project-relative physical
backing path. The fingerprint identifies the stream, short run record ID, and a prefix
of the original digest; it is a readable reference, not a summary of the log.
Neither metadata mode includes commands or log contents.

```console
ocura-oss logs run-<id> --stream stderr
ocura-oss logs run-<id> --info
```

## `compress` and `decompress`

Change finalized captured logs' physical storage while retaining original bytes,
recorded sizes and digests, JSON records, and retained manifests.

```text
ocura-oss compress [--run ID] [--min-bytes N] [--dry-run] [--json] [--root PATH]
ocura-oss decompress [--run ID] [--dry-run] [--json] [--root PATH]
```

| Option | Default | Description |
| --- | --- | --- |
| `--run ID` | all finalized run records | One full run record ID or unique prefix |
| `--min-bytes N` | `1048576` | `compress` only: minimum original size, as a nonnegative integer; require at least 10% savings as well |
| `--dry-run` | false | Verify and preview prospective changes without replacing files |
| `--json` | false | Emit `{"dry_run": false, "changes": [...]}` instead of text |
| `--root PATH` | current directory | Project root containing initialized state |

Each change entry contains `run_id`, `stream`, `action`, `original_bytes`,
`stored_bytes`, and project-relative physical `path`. Actions are `compressed`,
`would-compress`, `restored`, `would-restore`, `unchanged`, `small`, or
`no-savings`. Active attempts and run records
without captured output are not converted. Both commands return 0 on success and
2 for invalid input, unverifiable evidence, or a failed storage operation. A pass
can finish earlier conversions before a later log fails; it is not a transaction
over the whole ledger.

Use `--dry-run` to inspect older logs before an explicit pass. Conversion needs
temporary disk headroom. See [log compression](autocompression.md).

## `runs` and `show`

```text
ocura-oss runs [--pathway ID] [--outcome OUTCOME] [--tag TAG] [--observed KEY=VALUE]... [--after ID]
               [--oldest-first] [--limit N | --all] [--command] [--json] [--root PATH]
ocura-oss show ID [--command] [--json] [--root PATH]
```

`runs` lists finalized runs, newest first, by terminal record timestamp, then ID, including
earlier failed attempts on a pathway. Each entry carries the run record ID and the `branch_point_id`
to pass to `branch --from`. `--limit` defaults to 100 and accepts 1 through 1000;
`--all` returns every match instead. `--pathway` selects one pathway; `--outcome`
accepts the recorded outcomes listed under `run`. `--tag` selects the runs carrying
one [tag](#note-and-tag). `--after` resumes strictly after
a branch point, normally the previous page's `next_after`. `--oldest-first` reverses
the order, so that `--after` gives the runs that finished since. `--command` adds the
command each run recorded, which is left out otherwise. It ends the run's line, so
`ocura-oss runs --all --command | grep train.py` finds the runs of one script.

`--observed` keeps the runs whose [observed values](state-and-verification.md#observed-values)
match. Repeat it to require several:

| Filter | Keeps |
| --- | --- |
| `lr=1e-5..3e-4` | A number in the range. An end counts as a single value does, so a `float32` that reports `0.0003000000142492354` is inside. `lr=..3e-4` and `lr=1e-5..` leave one end open |
| `lr=3e-4~5%` | A number within 5% of 3e-4 |
| `dropout=0.1` | The same number to six significant digits, so a `float32` that reports `0.10000000149011612` matches |
| `batch=32,64` | Any of these. Whole numbers match exactly, so `batch=32` does not match 33, but does match `32.0` |
| `fast=true` | Text that is not a number, exactly as recorded |

A value is compared as a number whenever its text is one, whatever its type.
Leading zeros in `0012` keep it as text. Every requested value must be known
and match. Two counts explain missing evidence across the full query, repeated
on each page. Both exclude unfinished runs, known mismatches and runs excluded by other filters.

- `unmapped` counts runs with no mapping for at least one requested key. These
  may include older runs and runs recorded with `--no-observe`.
- `unobserved` counts runs with all requested mappings but at least one missing
  reading, such as a mapped option that the command omitted.

**Check what a match means.** A search for `batch=8` can find one run where
the parser returned 8 and another where the program set a variable to 8.
Likewise, `feature=false` can match both a TOML boolean and the string
`"false"`. The text listing flags these differences. JSON adds the following
lists only when they have entries.

- `mixed_sources` names filtered keys with different recorded mappings.
- `mixed_types` names filtered keys with different recorded types, including
  a mix of typed values and values with no type recorded.

These lists cover **only the runs on this page**. Use `--all` without
`--after` to check across all returned matches. Two pages can each have
consistent readings but differ from one another. Inspect the records privately
with `show ID --json` and keep distinct keys such as `requested_batch` and
`applied_batch` when the readings serve different purposes.

JSON contains `runs` (the run summaries used by `compare`, plus `branch_point_id`,
the run's `tags` and, with `--command`, its `command`),
`next_after` (the last returned branch point ID when more matches exist, otherwise
null), `unfinished_attempts`, `newer_runs`, `unobserved`, `unmapped`, and
`verification: {"scope": "records", "logs_checked": 0}`. `newer_runs` counts runs
left out of the page because they [need a later version](state-and-verification.md#records-from-a-later-version)
to read; the text view prints `runs not listed: N` when it is not zero.
Each returned run's records and lineage are checked. Log contents are not read.

A page goes through the ledger's [index](state-and-verification.md#the-index) and
opens only the records it returns plus any whose files are new or changed. With the
index off or unavailable, each page scans the branch point records once, and every
one must validate, even when filters exclude it. `verify` still checks every record.

A walk through the pages lists every run that had finished when it began. To see one
that finishes later, start again from the first page. `unfinished_attempts` counts the
runs still unfinished when a page was read, and `attempts` lists them.

To follow a ledger as it grows, use `--oldest-first` and resume after the last run you
saw. Such a page reads the clock and counts unfinished attempts before it scans, and
lists only runs that finished before then; a run stamped with that same clock
reading waits for a later page. A run still unfinished at that moment can finish
behind the page's cursor, where `--after` will not return it. A walk in which
every page reports `unfinished_attempts: 0` lists every run that finished before
its last page. Otherwise, list again once they finish or `recover` closes them.
This relies on the system clock not stepping backward.

`show` selects one run record, validates its record and lineage, and returns `run`,
`pathway`, `branch_point`, `children`, `note`, `log_files`, and
`verification: {"scope": "record_and_lineage", "logs_checked": 0}`. `note` is the run's
[editable note](#note-and-tag), or null when it has none; it is outside that
verification scope. The run record includes
declared parameters, timing, outcome, and recorded log paths, sizes, and digests.
`log_files` gives each captured stream's current file, as for `run`. If that
lookup fails, `log_files` is empty and `storage_warnings` reports why; the view
still succeeds, because the run record itself is valid.
The pathway includes the reason and source relationship. `branch_point` is the run's
terminal branch point, or null while the run is unfinished, and `children` lists the
pathways branched from it, oldest first. Finding them scans the pathway records, and
the branch point records unless the ledger has an
[index](state-and-verification.md#the-index). Command arguments and masking positions are omitted unless
`--command` is supplied. No log contents are read.

Both commands accept unique ID prefixes in their ID options. Agents should retain
and reuse the full returned IDs. A successful view returns 0, and invalid input
or records return 2 without a partial JSON result.

## `note` and `tag`

Keep editable commentary beside a finished run.

```text
ocura-oss note ID [TEXT | --clear] [--json] [--root PATH]
ocura-oss tag ID TAG... [--remove] [--json] [--root PATH]
```

```text
ocura-oss note run-7ce6 "diverged at step 400, lr too high"
ocura-oss tag run-7ce6 diverged baseline
ocura-oss tag run-7ce6 baseline --remove
ocura-oss runs --tag diverged
```

`note ID TEXT` replaces the run's note text, `note ID --clear` removes it, and
`note ID` prints the note and tags. `tag` adds each `TAG`, or removes it with
`--remove`. A tag is made of letters, digits, `_`, `.`, and `-`, and does not start
with `.` or `-`. Both commands print the resulting note; with `--json` they return
`run_id` and `note`, an object with `run_id`, `updated_at`, `text`, and `tags`, or null
when the run has no text and no tags left.

A note is commentary, not evidence. The run's record is never changed by it, and
`run --param` and `--reason` remain the place for facts that must not change. A
note keeps no earlier text, anyone able to write the project can change it, and a
[manifest](#manifest) does not list it. `verify` still reports a note file that is
damaged. See [notes](state-and-verification.md#notes).

Both commands accept a unique ID prefix. They return 0, or 2 for an unknown run or
an invalid tag.

## `pathways`

List structurally valid pathway records in creation order, oldest first.

```text
ocura-oss pathways [--root PATH] [--json]
```

#### Options

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `--root PATH` | path | current directory | Project root containing initialized state |
| `--json` | flag | false | Emit one machine-readable JSON document |

#### Output

Each entry contains:

| Field | Type | Description |
| --- | --- | --- |
| `id` | string | Pathway identifier |
| `parent_pathway_id` | string or null | Parent pathway for a branch |
| `source_branch_point_id` | string or null | Branch point from which the branch was created |
| `created_at` | string | UTC ISO 8601 timestamp |
| `reason` | string | Branch reason; `default pathway` for the default pathway |
| `parameters` | object | Effective declared pathway parameters |
| `has_terminal_evidence` | boolean | Whether any run on the pathway has a matching terminal point |

JSON mode returns `{"pathways": [...]}`.

The listing is fail-closed. A malformed or misnamed record causes exit status 2 instead of producing a partial list. This command does not verify pathway relationships or logs; use `verify` for complete state verification.

#### Exit status

| Status | Meaning |
| --- | --- |
| 0 | The validated list was emitted |
| 2 | State was missing, malformed, inconsistent, or unreadable |

## `branch-points`

List structurally valid terminal branch point records in reverse creation order, newest first.

```text
ocura-oss branch-points [--root PATH] [--json]
```

#### Options

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `--root PATH` | path | current directory | Project root containing initialized state |
| `--json` | flag | false | Emit one machine-readable JSON document |

#### Output

Each entry contains:

| Field | Type | Description |
| --- | --- | --- |
| `id` | string | Branch point identifier |
| `pathway_id` | string | Pathway that owns the source run record |
| `run_id` | string | Recorded command attempt |
| `outcome` | string | `passed`, `failed`, `launch_failed`, `interrupted`, or `abandoned` |
| `created_at` | string | UTC ISO 8601 timestamp |
| `branchable` | boolean | Whether the branch point can serve as a branch source |

JSON mode returns `{"branch_points": [...]}`. Command arguments and log contents are not included.

The listing is fail-closed. A malformed or misnamed record causes exit status 2. This command does not verify run record relationships or logs; use `verify` for complete state verification.

#### Exit status

| Status | Meaning |
| --- | --- |
| 0 | The validated list was emitted |
| 2 | State was missing, malformed, inconsistent, or unreadable |

## `branch`

Create a metadata-only child pathway from verified terminal evidence.

```text
ocura-oss branch --from BRANCH_POINT_ID --reason TEXT [--param KEY=VALUE] [--root PATH] [--json]
```

#### Arguments and options

| Name | Type | Default | Description |
| --- | --- | --- | --- |
| `--from BRANCH_POINT_ID` | branch point ID or unique prefix | required | Terminal branchable source branch point |
| `--reason TEXT` | string | required | Nonblank explanation recorded on the child pathway |
| `--param KEY=VALUE` | string pair | none | Override applied to the parent's effective parameters; repeatable |
| `--root PATH` | path | current directory | Project root containing the source |
| `--json` | flag | false | Emit the child pathway summary as JSON |

#### Verification and state effects

Before writing, `branch` validates the branch point, its run record, its pathway, their relationships, and the logs the run recorded. Missing, checksum-mismatched, nonterminal, nonbranchable, or otherwise unverifiable sources are rejected.

The child inherits the parent's effective parameters and applies the supplied overrides. The operation records the parent pathway, source branch point, reason, creation time, and effective parameters.

It does not copy a workspace, process, memory image, checkpoint, artifact, source run record, or external state. It does not run a command. Use `run --pathway CHILD_ID` to attach later evidence; that run records the child's effective parameters.

To create the child and immediately run its first command, use
[`run --from BRANCH_POINT_ID --reason TEXT`](#create-and-run-a-variation).

#### JSON output

JSON mode returns the fields documented for a pathway listing. `has_terminal_evidence` is `false` for the new child.

#### Exit status

| Status | Meaning |
| --- | --- |
| 0 | The child pathway was created |
| 2 | Input, source records, source logs, or state were invalid |

#### Example

```console
ocura-oss branch --from branch-point-<id> --reason "increase batch" --param batch=4
```

## `compare`

Choose two finished runs by ID, or review the branches from a source. Both forms
verify captured logs before reporting a result. Neither executes the commands.

```text
ocura-oss compare RUN_A RUN_B [--root PATH] [--command] [--json]
ocura-oss compare [--from BRANCH_POINT_ID] [--root PATH] [--command] [--json]
```

#### Two specific runs

Use `ocura-oss runs` to find the IDs. Supply exactly two different run IDs or
unique prefixes, in the order you want. These may be independent attempts,
earlier retries, or runs on different branches. Combining run IDs with `--from`
is an error. The command checks both records and their lineage, looks up their
terminal branch points, and verifies the two runs' captured logs. As with
`show`, the [index](state-and-verification.md#the-index) can locate branch
points. The records themselves are always read. A missing or duplicate lookup
triggers a scan. An unreadable or damaged branch point can block it. Use
`--archive` for a stable read-only copy and `verify` for a whole-ledger check.

With two IDs the JSON document has these fields. There is no branch selection
or `state` field.

| Field | Meaning |
| --- | --- |
| `left`, `right` | Run summaries in the requested order, each with the full ID, pathway ID, outcome, start time, duration and return code |
| `relationship` | `same_pathway`, `right_from_left`, `left_from_right`, or `no_direct_branch`. A direct branch must name the other run's exact terminal point |
| `parameters` | Lists of label names grouped by `changed`, `unchanged`, `left_only` and `right_only` |
| `command` | `masked` and `changed`. When either side masked an argument, `changed` is null and tokens are withheld even with `--command`. Otherwise that flag adds `changes` with `left` and `right` token arrays |
| `observed` | Lists of names grouped by `changed`, `unchanged`, `unknown`, `remapped`, `left_mismatch` and `right_mismatch`. A mismatch means a label disagrees with that run's observation. Null when neither run has a mapping |
| `context` | `left_recorded`, `right_recorded`, `both_dirty` and two lists of fact names. When both runs recorded context, `changed` names differing facts present on both sides and `unknown` names facts present on only one side. A file is named by its path, as in `file:data.csv` |
| `output` | Verified stream comparisons as described below |

A key in both `unchanged` and `remapped` has the same recorded value from
different sources. The text view says `batch (same value, different source)`
for a key named `batch`. Check both lists before treating readings as equivalent.

This view leaves out label and observation values, branch reasons, notes and log
contents. Names, file paths and IDs are still visible. Use `show RUN_ID --json`
for values and `logs RUN_ID --stream stderr --tail 10` for a verified excerpt.

#### Captured output

Both forms compare the original bytes of `stdout` and `stderr`, including when
one copy is compressed. Each stream has `before_bytes`, `after_bytes`, and
`changed`. The first two are sizes in argument order, or source then child for
a branch. A missing capture gives a null size and a null `changed` even when
both runs opted out. A captured empty stream has size zero. Two captured
streams match when both byte counts and SHA-256 digests agree. A missing or
damaged log that should exist is an error. A difference tells you the bytes
changed. Read the logs to decide what that means for your workload.

#### Options

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `--from BRANCH_POINT_ID` | branch point ID or unique prefix | newest branched source, or newest terminal source when no branches exist | Explicit source for targeted verification |
| `--root PATH` | path | current directory | Project root containing initialized state |
| `--command` | flag | false | Also show the command arguments that differ |
| `--json` | flag | false | Emit a structured comparison document |

#### Branch selection

With `--from`, comparison verifies the selected source and the child evidence used in the result.

Without `--from`, the complete state must pass verification before Ocura OSS selects the newest branch point referenced by a child pathway. A state with no child pathways selects its newest terminal branch point and reports `no_branch`. A malformed record, broken reference, unverified log, orphaned log file, unexpected log directory, run record without a branch point, or abandoned attempt anywhere in state blocks automatic selection. Attempts that another process is still recording do not.

#### Comparison state

| State | Meaning |
| --- | --- |
| `ready` | Every child pathway has terminal evidence |
| `partial` | At least one child pathway lacks terminal evidence |
| `no_branch` | No child pathway was created from the source branch point |

For a child with multiple run records, comparison uses the newest run record by start time and identifier. It reports pathway parameter differences and, when child evidence exists, run-level declared parameter differences. The pathway delta compares the two pathways' effective parameters. The run delta compares the labels the source run and the child run recorded, which include each run's own declarations.

Parameter deltas contain inherited, added, and changed values. When a label is
present only on the source, `source_only` lists its name and value. A label
declared on just the source run need never have been inherited by the branch.

#### Command and context

Labels are declarations, so comparison also reports what the runs recorded:

- `command` says whether the two recorded commands differ. Arguments are shown only with `--command`, as a list of changed, added, and removed tokens. Masked tokens stay masked and cannot be compared, which the output states.
- `not in the command` lists each label the child run added or changed whose value is not a whole word or number in its command: `4` is not in `--scale=-4` or `1e-4`. It is a hint, not a check that a label was applied: a program may read the value from a file or the environment, and a value that is present may belong to another option. Nothing is listed when the child run masked an argument.
- `observed` lists how the [observed values](state-and-verification.md#observed-values) differ. A value that either run did not observe is `unknown`, never unchanged, and so is the same text where only one run has its type. Values are the same when their text and type are, so the string `"false"` and the boolean `false` in a file differ, and the types are shown. `label differs` lists each of the child run's labels that contradicts what was observed. A label is text, so `3e-4` agrees with the number `0.0003`, but only with a string of the same text. Such a label is not searched for in the command.
- `context` lists the differences in [launch context](state-and-verification.md#optional-launch-context), or says which run recorded none. Two work trees with uncommitted changes are never reported as the same.

#### Branch JSON output

With no positional run IDs the top-level document contains these fields.

| Field | Type | Description |
| --- | --- | --- |
| `state` | string | `ready`, `partial`, or `no_branch` |
| `source_branch_point_id` | string | Selected source branch point |
| `source_pathway_id` | string | Pathway containing the source run |
| `source_run` | object | Reduced source run record summary |
| `children` | array | One comparison for each child pathway |

Each child contains its pathway ID, reason, source branch point, pathway parameter delta, source run, optional child run, optional run parameter delta, `command`, `context`, `observed`, `output`, and `missing_evidence` flag. `command`, `context`, `output`, and `observed` are null when the child has no run, and `observed` also when neither run had a mapping.

`command` contains `changed`, `masked` (at least one argument was recorded masked), and `absent_parameters`, the labels listed as `not in the command`. With `--command` it adds `changes`, a list of objects with `source` and `child` token arrays; an option before a changed value is included with it.

`context` contains `source_recorded`, `child_recorded`, `both_dirty`, and `changed`. `changed` maps keys such as `git.revision`, `git.dirty`, `platform.system`, and `file:requirements.lock` to `source` and `child` values, null where that run did not record the fact.

`observed` contains `changed`, `unchanged`, and `unknown` values by parameter name (`changed` adds `source_type` and `child_type` where they differ), `remapped` (names read from a different source in each run), and `contradicted`, which maps a name to the child run's `label` and its `observed` value.

A run summary contains `id`, `pathway_id`, `outcome`, `started_at`, `duration_seconds`, and `return_code`. `duration_seconds` is null for an `abandoned` run, and the text view prints `abandoned (duration unknown)`.

#### Exit status

| Status | Meaning |
| --- | --- |
| 0 | A comparison was emitted, including `partial` or `no_branch` |
| 2 | Selection, state, source evidence, or child evidence was invalid |

## `verify`

Recheck every state record and every log referenced by a recorded run.

```text
ocura-oss verify [--root PATH] [--json] [--against FILE]
```

#### Options

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `--root PATH` | path | current directory | Project root containing initialized state |
| `--json` | flag | false | Emit counts and the complete problem list as JSON |
| `--against FILE` | path | none | Manifest retained from an earlier `manifest`; every record it lists must still be present and unchanged |

#### Checks

Verification covers:

- record envelopes, kinds, schema versions, and canonical checksums
- payload identifiers and agreement between identifiers and filenames
- required fields and outcome invariants
- ledger, pathway, run record, and branch point references
- pathway lineage cycles and source-parent agreement
- that every run record has exactly one branch point
- referenced log containment, existence, byte count, and SHA-256 digest
- unreferenced files and unexpected directories under `.ocura-oss/logs/`
- unfinished attempts
- records that [need a later version](state-and-verification.md#records-from-a-later-version): their checksums are checked and they are listed, without counting as problems
- with `--against`, that every retained manifest entry is still present with the same checksum

`logs_checked` counts individual logs that passed verification. A valid run record normally contributes two logs, and none when it was recorded without capture.

Verification may run while other processes record runs under the same root. An attempt that a live process is still recording is listed under `attempts.running` and is not a problem; its logs are not checked until it is finalized. An abandoned attempt is a problem until [`recover`](#recover) closes it.

#### JSON output

| Field | Type | Description |
| --- | --- | --- |
| `ledger` | string | Ledger identifier |
| `status` | string | `ok` or `failed` |
| `digest` | string or null | SHA-256 of the manifest when the state is intact; null otherwise |
| `counts.pathways` | integer | Pathway records found |
| `counts.runs` | integer | Run records found |
| `counts.branch_points` | integer | Branch point records found |
| `counts.logs_checked` | integer | Referenced logs that passed verification |
| `attempts.running` | array | Identifiers of attempts a live process is still recording |
| `attempts.abandoned` | array | Identifiers of attempts whose recorder stopped; each is also a problem |
| `problems` | array | Objects containing `record` and `problem` strings |
| `newer_records` | array | Objects containing `record` and `needs` strings, one for each record that needs a later version |

The text view prints the digest on its own line when the state is intact, and one `newer record: FILE: NEEDS` line for each entry in `newer_records`.

Verification establishes consistency among local records and logs. It does not establish authorship or reproduce external execution conditions. Checksums kept inside the state cannot show that a record was rewritten together with its checksum; `--against` with a manifest kept elsewhere can.

#### Exit status

| Status | Meaning |
| --- | --- |
| 0 | No verification problems were found |
| 2 | State was missing, unreadable, malformed, inconsistent, or failed verification; or the `--against` file was unreadable, malformed, or listed no records |

## `manifest`

Verify the complete state, then print one checksum line for every record.

```text
ocura-oss manifest [--root PATH] [--json]
```

#### Options

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `--root PATH` | path | current directory | Project root containing initialized state |
| `--json` | flag | false | Emit the digest and entries as JSON |

#### Output

Each line is `KIND ID CHECKSUM`, where `KIND` is `ledger`, `pathway`, `run`, or `branch_point` and `CHECKSUM` is that record's stored SHA-256. Lines are sorted. JSON mode returns `{"digest": "...", "entries": [...]}`; the digest is the SHA-256 of the lines, each terminated by a newline.

Keep the output where this state's writers cannot change it and pass it to `verify --against` later. See [retained manifests](state-and-verification.md#retained-manifests) for what that detects and its limits.

A manifest is printed only for a state that verifies completely. Attempts still being recorded are not records yet and are not listed.

#### Exit status

| Status | Meaning |
| --- | --- |
| 0 | The state verified and the manifest was emitted |
| 2 | State was missing or failed verification; no manifest was emitted |

## `attempts`

List runs that have started and are not yet finalized, oldest first.

```text
ocura-oss attempts [--root PATH] [--json]
```

#### Options

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `--root PATH` | path | current directory | Project root containing initialized state |
| `--json` | flag | false | Emit one machine-readable JSON document |

#### Output

Each entry contains:

| Field | Type | Description |
| --- | --- | --- |
| `id` | string | Identifier of the run record the attempt becomes when finalized |
| `pathway_id` | string | Pathway the run was started on |
| `started_at` | string | UTC ISO 8601 timestamp |
| `state` | string | `running` while a live process is recording it; `abandoned` once that process has stopped |

JSON mode returns `{"attempts": [...]}`. Command arguments and log contents are not included. A finalized run is a run record and is not listed, so the list is empty when nothing is running and nothing was abandoned.

#### Exit status

| Status | Meaning |
| --- | --- |
| 0 | The validated list was emitted |
| 2 | State was missing, malformed, inconsistent, or unreadable |

## `recover`

Close every attempt whose recording process stopped before finalizing it.

```text
ocura-oss recover [--root PATH] [--json]
```

#### Options

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `--root PATH` | path | current directory | Project root containing initialized state |
| `--json` | flag | false | Emit the closed attempts as JSON |

#### Behavior

Each abandoned attempt is closed according to how far its recorder got:

| Action | When | Result |
| --- | --- | --- |
| `abandoned` | No outcome had been recorded | A run record with outcome `abandoned` and its terminal branch point |
| `completed` | The run record existed without its branch point | The missing branch point, with the run record's recorded outcome |
| `cleared` | The run record and branch point both existed | The leftover attempt entry is removed |

An `abandoned` run record has no finish time, duration, or return code; none is invented. Output captured before the recorder stopped is retained and measured, so it verifies afterward.

Running attempts are left alone, so `recover` is safe to call while other runs are in flight. Run it only after the abandoned command itself has stopped: a command that outlived its recorder can keep writing to logs that recovery has already measured.

#### JSON output

JSON mode returns `{"recovered": [...]}`. Each entry contains:

| Field | Type | Description |
| --- | --- | --- |
| `run_id` | string | Run record the attempt was closed as |
| `branch_point_id` | string | That run record's terminal branch point |
| `pathway_id` | string | Pathway containing the run record |
| `action` | string | `abandoned`, `completed`, or `cleared` |

The text view prints one line per closed attempt and a final `recovered: N` count.

#### Exit status

| Status | Meaning |
| --- | --- |
| 0 | Every abandoned attempt was closed, including when there were none |
| 2 | State was missing, or an attempt record or its evidence was malformed or unreadable |

## `settings`

Show this project's settings, or store new values.

```text
ocura-oss settings [KEY=VALUE ...] [--root PATH] [--json]
```

| Setting | Values | Default | Effect |
| --- | --- | --- | --- |
| `upgrade` | `off`, `overwrite` | `off` | `off` keeps a [ledger written by 0.8](state-and-verification.md#ledgers-written-by-08) in schema 3, which 0.8 also reads; storing `off` also stops the note about it. `overwrite` converts it in place on the next `run`, `branch`, or `recover` |
| `compress` | `off`, `on` | `off` | `on` stores each run's large captured logs as gzip, as [`run --compress`](#run) does. `run --no-compress` keeps one run's logs raw |
| `index` | `on`, `off` | `on` | `on` lets `runs` and `show` keep and use the [index](state-and-verification.md#the-index) of a large ledger. `off` makes them scan the records |

Without arguments the command prints each setting, its value, and whether the project stored it. Each `KEY=VALUE` is stored in `.ocura-oss/settings.json` first. A stored value takes precedence over the environment variables `OCURA_OSS_UPGRADE`, `OCURA_OSS_COMPRESS`, and `OCURA_OSS_INDEX`, which set `upgrade`, `compress`, and `index` for every project that has not stored one.

JSON mode returns `settings` (the value in effect for each setting) and `stored` (the values the project stored). An unknown setting or value returns exit status 2.

```console
$ ocura-oss settings upgrade=overwrite
upgrade: overwrite (project)
```

## `mcp`

Serve the ledger's read commands, `note`, and `tag` to an AI agent as Model Context
Protocol tools.

```text
ocura-oss mcp [--allow-run COMMAND]... [--archive] [--root PATH]
```

An MCP client starts this command and talks to it on stdin and stdout; it runs
until the client closes stdin. Most clients take an entry like this one:

```json
{"mcpServers": {"ocura-oss": {"command": "ocura-oss", "args": ["mcp", "--root", "/path/to/project"]}}}
```

Each tool runs the command of the same name and returns what it prints with `--json`.
The `runs` tool keeps the 0.10 order, oldest first, so a client can resume from its
saved cursor. Pass `"newest_first": true` on every call to use the CLI's default order.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `runs` | `pathway`, `outcome`, `tag`, `observed` (a list), `after`, `newest_first`, `limit`, `command` | The [`runs`](#runs-and-show) page |
| `show` | `run`, `command` | One run, as [`show`](#runs-and-show) |
| `logs` | `run`, `stream`, `tail`, `search` | Text from one verified log |
| `compare` | `runs` (array of two run IDs) or `from` (branch point), `command` | The [`compare`](#compare) result for that selection |
| `verify` | none | The [`verify`](#verify) report |
| `attempts` | none | Unfinished runs, as [`attempts`](#attempts) |
| `note` | `run`, `text` | The run's note after replacing its text, as [`note`](#note-and-tag) |
| `tag` | `run`, `tags`, `remove` | The run's note after the change, as [`tag`](#note-and-tag) |

`logs` returns the last `tail` lines (default 100). With `search` it returns the last
`tail` lines containing that text, each after its line number. It returns at most
64 KiB, keeping the end, and shows bytes that are not UTF-8 as replacement characters.
`note` with an empty `text` removes the text and keeps the tags.

A call that is refused, such as an unknown ID or a damaged record, returns the
[structured error](#structured-errors) with `isError` set. A `verify` that finds
problems returns its report without `isError`.

Of these tools, only `note` and `tag` change anything, and only a run's editable note;
a server started with `--archive` refuses them. The others are marked read-only for
clients that ask before a change. The server does not offer `branch`, `recover`, or
`settings`. It answers these requests one at a time, so a `verify` of a large ledger
delays the ones behind it. It speaks protocol revision 2026-07-28 and the `initialize`
handshake of 2025-11-25 and earlier.

### Let a client record runs

By default the server launches nothing. `--allow-run` names the start of a command
the client may launch, and may be repeated:

```json
{"mcpServers": {"ocura-oss": {"command": "ocura-oss", "args": ["mcp", "--root", "/path/to/project", "--allow-run", "python train.py"]}}}
```

The client can then run `python train.py --lr 3e-4`, but not `python other.py`. The words
must match exactly, and any arguments may follow them. Quote a word that contains
spaces; a backslash is an ordinary character. On Windows, the command cannot be a
`.bat` or `.cmd` file, or a name such as `npm` that stands for one, because Windows can
run its arguments as commands. Name the program it starts instead.

The server looks a program up on its own `PATH`, which need not include your virtual
environment. To be sure which Python runs, give its full path.

The server adds three tools:

| Tool | Arguments | Returns |
| --- | --- | --- |
| `run` | `command` (array), `from`, `reason`, `pathway`, `param` (a list), `substitute`, `observe`, `context` | The [`run`](#run) result, or the run's IDs and `"state": "running"` after 10 seconds |
| `wait` | `run`, `seconds` (0 to 50, default 50) | The same, for a run this server started |
| `stop` | `run` | The result of the stopped run, recorded as `interrupted`, or `"state": "stopping"` if saving its output takes longer than 15 seconds |

If a check before launch takes longer than ten seconds, `run` waits for the run IDs
or the check's result. A refusal reports `execution: "not_started"`. A `running`
reply includes a run ID you can pass to `wait` or `stop`.

A command that fails is a result, so it does not set `isError`. Until a run finishes,
`attempts` lists it, and `show` and `logs` cannot read it. Runs still going when the
client disconnects are stopped and recorded as `interrupted`. These three tools neither
wait for other requests nor hold them up, so a `stop` takes effect during a `wait`.

The command runs in the project root, without a shell and with no input, as the user
who started the server. `--allow-run` limits which command starts, not what it does:
the client chooses the remaining arguments, and a client that can also edit
`train.py` can run anything. Allowing only `python` permits any Python code.
`--allow-run` conflicts with `--archive`.

## `ext`

Run a command that another installed Python package adds. This is experimental: the
interface may change before 1.0.

```text
ocura-oss ext --list [--json]
ocura-oss ext [--debug] NAME [ARGUMENT ...]
```

A package adds a command by registering a function in its `pyproject.toml`:

```toml
[project.entry-points."ocura_oss.commands.v1"]
failures = "my_package:failures"
```

The function takes the arguments after the name and returns an exit status from 0 to
255, or `None` for 0. This one prints the stderr of the failed runs you name, after
checking each log against its record:

```python
import sys

from ocura_oss import Store


def failures(argv: list[str]) -> int:
    store = Store(".")
    for key in argv:
        record = store.load_run(store.resolve_id(key, "run"))
        if record.outcome.value == "failed":
            print(record.id)
            log = store.read_verified_log(record.id, stream="stderr")
            sys.stdout.write(log.decode(errors="replace"))
    return 0
```

With the package installed beside Ocura OSS, `ocura-oss ext failures RUN_A RUN_B` runs
it. Everything after the name goes to the command, including `--help`.

`--list` shows each command and the package and version that provide it, from package
metadata alone. A name that two packages provide runs neither. A command that raises an
exception exits 70 and prints the exception's type; `--debug` before the name prints the
traceback, which can contain private values. An error from Ocura OSS itself, such as an
unknown run ID, is reported as usual and exits 2, as does an unknown name.
`--json-errors` covers those errors; what a command prints and how it reports its own
failures are up to the command.

A command is the package's own code. It runs with your permissions and can read the
ledger, use the network, or start programs, so review a package before you install it.
`ocura-oss mcp` does not offer these commands.

### Record facts from outside the project

A command can bring in what Ocura OSS does not read itself, such as the hardware a run
used, a cluster job ID, or a dataset version. It has three places to put a fact:

| Place | How a command writes it | What it is afterwards |
| --- | --- | --- |
| [Observed values](state-and-verification.md#observed-values) | Set an environment variable, map it with `env:NAME` in `ocura-oss.toml`, and call `ocura_oss.run(..., observe=True)` | Part of the run's record. `show` and `compare` display it, `runs --observed` finds it, and the optional index can hold it |
| Parameter labels | Call `ocura_oss.run(..., parameters={...})` | Part of the run's record, shown by `show` and `compare` |
| [Notes and tags](#note-and-tag) | Call `Store.annotate()` for a finished run | Editable commentary, which `runs --tag` finds |

This command records a run together with the machine it ran on:

```python
import os
import platform

import ocura_oss


def on_this_machine(argv: list[str]) -> int:
    os.environ["HW_CPUS"] = str(os.cpu_count())
    os.environ["HW_MACHINE"] = platform.machine()
    result = ocura_oss.run(argv, observe=True, mirror=True)
    print(result.record.id)
    return 0 if result.record.outcome.value == "passed" else 1
```

The project's `ocura-oss.toml` says which of those values to record for which script:

```toml
["train.py"]
cpus = "env:HW_CPUS"
machine = "env:HW_MACHINE"
```

`ocura-oss ext on-this-machine python train.py` then records both with the run.
`ocura-oss runs --observed machine=AMD64` lists the runs from such machines, and
`compare` reports `observed: changed cpus, machine` for two runs from different ones. A
GPU's name and memory can be recorded the same way, for example from `nvidia-smi`.

Such a value is what the command reported, and the record names its source, such as
`env:HW_CPUS`. It describes the machine, not what the run used: a job limited to 2 of 8
processors still records 8.

On the `examples/0.11` branch, the [research commands example](https://github.com/Protention/ocura-oss/blob/examples/0.11/examples/ext_research/README.md) is an
installable package with a `hardware` command like this one and a `table` command
that writes recorded runs as Markdown or CSV.

## `demo`

Run the complete workflow in a new retained directory.

```text
ocura-oss demo --root PATH [--json]
```

#### Options

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `--root PATH` | path | required | Destination directory; it must not exist |
| `--json` | flag | false | Emit completed stages and comparison as JSON |

#### Behavior

The demonstration performs:

- initialization
- a passing baseline run with declared `batch=1`
- selection of the resulting terminal branch point
- a metadata branch with an explicit reason and effective `batch=4`
- a passing run explicitly attached to the child pathway
- complete state verification
- a `ready` comparison

Both commands must pass and verification must report no problems before the demonstration reports completion.

The destination is retained on success and failure. An existing destination produces exit status 2. If a stage fails, the diagnostic names that stage.

#### JSON output

The document contains the resolved `root`, an ordered `steps` array, and the complete `comparison` object.

#### Exit status

| Status | Meaning |
| --- | --- |
| 0 | Every demonstration stage completed |
| 2 | The destination existed, a stage failed, or resulting state did not verify |

## Exit status summary

| Status | Commands | Meaning |
| --- | --- | --- |
| 0 | all | Requested operation completed; for `run`, the child passed |
| 1 | `run` | Child failed or was interrupted and terminal evidence was recorded |
| 2 | all | Invalid input, missing or invalid state, verification failure, or demo failure |
| 3 | `run` | Child could not launch and launch-failed evidence was recorded |
| 70 | `ext` | The other package's command broke; otherwise `ext` returns that command's status |

Argument parsing errors also use status 2.

## Security and execution boundary

`run` executes command tokens directly with `shell=False`. Ocura OSS does not sandbox commands, restrict network access, contain hostile code, or guarantee process-tree isolation.

Use owner-authorized workloads inside an execution environment with suitable permissions and isolation. See [state and verification](state-and-verification.md) and [Python API reference](python-api.md) for the corresponding programmatic contract.
