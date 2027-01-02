# State and verification

Version 0.11.0.

Ocura OSS stores records and command output under `.ocura-oss/` in one project directory. It does not use a service or a global project index.

The descriptive names are **ledger**, **run record**, and **branch point**.
Their Python types are `Ledger`, `RunRecord`, and `BranchPoint`, and since 0.8 the
directory layout, record kinds, ID prefixes, JSON keys, and manifest entries below
use the same names. The [naming guide](naming-migration.md) maps the names used
before 0.8.

## Directory layout

```text
.ocura-oss/
  .gitignore
  ledger.json
  settings.json
  index.sqlite
  pathways/
    <pathway-id>.json
  runs/
    <run-id>.json
  branch-points/
    <branch-point-id>.json
  attempts/
    <run-id>.json
    <run-id>.lock
  notes/
    <run-id>.json
  log-locks/
    <run-id>.stdout.log.lock
    <run-id>.stderr.log.lock
  logs/
    <run-id>.stdout.log
    <run-id>.stderr.log
    <run-id>.stdout.log.gz
    <run-id>.stderr.log.gz
```

New ledgers contain a `.gitignore` with the pattern `*`. This keeps an ordinary
`git add .` from staging records, logs, and the ignore file itself. It leaves the
project's ignore rules and existing ledgers alone. For an older ledger, add
`.ocura-oss/` to your project's ignore rules. Review anything already tracked by
Git or included in backups. The ignore file is outside verification and the manifest.

