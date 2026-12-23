# Known issues

Version 0.10.0.

Open bugs in Ocura OSS, and how to avoid each one until it is fixed. They affect every
release so far. Updated 2026-12-23.

| Issue | Affects | Fix |
| --- | --- | --- |
| [A log can miss the end of the output](#a-log-can-miss-the-end-of-the-output) | All platforms | Next release |
| [`python` can start outside your virtual environment](#python-can-start-outside-your-virtual-environment) | Windows | Next release |
| [A full disk can end the command](#a-full-disk-can-end-the-command) | All platforms | Next release |
| [A reader that stops early changes the exit status](#a-reader-that-stops-early-changes-the-exit-status) | All platforms | Next release |
| [Redirected text can end in `UnicodeEncodeError`](#redirected-text-can-end-in-unicodeencodeerror) | Windows, Python 3.14 and earlier | None yet |
| [`Select-Object -First` ends the run](#select-object--first-ends-the-run) | Windows PowerShell | No fix possible |

## A log can miss the end of the output

`run` shows a command's output and saves it at the same time. If whatever shows the
output stops reading, the log stops as well. Five seconds after the command has ended,
`run` gives up, saves the run as complete, and can crash. This happens with a pager left
on its first page, as in `ocura-oss run -- COMMAND | less`, and in a terminal paused with
Ctrl+S. `verify` reports such a run as fine, because the log was already short when its
checksum was made.

**Avoid it:** add `--quiet`, and read the log afterwards. The command then writes its log
itself, so nothing can hold it up. `--json` has the same effect.

```console
ocura-oss run --quiet -- COMMAND
ocura-oss logs RUN_ID | less
```

**Check earlier runs:** the five seconds are part of the recorded duration, so a run
recorded as shorter than that is not affected. For a longer one, see whether its log ends
as it should, with `ocura-oss logs RUN_ID --tail 20`.

## `python` can start outside your virtual environment

On Windows, `ocura-oss run -- python train.py` runs the base Python that your
environment was made from, even when the environment is active. This happens with
environments made by `venv` or `uv`. A package installed only in the environment is then
missing, or another version of it is used. `run()` in Python and `mcp --allow-run python`
do the same. To see which Python starts:

```console
ocura-oss run -- python -c "import sys; print(sys.prefix)"
```

**Avoid it:** name the environment's own Python, in either of these ways.

```powershell
ocura-oss run -- .venv\Scripts\python.exe train.py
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

**Avoid it:** run with `--quiet`, then use `ocura-oss logs RUN_ID | head`.

## Redirected text can end in `UnicodeEncodeError`

On Windows with Python 3.14 or earlier, `show`, `pathways` and `compare` can stop with
this error when their output goes to a file or another program. It happens when a label or
a reason holds a character that the system's code page lacks, such as `→`. The records are
not affected.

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
