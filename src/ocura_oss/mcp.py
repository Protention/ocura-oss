# SPDX-License-Identifier: Apache-2.0

"""A Model Context Protocol server over stdio: tools for one ledger.

Each tool runs the CLI command of the same name and returns what that command
prints with ``--json``, so the two cannot drift apart. The server speaks the
2026-07-28 revision, where every request carries its protocol version, and the
``initialize`` handshake of the revisions before it.

Tools read the ledger and annotate its runs. A server given the commands it may
launch also records runs, each in its own ``ocura-oss run`` process, so that a long
run does not hold up other requests and can be stopped.
"""

from __future__ import annotations

import contextlib
import io
import json
import queue
import shlex
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import BinaryIO

from ocura_oss import __version__, model, supervise
from ocura_oss.errors import StoreError

MODERN = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_META = "io.modelcontextprotocol/"
_INFO = {"name": "ocura-oss", "version": __version__}
_CAPABILITIES: dict = {"tools": {}}
_INSTRUCTIONS = (
    "Access to this project's Ocura OSS ledger of recorded command runs."
    " `runs` lists them, failed and interrupted ones included; `show` describes one;"
    " `logs` reads the end of its output or searches it; `compare` checks two named runs"
    " or a source and its branches. `note` and `tag` keep editable commentary on a run"
    " without changing its record. An ID may be shortened to its first four or more"
    " hexadecimal characters."
)
_IN_A_SHELL = " To record a run, use `ocura-oss run` in a shell."
_FIRST_WAIT = 10  # Seconds `run` waits before it reports a command as running.
_LONGEST_WAIT = 50  # Many clients give up on a request after 60 seconds.
_STOP_WAIT = 15  # Seconds to wait for a stopped run, whose command has ten to end.
_LOG_LIMIT = 64 * 1024
_TYPES = {"string": str, "integer": int, "boolean": bool, "array": list}
_POSITIONAL = ("run", "text", "tags", "runs")  # Arguments the commands take as positionals.


def _tool(
    description: str,
    properties: dict,
    *,
    required: Sequence[str] = (),
    writes: bool = False,
    launches: bool = False,
) -> dict:
    return {
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
        # A writing tool keeps the default destructiveHint: a note keeps no earlier text.
        "annotations": {"readOnlyHint": not writes, "openWorldHint": launches},
    }


def _text(description: str, **more: object) -> dict:
    return {"type": "string", "description": description, **more}


_RUN = _text("Run ID (run-...) or a unique prefix of it.")
_TOOLS = {
    "runs": _tool(
        "List finished runs, oldest first, with outcome, timing, and the branch point ID"
        " of each. Failed and interrupted runs are included. No log contents.",
        {
            "pathway": _text("Only runs on this pathway (pathway-... or a unique prefix)."),
            "outcome": _text("Only this outcome.", enum=[item.value for item in model.Outcome]),
            "tag": _text("Only runs carrying this tag."),
            "observed": {
                "type": "array",
                "items": _text("KEY=8, KEY=32,64, KEY=1e-5..3e-4, or KEY=3e-4~5%."),
                "description": "Only runs whose observed values match every filter.",
            },
            "after": _text("Continue from the last page's next_after in the same order."),
            "newest_first": {
                "type": "boolean",
                "description": "List newest first. With after, return older runs.",
            },
            "limit": {"type": "integer", "description": "Page size, 1 to 1000. Default 100."},
            "command": {
                "type": "boolean",
                "description": "Also return each run's arguments, which can be long.",
            },
        },
    ),
    "show": _tool(
        "Describe one run: its pathway and the reason it was made, parameters, outcome,"
        " timing, log sizes and digests, and the pathways branched from it.",
        {
            "run": _RUN,
            "command": {"type": "boolean", "description": "Also return the arguments."},
        },
        required=["run"],
    ),
    "logs": _tool(
        "Read the end of one run's captured output after verifying it against the"
        " recorded checksum. With search, only lines containing the text are returned,"
        " each after its line number. At most 64 KiB is returned.",
        {
            "run": _RUN,
            "stream": _text("Which output. Default stdout.", enum=["stdout", "stderr"]),
            "tail": {"type": "integer", "description": "Last N lines. Default 100."},
            "search": _text("Only lines containing this exact text."),
        },
        required=["run"],
    ),
    "compare": _tool(
        "Compare two finished runs in the order given, including whether verified output"
        " changed. Without runs, compare a source with the latest run on each branch,"
        " including reasons and parameter values.",
        {
            "runs": {
                "type": "array",
                "items": _RUN,
                "minItems": 2,
                "maxItems": 2,
                "description": "Two different run IDs or unique prefixes. Omit with from.",
            },
            "command": {"type": "boolean", "description": "Also the arguments that differ."},
            "from": _text(
                "Source branch point (branch-point-... or a unique prefix)."
                " Default: the newest one that has branches."
            ),
        },
    ),
    "verify": _tool(
        "Recheck every record and every log a run refers to, and list the problems"
        " found. Reads every log, so it takes time on a large ledger.",
        {},
    ),
    "attempts": _tool("List runs that have started and are not finished.", {}),
    "note": _tool(
        "Replace the text of a finished run's note: commentary kept beside the run, never"
        " part of its record. Empty text removes it; earlier text is not kept.",
        {"run": _RUN, "text": _text("The note's new text.")},
        required=["run", "text"],
        writes=True,
    ),
    "tag": _tool(
        "Add tags to a finished run's note, or remove them. `runs` with tag lists the runs"
        " carrying one.",
        {
            "run": _RUN,
            "tags": {"type": "array", "items": _text("Letters, digits, _ . -"), "minItems": 1},
            "remove": {"type": "boolean", "description": "Remove these tags instead."},
        },
        required=["run", "tags"],
        writes=True,
    ),
}


