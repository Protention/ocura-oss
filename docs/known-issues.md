# Known issues

Version 0.11.0.

One PowerShell limitation remains in Ocura OSS 0.11.0. If you used 0.10.0 or earlier,
[check your older runs and exports](#runs-recorded-by-earlier-releases). Updated 2026-12-29.

| Issue | Affects | Fix |
| --- | --- | --- |
| [`Select-Object -First` ends the run](#select-object--first-ends-the-run) | PowerShell, except version 7 on Windows | Shell limitation |

## `Select-Object -First` ends the run

PowerShell ends a program as soon as `Select-Object -First` has its lines. In
`ocura-oss run -- COMMAND | Select-Object -First 5`, that stops the command too and leaves
the run unfinished. PowerShell 7 on Windows lets the run finish. In Windows PowerShell
5.1, `-First 1` can also leave a paused copy of the command behind.

**Let the command finish** and then use `ocura-oss logs RUN_ID | Select-Object -First 5`.
If recording stopped early, check that the command has stopped before running
`ocura-oss recover` to close the abandoned attempt.

## Runs recorded by earlier releases

0.11.0 fixes the following issues for new work. Upgrading leaves your existing
records, logs and exported files unchanged.

### A log can miss the end of the output

If whatever showed a run's output stopped reading, the run was saved as complete without
the rest of its log. That happened with a pager left on its first page, as in
`ocura-oss run -- COMMAND | less`, and in a terminal paused with Ctrl+S. `verify` reports
such a run as fine, because the log was already short when its checksum was made.

`run` waited five seconds before it gave up, and they are part of the recorded duration.
A long stall writing the log could have the same effect. A failed pipe read could
lose output even on a shorter run. If the ending matters, check for a known final
line with `ocura-oss logs RUN_ID --tail 20` or compare with an independent copy.

### A full disk can end the command

If a log could take no more while `run` showed the output, `run` closed the command's
output, and the command failed the next time it printed. The run can be recorded as failed
for that reason alone. Its stderr log then often ends with a broken pipe error, which
`ocura-oss logs RUN_ID --stream stderr --tail 5` shows.

### `python` can start outside your virtual environment

On Windows, `ocura-oss run -- python train.py` ran the base Python that the environment was
made from, even when the environment was active. With `--root`, a relative executable
path could select the environment in the caller's directory. Check the program's own
output for its interpreter path or package versions before relying on the result.

### A reader that stops early changes the exit status

A closed pipe could give `run` status 120 even after the command finished. Check
`ocura-oss runs --all` and `ocura-oss attempts` before retrying. A recorded run keeps
the command's own result.

### An empty pathway ID selects the default

An empty ID could start work on the default pathway and inherit its labels. If a script
could have passed an empty ID, inspect the pathway and parameters with `ocura-oss show RUN_ID`.

### An unfinished run can appear in a comparison

`compare --from` could report `ready` before a child run had its terminal branch point.
Check `ocura-oss attempts`. Wait for active runs to finish. Once all abandoned commands
have stopped, run `ocura-oss recover`, then `ocura-oss verify` and repeat the comparison.

### MCP can report the wrong run status

A slow refusal could return `running` without an ID. With some UTF-16 or UTF-32
settings, MCP could report `unknown` after a command finished. Check `ocura-oss runs --all`
and `ocura-oss attempts` in the same project before starting the work again.

### An export can be incomplete despite exit status 0

On Linux, an unbuffered write to a full or nonblocking destination could truncate a
log copy or JSON response. Export again to a blocking destination with enough space.
Check a whole log copy against `original_bytes` and `sha256` from
`ocura-oss logs RUN_ID --json` for the same stream.

### Redirected text can end in `UnicodeEncodeError`

Windows could fail to print a character after completing the operation. For example,
`init` could create the ledger and then fail to print its path. Check the existing
ledger with `ocura-oss verify --json` before retrying.

## Report a bug

Open an [issue](https://github.com/Protention/ocura-oss/issues) with your operating system
and Python version, the command, what you expected, and what happened. Remove secrets from
commands and logs first. Report a security problem
[privately](../SECURITY.md#reporting-a-vulnerability). This page does not list those before
a fix is released.
