# SPDX-License-Identifier: Apache-2.0

"""Values a project maps in ``ocura-oss.toml``, read where the command will find them.

Nothing here changes the command or its files. Values inside a Python program are
reported by the program itself, through :mod:`ocura_oss._startup`. A value that cannot
be read is recorded as not observed with the reason; nothing is guessed in its place.
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from ocura_oss import _startup, model
from ocura_oss.errors import classify_os_error
from ocura_oss.store import Store, StoreError

FILE_NAME = "ocura-oss.toml"
_SOURCE = re.compile(r"(arg|flag|file|env|var|argparse)(!?):(.+)", re.DOTALL)
_VARIABLE = re.compile(r"([\w.]+:)?[^\W\d]\w*(\.\w+)*")
_OPTION = re.compile(r"-[^=\s]+")
_NUMBER = re.compile(r"-\.?\d")
_WORDS = re.compile(r"[^A-Za-z0-9]+|(?<=[a-z0-9])(?=[A-Z])")
_SECRET = re.compile(
    r"(token|secrets?|passwords?|passwd|passphrase|credentials?|apikey|auth|authorization"
    r"|cookies?)$|^(key|pass|dsn)$",
    re.I,
)
_VERSION = re.compile(r"-(V:.+|[23][0-9.]*(-[0-9]+|-arm64)?)")
_PYTHON = re.compile(r"(python[0-9.]*(w|t|d|_d|-dbg)?|py|pyw|pypy[0-9.]*)(\.exe)?", re.I)


@dataclass(frozen=True, repr=False)
class Reading:
    """What was read before launch, and what the program is to report as it ends.

    ``observed`` holds both; ``pending`` holds the source of each value not reported
    yet. ``variables`` is the environment to launch with, or None for the inherited one.
    """

    observed: Mapping[str, model.Observed]
    pending: Mapping[str, tuple[str, str]]
    command: Sequence[str]
    start: int
    masked: Sequence[int]
    variables: Mapping[str, str] | None


class Launch:
    """One launch of a command, whose ``process`` ID is set once it has started."""

    def __init__(self, reading: Reading | None) -> None:
        self.reading = reading
        self.environment = dict(reading.variables) if reading and reading.variables else None
        self.folder: str | None = None
        self.process: int | None = None

    def observed(self) -> Mapping[str, model.Observed] | None:
        """Return every observed value, with those the program reported in place."""
        if self.reading is None:
            return None
        found = _report(self)
        observed = dict(self.reading.observed)
        for key in self.reading.pending:
            kind, value, reason = found.get(key, (None, None, "not reported"))
            observed[key] = replace(observed[key], value=value, reason=reason, type=kind)
        return observed


def _sensitive(name: str) -> bool:
    words = _WORDS.split(name)
    return any(_SECRET.search(word) for word in words) or "".join(words).lower().endswith(
        ("sessionid", "connectionstring", "databaseurl", "dburl")
    )


def _sources(name: str, entries: dict) -> dict[str, tuple[str, str]]:
    """Check the entire section before copying the environment or reading a mapped file."""
    sources = {}
    for key, source in entries.items():
        if model._PARAMETER_KEY_PATTERN.fullmatch(key) is None:
            raise _invalid(f"[{name}] invalid parameter name")
        label = f"[{name}] {key}"
        match = _SOURCE.fullmatch(source) if isinstance(source, str) else None
        if match is None or not source.isprintable():
            raise _invalid(
                f"{label}: expected arg:--NAME, flag:--NAME, env:NAME, file:PATH:KEY,"
                " var:NAME, or argparse:NAME"
            )
        kind, allowed, target = match.groups()
        if kind in ("arg", "flag"):
            names = target.split(",")
            if not all(_OPTION.fullmatch(option) for option in names):
                raise _invalid(f"{label}: expected options such as --batch or --batch,-b")
        else:
            names = [target.rpartition(":")[2] if kind in ("file", "var") else target]
        if kind == "var" and not _VARIABLE.fullmatch(target):
            raise _invalid(f"{label}: write var:NAME or var:MODULE:NAME")
        if not allowed and any(_sensitive(item) for item in (key, *names)):
            raise _invalid(
                f"{label} looks like a secret. Remove this mapping or use {kind}!:"
                " only after checking that its value is safe to record"
            )
        sources[key] = (kind, target)
    return sources


def capture(
    store: Store,
    command: Sequence[str],
    masked: Sequence[int],
    *,
    expected_sha256: str | None = None,
) -> Reading | None:
    """Read the mapped values for *command*, or return None when no section names it.

    A mapping that cannot be understood, and a mapped file or key that does not exist,
    raise StoreError before anything is launched.
    """
    root = store.root
    path = root / FILE_NAME
    if expected_sha256 is not None and (
        not isinstance(expected_sha256, str) or not re.fullmatch("[0-9a-fA-F]{64}", expected_sha256)
    ):
        raise _invalid("the expected SHA-256 must be 64 hexadecimal digits")
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StoreError(f"cannot read {FILE_NAME}", code=classify_os_error(exc)) from exc
    # Parse the same bytes we checked, even if the project file changes on disk.
    if expected_sha256 is not None and hashlib.sha256(data).hexdigest() != expected_sha256.lower():
        raise _invalid("mapping file changed since review")
    sections = _parse(FILE_NAME, data)
    found = _section(sections, command)
    if found is None:
        return None
    name, start = found
    if not name.isprintable():
        raise _invalid("invalid script name")
    entries = sections[name]
    if not isinstance(entries, dict):
        raise _invalid(f"[{name}] must be a table")
    if not entries:
        return None
    # Version 0.8 does not honor "requires" in a shared schema 3 ledger.
    # Refuse before reading mapped values, creating a branch or starting work.
    if store.older_format() == 3:
        raise StoreError(
            f"{FILE_NAME} maps values for {name}, but Ocura OSS 0.8 recovery would drop"
            " them in this schema 3 ledger. Use --no-observe (Python: observe=False)"
            " to run without mappings, or use a schema 4 ledger."
        )
    sources = _sources(name, entries)
    files: dict[str, object] = {}
    observed = {}
    pending = {}
    variables: Mapping[str, str] | None = None
    if any(kind in ("env", "var", "argparse") for kind, _ in sources.values()):
        variables = environment()
    unread = "the environment could not be read"
    options = {
        option
        for kind, target in sources.values()
        if kind in ("arg", "flag")
        for option in target.split(",")
    }
    for key, (kind, target) in sources.items():
        type_: str | None = None
        if kind == "env":
            value, reason = None, unread
            if variables is not None:
                value, reason = variables.get(_variable(target, variables)), "not set"
        elif kind == "file":
            (type_, value), reason = _from_file(root, f"[{name}] {key}", target, files), ""
        elif kind in ("var", "argparse"):
            value, reason = None, _unreported(root, command, start, masked)
            if not reason and variables is None:
                reason = unread
            if not reason:
                reason = "the run was not finished"
                pending[key] = (kind, target)
        else:
            value, reason = _from_command(kind, target, command, start, masked, options)
        if value is not None and not _startup.recordable(value):
            value, reason = None, "not text that can be recorded"
        # The same input can also be in a file or the environment. Apply the
        # Python reader's masking rule before writing the launch journal.
        if value is not None and any(_startup.holds(value, command[i]) for i in masked):
            type_, value, reason = None, None, "masked"
        observed[key] = model.Observed(
            source=f"{kind}:{target}",
            value=value,
            reason=reason if value is None else None,
            type=type_,
        )
    return Reading(observed, pending, command, start, masked, variables)


def _unreported(root: Path, command: Sequence[str], start: int, masked: Sequence[int]) -> str:
    """Return why the program cannot report its own values, or nothing when it can."""
    ran, flags = _script(command)
    if start == 0 or start != ran:
        return "Python does not run the script directly"
    # Such a Python would not load the reader, and would pass what loads it to its children.
    isolated = bool(flags & set("IES"))
    program = Path(command[0])
    if sys.platform == "win32" and program.name != command[0]:
        isolated |= any(program.parent.glob("*._pth"))
    if _launches(command[0]):
        # The launcher may take options from a script's first line.
        with contextlib.suppress(OSError, ValueError), open(root / command[start], "rb") as file:
            isolated |= re.match(rb"#!.*\s-", file.readline(1024)) is not None
    if isolated:
        return "Python was started in a way that ignores the reader, such as -I, -E, or -S"
    # The program takes masked values from its own arguments, so they are not written.
    return "masked" if any(index <= start for index in masked) else ""


@contextlib.contextmanager
def reporting(reading: Reading | None) -> Iterator[Launch]:
    """Yield what to launch with, which then returns the observed values."""
    launch = Launch(reading)
    with contextlib.ExitStack() as stack:
        if reading is not None and reading.pending:
            # Without a directory the run goes ahead, and these values are not observed.
            with contextlib.suppress(OSError):
                folder = stack.enter_context(
                    tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
                )
                _prepare(launch, reading, os.path.realpath(folder))
        yield launch


def _prepare(launch: Launch, reading: Reading, folder: str) -> None:
    """Write the program's reader and have Python load it."""
    variables = reading.variables or {}
    key = _variable("PYTHONPATH", variables)
    before = variables.get(key)
    hidden = [index - len(reading.command) for index in reading.masked]
    arguments = ", ".join(
        map(ascii, (dict(reading.pending), reading.command[reading.start], folder, key, hidden))
    )
    # Python is to load the project's own sitecustomize, or to find that there is none.
    text = (
        Path(_startup.__file__).read_text("utf-8")
        + f"\n\ntry:\n    _start({arguments}, {before is None})\nexcept Exception:\n    pass\n"
        + "del sys.modules[__name__]\nimport sitecustomize\n"
    )
    Path(folder, "sitecustomize.py").write_text(text, "utf-8")
    launch.folder = folder
    launch.environment = {**variables, key: folder + (os.pathsep + before if before else "")}


