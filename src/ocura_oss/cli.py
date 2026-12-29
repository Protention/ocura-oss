# SPDX-License-Identifier: Apache-2.0

"""Argparse wiring, exit-code mapping, concise text views, and JSON summaries."""

from __future__ import annotations

import argparse
import contextlib
import errno
import io
import json
import os
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any, BinaryIO, NoReturn, TextIO

from ocura_oss import (
    __version__,
    api,
    branching,
    demo,
    logstorage,
    model,
    runner,
    store,
    supervise,
)
from ocura_oss.errors import (
    ExecutionState,
    StoreError,
    reader_stopped,
    recovery_action,
    with_execution,
)
from ocura_oss.model import ModelError

EXIT_OK = 0
EXIT_COMMAND_FAILED = 1
EXIT_INVALID = 2
EXIT_LAUNCH_FAILED = 3


class _ParserError(Exception):
    """An already printed argument error in opt-in structured mode."""


class _ArgumentParser(argparse.ArgumentParser):
    structured_errors = False

    def error(self, message: str) -> NoReturn:
        if not self.structured_errors:
            super().error(message)
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        raise _ParserError(message)

    def parse_known_args(self, args: Any = None, namespace: Any = None) -> Any:
        if args is not None and self._subparsers is None:  # One command's own arguments.
            args = self._options_first(list(args))
        return super().parse_known_args(args, namespace)

    def _options_first(self, tokens: list[str]) -> list[str]:
        """Move options ahead of the other arguments, so they can be given in any order.

        argparse fills every positional from the first one it meets, so in
        ``compare A --root . B`` it has no place left for B.
        """
        end = tokens.index("--") if "--" in tokens else len(tokens)
        known = {name: item.nargs != 0 for item in self._actions for name in item.option_strings}
        options: list[str] = []
        others: list[str] = []
        rest = iter(tokens[:end])
        for token in rest:
            name, equals, _ = token.partition("=")
            matches = [name] if name in known else []
            if not matches and name.startswith("--"):  # argparse accepts a unique prefix.
                matches = [option for option in known if option.startswith(name)]
            if not matches:
                others.append(token)  # Such as a note that starts with a dash.
                continue
            options.append(token)
            if not equals and known[matches[0]]:
                value = next(rest, None)
                if value is None:
                    return tokens  # argparse reports the missing value.
                options.append(value)
        return options + others + tokens[end:]


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    command_tail: list[str] = []
    ext = next((place for place, token in enumerate(raw) if token != "--json-errors"), 0)
    if raw[ext : ext + 1] == ["ext"]:
        # What follows the command's name is its own, including --help and --.
        rest = enumerate(raw[ext + 1 :], ext + 2)
        named = (place for place, token in rest if not token.startswith("-"))
        end = next(named, len(raw))
        raw, command_tail = raw[:end], raw[end:]
    separator = raw.index("--") if "--" in raw else len(raw)
    options = raw[:separator]
    json_errors = "--json-errors" in options
    # Never interpret a child command's options. Accept the opt-in before or
    # after the subcommand without letting a subparser default overwrite it.
    raw = [token for token in options if token != "--json-errors"] + raw[separator:]
    parser = _build_parser(json_errors=json_errors)
    is_run = bool(raw and raw[0] == "run")
    try:
        if is_run:
            separator = raw.index("--") if "--" in raw else len(raw)
            head = raw[:separator]
            wants_help = "-h" in head or "--help" in head
            if "--" not in raw and not wants_help:
                message = (
                    "put the command after -- so its flags are not"
                    " interpreted by ocura-oss; for example:"
                )
                print(f"error: {message}", file=sys.stderr)
                print("  ocura-oss run -- python script.py", file=sys.stderr)
                if json_errors:
                    _emit_error(StoreError(message, code="invalid_input", execution="not_started"))
                return EXIT_INVALID
            command_tail = raw[separator + 1 :]
            args = parser.parse_args(head)
            if args.observe and "--observe" not in head:
                parser.error("spell --observe in full to read project mappings")
        else:
            args = parser.parse_args(raw)
    except _ParserError as exc:
        _emit_error(
            StoreError(
                str(exc),
                code="invalid_input",
                execution="not_started" if is_run else "not_applicable",
            )
        )
        return EXIT_INVALID
    json_errors = json_errors or args.json_errors
    # For logs, --json selects metadata instead of the log bytes.
    if json_errors and args.command_name != "logs":
        args.json = True
    retained = False
    try:
        _NOTICES[:] = _ledger_notices(args)
        for notice in _NOTICES:
            _say(f"note: {notice}")
        # Only built-in reports own stdout. Keep command and protocol streams intact.
        if args.command_name in ("run", "mcp", "ext") or args.json:
            return _dispatch(args, command_tail)
        with _report_stream(sys.stdout) as out, contextlib.redirect_stdout(out):
            return _dispatch(args, command_tail)
    except (StoreError, ModelError, OSError) as exc:
        error = exc if isinstance(exc, StoreError) else with_execution(exc, "not_applicable", {})
    except RecursionError:
        message = "state lineage is too deeply nested to verify; the state directory may be corrupt"
        error = StoreError(message, code="integrity_error")
    except demo.DemoError as exc:
        error = StoreError(f"demo step '{exc.step}' failed: {exc.message}", execution="unknown")
        retained = True
    _say(f"error: {_one_line(str(error))}")
    if retained:
        _say("the demo directory was retained")
    if json_errors:
        _emit_error(error, command=args.command_name)
    return EXIT_INVALID


