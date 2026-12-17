# Security

Ocura OSS runs trusted local commands directly on your machine. It does not sandbox commands, restrict network access, or isolate child processes.

## Before you record

**Ordinary runs save arguments and output.** Keep credentials out of command
lines, labels, branch reasons, notes and tags. Use your program's secure input
mechanism. `--mask-arg` hides a position in the recorded command. A program that
prints the same value can put it into both logs and terminal scrollback.
`--no-capture --quiet` prevents Ocura OSS from saving or streaming that output.
It still records arguments and labels.

The **checkout build** adds the following controls after 0.9.0.

- Use `run --minimal` on the unlabeled default pathway when the outcome and
  timing suffice. The recorder masks all command tokens before journaling and
  skips output, labels, launch context and project readings. Arguments are still
  visible to the shell, operating system and child program.
- Review each entry in `ocura-oss.toml` before enabling `--observe`. A name
  check can miss a sensitive value. The mapping file itself can override a name
  warning. For automation, supply the digest you reviewed separately with
  `--observe-sha256`. This covers the mapping file alone.
- Treat a ledger as private even if your last run was minimal. Records, the
  search index, temporary reports, logs and backups can include sensitive data.
  Connected MCP clients can request details. Archive mode still permits reads.
- `ocura-oss ext NAME` runs another installed package's code as you. Review a package
  before you install it.
- `ocura-oss mcp --allow-run` lets the client start the commands you name, as you,
  with any further arguments. It does not sandbox them. Name a specific script.

See [recording controls and limits](docs/state-and-verification.md#keeping-sensitive-values-out-of-records)
and [OWASP's guidance on data to exclude from logs](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html#data-to-exclude).

## Check access and retention

Use a private project directory and check who can read `.ocura-oss/`, its
backups and the system temporary directory. The checkout build requests owner
access for new directories (`0700`) and new POSIX records, logs and index files
(`0600`). Existing directories and files keep their permissions. On Windows,
file access depends on directory permissions. Python added restricted directory
creation in [3.11.10](https://docs.python.org/3.11/library/os.html#os.mkdir)
and [3.12.4](https://docs.python.org/3.12/library/os.html#os.mkdir), and
[3.13 and later](https://docs.python.org/3.13/library/os.html#os.mkdir) support it.
Older patch releases can inherit the parent's access rules. Check the actual
permissions on shared filesystems.

Keep histories only as long as you need them. New recording choices leave
earlier records intact. Git ignore rules do not affect tracked files or
backups. If a credential was exposed, [revoke or rotate it first](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository).
Restrict access, then check histories, terminal output, logs, agent transcripts,
Git and copies you shared. Avoid posting raw examples. Editing a verified record
or log in place breaks its integrity checks.

## Reporting a vulnerability

Please do not open a public issue with exploitable details. Use [GitHub private vulnerability reporting](https://github.com/Protention/ocura-oss/security/advisories/new) when it is available.

If private reporting is unavailable, open a minimal issue asking for a private contact channel. Do not include the vulnerability details in that issue.

A useful report includes the affected version, operating system, Python version, expected security boundary, observed behavior, and a minimal reproduction that contains no credentials or private data.

## Scope

Reports about record or log path escapes, verification bypasses, command-summary disclosure, unsafe process handling, or package integrity are in scope.

Direct command execution, inherited network access, and the absence of hostile-code containment are documented boundaries rather than sandbox vulnerabilities.