def _report(launch: Launch) -> dict[str, tuple[str | None, str | None, str | None]]:
    """Return what the launched process reported, as each value's type, text, and reason.

    Any Python started with the same environment leaves a report, named by its own ID
    and its parent's. On Windows the process launched may be the one that starts Python.
    """
    assert launch.reading is not None
    reason = "Python did not load the reader"
    with contextlib.suppress(OSError, ValueError, SyntaxError):
        for name in os.listdir(launch.folder) if launch.folder and launch.process else ():
            process, _, parent = name.partition("-")
            starter, _, redirected = parent.partition("-")
            if starter:
                reason = "another process ran Python"
            if process == str(launch.process) or (
                starter == str(launch.process)
                and (redirected or _launches(launch.reading.command[0]))
            ):
                reason = "the program did not exit normally"
                return ast.literal_eval(Path(launch.folder or "", name).read_text("ascii"))
    return dict.fromkeys(launch.reading.pending, (None, None, reason))


def _launches(program: str) -> bool:
    """Whether *program* is the Windows launcher, which only starts Python."""
    return re.fullmatch(r"(.*[\\/])?pyw?(\.exe)?", program, re.I) is not None


def _section(sections: Mapping[str, object], command: Sequence[str]) -> tuple[str, int] | None:
    """Find the section for what *command* runs, and the token that names it.

    A name is the program, or the script or module Python runs. One of several words
    may instead be a launcher and, in order, tokens after it. A script that is only
    another program's input is neither.
    """
    ran, _flags = _script(command)
    found = []
    for name in sections:
        first, *rest = name.split() or [""]
        if ran is not None and _names(name, command[ran]):
            found.append((name, ran))
        elif rest and _names(first, command[0]):
            index = 0
            for word in rest:
                index += 1
                while index < len(command) and not _names(word, command[index]):
                    index += 1
            if index < len(command):
                found.append((name, index))
    return max(found, key=lambda item: len(item[0]), default=None)