def _build_parser(*, json_errors: bool = False) -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="ocura-oss",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "A local execution ledger: record a baseline, branch, rerun, and "
            "compare. Use the CLI from your terminal, scripts, or an AI agent. "
            "Commands inherit your execution environment's permissions."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command_name", required=True)

    init_parser = subparsers.add_parser(
        "init",
        help="create a project ledger and a default pathway",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Creates a project ledger and its default line of work (pathway)"
            " under ROOT/.ocura-oss/."
            " Returns exit code 2 if state already exists."
        ),
    )
    init_parser.add_argument(
        "--root",
        default=None,
        metavar="PATH",
        help="project root directory (default: current directory)",
    )
    init_parser.add_argument(
        "--name",
        default="ocura-oss",
        metavar="NAME",
        help="name recorded in the project ledger (default: ocura-oss)",
    )
    init_parser.add_argument(
        "--json", action="store_true", help="print project paths and IDs as JSON"
    )

    run_parser = subparsers.add_parser(
        "run",
        help="run one command and record evidence",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Runs COMMAND directly with shell=False, the project root as working"
            " directory. Ordinary runs save arguments and stdout/stderr. Use --minimal"
            " for a result without command text or output. Project mappings are off"
            " unless you specify --observe. Put run's options before --.\n"
            "Example: ocura-oss run --pathway ID --param batch=2 -- python script.py --batch 2\n"
            "To create and run a variation in one step, use --from BRANCH_POINT_ID"
            " --reason TEXT instead of --pathway. --param then sets the new"
            " pathway's labels, inherited by its run.\n"
            "Parameters are recorded labels; pass actual inputs to COMMAND. A run"
            " also records its pathway's parameters, so a run on a branch does"
            " not repeat them.\n"
            "By default, output streams to the terminal and is saved under"
            " .ocura-oss/logs/. If you press Ctrl+C, or this"
            " process is asked to stop (SIGTERM, SIGHUP, or Ctrl+Break), the"
            " command is stopped and the partial attempt is still recorded as"
            " interrupted evidence; a second"
            " Ctrl+C exits immediately and leaves the attempt unfinished until"
            " `ocura-oss recover` closes it. With --json, stdout contains"
            " one result object and captured output stays in the logs.\n"
            "Use --no-capture --quiet to skip logs and terminal streaming."
            " --mask-arg hides one command token. Its value can still appear in"
            " labels or output. With --compress,"
            " captured logs of at least 1 MiB are stored as gzip after finalization"
            " when that saves at least 10%; `ocura-oss logs ID` reads either form.\n"
            "With --substitute, write {KEY} in COMMAND to pass a parameter's value"
            " and record it from one declaration: --param batch=4 --substitute --"
            ' python train.py --batch "{batch}". Quote the placeholder in PowerShell.\n'
            "Exit codes: 0 passed, 1 command failed or was interrupted,"
            " 3 could not launch; each finalized attempt has a branch point."
        ),
    )
    run_parser.add_argument(
        "--root",
        default=None,
        metavar="PATH",
        help="project root directory (default: current directory)",
    )
    run_parser.add_argument(
        "--pathway",
        default=None,
        metavar="ID",
        help=(
            "pathway to attach evidence to, as a full id or a unique prefix"
            " (default: the project's default pathway)"
        ),
    )
    run_parser.add_argument(
        "--from",
        dest="source_branch_point",
        default=None,
        metavar="ID",
        help="create a child from this verified branch point (full ID or unique prefix)",
    )
    run_parser.add_argument(
        "--reason",
        default=None,
        metavar="TEXT",
        help="reason for the new variation; required with --from",
    )
    run_parser.add_argument(
        "--param",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help=(
            "record a parameter label (not passed to COMMAND); replaces the"
            " pathway's value for the same key; with --from, sets the new"
            " pathway's labels; repeatable"
        ),
    )
    run_parser.add_argument(
        "--quiet",
        action="store_true",
        help="do not stream the command's output to the terminal",
    )
    run_parser.add_argument(
        "--json",
        action="store_true",
        help="print one JSON result without streaming command output",
    )
    run_parser.add_argument(
        "--minimal",
        action="store_true",
        help="mask all command tokens and disable logs and streaming on the default pathway."
        " Excludes labels, new branches, substitution, mappings and context",
    )
    # For `mcp`, which needs the run's ID before the result: one line of JSON at launch.
    run_parser.add_argument("--announce", action="store_true", help=argparse.SUPPRESS)
    observation = run_parser.add_mutually_exclusive_group()
    observation.add_argument(
        "--observe",
        action="store_true",
        help="save values from the matching ocura-oss.toml section, even without logs. "
        "Run summaries show counts. The show command reveals stored values",
    )
    observation.add_argument(
        "--no-observe",
        dest="observe",
        action="store_false",
        help="skip ocura-oss.toml and its mapped values (default)",
    )
    run_parser.set_defaults(observe=False)
    run_parser.add_argument(
        "--observe-sha256",
        metavar="DIGEST",
        help="with --observe, require the reviewed SHA-256 of the exact ocura-oss.toml bytes",
    )
    run_parser.add_argument(
        "--no-capture",
        action="store_true",
        help="retain no stdout or stderr (--observe still records mapped values)",
    )
    run_parser.add_argument(
        "--compress",
        action=argparse.BooleanOptionalAction,
        help="store this run's large captured logs as gzip after finalization;"
        " the project's `compress` setting decides when neither is given",
    )
    run_parser.add_argument(
        "--compress-min-bytes",
        type=int,
        default=None,
        metavar="N",
        help="minimum original log size to compress (default: 1048576); implies --compress",
    )
    run_parser.add_argument(
        "--mask-arg",
        action="append",
        default=[],
        type=int,
        metavar="POSITION",
        help=(
            "record a placeholder instead of the COMMAND token at this zero-based"
            " position; COMMAND still receives the real value; repeatable"
        ),
    )
    run_parser.add_argument(
        "--substitute",
        action="store_true",
        help=(
            "replace {KEY} in COMMAND tokens with that parameter's value, from --param"
            " and then the pathway; write {{ or }} for a literal brace"
        ),
    )
    run_parser.add_argument(
        "--context",
        action="store_true",
        help="record the platform and the git revision and dirty state at launch",
    )
    run_parser.add_argument(
        "--context-file",
        action="append",
        default=[],
        metavar="PATH",
        help="record the size and SHA-256 of this file at launch; repeatable",
    )
    run_parser.add_argument(
        "command",
        nargs="*",
        metavar="COMMAND",
        help="command tokens after -- (required); executed verbatim",
    )

    runs_parser = subparsers.add_parser(
        "runs", help="page recorded runs, newest first, without reading logs"
    )
    runs_parser.add_argument("--pathway", metavar="ID", help="only runs on this pathway")
    runs_parser.add_argument("--outcome", choices=[item.value for item in model.Outcome])
    runs_parser.add_argument("--tag", metavar="TAG", help="only runs carrying this tag")
    runs_parser.add_argument(
        "--observed",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="match a value (KEY=8, KEY=32,64, KEY=1e-5..3e-4, or KEY=3e-4~5%%)."
        " Repeat for several. Results flag mixed sources or types on this page",
    )
    runs_parser.add_argument(
        "--after", metavar="ID", help="continue after this branch point: a page's next_after"
    )
    runs_parser.add_argument(
        "--oldest-first",
        action="store_true",
        help="reverse the order; with --after, list the runs that finished since",
    )
    page_size = runs_parser.add_mutually_exclusive_group()
    page_size.add_argument(
        "--limit", type=int, default=100, help="page size, 1 to 1000 (default: 100)"
    )
    page_size.add_argument("--all", action="store_true", help="list every match")
    runs_parser.add_argument(
        "--command", action="store_true", help="also include recorded arguments"
    )
    runs_parser.add_argument("--root", default=None, metavar="PATH", help="project root directory")
    runs_parser.add_argument(
        "--json", action="store_true", help="print a JSON page and next_after ID"
    )

    show_parser = subparsers.add_parser(
        "show", help="inspect a run, its reason and log identities without reading logs"
    )
    show_parser.add_argument("run", metavar="ID", help="run ID (run-...) or unique prefix")
    show_parser.add_argument(
        "--command", action="store_true", help="also include recorded arguments"
    )
    show_parser.add_argument("--root", default=None, metavar="PATH", help="project root directory")
    show_parser.add_argument("--json", action="store_true", help="print machine-readable JSON")

    note_parser = subparsers.add_parser(
        "note",
        help="show, set, or clear a finished run's editable note",
        description=(
            "With TEXT, replaces the run's note; with --clear, removes it; with neither,"
            " prints the note and tags. A note is commentary kept beside the run record:"
            " it can be changed, keeps no earlier text, and is not part of a manifest."
        ),
    )
    note_parser.add_argument("run", metavar="ID", help="run ID (run-...) or unique prefix")
    note_text = note_parser.add_mutually_exclusive_group()
    note_text.add_argument("text", nargs="?", metavar="TEXT", help="the new note text")
    note_text.add_argument("--clear", action="store_true", help="remove the note text")
    tag_parser = subparsers.add_parser(
        "tag",
        help="add tags to a finished run, or remove them",
        description=(
            "Adds each TAG to the run, or removes it with --remove. Tags are part of the"
            " run's editable note; `runs --tag TAG` lists the runs carrying one."
        ),
    )
    tag_parser.add_argument("run", metavar="ID", help="run ID (run-...) or unique prefix")
    tag_parser.add_argument("tags", nargs="+", metavar="TAG", help="letters, digits, _ . -")
    tag_parser.add_argument("--remove", action="store_true", help="remove the tags instead")
    for note_command in (note_parser, tag_parser):
        note_command.add_argument(
            "--root", default=None, metavar="PATH", help="project root directory"
        )
        note_command.add_argument("--json", action="store_true", help="print the note as JSON")

    pathways_parser = subparsers.add_parser(
        "pathways",
        help="list pathways oldest first",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Lists each line of work (pathway): parent, source branch point, creation"
            " time, reason, declared parameters, and whether terminal evidence"
            " is attached."
        ),
    )
    pathways_parser.add_argument(
        "--root",
        default=None,
        metavar="PATH",
        help="project root directory (default: current directory)",
    )
    pathways_parser.add_argument(
        "--json", action="store_true", help="print machine-readable JSON instead of text"
    )

    branch_points_parser = subparsers.add_parser(
        "branch-points",
        help="list branch points newest first",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Lists terminal evidence that can identify the source of a variation."
            " Existing branch-point-... IDs remain valid; a branch point does not"
            " restore files, processes, or model state. Never includes commands or log contents."
        ),
    )
    branch_points_parser.add_argument(
        "--root",
        default=None,
        metavar="PATH",
        help="project root directory (default: current directory)",
    )
    branch_points_parser.add_argument(
        "--json", action="store_true", help="print machine-readable JSON instead of text"
    )

    branch_parser = subparsers.add_parser(
        "branch",
        help="create a variation from a branch point",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Records a child pathway whose effective parameters are the parent's"
            " plus your overrides. Metadata only: no workspace, artifact, or"
            " process is copied or rewound. Returns exit code 2 for missing,"
            " checksum-mismatched, nonterminal, nonbranchable, or unverifiable sources.\n"
            "An id may be shortened to a unique prefix of at least 4 hexadecimal"
            " characters, such as branch-point-447c or 447c."
        ),
    )
    branch_parser.add_argument(
        "--from",
        dest="source",
        required=True,
        metavar="BRANCH_POINT_ID",
        help=(
            "source branch point: an existing branch-point-... ID or unique prefix"
            " (see branch-points)"
        ),
    )
    branch_parser.add_argument(
        "--reason", required=True, metavar="TEXT", help="why this branch exists (nonblank)"
    )
    branch_parser.add_argument(
        "--param",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="parameter override added to the parent's effective parameters; repeatable",
    )
    branch_parser.add_argument(
        "--root",
        default=None,
        metavar="PATH",
        help="project root containing the source branch point (default: current directory)",
    )
    branch_parser.add_argument(
        "--json", action="store_true", help="print machine-readable JSON instead of text"
    )

    compare_parser = subparsers.add_parser(
        "compare",
        help="compare two finished runs or a source with its branches",
        description=(
            "Give two run IDs to compare those exact attempts in order. With no run IDs,"
            " compare a source with the newest run on each branch. The branch view reports"
            " ready, partial or no_branch. Both views verify captured output. Invalid"
            " records or logs give exit code 2."
        ),
    )
    compare_parser.add_argument(
        "runs",
        nargs="*",
        metavar="RUN_ID",
        help="two different run IDs or unique prefixes from 'ocura-oss runs' (omit with --from)",
    )
    compare_parser.add_argument(
        "--root",
        default=None,
        metavar="PATH",
        help="project root directory (default: current directory)",
    )
    compare_parser.add_argument(
        "--from",
        dest="source",
        default=None,
        metavar="BRANCH_POINT_ID",
        help=(
            "source branch point, as a branch-point-... ID or unique prefix (default: newest"
            " source with child pathways, or newest terminal branch point when no"
            " branches exist)"
        ),
    )
    compare_parser.add_argument(
        "--json", action="store_true", help="print machine-readable JSON instead of text"
    )
    compare_parser.add_argument(
        "--command", action="store_true", help="also show the arguments that differ"
    )

    verify_parser = subparsers.add_parser(
        "verify",
        help="re-check every state record and every log referenced by a recorded run",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Validates record envelopes, checksums, references, and semantic"
            " consistency; verifies each referenced log's size and SHA-256;"
            " reports orphaned files under .ocura-oss/logs/, runs without a"
            " branch point, and abandoned attempts. Attempts another process is"
            " still recording are listed and are not problems. Exits 0 when"
            " intact and 2 with an explicit problem list otherwise."
        ),
    )
    verify_parser.add_argument(
        "--root",
        default=None,
        metavar="PATH",
        help="project root directory (default: current directory)",
    )
    verify_parser.add_argument(
        "--json", action="store_true", help="print a JSON report including the problems list"
    )
    verify_parser.add_argument(
        "--against",
        default=None,
        metavar="FILE",
        help=(
            "manifest retained from an earlier `ocura-oss manifest`; every record it"
            " lists must still be present and unchanged"
        ),
    )

    manifest_parser = subparsers.add_parser(
        "manifest",
        help="print one checksum line per verified record",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Verifies the complete state, then prints one `KIND ID CHECKSUM` line"
            " for every record. Keep the output somewhere this state's writers"
            " cannot change, and pass it to `verify --against` later to detect"
            " records that were rewritten together with their checksums. Exits 2"
            " without printing a manifest when the state does not verify."
        ),
    )
    manifest_parser.add_argument(
        "--root",
        default=None,
        metavar="PATH",
        help="project root directory (default: current directory)",
    )
    manifest_parser.add_argument(
        "--json", action="store_true", help="print the digest and entries as JSON"
    )

    attempts_parser = subparsers.add_parser(
        "attempts",
        help="list unfinished attempts oldest first",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Lists attempts that have started and are not yet finalized. An"
            " attempt is running while a live process is recording it and"
            " abandoned once that process has stopped. Never includes commands"
            " or log contents."
        ),
    )
    attempts_parser.add_argument(
        "--root",
        default=None,
        metavar="PATH",
        help="project root directory (default: current directory)",
    )
    attempts_parser.add_argument(
        "--json", action="store_true", help="print machine-readable JSON instead of text"
    )

    recover_parser = subparsers.add_parser(
        "recover",
        help="close attempts whose recording process stopped",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Closes every abandoned attempt. One with no recorded outcome"
            " becomes an abandoned run with a branch point: its captured"
            " output is retained, and its outcome, finish time, and duration"
            " stay unknown. Running attempts are left alone. Run this only"
            " after the abandoned command itself has stopped."
        ),
    )
    recover_parser.add_argument(
        "--root",
        default=None,
        metavar="PATH",
        help="project root directory (default: current directory)",
    )
    recover_parser.add_argument(
        "--json", action="store_true", help="print machine-readable JSON instead of text"
    )

    logs_parser = subparsers.add_parser(
        "logs",
        help="read verified original log bytes or inspect storage metadata",
        description=(
            "Writes the selected log's verified original bytes to stdout, transparently"
            " decoding compressed storage. --info or --json emits metadata instead."
            " The run ID (run-...) may be a unique prefix of at least four hexadecimal characters."
        ),
    )
    logs_parser.add_argument("run", metavar="ID", help="run ID (run-...) or unique prefix")
    logs_parser.add_argument(
        "--stream", choices=("stdout", "stderr"), default="stdout", help="log stream"
    )
    logs_parser.add_argument(
        "--info", action="store_true", help="print verified metadata instead of log contents"
    )
    logs_parser.add_argument(
        "--json", action="store_true", help="print verified metadata as JSON; implies --info"
    )
    logs_parser.add_argument("--root", default=None, metavar="PATH", help="project root directory")

    logs_parser.add_argument(
        "--offset", type=int, default=0, metavar="N", help="start at original byte N"
    )
    logs_parser.add_argument(
        "--length", type=int, metavar="N", help="return at most N original bytes"
    )
    logs_parser.add_argument("--tail", type=int, metavar="N", help="print only the last N lines")
    logs_parser.add_argument(
        "--search",
        metavar="TEXT",
        help="print only the lines containing TEXT, each after its line number",
    )

    for name, verb in (("compress", "compress"), ("decompress", "restore")):
        storage_parser = subparsers.add_parser(
            name,
            help=f"{verb} finalized captured logs without changing recorded evidence",
            description=(
                "Changes only physical log storage after verifying the original bytes."
                " Defaults to all finalized runs; --run accepts a full ID or unique prefix."
                " --dry-run previews changes without replacing files."
            ),
        )
        storage_parser.add_argument(
            "--run",
            dest="run",
            default=None,
            metavar="ID",
            help="only this run ID (run-...) or unique prefix",
        )
        if name == "compress":
            storage_parser.add_argument(
                "--min-bytes",
                type=int,
                default=1_048_576,
                metavar="N",
                help="minimum original log size to compress (default: 1048576)",
            )
        storage_parser.add_argument(
            "--dry-run", action="store_true", help="preview storage changes without writing"
        )
        storage_parser.add_argument(
            "--json", action="store_true", help="print storage changes as JSON"
        )
        storage_parser.add_argument(
            "--root", default=None, metavar="PATH", help="project root directory"
        )

    demo_parser = subparsers.add_parser(
        "demo",
        help="run the complete workflow in a new retained directory",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Performs init, a baseline run, a branch point, an explained"
            " branch, an explicit rerun, full verification, and a ready"
            " comparison. Creates and retains DESTINATION, which must not exist;"
            " on any failure the directory is kept and the failing step is named."
        ),
    )
    demo_parser.add_argument(
        "--root",
        required=True,
        metavar="PATH",
        help="destination directory, which must not exist",
    )
    demo_parser.add_argument(
        "--json", action="store_true", help="print a JSON report of steps and comparison"
    )

    settings_parser = subparsers.add_parser(
        "settings",
        help="show or change this project's settings",
        description=(
            "Shows the project's settings, or stores each KEY=VALUE given."
            " upgrade=off (default) keeps an older ledger in its own schema;"
            " upgrade=overwrite converts it in place on the next run or branch."
            " compress=on stores each run's large logs as gzip, as `run --compress` does."
        ),
    )
    settings_parser.add_argument("assignments", nargs="*", metavar="KEY=VALUE")
    settings_parser.add_argument(
        "--root", default=None, metavar="PATH", help="project root directory"
    )
    settings_parser.add_argument("--json", action="store_true", help="print settings as JSON")

    mcp_parser = subparsers.add_parser(
        "mcp",
        help="serve the ledger to an AI agent over the Model Context Protocol",
        description=(
            "Speaks the Model Context Protocol on stdin and stdout until stdin closes."
            " An MCP client starts it; it offers runs, show, logs, compare, verify,"
            " attempts, note, and tag for the ledger under ROOT. It cannot change a run's"
            " record: note and tag change only the run's editable note. It records runs only"
            " when started with --allow-run."
        ),
    )
    mcp_parser.add_argument("--root", default=None, metavar="PATH", help="project root directory")
    mcp_parser.add_argument(
        "--allow-run",
        action="append",
        default=[],
        metavar="COMMAND",
        help="also offer run, wait, and stop, for commands that start with these words,"
        " such as 'python train.py'. They run with your permissions; may be repeated",
    )

    ext_parser = subparsers.add_parser(
        "ext",
        help="run a command that another installed package adds (experimental)",
        usage="%(prog)s --list [--json]\n       %(prog)s [--debug] NAME [ARGUMENT ...]",
        description=(
            "Runs a command that an installed Python package registers for ocura-oss. It is"
            " that package's code and runs with your permissions, so review a package before"
            " you install it. Listing reads package metadata only. Arguments after NAME go to"
            " the command."
        ),
    )
    ext_parser.add_argument("name", nargs="?", metavar="NAME", help=argparse.SUPPRESS)
    ext_parser.add_argument("--list", action="store_true", help="list the installed commands")
    ext_parser.add_argument("--json", action="store_true", help="print the list as JSON")
    ext_parser.add_argument(
        "--debug",
        action="store_true",
        help="print the traceback of a command that fails; it can contain private values",
    )

    for read_parser in (
        mcp_parser,
        pathways_parser,
        branch_points_parser,
        compare_parser,
        verify_parser,
        manifest_parser,
        attempts_parser,
        logs_parser,
        runs_parser,
        show_parser,
    ):
        read_parser.add_argument(
            "--archive",
            action="store_true",
            help="read a stable archive without ledger writes or writer coordination",
        )

    for command_parser in (parser, *dict.fromkeys(subparsers.choices.values())):
        command_parser.add_argument(
            "--json-errors",
            action="store_true",
            help="emit JSON results and structured errors; preserve human diagnostics on stderr",
        )
        if isinstance(command_parser, _ArgumentParser):
            command_parser.structured_errors = json_errors
    return parser