def _launch_tools(allowed: Sequence[Sequence[str]]) -> dict:
    permitted = "; ".join(json.dumps(list(words)) for words in allowed)
    return {
        "run": _tool(
            "Run a command in the project root and record it. It runs on the user's machine"
            " with their permissions, without a shell. The command must start with one of: "
            f"{permitted}. Returns the recorded result, or state `running` and the run ID"
            f" after {_FIRST_WAIT} seconds; then use `wait` or `stop`. Read output with `logs`."
            " Arguments and output are saved, so pass no secrets.",
            {
                "command": {
                    "type": "array",
                    "items": _text("One argument."),
                    "minItems": 1,
                    "description": "The program and its arguments, one per item.",
                },
                "from": _text("Branch from this branch point. Needs reason."),
                "reason": _text("Why this variation is tried. Needs from."),
                "pathway": _text("Record on this pathway. Not with from."),
                "param": {
                    "type": "array",
                    "items": _text("KEY=VALUE"),
                    "description": "Labels. They do not reach the command without substitute.",
                },
                "substitute": {
                    "type": "boolean",
                    "description": "Replace {KEY} in the command with that label's value.",
                },
                "observe": {
                    "type": "boolean",
                    "description": "Save the values the project's ocura-oss.toml maps.",
                },
                "context": {"type": "boolean", "description": "Save the platform and Git state."},
            },
            required=["command"],
            writes=True,
            launches=True,
        ),
        "wait": _tool(
            "Wait for a run this server started, and return its recorded result or state"
            " `running`.",
            {
                "run": _RUN,
                "seconds": {
                    "type": "integer",
                    "description": f"0 to {_LONGEST_WAIT}. Default {_LONGEST_WAIT}.",
                },
            },
            required=["run"],
        ),
        "stop": _tool(
            "Stop a run this server started. It is recorded as interrupted.",
            {"run": _RUN},
            required=["run"],
            writes=True,
        ),
    }


