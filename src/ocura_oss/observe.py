# SPDX-License-Identifier: Apache-2.0

"""Values a project maps in ``ocura-oss.toml``, read where the command will find them.

Nothing here changes the command or its files. Values inside a Python program are
reported by the program itself, through :mod:`ocura_oss._startup`. A value that cannot
be read is recorded as not observed with the reason; nothing is guessed in its place.
"""

from __future__ import annotations

import ast
import contextlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from ocura_oss import _startup, model
from ocura_oss.errors import classify_os_error
from ocura_oss.store import StoreError

FILE_NAME = "ocura-oss.toml"
_SOURCE = re.compile(r"(arg|flag|file|env|var|argparse)(!?):(.+)", re.DOTALL)
_VARIABLE = re.compile(r"([\w.]+:)?[^\W\d]\w*(\.\w+)*")
_OPTION = re.compile(r"-[^=\s]+")
_NUMBER = re.compile(r"-\.?\d")
_WORDS = re.compile(r"[^A-Za-z0-9]+|(?<=[a-z0-9])(?=[A-Z])")
_SECRET = re.compile(
    r"(token|secrets?|passwords?|passwd|passphrase|credentials?|apikey|auth)$|^(key|pass)$", re.I
)
_PYTHON = re.compile(r"(python[0-9.]*(w|t|d|_d|-dbg)?|py|pyw|pypy[0-9.]*)(\.exe)?", re.I)


@dataclass(frozen=True)
class Reading:
    """What was read before launch, and what the program is to report as it ends.

    ``observed`` holds both; ``pending`` holds the source of each value not reported
    yet. ``variables`` is the environment, or None where it could not be read.
    """

    observed: Mapping[str, model.Observed]
    pending: Mapping[str, tuple[str, str]]
    script: str
    hidden: Sequence[str]
    variables: Mapping[str, str] | None


def capture(root: Path, command: Sequence[str], masked: Sequence[int]) -> Reading | None:
    """Read the mapped values for *command*, or return None when no section names it.

    A mapping that cannot be understood, and a mapped file or key that does not exist,
    raise StoreError before anything is launched.
    """
    path = root / FILE_NAME
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StoreError(f"cannot read {FILE_NAME}", code=classify_os_error(exc)) from exc
    sections = _parse(FILE_NAME, data)
    found = _section(sections, command)
    if found is None:
        return None
    name, start = found
    entries = sections[name]
    if not isinstance(entries, dict):
        raise _invalid(f"[{name}] must be a table")
    files: dict[str, object] = {}
    observed = {}
    pending = {}
    variables = environment()
    options = {
        name
        for source in entries.values()
        if isinstance(source, str) and re.match(r"(arg|flag)!?:", source)
        for name in source.partition(":")[2].split(",")
    }
    for key, source in entries.items():
        if model._PARAMETER_KEY_PATTERN.fullmatch(key) is None:
            raise _invalid(f"[{name}] {key}: invalid parameter name")
        match = _SOURCE.fullmatch(source) if isinstance(source, str) else None
        if match is None:
            raise _invalid(
                f"[{name}] {key}: expected arg:--NAME, flag:--NAME, env:NAME, file:PATH:KEY,"
                " var:NAME, or argparse:NAME"
            )
        kind, allowed, target = match.groups()
        words = _WORDS.split(target.rpartition(":")[2])
        if not allowed and any(_SECRET.search(word) for word in words):
            raise _invalid(
                f"[{name}] {key}: {target} looks like a secret, and its value would be"
                f" recorded; write {kind}!:{target} if it is not one"
            )
        type_: str | None = None
        if kind == "env":
            value, reason = None, "the environment could not be read"
            if variables is not None:
                value, reason = variables.get(_variable(target, variables)), "not set"
        elif kind == "file":
            (type_, value), reason = _from_file(root, f"[{name}] {key}", target, files), ""
        elif kind in ("var", "argparse"):
            if kind == "var" and not _VARIABLE.fullmatch(target):
                raise _invalid(f"[{name}] {key}: write var:NAME or var:MODULE:NAME")
            value, reason = None, "Python does not run the script directly"
            if start == _script(command):
                reason = "the run was not finished"
                pending[key] = (kind, target)
        else:
            value, reason = _from_command(
                kind, target, command, start, masked, options, f"[{name}] {key}"
            )
        if value is not None and not _startup.recordable(value):
            value, reason = None, "not text that can be recorded"
        observed[key] = model.Observed(
            source=f"{kind}:{target}",
            value=value,
            reason=reason if value is None else None,
            type=type_,
        )
    hidden = [command[index] for index in masked]
    return Reading(observed, pending, command[start], hidden, variables)


@contextlib.contextmanager
def reporting(
    reading: Reading | None,
) -> Iterator[tuple[dict[str, str] | None, Callable[[], Mapping[str, model.Observed] | None]]]:
    """Yield the environment to launch with and a call that returns the observed values.

    The environment is None, for the inherited one, unless the program is to report.
    """
    if reading is None or not reading.pending:
        yield None, lambda: reading.observed if reading else None
        return
    with contextlib.ExitStack() as stack:
        launch = report = None
        try:
            folder = stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
            if reading.variables is not None:
                report = os.path.join(os.path.realpath(folder), "report")
                launch = _prepare(reading, reading.variables, report)
        except OSError:
            pass  # The run goes ahead, and these values are not observed.
        yield launch, lambda: _reported(reading, report)