def _dispatch(args: argparse.Namespace, command_tail: list[str]) -> int:
    name = args.command_name
    if name == "init":
        return _init(args)
    if name == "run":
        return _run(args, command_tail)
    if name == "runs":
        return _runs(args)
    if name == "show":
        return _show(args)
    if name in ("note", "tag"):
        return _note(args)
    if name == "pathways":
        return _pathways(args)
    if name == "branch-points":
        return _branch_points(args)
    if name == "branch":
        return _branch(args)
    if name == "compare":
        return _compare(args)
    if name == "verify":
        return _verify(args)
    if name == "manifest":
        return _manifest(args)
    if name == "attempts":
        return _attempts(args)
    if name == "recover":
        return _recover(args)
    if name == "logs":
        return _logs(args)
    if name in ("compress", "decompress"):
        return _change_log_storage(args)
    if name == "demo":
        return _demo(args)
    if name == "settings":
        return _settings(args)
    if name == "ext":
        return _ext(args, command_tail)
    if name == "mcp":
        from ocura_oss import mcp  # Not loaded for other commands.

        root = store.resolve_root(args.root)  # Fixed now, whatever the client does later.
        allowed = [mcp.words(text) for text in args.allow_run]
        return mcp.Server(main, root, archive=args.archive, allowed=allowed).serve()
    raise StoreError(f"unknown command: {name}", code="invalid_input")