def _names(name: str, token: str) -> bool:
    path, name = (text.replace("\\", "/").removesuffix(".exe") for text in (token, name))
    return f"/{path}".endswith(f"/{name}")


def _script(command: Sequence[str]) -> tuple[int | None, set[str]]:
    """Return the position of the program, or of the script or module Python runs.

    Python's own one-letter options come with it. There is no position when Python
    would not run a script, as with --version or an option it does not have.
    """
    flags: set[str] = set()
    if not _PYTHON.fullmatch(command[0].replace("\\", "/").rpartition("/")[2]):
        return 0, flags
    index = 1
    if _launches(command[0]) and index < len(command) and _VERSION.fullmatch(command[index]):
        index += 1
    while index < len(command):
        token = command[index]
        if token == "--":
            index += 1
        if token == "--" or not token.startswith("-"):
            return (index if index < len(command) else None), flags
        takes_next = token == "--check-hash-based-pycs"
        if token == "-" or (token.startswith("--") and not takes_next):
            return None, flags
        # One-letter options may be joined, and the rest of a token is -W's or -X's value.
        for place, letter in enumerate("" if takes_next else token[1:], 2):
            if letter == "m" and place == len(token) and index + 1 < len(command):
                return index + 1, flags
            if letter in "WX":
                takes_next = place == len(token)
                break
            if letter not in "bBdEiIOPqRsStuvx":
                return None, flags
            flags.add(letter)
        index += 1 + takes_next
    return None, flags