def _prepare(reading: Reading, variables: Mapping[str, str], report: str) -> dict[str, str]:
    """Write the program's reader and return the environment that has Python load it."""
    folder = os.path.dirname(report)
    key = _variable("PYTHONPATH", variables)
    before = variables.get(key)
    arguments = ", ".join(map(ascii, (dict(reading.pending), reading.script, report, before)))
    # Python is to load the project's own sitecustomize, or to find that there is none.
    text = (
        Path(_startup.__file__).read_text("utf-8")
        + f"\n\ntry:\n    _start({arguments})\nexcept Exception:\n    pass\n"
        + "del sys.modules[__name__]\nimport sitecustomize\n"
    )
    Path(folder, "sitecustomize.py").write_text(text, "utf-8")
    return {**variables, key: folder + (os.pathsep + before if before else "")}


def _reported(reading: Reading, report: str | None) -> dict[str, model.Observed]:
    """Return every observed value, with those the program reported in place."""
    found: dict[str, tuple[str | None, str | None, str | None]] = {}
    missing = "Python did not load the reader"
    try:
        if report is not None and (text := Path(report).read_text("ascii")) is not None:
            missing = "the program did not exit normally"
            found = ast.literal_eval(text)
    except (OSError, ValueError, SyntaxError):
        pass
    observed = dict(reading.observed)
    for key in reading.pending:
        kind, value, reason = found.get(key, (None, None, missing))
        if value is not None and any(_holds(value, token) for token in reading.hidden):
            kind, value, reason = None, None, "masked"
        observed[key] = replace(observed[key], value=value, reason=reason, type=kind)
    return observed


def _holds(text: str, token: str) -> bool:
    """Whether *text* could show part of a masked argument."""
    for secret in filter(None, (token, token.partition("=")[2])):
        if secret in text or repr(secret)[1:-1] in text or text in secret:
            return True
        with contextlib.suppress(ValueError):
            # The program may have converted it, so 0012 is also 12.0.
            number = float(secret)
            if any(float(item) == number for item in model._NUMBER.findall(text)):
                return True
    return False


def _section(sections: Mapping[str, object], command: Sequence[str]) -> tuple[str, int] | None:
    """Find the section for what *command* runs, and the token that names it.

    One word names the program, or the script or module Python runs. Several words
    name a launcher and, in order, tokens after it. A script that is only another
    program's input is neither.
    """
    ran = _script(command)
    found = []
    for name in sections:
        first, *rest = name.split() or [""]
        index = 0 if rest else ran
        if index is None or not _names(first, command[index]):
            continue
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


def _script(command: Sequence[str]) -> int | None:
    """Return the position of the program, or of the script or module Python runs."""
    if not _PYTHON.fullmatch(command[0].replace("\\", "/").rpartition("/")[2]):
        return 0
    index = 1
    while index < len(command):
        token = command[index]
        if not token.startswith("-"):
            return index
        if token in ("-", "--"):
            return None
        takes_next = token == "--check-hash-based-pycs"
        # One-letter options may be joined, and the rest of a token is -W's or -X's value.
        for place, letter in enumerate("" if token.startswith("--") else token):
            last = place + 1 == len(token)
            if letter == "m" and last and index + 1 < len(command):
                return index + 1
            if letter in "cm":
                return None
            if letter in "WX":
                takes_next = last
                break
        index += 1 + takes_next
    return None


def _from_command(
    kind: str,
    target: str,
    command: Sequence[str],
    start: int,
    masked: Sequence[int],
    options: set[str],
    label: str,
) -> tuple[str | None, str]:
    """Read an option from the tokens after the script; the last one given wins.

    Only the command's own parser knows what its options mean, so a token that some
    parser would read as setting this option leaves the value unobserved.
    """
    names = target.split(",")
    if not all(_OPTION.fullmatch(name) for name in names):
        raise _invalid(f"{label}: {target} must name options, such as --batch or --batch,-b")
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
    """Return the variables a command inherits, which os.environ need not match."""
    found: dict[str, str] = {}
    try:
        import ctypes

        if sys.platform == "win32":
            kernel32 = ctypes.WinDLL("kernel32")
            kernel32.GetEnvironmentStringsW.restype = ctypes.c_void_p
            kernel32.FreeEnvironmentStringsW.argtypes = (ctypes.c_void_p,)
            block = kernel32.GetEnvironmentStringsW()
            place = block
            while entry := ctypes.wstring_at(place):
                # Windows keeps each drive's directory under a name that starts with =.
                name, _, value = entry[1:].partition("=")
                found[entry[0] + name] = value
                place += 2 * (len(entry) + 1)
            kernel32.FreeEnvironmentStringsW(block)
            return found
        library = ctypes.CDLL(None)
        pointers = ctypes.POINTER(ctypes.c_char_p)
        if sys.platform == "darwin":
            library._NSGetEnviron.restype = ctypes.POINTER(pointers)
            entries = library._NSGetEnviron().contents
        else:
            entries = pointers.in_dll(library, "environ")
        index = 0
        while entries and (item := entries[index]) is not None:
            name, _, value = os.fsdecode(item).partition("=")
            found.setdefault(name, value)
            index += 1
    except (ImportError, OSError, AttributeError, ValueError):
        return None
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
    except (ValueError, RecursionError) as exc:  # Undecodable, or not valid TOML or JSON.
        raise StoreError(f"cannot parse {name}: {exc}", code="invalid_input") from exc
    if not isinstance(value, dict):
        raise StoreError(f"{name} must hold an object", code="invalid_input")
    return value


def _invalid(message: str) -> StoreError:
    return StoreError(f"{FILE_NAME}: {message}", code="invalid_input")