def _open_store(
    root_value: str | None, *, require_state: bool = True, archive: bool = False
) -> store.Store:
    root = store.resolve_root(root_value)
    state = store.Store(root, archive=archive)
    if require_state:
        state.require()
    return state


def _collect_parameters(tokens: Sequence[str]) -> dict:
    parameters: dict[str, str] = {}
    for token in tokens:
        key, value = model.parse_parameter(token)
        if key in parameters:
            raise model.ValidationError(f"duplicate parameter declaration: {key}")
        parameters[key] = value
    return parameters


_NOTICES: list[str] = []
_WRITING_COMMANDS = ("run", "branch", "recover")
_FORMAT_WRITERS = {3: "0.8"}


def _ledger_notices(args: argparse.Namespace) -> list[str]:
    """Upgrade an older ledger when its setting allows; otherwise say how to allow it.

    Only the commands that record, and ``verify``, mention an older ledger: the
    others read it the same either way.
    """
    if args.command_name not in (*_WRITING_COMMANDS, "verify"):
        return []
    state = store.Store(store.resolve_root(args.root), archive=getattr(args, "archive", False))
    try:
        older = state.older_format() if state.ledger_path.is_file() else None
        if older is None:
            return []
        writing = args.command_name in _WRITING_COMMANDS and not state.archive
        upgrade = state.setting("upgrade") == "overwrite"
        chosen = "upgrade" in state.settings()
        result = state.upgrade_records() if writing and upgrade else None
    except StoreError:
        return []  # The command itself reports what is wrong with the ledger.
    current = model.SCHEMA_VERSION
    if result is not None:
        converted, busy = result
        if busy:
            return [
                f"upgrading this ledger from schema {older} to {current}: {converted} records"
                " converted. A run is still being recorded, or a file was in use, so a"
                " later `run` or `branch` finishes the upgrade"
            ]
        return [
            f"upgraded ledger from schema {older} to {current} ({converted} records)."
            " Output logs were not changed. Manifests saved before this upgrade no longer"
            " match; save a new one with `ocura-oss manifest`"
        ]
    if upgrade:
        return [
            f"this ledger uses schema {older}; the next `run` or `branch` upgrades it"
            f" to schema {current}"
        ]
    if chosen:
        return []  # The project stored `upgrade=off`: it keeps this schema on purpose.
    writer = _FORMAT_WRITERS.get(older, "an earlier version")
    return [
        f"this ledger uses schema {older}, which ocura-oss {writer} also reads, and new"
        " records keep it. To upgrade it in place: `ocura-oss settings upgrade=overwrite`"
        f" (for every project: set {store.UPGRADE_ENV}=overwrite). To keep schema {older}"
        " and stop this note: `ocura-oss settings upgrade=off`"
    ]


