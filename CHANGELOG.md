# Changelog

This file records user-visible changes to Ocura OSS.

## 0.11.0 - 2027-01-01

The record format is unchanged, so 0.9.0 and 0.10.0 can keep using the same ledger. The
[known issues](https://github.com/Protention/ocura-oss/blob/main/docs/known-issues.md)
list the bugs that are still open, and what to check in runs recorded by earlier releases.

### Changed behaviour

Check scripts that page through runs, read run IDs, compare files or start a program by
its bare name.

- List the newest runs first in `runs`, `Store.list_runs()` and the MCP `runs` tool, so
  that the first page holds the latest ones. To keep following new runs from a saved
  cursor, use `--oldest-first`, or `oldest_first=True` in Python. In MCP, `after` now
  continues with older runs.
- Print the lines that `run` adds on stderr, so that stdout holds only what the command
  printed. `ocura-oss run -- COMMAND | tail` now shows the command's last lines. The summary
  after a run normally has three lines. It points to stderr when
  the command failed and wrote there. `show` has the pathway and log paths that the
  summary no longer prints. Scripts that read IDs from it should use `--json`.
- Name the changed files in `compare RUN_A RUN_B`, as `compare --from` does. Before, this
  view said only that files changed. In JSON, `context.changed` now lists entries
  such as `file:settings.json` in place of `files`. Check paths before sharing.
- Look up a bare program name only on `PATH`. On Windows, `ocura-oss run -- tool.exe` no
  longer starts a `tool.exe` in the current folder. Write `.\tool.exe`.

### Fixed

- Report the result of a slow pre-launch check in MCP. A refusal could return
  `running` without an ID. A command that finished could also appear to have an
  unknown outcome when `PYTHONIOENCODING` selected UTF-16 or UTF-32.
- Leave a run for `recover` if reading its output fails or a log write stalls. Recovered
  logs may be incomplete.
- Record the result of a command that leaves a program running, such as a server that
  still holds the output. `run` waits about ten seconds for the output to end. On
  Windows, it used to wait until that program ended.
- Leave an attempt alone while its command still runs after the recorder was killed, on
  Linux and macOS. `recover` used to close such a run while it was still being written,
  and `verify` then reported its log as changed.
- Resolve relative program paths and `PATH` entries from the project root. Reject an
  empty `--pathway` before launch.
- Report incomplete exports and preserve the command status when a JSON reader closes.
  Escape characters the destination code page cannot represent in text reports.
- Require a terminal point for the newest child run in `compare --from`. Exclude
  unfinished runs from pathway evidence and missing observation counts.
- Keep a run's logs complete when what reads its output is slow, as a pager can be. Before,
  the last output could be missing from the log while the run was recorded as complete, and
  `run` could crash as it ended. Every earlier release has this fault, and `verify` cannot
  point out the runs it affected.
- Let a command run to its end when `run` shows its output and a log cannot be written in
  full, as on a full disk. The attempt is then left for `recover`. Before, `run` cut off
  the command's output, and could record a failure that the command would not have had.
- Finish short writes to a custom display stream. When display fails, `run` exits
  with status 2 and Python's `run(mirror=True)` raises `StoreError` after recording.
- Find a command's program on `PATH` on every platform. `ocura-oss run -- python` now
  runs the active virtual environment's Python on Windows too. Before, it ran the base
  Python that the environment was made from. A name that stands for a batch file, such
  as `npm`, now starts there as well, and `mcp --allow-run` refuses it as it does
  `npm.cmd`.
- Start only the Git on `PATH` for `run --context`. On Windows, a `git.exe` in the
  current folder ran instead.
- Let a reader stop early, as `head` does, without changing the exit status of `run` or
  `runs`. Before, a reader that had already gone could keep `run` from starting the command.

### Added

- Add `runs --command`, and `command` in the MCP `runs` tool, to list what each run ran.
  In Python, a `ListedRun` has its `command`, and `to_dict(include_command=True)` includes
  it.

## 0.10.0 - 2026-12-18

- Compare any two finished attempts with `compare RUN_A RUN_B`, Python
  `compare_runs`, or the MCP `compare` tool's `runs` array. The order is explicit.
  This works on existing runs, including retries. The summary shows label and
  observation names and leaves their values out.
- Add `ocura-oss ext NAME`, which runs a command that another installed package
  registers, and `ext --list`. Such a command can record facts from outside the
  project with a run, such as its hardware. Experimental.
- Let an MCP client record runs with `mcp --allow-run COMMAND`, which names the start
  of a permitted command and adds the tools `run`, `wait`, and `stop`. Without it the
  server launches nothing, as before.
  A `stop` takes effect during a `wait`, and runs still going
  when the client disconnects are stopped. On Windows, `.bat` and `.cmd` files are
  refused, because Windows can run their arguments as commands.
- Stop a command promptly on Windows with Python before 3.11.9 or 3.12.3. There, a
  stop request could go unnoticed until the command ended by itself.
- Record a run as `interrupted` when it is stopped while its command is being launched.
  Before, the attempt was left for `recover`, and on Windows a suspended process could
  remain.
- Show run IDs, return codes, source-only labels and verified stdout and stderr
  changes in branch comparisons. Missing capture gives an unknown change.
  Bare `compare` and `compare --from` keep their selection rules.
- Treat a newly mapped key as unknown against an older run that lacks it.
- In `runs --observed`, distinguish runs with no mapping for a requested key
  (`unmapped`) from runs with a mapping and a missing value (`unobserved`).
- Flag filtered keys with different mappings or recorded types on a results
  page (`mixed_sources` and `mixed_types`). When a value stays the same across
  a mapping change, `compare` now explains both together in its text output.
- Keep new ledgers out of ordinary Git adds. `init` and `demo` write a local
  `.ocura-oss/.gitignore` without changing project files or existing ledgers.
- Have `compare` report whether the recorded commands differ and how the recorded
  launch context differs. It lists a changed parameter label whose value is not in the
  command, such as `batch=4` on a run that used `--batch 8`. Arguments stay out of the
  output unless `--command` is given, and the MCP `compare` tool takes `command` too.
  Stored records are unchanged, so this works on runs already recorded.
- Add `run --minimal` and Python `minimal=True` on the unlabeled default
  pathway. Keep the outcome, timing, identifiers and token count while masking
  every token and skipping child output recording and streaming.
- Request private access when creating state directories, logs and the search
  index. Existing permissions are preserved. See [platform limits](SECURITY.md#check-access-and-retention).
- Omit command arguments, labels and observed values from the default Python
  display of a run. Saved details remain accessible through its fields.
- Accept options anywhere among a command's other arguments, as in
  `compare RUN_A --root . RUN_B` or `note ID --root . "text"`.
- Escape control characters in reasons, labels and notes in terminal reports.
  JSON, records and command output retain their original content.
- Add project readings from arguments, flags, TOML, JSON and the environment.
  Use `run --observe` or Python `observe=True` after reviewing `ocura-oss.toml`.
  The file is skipped by default. A request needs a nonempty matching section.
  To detect mapping changes in automation, supply a reviewed `--observe-sha256`
  digest or `observe_sha256` in Python. The run summary reports counts.
  Detailed views can return stored values even when log capture is off.
  Check for sensitive names before reading sources and withhold readings
  that appear to copy a masked argument. Masking leaves captured output intact.
- Require a reader that understands observations to recover a mapped attempt.
  Observations require schema 4. Ordinary runs can still share a schema 3 ledger
  with 0.8. Version 0.9 ignores observations in completed runs.
- Observe the values a Python program held: a module variable (`var:`), or what
  `argparse` returned (`argparse:`). The program reports them as it exits, and only
  the process that was launched is believed. Its scripts need no changes, and its
  environment and import path are restored before they start.
- Find runs by observed value with `runs --observed`, the MCP `runs` tool, and
  `Store.list_runs(observed=...)`: a range (`lr=1e-5..3e-4`), a share (`lr=3e-4~5%`),
  or values (`batch=32,64`). A float matches to six significant digits, so a `float32`
  still matches the value it was given. The index keeps each run's observed values, and
  its layout changes, so it is rebuilt once and 0.9 scans instead of using it.
- Add `CommandDelta`, `ContextDelta`, `ObservedDelta`, `Observed`, and `ObservedFilter`,
  and `observed` on `RunRecord` and `Attempt`.
- Remove the `examples/0.7` branch and the link to it.

## 0.9.0 - 2026-11-22

This release changes the stored record format so that later releases can add to it
without breaking earlier ones. It reads ledgers written by 0.8 and records into them.
1.0 is meant to keep this format, so please report a ledger that this release reads,
records into, or upgrades wrongly at https://github.com/Protention/ocura-oss/issues.

### Upgrading from 0.8

Installing this release leaves an existing project's records as they are. A ledger
written by 0.8 stays usable from 0.8: this release records into it in schema 3 until
you upgrade it. **Upgrade a project only once every environment that uses it has this
release**, because 0.8.0 cannot read an upgraded ledger.

- Keep a ledger written by 0.8 in schema 3 by default. New records are written in
  schema 3 beside the older ones, so 0.8 still reads, verifies, and records into the
  ledger, and a manifest retained under 0.8 still verifies. `run`, `branch`,
  `recover`, and `verify` print a note that says how to upgrade;
  `ocura-oss settings upgrade=off` stops it.
- Add an opt-in upgrade. `ocura-oss settings upgrade=overwrite` for one project, or
  `OCURA_OSS_UPGRADE=overwrite` for every project, converts the ledger to schema 4 in
  place on the next `run`, `branch`, or `recover`. IDs and log files do not change.
  Manifests retained before the upgrade no longer match; save a new one afterwards.
- Write new ledgers in schema version 4 and read schemas 3 and 4. A schema 4 run record
  names its captured output in one `streams` object. Command output and the Python
  API are unchanged: `show --json` and `RunRecord` keep `stdout_log` and the related
  fields.

### New commands and settings

- Add `ocura-oss mcp`, a Model Context Protocol server over stdio. An agent client
  reads the ledger through the tools `runs`, `show`, `logs`, `compare`, `verify`, and
  `attempts`, and keeps a run's note and tags with `note` and `tag`. It cannot record
  a run or change a run's record; recording still goes through `run`. It adds no
  dependency.
- Add `logs --tail N` and `logs --search TEXT`, which print the last lines of a log
  or its numbered lines containing the text.
- Add the `settings` command and `.ocura-oss/settings.json`. Each setting also has an
  environment variable, which a project follows until it stores its own value.
- Add the `compress` setting. `ocura-oss settings compress=on`, or
  `OCURA_OSS_COMPRESS=on` for every project, compresses each run's large logs as
  `run --compress` does. `run --no-compress` and `run(compress=False)` keep one
  run's logs raw. In Python, `run(compress=...)` now defaults to `None`, which
  follows the setting.
- Add `ocura-oss note` and `ocura-oss tag`, which keep editable text and tags beside
  a finished run, and `runs --tag TAG`, which lists the runs carrying a tag. `show`
  returns the note, and `runs` returns each run's `tags`. A note can be changed and
  is not listed in a manifest, so it never alters a run's record or a retained
  manifest's result. 0.8 ignores the `notes/` directory.
- Add `notices` to JSON results when a command prints a `note:` line.

### Changed behaviour

- Show a command's output, and write it to its log, as the command writes it. `run`
  used to hold output back until 64 KiB had arrived or the command had exited.
- Keep an index of finished runs, so `runs` and `show` open only the records they
  return. `.ocura-oss/index.sqlite` is a cache built from the
  records: `verify` ignores it, deleting it loses nothing, and
  `ocura-oss settings index=off` or `OCURA_OSS_INDEX=off` turns it off. It uses the
  `sqlite3` module that ships with Python, so there is still no dependency.
- Report a record that needs a later version as `newer record` in `verify`, with
  integrity still ok, where 0.8 reported it as damage. `runs` leaves such a run out
  and counts it in `newer_runs`; runs branched from it are read as usual. A record may
  list what a reader needs in a `requires` array. `verify` checks a stream a later
  version adds under `streams` as it checks stdout.
- Report a log stored in an encoding this version does not read the same way,
  where 0.8 reported a missing log and an orphaned file.

## 0.8.0 - 2026-11-06

This release renames stored state and cannot read ledgers written by earlier versions.

- Use the names ledger, run, and branch point in stored state and JSON output, as
  0.7 did in Python. State is now `ledger.json`, `runs/`, and `branch-points/`; IDs
  start with `ledger-`, `run-`, and `branch-point-`, and logs are named for the run
  ID. JSON keys are `ledger_id`, `run_id`, `branch_point_id`, and
  `source_branch_point_id`, and `verify --json` counts `runs` and `branch_points`.
  Records carry schema version 3.
- Refuse state written by 0.5 to 0.7 (schema 2) with exit status 2 and a message
  to keep using `ocura-oss<0.8` for it or start a new ledger. The old directory is
  not modified, and there is no conversion.
- Remove the names 0.7 kept for compatibility: `Den`, `Atom`, `Chokepoint`, their
  attributes, fields, and keyword arguments, `load_atom()` and the other old
  `Store` methods, the `chokepoints` command, and the `--atom` option.
  `docs/naming-migration.md` maps each one to its replacement.

## 0.7.2 - 2026-11-02

- On Python 3.11 and 3.12, record a stop request that arrives between polls of the
  command as an interrupted run. It could instead end `run` with a traceback, leaving
  the attempt for `recover` and, on macOS, the command still running.

## 0.7.1 - 2026-11-02

This documentation release changes no code or record formats.

- Use full URLs for README links so they resolve on PyPI. The release check now
  reports relative links in a built package description.
- Show how to fetch the history inspector after installing from PyPI; the script
  is not in the distributions.
- Introduce opt-in log compression in the overview.
- Replace pre-release wording in the example guide that shipped in the 0.7.0 source
  distribution.

## 0.7.0 - 2026-11-01

- Keep the demo and history inspection as the primary example in the core
  repository. Move the autoregressive demonstration and its backend tests to the
  semi-permanent `examples/0.7` branch, alongside the CI-report and Dream examples.
  Link their setup and compatibility requirements from the use-case catalog.
- On Windows, `verify` no longer reports an unreadable attempt when a concurrent
  run finalizes while it reads; a read denied while the record still exists is
  retried briefly, and one denied throughout is still reported.
- Preserve both filenames and Windows error details when wrapping operating-system
  failures, and accept indexing-only command sequences supported by earlier callers.
- Add `run --from BRANCH_POINT_ID --reason TEXT -- COMMAND` and Python
  `run(..., source_branch_point_id=ID, reason=TEXT)` to create and execute a
  variation in one call. Parameters override the new child pathway's inherited
  labels; labels declared only on the source run are not copied. Existing run
  results, defaults, and the separate `branch`/`run --pathway` workflow remain unchanged. Input
  is checked before the child is created. A later storage or execution failure can
  leave the child in place; structured errors retain known child and source IDs for
  inspection and explicit continuation without automatic retries.
- Record a stop request arriving between process-polling timeouts as an interrupted
  run, stopping the command and retaining its evidence through the existing result
  interface.
- Add canonical public names `Ledger`, `RunRecord`, and `BranchPoint`; retain
  `Pathway` and the legacy `Den`, `Atom`, and `Chokepoint` class aliases. Add
  descriptive result properties, Store readers, source keywords, and the
  `branch-points` CLI alias and `--run` storage selector. Existing constructor
  fields, success JSON, schema-2 records, IDs, checksums, and retained manifests
  remain compatible.
- Add opt-in `--json-errors` for JSON results and structured failures, including
  argument errors, stable error categories, known run IDs, execution state, and
  recovery guidance. Existing `--json` behavior and exit statuses remain unchanged.
  `logs` still prints log bytes. Python `StoreError` exposes diagnostic fields too;
  `run()` errors that were `ValidationError` or `OSError` still are. A failure after launch directs
  callers to inspect retained attempts and runs before considering resubmission.
- Add an executable history inspection example for a fresh caller with only a
  ledger root. It includes failed retries, empty variations, unfinished attempts,
  and verified bounded log excerpts with original-content references. It never
  executes or recovers a workload. Update terminology and migration guidance.
- **Fixed:** validating a pathway no longer doubles its work for every branch
  generation. A history built by branching each run from the previous one made
  `run`, `branch`, `compare`, and `verify` take seconds after about ten generations
  and far longer after that. Each record is now validated once per operation.
- `ocura-oss --version` prints the installed version.
- `pathways` and `compare` read the atom records once per command, instead of
  once for every pathway or child pathway.
- Add `ocura-oss runs` and `Store.list_runs()`: finalized runs ordered by terminal
  record timestamp and ID, including failed retries, each with the `chokepoint_id`
  to branch from.
  Filter by pathway or outcome, page with `--limit` and `--after`, or list every
  match with `--all`. Each page counts the runs still unfinished, which can finish
  behind its cursor; a walk whose pages count none lists every finished run.
- Add `ocura-oss show` and `Store.inspect_run()`: one run with its pathway, terminal
  chokepoint, and the pathways branched from it. Command arguments are included
  only with `--command`. Neither command reads log contents.
- Add `--archive` to the commands that only read, and `Store(root, archive=True)`,
  to read a stable copy of a ledger without creating lock files. Archive mode
  refuses every change, and refuses a ledger with unfinished attempts, saying how
  to list and recover them.
- Add `ocura-oss logs`, `Store.open_verified_log()`, and `Store.log_info()`: a
  run's verified original log bytes, `--offset`/`--length` excerpts, and storage
  metadata with `--info` or `--json`.
- Add opt-in lossless log compression. `run --compress` (or `--compress-min-bytes N`)
  stores a run's captured logs of at least 1 MiB as gzip once it finishes, when that
  saves at least 10%; `compress` and `decompress` convert finalized logs, and
  `--dry-run` previews either. Logs stay raw by default. Records, IDs, digests, and
  retained manifests do not change, and every reader returns the original bytes.
  `run` and `show` print each log's current file, reported as `log_files` in JSON
  and by `Store.log_files()`, so standard gzip tools can open compressed logs.
  Ocura OSS 0.6 cannot read compressed logs: run `decompress` and `verify` before
  opening the ledger with it.
- Keep completed run results available when optional compression or log-path
  reporting fails. Interrupted compression reports a storage warning and leaves
  finalized evidence intact. Refused locks fail promptly for writes; verified
  reads can fall back to unlocked access where locks are unavailable.
- Support linked log directories when reporting storage paths, classify conversion
  failures by their underlying cause, and stop log output quietly when its reader
  closes the pipe.

## 0.6.0 - 2026-10-22

- **License:** Ocura OSS is now released under the Apache License 2.0. Versions 0.5.0
  and earlier remain under MPL-2.0. Contributions are accepted under Apache-2.0.
- `branch --from`, `compare --from`, and `run --pathway` accept a shortened ID: at
  least four of its leading hexadecimal characters, with or without the kind word.
  The prefix must match exactly one record; an ambiguous one is rejected with the
  matches listed. Output and records still carry full IDs. Add `Store.resolve_id()`.
  The Python workflow functions still take full IDs.
- **Changed:** a run now records its pathway's effective parameters together with
  its own, so a run on a branch no longer repeats the branch's `--param` values. A
  parameter declared on the run replaces the pathway's value for the same key. Before
  this release a run recorded only what it declared, plus any pathway parameter that
  `--substitute` used. `compare` therefore reports a child run's inherited labels
  under `run_parameters` where it previously reported none. Atoms already recorded
  are not changed.
- A command run where there is no state now names `ocura-oss init` in its error.
  When a directory above the root holds state, the error names that directory
  instead. State is never created implicitly.
- `ocura-oss run` now handles `SIGTERM`, `SIGHUP`, and Ctrl+Break on Windows as it
  handles the first Ctrl+C: the command is stopped and the run is recorded as
  `interrupted` with exit status 1. Before this release those requests ended the
  recorder, left an abandoned attempt, and left the command running. A signal the
  caller ignores, as under `nohup`, stays ignored. The Python `run()` function
  installs no signal handlers.
- **Changed:** a command no longer outlives a killed recorder on Windows or Linux.
  On Windows the operating system ends the command and the processes it started,
  and an interrupted run now ends those processes too. On Linux the kernel kills
  the command itself. On macOS the command still keeps running. A command that
  finishes on its own is not affected. See "When the recorder stops" in
  `docs/state-and-verification.md`.
- Documentation: the README and overview show what `compare` prints, say when a
  different tool is the better choice, and state how to remove the package's data.
- Add an optional, standalone tool to copy complete 0.4 ledgers into schema 2.
  It verifies the source, preserves IDs and log bytes, and writes a separate copy
  with a migration receipt. Download it from `tools/migrations/`; it is excluded
  from both the wheel and source distribution and adds no runtime dependencies.

## 0.5.0 - 2026-10-07

- **Breaking:** change the record format to schema version 2. State written by 0.4 and
  earlier is rejected with exit status 2 and left untouched; there is no migration. To
  keep using existing records, stay on 0.4 for that project (`ocura-oss<0.5`). To record
  with 0.5, move the old `.ocura-oss/` aside and run `ocura-oss init`. See "Upgrading
  from 0.4" in `docs/state-and-verification.md`. `Atom` log fields, `finished_at`, and `duration_seconds`
  may now be `None`, and `RunSummary.duration_seconds` may be `None`.
- Journal each run under `.ocura-oss/attempts/` before its command launches. An attempt
  whose recording process is interrupted twice or killed stays visible instead of leaving
  orphaned logs. Add `ocura-oss attempts` and `Store.list_attempts()` to list unfinished
  attempts as `running` or `abandoned`.
- Add `ocura-oss recover`, `recover()`, and `Store.recover()` to close abandoned attempts.
  One with no recorded outcome becomes an atom with the new `abandoned` outcome: its
  captured output is retained, and no finish time, duration, or return code is invented.
- Support several processes recording runs under one state root at once. `verify` and
  `compare` work while runs are in flight and report them as running rather than as damage.
  Of several concurrent `init` calls, exactly one succeeds.
- Report an atom that does not have exactly one chokepoint as a verification problem.
- Add `run --no-capture` and `run(capture=False)` to retain no stdout or stderr. The atom
  records `output_capture: none` instead of log paths.
- Add `run --mask-arg POSITION` and `run(masked_arguments=[...])` to store a placeholder for
  chosen command tokens while the command still receives the real values.
- Add `run --substitute` and `run(substitute=True)` to replace `{KEY}` in command tokens
  with declared or pathway parameter values and record every parameter used, so one
  declaration both labels and configures a run.
- Add opt-in launch context: `run --context` records the platform and the git revision and
  dirty state, and `run --context-file PATH` records a file's size and SHA-256. Nothing is
  queried, executed, or read for context unless requested.
- Add `ocura-oss manifest`, `verify --against FILE`, and `verify(against=...)`. A manifest
  kept outside the state detects records later rewritten together with their checksums.
  `verify` also reports a digest of the manifest.
- State how the format evolves: readers ignore payload fields they do not recognize, so a
  schema version can gain optional fields without another break.
- Publish releases from GitHub Actions through PyPI Trusted Publishing.
- Keep the core runtime dependency-free.

## 0.4.0 - 2026-09-16

- Add `Store.read_verified_log()` to read stdout or stderr as bytes and verify
  their exact byte count and SHA-256 digest against the stored atom. Update the
  autoregressive report to use this method when consuming its saved output.

## 0.3.0 - 2026-09-08

- Add `init --json` and `run --json` for complete machine-readable command workflows.
  Execution JSON retains the existing exit codes and keeps subprocess output in logs.
- Escape Unicode in CLI JSON so paths and labels round-trip on legacy Windows encodings.
- Add a small repository-only autoregressive character-model example with optional PyTorch and JAX
  backends, an optional local Ray Core executor, a baseline/variant experiment,
  and a report reconstructed from saved evidence. Example scripts, requirements, and
  tests are excluded from both package distributions; documentation links to the repository.
- Explain local experiment workflows for terminal users, scripts, and AI agents;
  clarify recorded parameter labels and provide a repository CLI reference.
- Keep the core runtime dependency-free and preserve the existing state format.

## 0.2.2 - 2026-08-24

- Make automatic comparison select the newest chokepoint that has child pathways, while preserving `no_branch` for states with no branches.
- Retain valid log references during verification so checksum-mismatched logs receive one accurate problem report.

## 0.2.1 - 2026-08-24

- Point package metadata and repository documentation to the hosted Ocura OSS reference at `https://ocuna-ai.com/docs`.

## 0.2.0 - 2026-08-24

- Add a provisional typed Python API for initialization, execution, branching, comparison, verification, and demonstration.
- Export `Store` as the low-level state initialization, inspection, log-resolution, and verification interface; direct record writers remain internal.
- Publish a `py.typed` marker and package API reference.

## 0.1.1 - 2026-08-24

- Correct the installation guidance for the published PyPI package.

## 0.1.0 - 2026-08-24

- Initial public research package for recording, branching, verifying, and comparing trusted local command runs.