def words(text: str) -> tuple[str, ...]:
    """Split the start of a permitted command, where quotes may hold spaces."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=False)
    lexer.whitespace_split, lexer.escape, lexer.commenters = True, "", ""
    try:
        found = tuple(lexer)
    except ValueError as exc:
        raise StoreError(f"--allow-run: {exc}", code="invalid_input") from exc
    if not found:
        raise StoreError("--allow-run needs the start of a command", code="invalid_input")
    return found


def identify(attempt: model.Attempt) -> dict:
    """Return the IDs a started run will have once it is recorded."""
    return {
        "run_id": attempt.id,
        "branch_point_id": attempt.branch_point_id,
        "pathway_id": attempt.pathway_id,
    }


class _Launch:
    """One ``ocura-oss run`` process, which prints the run's IDs and later its result."""

    def __init__(self, arguments: Sequence[str]) -> None:
        self.ids: dict = {}
        self._result: dict = {}
        self._asked = False
        self._asking = threading.Lock()
        self._known, self._done = threading.Event(), threading.Event()
        # -P keeps modules in the working directory from replacing Python's own.
        self._process = subprocess.Popen(  # noqa: S603
            [sys.executable, "-P", "-m", "ocura_oss", *arguments],
            stdin=subprocess.DEVNULL,  # Ours carries the protocol.
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            # Ctrl+Break can be sent only to a process group.
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self._process.stdout is not None
        raw = self._process.stdout.readline()
        with contextlib.suppress(ValueError):  # An early error spans several lines.
            self.ids = json.loads(raw)
            self._known.set()
            raw = b""
        raw += self._process.stdout.read()
        self._process.stdout.close()
        self._process.wait()
        try:
            self._result = json.loads(raw)
        except ValueError:
            error = {
                "code": "invalid_state",
                "message": "the recorder stopped without a result; `attempts` lists the run,"
                " and `ocura-oss recover` closes it",
                "execution": "unknown",
                "ids": self.ids,
                "recovery": "inspect_attempts_and_runs",
            }
            self._result = {"error": error}
        self._done.set()
        self._known.set()

    def report(self, seconds: float) -> dict:
        """Return the result, or the run's IDs when it is still going after *seconds*."""
        self._done.wait(seconds)
        self._known.wait()  # Either the IDs arrived or the recorder has already finished.
        if self._done.is_set():
            return _content(json.dumps(self._result), failed="error" in self._result)
        state = "stopping" if self._asked else "running"
        return _content(json.dumps({**self.ids, "state": state}))

    def ask_to_stop(self) -> None:
        """Have the recorder stop its command, as Ctrl+Break or SIGTERM would."""
        # Before it has announced the run, the recorder may not handle a request yet.
        self._known.wait(_STOP_WAIT)
        with self._asking:
            # A second request would end the recorder before it saves the run.
            if self._asked or self._done.is_set():
                return
            self._asked = True
        try:
            self._process.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))
        except OSError:  # Such as a server without a console.
            self._process.kill()

    def stop(self) -> dict:
        """Stop the command. Its recorder may take longer to save a large log."""
        self.ask_to_stop()
        return self.report(_STOP_WAIT)


class _Rejected(Exception):
    """A request the protocol answers with a JSON-RPC error."""

    def __init__(self, code: int, message: str, data: dict | None = None) -> None:
        super().__init__(message)
        self.code, self.data = code, data