def _settings(args: argparse.Namespace) -> int:
    state = _open_store(args.root)
    chosen = [token.partition("=") for token in args.assignments]
    for key, separator, value in chosen:  # Check them all before storing any.
        if not separator:
            raise StoreError(f"expected KEY=VALUE, got {key!r}", code="invalid_input")
        store.check_setting(key, value)
    for key, _separator, value in chosen:
        state.set_setting(key, value)
    values = {key: state.setting(key) for key in store.SETTINGS}
    stored = state.settings()
    if args.json:
        _emit_json({"settings": values, "stored": stored})
        return EXIT_OK
    for key, value in values.items():
        source = "project" if key in stored else "default or environment"
        print(f"{key}: {value} ({source})")
    return EXIT_OK


def _ext(args: argparse.Namespace, command_tail: Sequence[str]) -> int:
    if args.list == (args.name is not None):
        raise StoreError("give a command's name, or --list", code="invalid_input")
    from ocura_oss import extensions  # Its entry-point lookup is slow to import.

    if args.name is not None:
        return extensions.run(args.name, command_tail, debug=args.debug)
    commands = extensions.installed()
    if args.json:
        rows = [{"name": name, "providers": found} for name, found in commands.items()]
        _emit_json({"commands": rows})
        return 0
    for name, found in commands.items():
        conflict = "  (conflict: uninstall all but one)" if len(found) > 1 else ""
        print(_one_line(f"{name}  {', '.join(found)}{conflict}"))
    if not commands:
        print("no installed package adds a command")
    return 0


def _emit_json(payload: dict) -> None:
    if _NOTICES and "error" not in payload:
        payload = {**payload, "notices": list(_NOTICES)}
    # Escaped Unicode round-trips through JSON even on legacy Windows stdout encodings.
    try:
        with _reader_may_stop(), _report_stream(sys.stdout) as out:
            print(json.dumps(payload, ensure_ascii=True, indent=2), file=out)
    except OSError:
        if "error" not in payload:  # Reporting a failed write can itself fail.
            raise


def _emit_error(error: StoreError, *, command: str | None = None) -> None:
    execution: ExecutionState = error.execution
    if command == "run" and execution == "not_applicable":
        # Only an execution boundary can establish that launch never happened.
        execution = "unknown"
    _emit_json(
        {
            "error": {
                "code": error.code,
                "message": str(error),
                "execution": execution,
                "ids": error.ids,
                "recovery": error.recovery or recovery_action(error.code, execution),
            }
        }
    )


def _init(args: argparse.Namespace) -> int:
    state = _open_store(args.root, require_state=False)
    ledger, pathway = state.initialize_state(name=args.name)
    if args.json:
        _emit_json(
            {
                "root": str(state.root),
                "state_dir": str(state.state_dir),
                "ledger_id": ledger.id,
                "default_pathway_id": pathway.id,
            }
        )
        return EXIT_OK
    print(f"project ledger: {ledger.id}")
    print(f"default pathway: {pathway.id}")
    print(f"state: {state.state_dir}")
    return EXIT_OK


def _run(args: argparse.Namespace, command_tail: Sequence[str]) -> int:
    if args.announce and args.json and hasattr(sys.stdout, "reconfigure"):
        # MCP reads one line of ASCII JSON for the IDs, whatever the command's encoding.
        sys.stdout.reconfigure(encoding="ascii")
    try:
        if not command_tail:
            raise model.ValidationError("run requires at least one command token after --")
        if args.command:
            raise model.ValidationError("unexpected tokens before --; put the command after --")
        state = _open_store(args.root)
        if args.minimal and (args.param or args.reason is not None or args.source_branch_point):
            raise model.ValidationError("--minimal excludes labels, new branches and reasons")
        declared = _collect_parameters(args.param)
        source_id = None
        if args.source_branch_point is not None:
            if args.pathway is not None:
                raise model.ValidationError("--from conflicts with --pathway")
            if args.reason is None or not args.reason.strip():
                raise model.ValidationError("--from requires a nonempty --reason")
            source_id = state.resolve_id(args.source_branch_point, "branch_point")
            pathway_id = None
        elif args.reason is not None:
            raise model.ValidationError("--reason requires --from")
        elif args.pathway is not None:
            pathway_id = state.resolve_id(args.pathway, "pathway")
        else:
            pathway_id = state.load_ledger().default_pathway_id
        if pathway_id is not None:
            state.load_pathway(pathway_id)
    except (StoreError, ModelError, OSError) as exc:
        raise with_execution(exc, "not_started", {})  # noqa: B904 - it sets the cause
    mirror = not (args.quiet or args.json)

    def announce(attempt: model.Attempt) -> None:
        from ocura_oss import mcp

        with contextlib.suppress(OSError), _report_stream(sys.stdout) as out:
            print(json.dumps(mcp.identify(attempt)), file=out)

    if not args.json and not args.minimal:
        _say(f"recording under {state.state_dir}")
    with supervise.stop_requests_interrupt():
        execution = api.run(
            list(command_tail),
            root=state.root,
            pathway_id=pathway_id,
            source_branch_point_id=source_id,
            reason=args.reason,
            parameters=declared,
            mirror=mirror,
            capture=not args.no_capture,
            observe=args.observe,
            observe_sha256=args.observe_sha256,
            minimal=args.minimal,
            # None leaves the choice to the project's `compress` setting.
            compress=(args.compress_min_bytes is not None or None)
            if args.compress is None
            else args.compress,
            compression_min_bytes=(
                1_048_576 if args.compress_min_bytes is None else args.compress_min_bytes
            ),
            masked_arguments=args.mask_arg,
            substitute=args.substitute,
            context=args.context,
            context_files=args.context_file,
            _started=announce if args.announce else None,
        )
    record = execution.record
    files, lookup_warnings = _log_files(state, record) if args.json else ({}, ())
    storage_warnings = execution.storage_warnings + lookup_warnings
    for message in storage_warnings:
        _say(f"warning: {message}")
    if args.json:
        payload: dict[str, object] = {
            "run_id": record.id,
            "branch_point_id": execution.branch_point.id,
            "pathway_id": record.pathway_id,
            "outcome": record.outcome.value,
            "duration_seconds": record.duration_seconds,
            "return_code": record.return_code,
            "launch_error_category": record.launch_error_category,
            "output_capture": record.output_capture.value,
            "stdout_log": record.stdout_log,
            "stderr_log": record.stderr_log,
            "log_files": files,
        }
        if record.observed is not None:
            payload["observation_counts"] = _observation_counts(record)
        if storage_warnings:
            payload["storage_warnings"] = list(storage_warnings)
        _emit_json(payload)
    elif not runner.still_showing():
        _print_run(execution, args.root)
    if record.outcome is model.Outcome.LAUNCH_FAILED:
        return EXIT_LAUNCH_FAILED
    if record.outcome in (model.Outcome.FAILED, model.Outcome.INTERRUPTED):
        return EXIT_COMMAND_FAILED
    return EXIT_OK


def _log_files(
    state: store.Store, record: model.RunRecord
) -> tuple[dict[str, str], tuple[str, ...]]:
    """Look up current log files; this report never replaces a valid record."""
    try:
        return state.log_files(record), ()
    except StoreError as exc:
        return {}, (f"log file lookup failed: {exc}",)


def _observation_counts(record: model.RunRecord) -> dict[str, int]:
    observations = record.observed or {}
    saved = sum(item.value is not None for item in observations.values())
    return {"recorded": saved, "unavailable": len(observations) - saved}