Keep the ledger in a private project directory. On POSIX Ocura OSS
requests `0700` for new state directories and `0600` for new records, logs
and the optional SQLite index. If an existing index permits group or other
access, observed-value lookups scan records instead of adding values to that
index. This preserves existing permissions and leaves earlier copies in place.
On Windows, check directory and inherited file permissions, especially on
older Python patch releases. See [access and retention](../SECURITY.md#check-access-and-retention).

`attempts/` holds one entry for each run that has started and is not yet finalized. It is empty when nothing is running and nothing was abandoned.

`settings.json` exists only after [`ocura-oss settings`](cli.md#settings) has stored a value. It is a plain JSON object, not a record: it has no envelope and is not part of verification or the manifest.

### Notes

`notes/` holds at most one record for each run: the text and tags stored by
[`ocura-oss note` and `tag`](cli.md#note-and-tag). The directory exists once a note
has been stored.

```json
{
  "schema_version": 4,
  "kind": "note",
  "payload": {
    "run_id": "run-7ce6...",
    "updated_at": "2026-11-20T14:20:05.120000+00:00",
    "text": "diverged at step 400, lr too high",
    "tags": ["diverged"]
  },
  "checksum": {"algorithm": "sha256", "value": "..."}
}
```

A note is the one record meant to be edited. Changing it replaces the file, earlier
text is not kept, and a note left with no text and no tags is removed. The run,
pathway, and branch point records are never rewritten for it.

Verification checks each note's envelope and checksum and that its run is recorded,
so a damaged note is reported. The manifest does not list notes: an edit would
otherwise fail `verify --against`. So a note can be changed or removed without a
retained manifest showing it, and it should hold nothing that has to be provable
later. Put such facts in `run --param` or the branch reason.

A note is written in the ledger's schema and converted with it by an upgrade.
Version 0.8 ignores the `notes/` directory.

### The index

`index.sqlite` can appear with the first `runs` or `show` after a run finishes.
`compare RUN_A RUN_B` can reuse an existing index. Verification and the
manifest ignore this disposable cache.

It records where each branch point falls in finish order, and each run's
[observed values](#observed-values), so `runs` and `show` open only the records they
return instead of every one. For example, `runs --limit 20` on a ledger of 20,000 runs
reads about 20 branch point records where a scan reads 20,000, and `runs --observed`
compares the values in the index instead of opening every run record. Every run those
commands return is still read from its JSON record and checked, so a wrong index cannot
change what a run says. A run whose record does not match a filter it was chosen by
drops the index, and the command scans instead. Two-run comparisons use the
index to locate terminal points, then check both points, records, lineage and
captured logs. If the lookup misses a run, returns duplicates or disagrees
with a selected record, the command scans the branch points.

Each row is tied to its record file's size and modification time. A record that is
new or changed is read again the next time its index table is used. `run` itself
never touches the index. An index that is damaged, locked by another process, or
written by a later version is not used, and the command scans the records as it does
in a small ledger. The same happens under `--archive`, on a read-only project, and
when Python was built without SQLite.

`ocura-oss settings index=off` stops index creation and use. An existing
index can still contain observed values after this change. The file's
layout can change between releases, so read the ledger through the commands or the
Python API. Keep the file out of version control and out of copies you sign or
compare; earlier releases ignore it.

Each finalized captured stream normally has either its raw `.log` file or a
losslessly compressed `.log.gz` backing file. A conversion interrupted after
publication may leave both; readers verify both representations and prefer raw
storage, and a later conversion can finish removing the duplicate.
`log-locks/` holds local advisory locks that coordinate reads and conversion.
The run record continues to record the logical
`.log` path and the original size and SHA-256. `ocura-oss logs ID` and
`Store.read_verified_log()` transparently return the verified original bytes.
`logs ID --info` reports the current physical path and sizes. Logs stay raw
unless compression is requested; see [log compression](autocompression.md).

## Record envelope

Each JSON record contains an envelope:

```json
{
  "schema_version": 4,
  "kind": "run",
  "payload": {},
  "checksum": {
    "algorithm": "sha256",
    "value": "<64 lowercase hexadecimal characters>"
  }
}
```

The checksum covers the schema version, kind, and canonical payload. It provides local change detection. It is not an authenticated signature and does not establish authorship: anyone who can write the directory can replace a record and its checksum together. A [retained manifest](#retained-manifests) detects that.

## Format compatibility

This release writes schema version 4 and reads schemas 3 and 4. Version 0.8 wrote schema 3; see [ledgers written by 0.8](#ledgers-written-by-08). State written by Ocura OSS 0.5 to 0.7 carries schema 2, and state from 0.4 and earlier carries schema 1; both are rejected, see [upgrading from 0.7 and earlier](#upgrading-from-07-and-earlier).

Schema 4 differs from schema 3 in one place. A run record names its captured output in one `streams` object, where schema 3 used six separate fields:

```json
"streams": {
  "stdout": {"log": ".ocura-oss/logs/<run-id>.stdout.log", "bytes": 10, "sha256": "<digest>"},
  "stderr": {"log": ".ocura-oss/logs/<run-id>.stderr.log", "bytes": 0, "sha256": "<digest>"}
}
```

A run recorded without capture has an empty `streams`. An unfinished attempt names its logs the same way, with only `log` in each entry. Command output and the Python API are the same for both schemas: `show --json` and `RunRecord` keep `stdout_log`, `stdout_bytes`, `stdout_sha256` and the `stderr` equivalents.

From schema 4 on, a record changes in one of three ways:

- **An optional field is added.** A reader ignores payload fields it does not recognize, so the record stays readable by earlier releases. The field must be safe to ignore. A new stream is such a field: `verify` checks any entry under `streams` that has `bytes` and `sha256`, and counts its file as the record's own.
- **The record lists what it needs.** A record that an earlier release would reject or misread carries a `requires` array in its payload naming each capability a reader must have. Unfinished attempts with mappings require [`observed-recovery`](#earlier-releases).
- **The schema version increases.** This is for a change that neither of the first two can express, such as a removed or renamed field. A record with a later schema is reported as newer, not damaged, whatever its envelope holds; a later schema that computes the checksum differently names a different algorithm.

A new kind of fact goes in its own record kind and directory, as notes do; earlier releases do not look inside directories they do not know. Every file a record refers to is named under `streams` in its payload.

The repository keeps small ledgers in the 0.8.0 and 0.9.0 layouts as test fixtures. Every later release that reads schema 3 or 4 must read the matching one unchanged.

This describes how the format changes. It is not a commitment that schema 4 is final: the 0.x status in the [overview](index.md#project-status) still applies.

### Records from a later version

A record this version cannot read is named and left alone; it is not reported as damage. That is a record with a higher schema version, or one whose `requires` names something this version does not have.

| Command | What it does with such a record |
| --- | --- |
| `verify` | Checks its checksum, prints `newer record: FILE: WHAT IT NEEDS`, and still reports `integrity: ok`. Its logs are not reported as orphaned files, and their contents are not checked |
| `runs` | Leaves the run out and reports how many were left out |
| `show`, `logs`, `branch --from`, `run --from`, `compare` | Stop with exit status 2 and `needs a newer ocura-oss` when they need that record's contents |

A captured log stored in an encoding this version does not read, such as one a later version adds beside [gzip](autocompression.md#space-and-compatibility-limits), is handled the same way: `verify` names it and does not check its contents, and `logs` stops with `needs a newer ocura-oss`.

Runs branched from such a run are read, listed, and verified as usual. A record edited after it was written still fails its checksum, whatever its schema.

### Ledgers written by 0.8

This release reads a 0.8 ledger without changing it, and records into it in schema 3, the schema 0.8 wrote. Version 0.8 goes on reading, verifying, and recording into the same ledger, so a project can be used from both versions for as long as it is not upgraded. A manifest retained under 0.8 still verifies.

A new ledger created by `ocura-oss init` starts in schema 4.

`run`, `branch`, `recover`, and `verify` print a note while the ledger record is still schema 3:

```text
note: this ledger uses schema 3, which ocura-oss 0.8 also reads, and new records keep it. To upgrade it in place: `ocura-oss settings upgrade=overwrite` (for every project: set OCURA_OSS_UPGRADE=overwrite). To keep schema 3 and stop this note: `ocura-oss settings upgrade=off`
```

Staying on schema 3 is a supported way to use a project. `ocura-oss settings upgrade=off` stores that choice: the note stops, and the project keeps schema 3 even where `OCURA_OSS_UPGRADE=overwrite` is set.

To move the ledger to schema 4, opt in with either of these. A value stored for the project takes precedence over the environment variable.

```text
ocura-oss settings upgrade=overwrite     # this project, stored in .ocura-oss/settings.json
OCURA_OSS_UPGRADE=overwrite              # every project used from this environment
```

The next `run`, `branch`, or `recover` then rewrites each schema 3 record in schema 4 and reports how many it converted. From then on new records are written in schema 4. The upgrade happens as that command starts, so it is done even if the command then stops on a bad argument. Read commands and `--archive` never convert anything.

- Record IDs, log files, and what each record says are unchanged. `compare` gives the same result before and after.
- Each record is replaced in one step and the ledger record is converted last. An upgrade that is interrupted leaves a ledger that verifies, and the next recording command finishes it.
- While any process is still recording a run in schema 3, the ledger record is held back, and a later recording command converts what that process wrote.
- A manifest retained before the upgrade lists the old checksums and no longer matches. Save a new one with `ocura-oss manifest`.

**Upgrade a project only once every environment that uses it has this release.** Version 0.8.0 stops at any schema it does not know, and that cannot be changed in a release that is already installed:

| The ledger | What 0.8.0 does |
| --- | --- |
| Has not been upgraded, whichever version recorded into it | Works as before |
| Has been upgraded, or an upgrade has started | Every command stops with `unsupported schema version 4`, or `verify` reports the converted records as unsupported |

[Project observations](#earlier-releases) require schema 4. On a shared
schema 3 ledger, omit `--observe` to record ordinary runs. An observation
request by itself never upgrades the ledger.

### Compressed-storage extension

Optional log compression changes only physical log storage; JSON records and the
schema version stay the same.

`run --compress` considers only that run's own finalized captured logs, once, at
1 MiB or larger, with gzip level 6 and a minimum 10% saving. A manual `compress`
pass handles existing finalized logs. Storage conversion preserves original
bytes, original hashes, record checksums, and retained manifests. It does not
compress active streams or enforce a disk quota, and needs room for temporary
storage alongside the source file. JSON records and workload artifacts are never
compressed.

### Upgrading from 0.7 and earlier

Version 0.8 renamed the stored names (see the [naming guide](naming-migration.md)), so versions 0.8 and later cannot read a `.ocura-oss/` directory written by 0.7 or earlier, and they do not convert one. Every command pointed at such a directory, including `verify`, stops with exit status 2 and a message naming the cause:

```text
error: unsupported schema version 2 in ledger record den.json; Ocura OSS 0.5 to 0.7 wrote this state, and this version cannot read or convert it. Keep using "ocura-oss<0.8" for it, or move .ocura-oss aside and run `ocura-oss init`
```

State from 0.4 and earlier gets the same message with schema version 1 and `"ocura-oss<0.5"`. The old directory is never modified. Decide per project before upgrading:

| You want to | Do this |
| --- | --- |
| Keep working with the existing records | Stay on the release line that wrote them: `python -m pip install "ocura-oss<0.8"` in its environment, or `"ocura-oss<0.5"` for 0.4 state. It reads and extends the directory as before |
| Start recording with a current version in the same project | Move the old directory aside, then run `ocura-oss init`. For example `mv .ocura-oss .ocura-oss-0.7`, or in PowerShell `Rename-Item .ocura-oss .ocura-oss-0.7` |
| Look at old records after upgrading | The logs under the moved directory's `logs/` are plain files, and the records are plain JSON. To use the old commands on them again, move the directory back to `.ocura-oss` in an environment that has the old version |

A new state directory starts empty. Identifiers from the old one are unknown to it, so a branch cannot name an old branch point as its source: record the baseline again before branching from it. If you need comparisons or listings from the old records later, save them with the old version first, for example `ocura-oss compare --json --from ID` and `ocura-oss branch-points --json`.

The optional [repository-only migration script](https://github.com/Protention/ocura-oss/blob/main/tools/migrations/README.md) converts complete 0.4 state to schema 2, for use with 0.5 to 0.7. There is no conversion to schema 3.

## Record relationships

- The ledger identifies one default pathway.
- Every pathway belongs to that ledger.
- A child pathway identifies both its parent and the source branch point on that parent.
- Every run record belongs to an existing pathway.
- Every run record has exactly one branch point.
- Every branch point belongs to the same pathway as its run record and has the same outcome.
- Record filenames match their payload IDs.

A branch records lineage metadata only. A later run must name the child pathway to attach evidence to it.

## Attempts and recovery

A run is journaled before its command launches, so an attempt stays visible even when the process recording it never gets to finish:

1. `run` takes an operating-system lock on `attempts/<run-id>.lock`, then writes `attempts/<run-id>.json`. That attempt record holds the pathway, the identifiers reserved for the run record and branch point, the start time, the recorded command, and the declared parameters.
2. The command runs.
3. `run` writes the run record, then the branch point, then removes the attempt record and releases the lock.

The operating system releases the lock when the recording process exits for any reason, including a forced kill. On Linux and macOS the command shares the lock, so it lasts until the command has ended too. The recorder holds the lock exclusively; anything that only asks whether a recorder is alive takes it shared, so concurrent verifiers and listings never mistake one another for a recorder. An attempt record is therefore in one of two states:

| State | Meaning |
| --- | --- |
| `running` | A live process holds the attempt's lock: its recorder, or a command that outlived it |
| `abandoned` | No process holds the lock; the recorder stopped before finalizing the attempt |

`ocura-oss attempts` and `Store.list_attempts()` list unfinished attempts with their state. `ocura-oss recover` and `recover()` close each abandoned attempt according to how far its recorder got:

| The recorder had written | Action | Result |
| --- | --- | --- |
| Only the attempt record | `abandoned` | A run record with outcome `abandoned` and its terminal branch point |
| The run record | `completed` | The missing branch point, carrying the run record's recorded outcome |
| The run record and branch point | `cleared` | Nothing new; the leftover attempt record is removed |

An `abandoned` run record states what is known and nothing else. It keeps the start time, recorded command, declared parameters, and [observed values](#observed-values), and has no finish time, duration, return code, or launch category. Whatever output had been captured is retained: recovery measures each log as it finds it and records that size and digest, so the logs verify from then on. An abandoned run record's branch point is branchable, like any other.

Running attempts are never touched by recovery. Recovery needs each abandoned attempt's lock to itself, and waits about a quarter of a second for a reader that is checking the same attempt. If a reader holds on longer than that, recovery leaves that attempt for the next call; verification keeps reporting it as abandoned in the meantime.

### When the command finishes

For captured runs, wait for child processes that inherit stdout or stderr before the command returns. If a child must keep running, launch it with both streams redirected elsewhere; that output is outside the captured logs. A command that finishes normally leaves any surviving child processes running.

With streamed CLI output, `run` waits about ten seconds for such a child to let go of the output, then records the result. What the child prints later is not logged, and can fail because nothing reads it any more. With `--quiet` or `--json`, the recorder finalizes at once while the child still holds the log files open. If that child writes afterward, later verification reports the log as changed. These modes do not remove the need to finish captured output before the command returns.

### When the recorder stops

`ocura-oss run` treats a request to stop it as it treats the first Ctrl+C: it stops the command, records the run as `interrupted`, and exits with status 1. The requests are `SIGTERM` and `SIGHUP` on Linux and macOS, and Ctrl+Break on Windows. A signal the caller already ignores stays ignored, so a run started under `nohup` survives its terminal. On Windows, stopping the command also ends the processes it started; on Linux and macOS only the command itself is signaled.

The Python `run()` function installs no lasting signal handlers: it holds back a `KeyboardInterrupt` only while the command is being launched. It records an interruption when `KeyboardInterrupt` is raised in the calling thread, so a program that wants the same behavior can set `signal.default_int_handler` for those signals.

A recorder that is killed outright records nothing, and its attempt becomes `abandoned` once its command has ended. What happens to the command depends on the operating system:

| System | The command when its recorder is killed |
| --- | --- |
| Windows | The operating system ends it, together with the processes it started. If the kill lands while the command is being created, a paused process that has run nothing can remain |
| Linux | The kernel kills it; processes it started keep running |
| macOS | It keeps running |

On Linux this applies when the recording process has a single thread as it launches the command, which is always true of `ocura-oss run`.

These operating-system mechanisms are best effort: a command still runs when one is unavailable. On Linux the kernel request is also skipped in hosts that cannot use a pre-exec hook, such as Python subinterpreters.

Limits:

- On Linux and macOS, a command that outlives its killed recorder keeps the attempt `running`, and so do processes it started that share its open files, as those of a shell script do. `recover` leaves the attempt alone until they end. `kill $(lsof -t .ocura-oss/attempts/RUN_ID.lock)` ends them; macOS includes `lsof`.
- A process that closed those files can keep writing to the logs unnoticed. Recover only after it has stopped; otherwise later verification reports its log as changed.
- The locks are advisory operating-system file locks. They are reliable on local filesystems. On a network filesystem, a running attempt may be reported as abandoned or the reverse. Where the filesystem refuses file locks, `run`, `recover`, `compress`, and `decompress` stop with an error, and reads and `verify` continue without locks.

## Concurrent use

Several processes may record runs under one state root at the same time. Each run writes only files named with its own freshly generated identifiers, every record appears atomically, and nothing written by one run is rewritten by another.

`verify` and `compare` may run while other runs are in flight. A running attempt is reported as in progress and is not a problem; its logs are not checked until it is finalized.

Ocura OSS does not coordinate anything outside its own records:

- Concurrent commands share the project root as their working directory. Keeping their workspace files apart is the workload's job.
- Listings order records by recorded timestamp and then identifier. Runs that overlap in time have no other ordering.
- `compare` without an explicit source selects the newest branched source at the moment it runs. Pass the source branch point when other work may be adding branches.
- Of several processes initializing the same root at once, exactly one succeeds.

## Verification

`verify()` and `Store.verify_state()` check:

- envelope shape, record kind, and schema version
- canonical payload checksum
- identifier and filename agreement
- required fields and semantic outcome invariants
- ledger, pathway, run record, and branch point references
- lineage cycles and source-parent agreement
- that every run record has exactly one branch point
- referenced log containment, existence, size, and SHA-256 digest
- unreferenced files or unexpected directories under `logs/`
- unfinished attempts: a running attempt is listed, and an abandoned attempt is a problem until it is recovered

The report counts records that were structurally readable and logs that passed evidence verification. Problems identify the affected record or log.

Automatic source selection for `compare()` requires the complete state to verify. Supplying a source branch point ID performs targeted verification of that source and the child evidence included in its comparison.

Verification establishes consistency among local records and logs. It does not capture or prove the external conditions needed to reproduce a command.

### Retained manifests

When the state is intact, verification also produces a manifest and a digest:

- The manifest has one `KIND ID CHECKSUM` line for every verified record, sorted. `ocura-oss manifest` prints it, and `StateVerification.manifest` holds it.
- The digest is the SHA-256 of those lines, each terminated by a newline. `verify` reports it, and `StateVerification.digest` holds it.

A run record's checksum covers its recorded log sizes and digests, and verification has just matched the logs to them, so a manifest line for a run record also pins that run's output.

Checksums stored inside `.ocura-oss/` cannot show that a record was rewritten by someone able to write there. A manifest kept elsewhere can. Save it where this state's writers cannot change it, such as a commit in another repository or a build artifact, then pass it back:

```console
ocura-oss manifest > ../trusted/experiment.manifest
ocura-oss verify --against ../trusted/experiment.manifest
```

Every retained entry must still be present with the same checksum. Records added since are allowed, so a manifest stays useful while work continues. A manifest that lists no records is rejected rather than treated as a pass: it would check nothing, and an empty file is what a failed export leaves behind. A rewritten record, a replaced log, or a removed run is reported as a retained record that is missing or was changed.

The protection is exactly as strong as the place the manifest is kept. A manifest stored beside the ledger can be replaced along with it. The digest alone identifies one exact set of records; it changes with every new run, so use it to confirm that two copies of a finished ledger match, and use the manifest to check a ledger that is still growing.

## Reading verified output

`Store.read_verified_log(run_id, stream="stdout")` loads and validates the stored
run record and its lineage, checks the selected log's containment, and verifies the exact
bytes it returns against the run record's recorded byte count and SHA-256 digest. Pass
`stream="stderr"` for the other stream. Both streams can be read for failed attempts.

The complete selected log is held in memory and returned as bytes. Decoding and
metric interpretation belong to the caller. Unlike resolving a path and reading it
later, this method verifies the same bytes your code receives. Raw and gzip
storage both return the original bytes; `ocura-oss logs ID` exposes this read at
the CLI, while `logs ID --info` returns verified storage metadata.

The read is scoped to the selected stream: it does not verify the other stream,
unrelated records, or the whole ledger. Continue to use `verify()` or
`Store.verify_state()` for a complete check. Local advisory locks coordinate
readers with compression and decompression, without providing an atomic snapshot
of the ledger; returned bytes remain unchanged if the file changes afterward.
A run recorded without output capture has no log, and the read raises `StoreError`.
See the [Python API](python-api.md#storeread_verified_log) for usage and errors.

## Stored information

Run records retain command arguments, outcomes, timing, return codes, declared parameters, log paths, byte counts, and log digests. Logs retain command output. Pathways retain branch reasons and effective declared parameters. An unfinished attempt retains the same command arguments and declared parameters as the run record it becomes.

Environment values are inherited by the child process but are not serialized, except variables mapped as [observed values](#observed-values). Dependency versions, workspace contents, process memory, network activity, and external-system state are not recorded. The source revision is recorded only when [launch context](#optional-launch-context) is requested.

### Optional launch context

A run records nothing about its surroundings unless asked. Two options add a `context` object to the attempt and the run record:

| Option | Records |
| --- | --- |
| `run --context`, or `context=True` | `platform`: the operating system name, release, and machine type. `git`: the checked-out revision and whether the work tree differs from it, or null when the project root is not inside a work tree with at least one commit or git is unavailable |
| `run --context-file PATH`, or `context_files=[...]` | `files`: the size and SHA-256 of each named file, read just before launch. A relative path is resolved against the project root. A file that cannot be read stops the run before the command launches |

The work tree is `dirty` when it has modified or untracked files other than `.ocura-oss/` itself. Untracked files and changes inside submodules count whatever the user's or repository's git settings say about showing them. Files matched by ignore rules do not count. Reading git state runs the `git` on `PATH` twice in the project root; that is the only extra process, and only with `--context`.

Context is a description, not a guarantee:

- It records the moment of launch. Verification does not recheck it, and a named file may change afterward.
- It does not record installed package versions. Those belong to whichever interpreter the command uses, which need not be the one running Ocura OSS. Name a lock file with `--context-file` to pin them.
- A revision and file digests narrow down what ran. They do not make a command reproducible or restore a workspace.

The `context` field is absent from a record written without these options.

### Observed values

The recorder skips `ocura-oss.toml` in the project root unless the caller selects `--observe` or `observe=True`. Review each source first. Each section names a script, and each entry maps a parameter name to a source:

```toml
["train.py"]
batch = "arg:--batch,-b"
fast = "flag:--fast"
lr = "file:config.toml:train.lr"
seed = "env:SEED"
dropout = "var:settings.DROPOUT"
epochs = "argparse:epochs"
```

| Source | Records | When it is not there |
| --- | --- | --- |
| `arg:--NAME` | The option's value in the command, as `--NAME VALUE` or `--NAME=VALUE`. Several spellings are separated by commas, and the last one given wins | Not observed |
| `flag:--NAME` | `true` when the command has the option | Not observed. It is not recorded as false, because another spelling may have set it |
| `file:PATH:KEY` | The value at a dotted key in a `.toml` or `.json` file inside the project root | The run stops before launch |
| `env:NAME` | The variable the command inherits | Not observed |
| `var:NAME` or `var:MODULE:NAME` | The last value of a module variable in a Python program: in the script itself, or in a module it imported. Dots reach into it, as in `var:config.train.lr` | Not observed |
| `argparse:NAME` | What `argparse` returned in a Python program, wherever the program keeps it. Use the attribute's name, such as `batch_size` | Not observed |

Ocura OSS reads the project; the project does not depend on Ocura OSS. A script imports nothing, and runs the same without it. The command and its files are the same with and without the mapping.

- A section with one word applies when the command runs it: the program itself, or the script or module that Python runs. `train.py` covers `python -u src/train.py`, and `pkg.train` covers `python -m pkg.train`. A script that is another program's input, as in `python -m py_compile train.py`, is not covered.
- A section with several words names a script with those words, or else a launcher and then, in order, tokens after it: `["torchrun train.py"]` covers `torchrun --nproc 4 train.py`. An explicit request with no matching nonempty section stops before launch. Nothing inside a shell string, such as `bash -c "python train.py"`, is found.
- A value is stored as text in the record's `observed` object, apart from `declared_parameters`, with its `source`. Its `type` is the Python type a file or program gives it, and null for an argument or variable of the environment, whose type only the command decides. One that could not be observed has a null `value` and a `reason`, and no label is used in its place.
- Numbers, strings, booleans, nulls, dates, and lists of those other than dates are recorded, up to 64 KiB. A table is not, because it can hold values that nobody named: map one of its keys.
- A mapping that cannot be understood, or a file outside the project root, stops the run before launch. Links are followed before that is checked. YAML is not read, because the standard library has no reader for it.

The `run` summary reports counts. `show` and branch comparisons can display
values. A two-ID comparison summarizes names. `runs --observed` finds runs by
[a value or range](cli.md#runs-and-show) and the optional SQLite index can
contain the values. A connected MCP client may retrieve them. Archive mode
prevents changes while still permitting reads.

With `--observe`, use `--observe-sha256 DIGEST` to reject changes to the exact
mapping file bytes before parsing them. Keep the reviewed digest outside the
project. This leaves the actual inputs free to change.

The recorder checks the mapping keys and source names, including option aliases,
before copying the environment or reading mapped files. A name such as `API_TOKEN`
or `DATABASE_URL` stops recording. For a false alarm, `!` after the source kind
overrides that name check. Review any such exception before using `--observe`.
A harmless-looking name can still point to a credential.

When you mask an argument, the recorder also withholds readings that appear
to repeat it, including copies in mapped files and environment variables. It
checks for the token, the value in `--name=value`, and numeric equivalents
such as `0012` and `12.0`. This can hide unrelated values. Transformed or
encoded copies can escape the check. Python before 3.10 reports nothing when
an argument is masked.

#### What each source shows

`arg:`, `flag:`, `file:`, and `env:` record what the command was given, frozen when it launches: a command with `env:`, `var:`, or `argparse:` entries is launched with the same copy of the environment that was read. Nothing is observed from an environment that cannot be copied exactly, such as one that repeats a name, and the command inherits it as usual. A program can still ignore or replace a value. `var:` and `argparse:` record what a Python program held.

Options are read from the tokens after the script and before any `--`. Only the command's own parser knows what they mean, so a value is not observed when another token might set it: a shorter form (`--bat`), another spelling (`-batch`, `--batch_size` for `--batch-size`), a joined short option (`-b8`, `-vb8`, `-b=8`), `--no-NAME`, or an argument file (`@NAME`). Map such an option too if it is a separate one. Three things cannot be recognized: an alias that is not in the mapping, an option that takes several values, and an option that the parser reads as the value of the one before it. `argparse:` has none of these limits.

A Python program reports its own values as it exits, which has these limits:

- `var:` gives the last value, not each value it had. A variable inside a function cannot be read; `argparse:` can, because it keeps what was returned.
- Reading an attribute is what Python does for `config.train.lr`, so a property or `__getattr__` runs. A dictionary or module is looked into directly.
- Nothing is observed after `os._exit`, a crash, or a forced stop, and when Python ignores the reader: with `-I`, `-E`, or `-S`, those options in the first line of a script that `py` runs, or an embedded Python with a `._pth` file. The reader is not added where this can be seen beforehand, so a worker cannot load it instead.
- Python must be given the script, as in `python train.py`. A section that names a launcher, or a script run by its own `#!` line as `./train.py`, reports nothing this way.
- Only the process that was launched reports, never its workers. `py` in an activated virtual environment starts Python two processes away and is not observed; use `python`.
- `argparse:` is not observed when two calls returned different values, in one thread or several, or when the parser rejected the command. A library that changes the values after `argparse` returns them, such as one that merges a configuration file, is not followed.

For these two sources only, Ocura OSS adds a temporary directory to `PYTHONPATH` so that Python loads a small reader as it starts. The reader restores `PYTHONPATH` and `sys.path`, runs the project's own `sitecustomize` if it has one, and imports no module that the project could replace, all before the script starts. With `argparse:` it wraps the parsing methods of `ArgumentParser` once the program imports it. The directory is removed when the run ends; one whose recorder is killed stays in the system's temporary directory.

#### Earlier releases

Only unfinished attempts with mappings carry `requires: ["observed-recovery"]`.
Ocura OSS 0.9.0 can read a completed run and ignore its optional `observed` field.
While a marked attempt is unfinished, 0.9.0's `attempts` and `recover` stop with an
error that names it and do nothing else, so other abandoned attempts wait as well. Its
`verify` and `runs` still work. The journal is left for a version that understands the
mappings: run `recover` with 0.10 or later.
Recovery preserves launch values already written to the journal. A Python value
reported only at exit may be unavailable if the recorder stopped before saving
the run. Earlier development builds wrote some unmarked mapped attempts. Use a
capable reader for those too.

Ocura OSS 0.8.0 ignores `requires` in its own schema 3 format. On a
[shared schema 3 ledger](#ledgers-written-by-08) an explicit observation request with a matching
nonempty section therefore stops before reading its mapped values, creating a
child pathway or launching. Pass `--no-observe` to keep working without mappings.
Ordinary runs skip the mapping file. Enabling mappings never
requests an upgrade. Upgrade only after everyone using the ledger has moved off 0.8.

### Keeping sensitive values out of records

Use `run --minimal` on the unlabeled default pathway when a result and its
timing are enough. IDs, outcome, timestamps and the number of command tokens
are still recorded. The command sees the original arguments. Minimal mode
suppresses streaming and rejects labels, child branches, substitution, launch
context and observations. It leaves existing history and later notes alone.

| Option | Effect | Recorded as |
| --- | --- | --- |
| `run --minimal`, or `minimal=True` | Mask every token and skip output logs and streaming | All positions in `masked_arguments`, `output_capture` is `none` |
| `run --no-capture`, or `capture=False` | No stdout or stderr is written to disk | `output_capture` is `none`, and the six log fields are null |
| `run --no-observe`, or `observe=False` | By default the mapping file is skipped. No mapped values or Python reader are used | `observed` is absent, just as when no mapping applied |
| `run --mask-arg POSITION`, or `masked_arguments=[...]` | The command token at that zero-based position is stored as `<masked>` in the attempt and the run record; the command still receives the real value | `masked_arguments` lists the masked positions |

`output_capture` is `full` for an ordinary run. A command token that happens to equal `<masked>` is not listed in `masked_arguments`, so it is not mistaken for a masked one.

The recording options cannot detect all sensitive values.

- Masking covers command tokens in records. It does not alter output: a command that prints a masked value still writes it to a captured log. Use `--no-capture --quiet` to skip both logs and terminal streaming.
- Declared parameters and branch reasons are stored as given. Keep secrets out of them. That includes any parameter passed to the command with `--substitute`: its value is recorded as a label even when its command token is masked.
- Another unmasked argument, an input file, notes or tags can still contain the value. A masked argument remains visible to the shell, operating system and running process. Commands can write their own files or send data elsewhere.

## Execution boundary

Commands run directly on the local machine with `shell=False` and the project root as the working directory. Ocura OSS does not sandbox commands, restrict network access, or isolate process trees. Use it only for trusted, same-owner local workloads.