class Server:
    """Answer MCP requests for the ledger under one project root."""

    def __init__(
        self,
        command: Callable[[Sequence[str]], int],
        root: Path,
        *,
        archive: bool = False,
        allowed: Sequence[Sequence[str]] = (),
    ) -> None:
        if archive and allowed:
            raise StoreError("--archive conflicts with --allow-run", code="invalid_input")
        self._command, self._root, self._archive = command, root, archive
        for start in allowed:
            if problem := _batch_file(start[0], root):
                raise StoreError(f"--allow-run: {problem}", code="invalid_input")
        self._allowed = [list(start) for start in allowed]
        self._tools = {**_TOOLS, **(_launch_tools(allowed) if allowed else {})}
        self._instructions = _INSTRUCTIONS + ("" if allowed else _IN_A_SHELL)
        self._launches: list[_Launch] = []
        self._left = False
        self._launching, self._sending = threading.Lock(), threading.Lock()

    def serve(self, source: BinaryIO | None = None, sink: BinaryIO | None = None) -> int:
        """Answer one message per line until *source* ends.

        Other threads answer, so that this one sees the client leave. A call that can
        wait for a run has its own and holds up nothing; the rest are answered in order.
        """
        source = sys.stdin.buffer if source is None else source
        sink = sys.stdout.buffer if sink is None else sink
        lines: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()

        def work() -> None:
            while (line := lines.get()) is not None:
                self._reply(line, sink)

        def start(target: Callable[..., None], *arguments: object) -> threading.Thread:
            thread = threading.Thread(target=target, args=arguments, daemon=True)
            thread.start()
            return thread

        threads = [start(work)]
        try:
            with supervise.stop_requests_interrupt():
                for line in source:
                    if self._can_wait(line):
                        threads = [item for item in threads if item.is_alive()]
                        threads.append(start(self._reply, line, sink))
                    else:
                        lines.put(line)
                self._leave()
                lines.put(None)
                for thread in threads:
                    thread.join()
        except KeyboardInterrupt:
            return 130
        finally:
            self.close()
        return 0

    def _can_wait(self, line: bytes) -> bool:
        """Whether *line* calls a tool that can wait for a run."""
        try:
            called = json.loads(line)["params"]["name"]
        except (ValueError, RecursionError, LookupError, TypeError):
            return False
        return called in ("run", "wait", "stop")

    def _reply(self, line: bytes, sink: BinaryIO) -> None:
        reply = self.answer(line) if line.strip() else None
        if reply is not None:
            text = json.dumps(reply, separators=(",", ":"))
            # The client may have left.
            with self._sending, contextlib.suppress(OSError):
                sink.write(text.encode("ascii") + b"\n")
                sink.flush()

    def _leave(self) -> None:
        """Start no more runs, and ask those still going to stop."""
        with self._launching:
            self._left = True
        for launch in self._launches:
            launch.ask_to_stop()

    def close(self) -> None:
        """Stop the runs still going, which no client would be watching."""
        self._leave()
        for launch in self._launches:
            launch.stop()

    def answer(self, line: bytes) -> dict | None:
        """Return the reply to one message, or None when it takes none."""
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            return {"jsonrpc": "2.0", "error": {"code": -32700, "message": "Parse error"}}
        if not isinstance(message, dict) or not isinstance(message.get("method"), str):
            error = {"code": -32600, "message": "expected one JSON-RPC request"}
            return {"jsonrpc": "2.0", "error": error}
        if "id" not in message:
            return None  # A notification, such as `notifications/cancelled`.
        reply: dict = {"jsonrpc": "2.0", "id": message["id"]}
        try:
            reply["result"] = self._result(message["method"], message.get("params", {}))
        except _Rejected as exc:
            reply["error"] = {"code": exc.code, "message": str(exc)}
            if exc.data is not None:
                reply["error"]["data"] = exc.data
        except Exception as exc:  # A fault in one call must not end the session.
            reply["error"] = {"code": -32603, "message": f"{type(exc).__name__}: {exc}"}
        return reply

    def _result(self, method: str, params: object) -> dict:
        if not isinstance(params, dict):
            raise _Rejected(-32602, "params must be an object")
        meta = params.get("_meta")
        meta = meta if isinstance(meta, dict) else {}
        # A request that names its protocol version is answered on its own;
        # one that does not belongs to a session opened with `initialize`.
        version = meta.get(f"{_META}protocolVersion")
        modern = version is not None
        versions = [MODERN, *LEGACY]
        if modern and version != MODERN:
            data = {"supported": versions, "requested": str(version)}
            raise _Rejected(-32022, "Unsupported protocol version", data)
        if modern and not isinstance(meta.get(f"{_META}clientCapabilities"), dict):
            raise _Rejected(-32602, f"_meta lacks {_META}clientCapabilities")
        cached = {"ttlMs": 300_000, "cacheScope": "public"} if modern else {}
        result: dict
        if method == "initialize" and not modern:
            asked = params.get("protocolVersion")
            result = {
                "protocolVersion": asked if asked in LEGACY else LEGACY[0],
                "capabilities": _CAPABILITIES,
                "serverInfo": _INFO,
                "instructions": self._instructions,
            }
        elif method == "ping" and not modern:
            result = {}
        elif method == "server/discover" and modern:
            result = {
                "supportedVersions": versions,
                "capabilities": _CAPABILITIES,
                "instructions": self._instructions,
                **cached,
            }
        elif method == "tools/list":
            tools = [{"name": name, **tool} for name, tool in self._tools.items()]
            result = {"tools": tools, **cached}
        elif method == "tools/call":
            result = self._call(params.get("name"), params.get("arguments", {}))
        else:
            raise _Rejected(-32601, f"Method not found: {method}")
        if modern:
            result = {"resultType": "complete", **result, "_meta": {f"{_META}serverInfo": _INFO}}
        return result

    def _call(self, name: object, arguments: object) -> dict:
        tool = self._tools.get(name) if isinstance(name, str) else None
        if tool is None:
            raise _Rejected(-32602, f"Unknown tool: {name}")
        if not isinstance(arguments, dict):
            raise _Rejected(-32602, "arguments must be an object")
        problem = _problem(tool["inputSchema"], arguments)
        if problem is not None:
            return _refused("invalid_input", problem)
        if self._archive and not tool["annotations"]["readOnlyHint"]:
            return _refused("invalid_state", "archive mode does not permit changes")
        if name == "run":
            return self._launch(arguments)
        if name in ("wait", "stop"):
            return self._running(str(name), **arguments)
        if name == "logs":
            arguments.setdefault("tail", 100)
        argv = [str(name), "--json-errors", f"--root={self._root}"]
        if self._archive:
            argv.append("--archive")
        if name == "runs" and not arguments.pop("newest_first", False):
            argv.append("--oldest-first")
        argv += _options(arguments)
        given = [arguments[key] for key in ("run", "text") if key in arguments]
        given.extend(arguments.get("runs", []))
        if given:  # After `--` a value is never read as an option.
            argv += ["--", *given, *arguments.get("tags", [])]
        # The command prints to this capture, so stdout carries protocol messages only.
        captured = io.BytesIO()
        printed = io.TextIOWrapper(captured, encoding="utf-8", newline="\n")
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(io.StringIO()):
            status = self._command(argv)
            printed.flush()
        raw = captured.getvalue()
        if name == "logs" and status == 0:
            cut = len(raw) > _LOG_LIMIT
            text = raw[-_LOG_LIMIT:].decode("utf-8", errors="replace")
            return _content(f"[only the last {_LOG_LIMIT} bytes]\n{text}" if cut else text)
        payload = json.loads(raw)
        # `verify` reporting problems has done its work; only a refused call is an error.
        return _content(json.dumps(payload, separators=(",", ":")), failed="error" in payload)

    def _launch(self, arguments: dict) -> dict:
        command = arguments["command"]
        if not any(command[: len(start)] == start for start in self._allowed):
            permitted = "; ".join(map(json.dumps, self._allowed))
            return _refused("invalid_input", f"the command must start with one of: {permitted}")
        if problem := _batch_file(command[0], self._root):  # It may have appeared since startup.
            return _refused("invalid_input", problem)
        options = _options({key: arguments[key] for key in arguments if key != "command"})
        argv = ["run", "--json-errors", "--announce", f"--root={self._root}", *options, "--"]
        with self._launching:
            if self._left:
                return _refused("invalid_state", "the client has disconnected")
            launch = _Launch([*argv, *command])
            self._launches.append(launch)
        return launch.report(_FIRST_WAIT)

    def _running(self, action: str, run: str, seconds: int = _LONGEST_WAIT) -> dict:
        key = run.removeprefix("run-")
        found = [
            launch
            for launch in self._launches
            if len(key) >= 4 and launch.ids.get("run_id", "").startswith(f"run-{key}")
        ]
        if len(found) != 1:
            return _refused(
                "record_not_found",
                "this server did not start that run; `attempts` lists unfinished runs"
                " and `show` describes a finished one",
            )
        if not 0 <= seconds <= _LONGEST_WAIT:
            return _refused("invalid_input", f"seconds must be from 0 to {_LONGEST_WAIT}")
        return found[0].stop() if action == "stop" else found[0].report(seconds)