def _print_run(execution: runner.RunExecution, root: str | None) -> None:
    """Print a short summary to stderr, which leaves stdout to the command's output."""
    record = execution.record
    # So that a suggested command finds the same ledger.
    ending = "" if root is None else f' --root "{root}"'
    lines = [
        f"run: {_comparison_run(model.run_summary_from_run(record))}",
        f"branch point: {execution.branch_point.id}",
    ]
    if record.observed is not None:
        counts = _observation_counts(record)
        lines.append(
            f"mapped values: {counts['recorded']} recorded, {counts['unavailable']} unavailable;"
            f" details: ocura-oss show {record.id}{ending}"
        )
    passed = record.outcome is model.Outcome.PASSED
    if record.outcome is model.Outcome.LAUNCH_FAILED:
        lines.append(f"launch error: {record.launch_error_category}")
    elif record.output_capture is not model.OutputCapture.FULL:
        lines.append("output: not captured")
    elif record.stderr_bytes and not (passed and record.stdout_bytes):
        lines.append(f"read: ocura-oss logs {record.id} --stream stderr{ending}")
    elif record.stdout_bytes:
        lines.append(f"read: ocura-oss logs {record.id}{ending}")
    else:
        lines.append("output: none")
    _say("\n".join(lines))


def _pathway_summaries(state: store.Store) -> list[model.PathwaySummary]:
    summaries = []
    recorded_pathways = state._finalized_pathways()
    for pathway in state.list_pathways():
        summaries.append(
            model.PathwaySummary(
                id=pathway.id,
                parent_pathway_id=pathway.parent_pathway_id,
                source_branch_point_id=pathway.source_branch_point_id,
                created_at=pathway.created_at,
                reason=pathway.reason,
                parameters=pathway.parameters,
                has_terminal_evidence=pathway.id in recorded_pathways,
            )
        )
    return summaries


def _one_line(text: str) -> str:
    """Keep control characters in metadata out of terminal reports."""
    return text if text.isprintable() else json.dumps(text)


def _pathways(args: argparse.Namespace) -> int:
    state = _open_store(args.root, archive=args.archive)
    summaries = _pathway_summaries(state)
    if args.json:
        _emit_json({"pathways": [item.to_dict() for item in summaries]})
        return EXIT_OK
    for item in summaries:
        parent = item.parent_pathway_id or "-"
        source = item.source_branch_point_id or "-"
        evidence = "yes" if item.has_terminal_evidence else "no"
        parameter_text = ", ".join(
            f"{key}={value}" for key, value in sorted(item.parameters.items())
        )
        print(f"pathway {item.id}")
        print(f"  parent: {parent}")
        print(f"  source: {source}")
        print(f"  created: {item.created_at}")
        print(f"  reason: {_one_line(item.reason)}")
        print(f"  parameters: {_one_line(parameter_text) or '(none)'}")
        print(f"  terminal evidence: {evidence}")
    return EXIT_OK


def _branch_points(args: argparse.Namespace) -> int:
    state = _open_store(args.root, archive=args.archive)
    summaries = [
        model.BranchPointSummary(
            id=item.id,
            pathway_id=item.pathway_id,
            run_id=item.run_id,
            outcome=item.outcome,
            created_at=item.created_at,
            branchable=item.branchable,
        )
        for item in state.list_branch_points()
    ]
    if args.json:
        _emit_json({"branch_points": [item.to_dict() for item in summaries]})
        return EXIT_OK
    for item in summaries:
        branchable = "yes" if item.branchable else "no"
        print(
            f"{item.created_at}  {item.id}  pathway={item.pathway_id}"
            f"  run={item.run_id}  outcome={item.outcome.value}"
            f"  branchable={branchable}"
        )
    return EXIT_OK


def _runs(args: argparse.Namespace) -> int:
    state = _open_store(args.root, archive=args.archive)
    page = state.list_runs(
        pathway_id=None if args.pathway is None else state.resolve_id(args.pathway, "pathway"),
        outcome=None if args.outcome is None else model.Outcome(args.outcome),
        after=None if args.after is None else state.resolve_id(args.after, "branch_point"),
        limit=None if args.all else args.limit,
        tag=args.tag,
        observed=args.observed,
        oldest_first=args.oldest_first,
    )
    with _reader_may_stop():  # As in `runs | head`.
        _print_runs(page, args)
        print(end="", flush=True)
    return EXIT_OK


def _print_runs(page: store.RunPage, args: argparse.Namespace) -> None:
    if args.json:
        _emit_json(page.to_dict(include_command=args.command))
    else:
        for item in page.runs:
            run = item.run
            print(
                f"{run.started_at}  {run.id}  branch_point={item.branch_point_id}"
                f"  pathway={run.pathway_id}  {_run_phrase(run)}"
                + (f"  tags={','.join(item.tags)}" if item.tags else "")
                + (f"  command={json.dumps(item.command)}" if args.command else "")
            )
        if page.next_after is not None:
            print(f"next after: {page.next_after}")
        if page.unfinished_attempts:
            print(f"unfinished attempts: {page.unfinished_attempts} (not listed; see `attempts`)")
        if page.newer_runs:
            print(f"runs not listed: {page.newer_runs} (need a newer ocura-oss; see `verify`)")
        if page.unobserved:
            print(f"runs not observed: {page.unobserved} (a filtered value was not observed)")
        if page.unmapped:
            print(f"runs missing a mapping: {page.unmapped} (a filter key was not mapped)")
        for kind, names in (("sources", page.mixed_sources), ("recorded types", page.mixed_types)):
            if names:
                print(f"different {kind} on this page: " + _one_line(", ".join(names)))
        print("verification: records checked; logs not checked")


def _show(args: argparse.Namespace) -> int:
    state = _open_store(args.root, archive=args.archive)
    inspected = state.inspect_run(state.resolve_id(args.run, "run"))
    files, storage_warnings = _log_files(state, inspected.record)
    for message in storage_warnings:
        _say(f"warning: {message}")
    if args.json:
        payload = {**inspected.to_dict(include_command=args.command), "log_files": files}
        if storage_warnings:
            payload["storage_warnings"] = list(storage_warnings)
        _emit_json(payload)
        return EXIT_OK
    record, pathway = inspected.record, inspected.pathway
    print(f"run: {record.id}")
    print(f"result: {_run_phrase(model.run_summary_from_run(record))}")
    print(f"pathway: {pathway.id}")
    print(f"reason: {_one_line(pathway.reason)}")
    print(f"source branch point: {pathway.source_branch_point_id or '-'}")
    branch_point = inspected.branch_point
    print(f"branch point: {'- (unfinished)' if branch_point is None else branch_point.id}")
    for child in inspected.children:
        print(f"child pathway: {child.id}  reason: {_one_line(child.reason)}")
    print(f"parameters: {json.dumps(dict(record.declared_parameters), ensure_ascii=True)}")
    _print_observed(record)
    for stream in ("stdout", "stderr"):
        if record.output_capture is model.OutputCapture.FULL:
            print(f"{stream}: {files.get(stream, 'unavailable')}")
            print(f"  bytes: {getattr(record, f'{stream}_bytes')}")
            print(f"  sha256: {getattr(record, f'{stream}_sha256')}")
        else:
            print(f"{stream}: not captured")
    if args.command:
        print(f"command: {json.dumps(list(record.command), ensure_ascii=True)}")
    print("verification: record and lineage checked; logs not checked")
    _print_note(inspected.note)
    return EXIT_OK


def _print_observed(record: model.RunRecord) -> None:
    for key, item in sorted((record.observed or {}).items()):
        value = f"not observed: {item.reason}" if item.value is None else f"{item.value!a}"
        print(f"observed: {key} {_one_line(value)} ({_one_line(item.source)})")


