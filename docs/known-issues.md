# Known issues

Version 0.10.0.

Open bugs in this release of Ocura OSS and how to avoid them. Updated 2026-12-25.

| Issue | Affects | Fix |
| --- | --- | --- |
| [A log can miss the end of the output](#a-log-can-miss-the-end-of-the-output) | All platforms | Next release for a paused display |
| [`python` can start outside your virtual environment](#python-can-start-outside-your-virtual-environment) | Windows | Next release for `python` on `PATH` |
| [A full disk can end the command](#a-full-disk-can-end-the-command) | All platforms | Next release |
| [A reader that stops early changes the exit status](#a-reader-that-stops-early-changes-the-exit-status) | All platforms | Next release for plain text |
| [An empty pathway ID selects the default](#an-empty-pathway-id-selects-the-default) | All platforms | None yet |
| [An unfinished run can appear in a comparison](#an-unfinished-run-can-appear-in-a-comparison) | All platforms | None yet |
| [MCP can report the wrong run status](#mcp-can-report-the-wrong-run-status) | All platforms | None yet |
| [An export can be incomplete despite exit status 0](#an-export-can-be-incomplete-despite-exit-status-0) | Linux | None yet |
| [Redirected text can end in `UnicodeEncodeError`](#redirected-text-can-end-in-unicodeencodeerror) | Windows, Python 3.14 and earlier | None yet |
| [`Select-Object -First` ends the run](#select-object--first-ends-the-run) | Windows PowerShell | No fix possible |

## A log can miss the end of the output

`run` shows a command's output and saves it at the same time. If whatever shows the
output stops reading, the log stops as well. Five seconds after the command has ended,
`run` gives up, saves the run as complete, and can crash. This happens with a pager left
on its first page, as in `ocura-oss run -- COMMAND | less`, and in a terminal paused with
Ctrl+S. `verify` reports such a run as fine, because the log was already short when its
checksum was made.

The same loss can happen if a write to the log stalls while more output waits in the
pipe. If reading the pipe fails, even a run lasting less than five seconds can lose
output.

**Use `--quiet` or `--json`** to let the command write directly to its logs. Read them
afterwards.

```console
ocura-oss run --quiet -- COMMAND
ocura-oss logs RUN_ID | less
```

**Check earlier runs** with `ocura-oss logs RUN_ID --tail 20`. Look for the command's
expected final line or check an independent record of how much output it wrote.

## `python` can start outside your virtual environment

On Windows, `ocura-oss run -- python train.py` runs the base Python that your
environment was made from, even when the environment is active. This happens with
environments made by `venv` or `uv`. A package installed only in the environment is then
missing, or another version of it is used. `run()` in Python and `mcp --allow-run python`
do the same. To see which Python starts:

```console
ocura-oss run -- python -c "import sys; print(sys.prefix)"
```

With `--root`, a relative path such as `.venv\Scripts\python.exe` can select the
environment in the directory you started from while the command runs in the other project.

**Use the full path** to the intended Python. In PowerShell, with that environment active,
you can get it from `Get-Command`.

```powershell
ocura-oss run -- (Get-Command python).Source train.py
```

A batch file, such as `npm`, is not found by its short name either. Write `npm.cmd`.

## A full disk can end the command

If a log can take no more while `run` shows the output, `run` closes the command's
output. That happens on a full disk or past a file-size limit. The command then fails the
next time it prints, although it could have finished without its log. The run is recorded
as failed, or is left unfinished.

**Avoid it:** check the free space before a long run, or pass `--no-capture` if you do
not need the log.

## A reader that stops early changes the exit status

With `ocura-oss run -- COMMAND | head`, `run` exits with status 120 once `head` has its
lines, whatever the command returned. The run is still recorded with the command's own
result. If the reader has already gone when `run` starts, the command does not run at all.

With `--json` or `--json-errors`, the command can finish and be recorded even if the
reader was already gone. A successful command and a failed one can both give status 120.

**Read the whole JSON response** or run with `--quiet` and use `ocura-oss logs RUN_ID | head`.
After status 120, check `ocura-oss runs --all` and `ocura-oss attempts` before retrying.

## An empty pathway ID selects the default

If a script passes `--pathway=` to `ocura-oss run`, the command starts on the default
pathway and inherits its labels. The same happens with `pathway_id=""` in Python or
`"pathway": ""` in an MCP `run` request.

**Check the ID before starting work.** Stop the script if a required ID is empty.
Use `ocura-oss pathways` to find the intended ID. Omit the option to use the default.

## An unfinished run can appear in a comparison

If recording stops after saving a child run but before saving its branch point,
`ocura-oss compare --from BRANCH_POINT_ID` can include the child and report `ready`.
The child is still missing from `ocura-oss runs`.

**Check `ocura-oss attempts` before using the comparison.** Wait for live runs to
finish. Once all abandoned commands have stopped, run `ocura-oss recover`, then
`ocura-oss verify` and repeat the comparison.

## MCP can report the wrong run status

When the MCP server allows `run`, two replies can be misleading.

- If a check before launch takes longer than ten seconds and then fails, `run` can
  report `running` without a run ID. The command never started, so there is no ID for
  `wait` or `stop`.
- With `PYTHONIOENCODING` set to `utf-16`, `utf-16-le` or `utf-32-le`, `run` can report
  `unknown` for `execution` after the command finished and was recorded. Leave the
  variable unset or set it to `utf-8` when starting the server.

**Check before retrying.** Use `ocura-oss runs --all` and `ocura-oss attempts` in
the same project. Inspect a matching run with `ocura-oss show RUN_ID` to avoid
starting the work twice.

## An export can be incomplete despite exit status 0

With unbuffered output (`python -u` or `PYTHONUNBUFFERED=1`), `ocura-oss logs RUN_ID`
can write only part of a log and still exit successfully if the destination reaches
a file size limit or a nonblocking pipe fills up. The saved log stays intact.
A full nonblocking pipe can also truncate a large `show RUN_ID --command --json`
response without changing the exit status.

**Use a blocking destination** with room for the output. Parse JSON before accepting
it. For a whole log, compare the copy's byte count and SHA-256 with `original_bytes`
and `sha256` from `ocura-oss logs RUN_ID --json` for the same stream.

## Redirected text can end in `UnicodeEncodeError`

On Windows with Python 3.14 or earlier, `show`, `pathways` and `compare` can stop with
this error when their output goes to a file or another program. It happens when a label or
a reason holds a character that the system's code page lacks, such as `→`. With such a
character in the project path, `init` can create the ledger and then fail to print its
location. The records are unaffected.

**Avoid it:** set the environment variable `PYTHONUTF8=1`, or use `--json`.

## `Select-Object -First` ends the run

Windows PowerShell ends any program as soon as `Select-Object -First` has its lines. In
`ocura-oss run -- COMMAND | Select-Object -First 5`, that stops the command too and leaves
the run unfinished. With `-First 1`, a paused copy of the command can stay behind as well,
which you can end in Task Manager. A later release cannot change what PowerShell does.

**Avoid it:** run without it, then use `ocura-oss logs RUN_ID | Select-Object -First 5`.
`ocura-oss recover` closes a run that was left unfinished.

## Report a bug

Open an [issue](https://github.com/Protention/ocura-oss/issues) with your operating system
and Python version, the command, what you expected, and what happened. Remove secrets from
commands and logs first. Report a security problem
[privately](../SECURITY.md#reporting-a-vulnerability). This page does not list those before
a fix is released.