def _batch_file(program: str, root: Path) -> str | None:
    """Say why a client may not start a Windows batch file, or return None for others."""
    found = supervise.find_program(program, root) or program
    # Windows ignores dots and spaces that end a name.
    if sys.platform != "win32" or not found.rstrip(". ").lower().endswith((".bat", ".cmd")):
        return None
    return (
        f"{program} is a batch file, and Windows can run its arguments as commands."
        " Name the program it starts instead"
    )


def _options(arguments: dict) -> list[str]:
    """Return command-line options for the arguments that are not positionals."""
    options = []
    for key, value in arguments.items():
        if key in _POSITIONAL or value is False:
            continue
        for item in value if isinstance(value, list) else [value]:
            options.append(f"--{key}" if item is True else f"--{key}={item}")
    return options


def _problem(schema: dict, arguments: dict) -> str | None:
    """Say why *arguments* do not fit *schema*, or return None when they do."""
    for key in schema["required"]:
        if key not in arguments:
            return f"missing argument: {key}"
    for key, value in arguments.items():
        kind = schema["properties"].get(key, {}).get("type")
        if kind is None:
            return f"unknown argument: {key}"
        if type(value) is not _TYPES[kind]:
            return f"argument {key} must be of type {kind}"
        if isinstance(value, list) and any(type(item) is not str for item in value):
            return f"argument {key} must hold only strings"
        if key == "runs" and isinstance(value, list) and len(value) != 2:
            return "runs must contain exactly two run IDs"
    return None


def _content(text: str, *, failed: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": failed}


def _refused(code: str, message: str) -> dict:
    return _content(json.dumps({"error": {"code": code, "message": message}}), failed=True)