def _print_note(note: model.Note | None) -> None:
    """Print a run's note and tags, which can be edited and are not verified evidence."""
    if note is None:
        return
    if note.text:
        print(f"note: {_one_line(note.text)}")
    if note.tags:
        print(f"tags: {', '.join(note.tags)}")
    print(f"note updated: {note.updated_at}")


def _note(args: argparse.Namespace) -> int:
    state = _open_store(args.root)
    run_id = state.resolve_id(args.run, "run")
    note: model.Note | None
    if args.command_name == "tag":
        note = state.annotate(run_id, **{"remove" if args.remove else "add": args.tags})
    elif args.clear or args.text is not None:
        note = state.annotate(run_id, text="" if args.clear else args.text)
    else:
        note = state.load_note(run_id)
    if note is not None and not (note.text or note.tags):
        note = None  # The change left nothing, so no note is stored.
    if args.json:
        payload = None if note is None else model.note_to_payload(note)
        _emit_json({"run_id": run_id, "note": payload})
        return EXIT_OK
    print(f"run: {run_id}")
    _print_note(note)
    if note is None:
        print("note: -")
    return EXIT_OK


def _branch(args: argparse.Namespace) -> int:
    overrides = _collect_parameters(args.param)
    state = _open_store(args.root)
    branch_point, _run, pathway = branching.load_verified_source(
        state, state.resolve_id(args.source, "branch_point")
    )
    child = branching.create_child_pathway(
        state,
        source_branch_point=branch_point,
        source_pathway=pathway,
        reason=args.reason,
        overrides=overrides,
    )
    summary = model.PathwaySummary(
        id=child.id,
        parent_pathway_id=child.parent_pathway_id,
        source_branch_point_id=child.source_branch_point_id,
        created_at=child.created_at,
        reason=child.reason,
        parameters=child.parameters,
        has_terminal_evidence=False,
    )
    if args.json:
        _emit_json(summary.to_dict())
        return EXIT_OK
    print(f"pathway: {child.id}")
    print(f"parent: {child.parent_pathway_id}")
    print(f"source branch point: {child.source_branch_point_id}")
    return EXIT_OK


def _compare(args: argparse.Namespace) -> int:
    if args.runs and (len(args.runs) != 2 or args.source is not None):
        raise StoreError(
            "give two run IDs for 'compare RUN_A RUN_B', or use 'compare --from BRANCH_POINT_ID'",
            code="invalid_input",
        )
    state = _open_store(args.root, archive=args.archive)
    if args.runs:
        left, right = (state.resolve_id(value, "run") for value in args.runs)
        pair = branching.compare_runs(state, left, right)
        if args.json:
            _emit_json(pair.to_dict(include_command=args.command))
        else:
            _print_pair(pair, include_command=args.command)
        return EXIT_OK
    source = None if args.source is None else state.resolve_id(args.source, "branch_point")
    result = branching.compare(state, source)
    if args.json:
        _emit_json(result.to_dict(include_command=args.command))
        return EXIT_OK
    print(f"comparison: {result.state.value}")
    print(f"source branch point: {result.source_branch_point_id}")
    print(f"source pathway: {result.source_pathway_id}")
    print(f"source run: {_comparison_run(result.source_run)}")
    if not result.children:
        print("No branches from this run. Use 'ocura-oss runs' to find two run IDs,")
        print("then 'ocura-oss compare RUN_A RUN_B' to compare those attempts.")
    for child in result.children:
        print(f"child pathway: {child.pathway_id}")
        print(f"  reason: {_one_line(child.reason)}")
        print(f"  parameters: {_one_line(child.parameters.phrase())}")
        print(f"  child run: {_comparison_run(child.child_run)}")
        if child.run_parameters is not None:
            print(f"  run parameters: {_one_line(child.run_parameters.phrase())}")
        if child.command is not None:
            print(f"  command: {child.command.phrase(include_command=args.command)}")
            for key, value in sorted(child.command.absent_parameters.items()):
                print(f"  not in the command: {key}={_one_line(value)}")
        if child.observed is not None:
            print(f"  observed: {_one_line(child.observed.phrase())}")
            for key, sides in sorted(child.observed.contradicted.items()):
                label, value = sides["label"], sides["observed"]
                print(f"  label differs: {key}={_one_line(label)}, observed {value!a}")
        if child.context is not None:
            print(f"  context: {_one_line(child.context.phrase())}")
        if child.output is not None:
            _print_output(child.output)
    return EXIT_OK


def _comparison_run(run: model.RunSummary | None) -> str:
    if run is None:
        return "missing evidence"
    code = f"  exit {run.return_code}" if run.return_code is not None else ""
    return f"{_run_phrase(run)}{code}  {run.id}"


def _print_output(output: Mapping[str, model.StreamDelta]) -> None:
    for name, delta in output.items():
        print(f"  {name}: {delta.phrase()}")


def _print_pair(pair: model.RunComparison, *, include_command: bool) -> None:
    def keys(groups: Mapping[str, tuple[str, ...]]) -> str:
        same = set(groups.get("remapped", ())).intersection(groups["unchanged"])
        parts = []
        for group, names in groups.items():
            if same and group in ("unchanged", "remapped"):
                names = tuple(name for name in names if name not in same)
            if names:
                parts.append(f"{group.replace('_', ' ')} {', '.join(names)}")
            if same and group == "remapped":
                parts.append(f"{', '.join(sorted(same))} (same value, different source)")
        return _one_line("; ".join(parts)) or "(none)"

    relation = {
        "same_pathway": "same pathway",
        "right_from_left": "right is on a branch from left",
        "left_from_right": "left is on a branch from right",
        "no_direct_branch": "no direct branch recorded",
    }
    print(f"comparison: two runs ({relation[pair.relationship]})")
    print(f"left run:  {_comparison_run(pair.left)}")
    print(f"right run: {_comparison_run(pair.right)}")
    print(f"  labels: {keys(pair.parameters)}")
    command = (
        pair.command.phrase(include_command=include_command) if pair.command else "unknown (masked)"
    )
    print(f"  command: {command}")
    if pair.observed is not None:
        print(f"  observed: {keys(pair.observed)}")
    context = pair.context
    if context.source_recorded and context.child_recorded:
        facts = []
        if changed := pair.changed_context:
            facts.append("changed " + ", ".join(map(model._shown, changed)))
        if unknown := pair.unknown_context:
            names = ", ".join(map(model._shown, unknown))
            facts.append(f"recorded on one side only ({names})")
        if context.both_dirty:
            facts.append("both runs had uncommitted changes, which are not compared")
        detail = "; ".join(facts) or "unchanged"
    elif context.source_recorded or context.child_recorded:
        detail = "recorded only on the " + ("left" if context.source_recorded else "right")
    else:
        detail = "not recorded"
    print(f"  context: {detail}")
    _print_output(pair.output)


def _run_phrase(summary: model.RunSummary | None) -> str:
    if summary is None:
        return "missing evidence"
    if summary.duration_seconds is None:
        return f"{summary.outcome.value} (duration unknown)"
    return f"{summary.outcome.value} {summary.duration_seconds:.6f}s"


def _verify(args: argparse.Namespace) -> int:
    state = _open_store(args.root, archive=args.archive)
    retained = None if args.against is None else _read_manifest(args.against)
    report = state.verify_state(against=retained)
    ledger = state.load_ledger()
    status = "ok" if report.ok else "failed"
    if args.json:
        _emit_json(
            {
                "ledger": ledger.id,
                "status": status,
                "digest": report.digest,
                "counts": {
                    "pathways": report.pathways,
                    "runs": report.run_records,
                    "branch_points": report.branch_points,
                    "logs_checked": report.logs_checked,
                },
                "attempts": {
                    "running": list(report.running_attempts),
                    "abandoned": list(report.abandoned_attempts),
                },
                "problems": [
                    {"record": record, "problem": problem} for record, problem in report.problems
                ],
                "newer_records": [
                    {"record": record, "needs": needs} for record, needs in report.newer
                ],
            }
        )
        return EXIT_OK if report.ok else EXIT_INVALID
    print(f"project ledger: {ledger.id}")
    print(
        f"verified: {report.pathways} pathways, {report.run_records} runs,"
        f" {report.branch_points} branch points, {report.logs_checked} logs"
    )
    if report.running_attempts:
        print(f"running attempts: {len(report.running_attempts)}")
    for record, needs in report.newer:
        print(f"newer record: {record}: {needs}")
    for record, problem in report.problems:
        print(f"problem: {record}: {problem}")
    if report.digest is not None:
        print(f"digest: {report.digest}")
    print(f"integrity: {status}")
    return EXIT_OK if report.ok else EXIT_INVALID