def _from_command(
    kind: str,
    target: str,
    command: Sequence[str],
    start: int,
    masked: Sequence[int],
    options: set[str],
) -> tuple[str | None, str]:
    """Read an option from the tokens after the script; the last one given wins.

    Only the command's own parser knows what its options mean, so a token that some
    parser would read as setting this option leaves the value unobserved.
    """
    names = target.split(",")
    end = len(command)
    if "--" in command[start:]:
        end = command.index("--", start)
    at: int | None = None
    joined = False
    uncertain = False
    skip = -1
    for index in range(start + 1, end):
        name, equals, _value = command[index].partition("=")
        if index == skip:
            uncertain |= name.startswith("@")
            continue
        if name in names:
            at, joined = index, bool(equals)
            # Parsers disagree on whether -b=8 gives 8 or =8.
            uncertain |= joined and len(name) == 2
            # A value that looks like the option itself is still its value.
            skip = index + 1 if kind == "arg" and not equals else -1
        elif name not in options:
            # @NAME may be a file of arguments.
            uncertain |= name.startswith("@") or any(_may_set(name, item) for item in names)
    if uncertain:
        return None, "another token in the command may set it"
    if kind == "flag":
        # Absent is not "false": another spelling of the option may have set it.
        if at is None:
            return None, "not in the command"
        if joined:
            return None, "given a value"
        return (None, "masked") if at in masked else ("true", "")
    if at is None:
        return None, "not in the command"
    place = at if joined else at + 1
    if place >= end or (
        not joined and command[place].startswith("-") and not _NUMBER.match(command[place])
    ):
        return None, "no readable value"
    if place in masked or at in masked:
        return None, "masked"
    return command[place].partition("=")[2] if joined else command[place], ""


def _may_set(token: str, option: str) -> bool:
    """Whether some parser would read *token*, which is not *option*, as setting it."""
    token, option = token.replace("_", "-"), option.replace("_", "-")
    if len(token) < 2 or token[0] != "-" or _NUMBER.match(token):
        return False
    if len(option) == 2:
        # A short option may be joined to its value, or to other short options.
        return token[1] != "-" and option[1] in token[1:]
    # argparse accepts a unique prefix, and several parsers add --no-NAME. Some treat
    # -NAME and --NAME alike, or - and _.
    spellings = (option, "-" + option, "--no-" + option.lstrip("-"))
    return token == option[1:] or any(item.startswith(token) for item in spellings)