def _read_manifest(location: str) -> list[str]:
    raw = Path(location).read_bytes()
    # Windows PowerShell writes redirected output as UTF-16, or as UTF-8 with a mark.
    encoding = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        return raw.decode(encoding).splitlines()
    except UnicodeDecodeError as exc:
        raise StoreError(
            f"manifest {location} is not UTF-8 or UTF-16 text", code="invalid_input"
        ) from exc


def _manifest(args: argparse.Namespace) -> int:
    state = _open_store(args.root, archive=args.archive)
    report = state.verify_state()
    if not report.ok:
        record, problem = report.problems[0]
        raise StoreError(
            f"a manifest requires a fully verified state ({record}: {problem})",
            code="integrity_error",
        )
    if args.json:
        _emit_json({"digest": report.digest, "entries": list(report.manifest)})
        return EXIT_OK
    for entry in report.manifest:
        print(entry)
    return EXIT_OK


def _attempts(args: argparse.Namespace) -> int:
    state = _open_store(args.root, archive=args.archive)
    attempts = state.list_attempts()
    if args.json:
        _emit_json(
            {
                "attempts": [
                    {
                        "id": attempt.id,
                        "pathway_id": attempt.pathway_id,
                        "started_at": attempt.started_at,
                        "state": attempt_state.value,
                    }
                    for attempt, attempt_state in attempts
                ]
            }
        )
        return EXIT_OK
    for attempt, attempt_state in attempts:
        print(
            f"{attempt.started_at}  {attempt.id}  pathway={attempt.pathway_id}"
            f"  state={attempt_state.value}"
        )
    return EXIT_OK


def _recover(args: argparse.Namespace) -> int:
    state = _open_store(args.root)
    recovered = state.recover()
    if args.json:
        _emit_json(
            {
                "recovered": [
                    {
                        "run_id": item.run_id,
                        "branch_point_id": item.branch_point_id,
                        "pathway_id": item.pathway_id,
                        "action": item.action.value,
                    }
                    for item in recovered
                ]
            }
        )
        return EXIT_OK
    for item in recovered:
        print(
            f"{item.action.value}: run {item.run_id}  branch point {item.branch_point_id}"
            f"  pathway={item.pathway_id}"
        )
    print(f"recovered: {len(recovered)}")
    return EXIT_OK


def _demo(args: argparse.Namespace) -> int:
    report = demo.run_demo(Path(args.root))
    if args.json:
        _emit_json(report.to_dict())
        return EXIT_OK
    print(f"demo completed: {report.root}")
    for step in report.steps:
        label = "branch-point" if step.step == "branch_point" else step.step
        print(f"  {label}: {step.detail}")
    print(f"comparison: {report.comparison.state.value}")
    print("retained state under .ocura-oss/")
    return EXIT_OK


def _logs(args: argparse.Namespace) -> int:
    lines = args.tail is not None or args.search is not None
    if (args.info or args.json or lines) and (args.offset or args.length is not None):
        raise StoreError(
            "log byte ranges cannot be combined with --info, --json, --tail, or --search",
            code="invalid_input",
        )
    if args.tail is not None and args.tail < 1:
        raise StoreError("--tail must be at least 1", code="invalid_input")
    state = _open_store(args.root, archive=args.archive)
    run_id = state.resolve_id(args.run, "run")
    if args.info or args.json:
        info = state.log_info(run_id, stream=args.stream)
        if args.json:
            _emit_json(asdict(info))
            return EXIT_OK
        print(f"fingerprint: {info.fingerprint}")
        print(f"run: {info.run_id}")
        print(f"stream: {info.stream}")
        print(f"outcome: {info.outcome}")
        print(f"started: {info.started_at}")
        print(f"encoding: {info.encoding}")
        print(f"original bytes: {info.original_bytes}")
        print(f"stored bytes: {info.stored_bytes}")
        print(f"sha256: {info.sha256}")
        print(f"storage path: {info.path}")
        return EXIT_OK
    output = getattr(sys.stdout, "buffer", None)
    if output is None:
        raise StoreError(
            "reading log bytes requires binary stdout; use --info or --json", code="invalid_input"
        )
    source_log = state.open_verified_log(
        run_id, stream=args.stream, offset=args.offset, length=args.length
    )
    with source_log as source, _reader_may_stop():
        if lines:
            search = None if args.search is None else os.fsencode(args.search)
            for number, line in logstorage.select_lines(source, search=search, tail=args.tail):
                _write_all(output, line if search is None else b"%d:%b" % (number, line))
        while chunk := source.read(1024 * 1024):
            _write_all(output, chunk)
        output.flush()
    return EXIT_OK


def _write_all(output: BinaryIO, data: bytes) -> None:
    remaining = memoryview(data)
    while remaining:
        sent = output.write(remaining)
        if not sent:
            raise BlockingIOError(errno.EAGAIN, "stdout accepted no data")
        remaining = remaining[sent:]


@contextlib.contextmanager
def _report_stream(stream: TextIO) -> Iterator[TextIO]:
    buffer = getattr(stream, "buffer", None)
    raw = getattr(buffer, "raw", buffer)
    if not isinstance(stream, io.TextIOWrapper) or type(raw) is not io.FileIO:
        yield stream  # Console or caller-provided stream, including MCP.
        stream.flush()
        return
    # A private buffer checks short writes even under -u and keeps failed
    # flushes away from interpreter shutdown. Leave the original descriptor open.
    stream.flush()
    errors = "backslashreplace" if stream.errors in ("strict", "surrogateescape") else stream.errors
    # Handle a closed reader only during close, never inside the command.
    report = open(  # noqa: SIM115
        stream.fileno(), "w", encoding=stream.encoding, errors=errors, closefd=False
    )
    try:
        yield report
    finally:
        with _reader_may_stop():
            report.close()


@contextlib.contextmanager
def _reader_may_stop() -> Iterator[None]:
    """Let what reads stdout, such as `head`, stop before the output ends."""
    try:
        yield
    except OSError as exc:
        if not reader_stopped(exc):
            raise


def _say(text: str) -> None:
    """Print our own lines to stderr. Nothing fails when they cannot be read there."""
    if sys.stderr is not None:  # Without one, print() would use stdout.
        with contextlib.suppress(OSError), _report_stream(sys.stderr) as out:
            print(text, file=out)


def _change_log_storage(args: argparse.Namespace) -> int:
    state = _open_store(args.root)
    run_id = None if args.run is None else state.resolve_id(args.run, "run")
    if args.command_name == "compress":
        changes = state.compress_logs(run_id=run_id, min_bytes=args.min_bytes, dry_run=args.dry_run)
    else:
        changes = state.decompress_logs(run_id=run_id, dry_run=args.dry_run)
    if args.json:
        _emit_json({"dry_run": args.dry_run, "changes": [asdict(item) for item in changes]})
        return EXIT_OK
    if args.dry_run:
        print("dry run: no storage changes written")
    for item in changes:
        print(
            f"{item.action}: run {item.run_id}  stream={item.stream}"
            f"  original={item.original_bytes}  stored={item.stored_bytes}  path={item.path}"
        )
    print(f"logs considered: {len(changes)}")
    return EXIT_OK