def environment() -> dict[str, str] | None:
    """Return the variables a command inherits, which os.environ need not match.

    The command is launched with exactly these, so there are none when a mapping cannot
    hold them all: a repeated name, or an entry without one.
    """
    entries: list[str] = []
    try:
        import ctypes

        if sys.platform == "win32":
            kernel32 = ctypes.WinDLL("kernel32")
            kernel32.GetEnvironmentStringsW.restype = ctypes.c_void_p
            kernel32.FreeEnvironmentStringsW.argtypes = (ctypes.c_void_p,)
            block = kernel32.GetEnvironmentStringsW()
            place = block
            while entry := ctypes.wstring_at(place):
                entries.append(entry)
                # A character outside the basic plane takes two UTF-16 units.
                place += len(entry.encode("utf-16-le", "surrogatepass")) + 2
            kernel32.FreeEnvironmentStringsW(block)
        else:
            library = ctypes.CDLL(None)
            pointers = ctypes.POINTER(ctypes.c_char_p)
            if sys.platform == "darwin":
                library._NSGetEnviron.restype = ctypes.POINTER(pointers)
                listed = library._NSGetEnviron().contents
            else:
                listed = pointers.in_dll(library, "environ")
            while listed and (item := listed[len(entries)]) is not None:
                entries.append(os.fsdecode(item))
    except (ImportError, OSError, AttributeError, ValueError):
        return None
    found: dict[str, str] = {}
    for entry in entries:
        # Windows keeps each drive's directory under a name that starts with =.
        name, equals, value = entry[1:].partition("=")
        name = entry[:1] + name
        if not equals or name in found or (entry[0] == "=" and sys.platform != "win32"):
            return None
        found[name] = value
    return found


def _variable(name: str, variables: Mapping[str, str]) -> str:
    """Return the key *name* has, which Windows looks up without regard to case."""
    if sys.platform != "win32":
        return name
    return next((key for key in variables if key.upper() == name.upper()), name)


def _from_file(root: Path, label: str, target: str, files: dict[str, object]) -> tuple[str, str]:
    """Return the type and text of a value in a file inside the project."""
    name, _, key = target.rpartition(":")
    if not name or not key:
        raise _invalid(f"{label}: write file:PATH:KEY, such as file:config.toml:train.lr")
    if name not in files:
        try:
            # Links are followed first, so none can lead out of the project.
            path = Path(os.path.realpath(root / name))
            inside = not Path(name).anchor and path.is_relative_to(os.path.realpath(root))
            data = path.read_bytes() if inside else b""
        except ValueError as exc:
            raise _invalid(f"{label}: {name!a} is not a file path") from exc
        except OSError as exc:
            detail = exc.strerror or exc.__class__.__name__
            raise StoreError(
                f"{label}: cannot read {name}: {detail}", code=classify_os_error(exc)
            ) from exc
        if not inside:
            raise _invalid(f"{label}: {name} is not inside the project root")
        files[name] = _parse(name, data)
    value = files[name]
    for part in key.split("."):
        if not isinstance(value, dict) or part not in value:
            raise _invalid(f"{label}: {name} has no {key}")
        value = value[part]
    try:
        return _startup.describe(value)
    except _startup.Unreadable as exc:
        raise _invalid(f"{label}: {key} {exc}") from exc


def _parse(name: str, data: bytes) -> dict:
    """Read TOML or JSON, the formats the standard library can read."""
    try:
        text = data.decode("utf-8-sig")
        if name.lower().endswith(".json"):
            value = json.loads(text)
        elif name.lower().endswith(".toml"):
            import tomllib

            value = tomllib.loads(text)
        else:
            raise StoreError(f"{name}: only .toml and .json can be read", code="invalid_input")
    except (ValueError, RecursionError) as exc:
        # Parser messages can contain parts of the document, such as a duplicate table.
        line = getattr(exc, "lineno", None)
        where = f" at line {line}" if line else ""
        raise StoreError(f"cannot parse {name}{where}", code="invalid_input") from None
    if not isinstance(value, dict):
        raise StoreError(f"{name} must hold an object", code="invalid_input")
    return value


def _invalid(message: str) -> StoreError:
    return StoreError(f"{FILE_NAME}: {message}", code="invalid_input")
