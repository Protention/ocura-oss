# SPDX-License-Identifier: Apache-2.0

"""Values a project maps in ``ocura-oss.toml``, read where the command will find them.

Nothing here changes the command, its environment, or its files. A value that cannot
be read is recorded as not observed with the reason; nothing is guessed in its place.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from ocura_oss import model
from ocura_oss.errors import classify_os_error
from ocura_oss.store import StoreError

FILE_NAME = "ocura-oss.toml"
_SOURCE = re.compile(r"(arg|flag|file|env)(!?):(.+)", re.DOTALL)
_OPTION = re.compile(r"-[^=\s]+")
_NUMBER = re.compile(r"-\.?\d")
_SECRET = re.compile(r"(token|secret|password|passwd|credentials?|apikey|auth)$|^(key|pass)$", re.I)


def capture(
    root: Path, command: Sequence[str], masked: Sequence[int]
) -> dict[str, model.Observed] | None:
    """Return the mapped values for *command*, or None when no section names its script.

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
    options = {
        name
        for source in entries.values()
        if isinstance(source, str) and source.startswith(("arg", "flag"))
        for name in source.partition(":")[2].split(",")
    }
    for key, source in entries.items():
        if model._PARAMETER_KEY_PATTERN.fullmatch(key) is None:
            raise _invalid(f"[{name}] {key}: invalid parameter name")
        match = _SOURCE.fullmatch(source) if isinstance(source, str) else None
        if match is None:
            raise _invalid(
                f"[{name}] {key}: expected arg:--NAME, flag:--NAME, env:NAME, or file:PATH:KEY"
            )
        kind, allowed, target = match.groups()
        words = re.split(r"[^A-Za-z0-9]+", target.rpartition(":")[2])
        if not allowed and any(_SECRET.search(word) for word in words):
            raise _invalid(
                f"[{name}] {key}: {target} looks like a secret, and its value would be"
                f" recorded; write {kind}!:{target} if it is not one"
            )
        if kind == "env":
            value, reason = os.environ.get(target), "not set"
        elif kind == "file":
            value, reason = _from_file(root, f"[{name}] {key}", target, files), ""
        else:
            value, reason = _from_command(
                kind, target, command, start, masked, options, f"[{name}] {key}"
            )
        observed[key] = model.Observed(
            source=f"{kind}:{target}", value=value, reason=None if value is not None else reason
        )
    return observed


def _section(sections: Mapping[str, object], command: Sequence[str]) -> tuple[str, int] | None:
    """Find the first token that a section names, as a whole path or its last parts."""
    for index, token in enumerate(command):
        path = "/" + token.replace("\\", "/").removeprefix("./")
        named = [name for name in sections if path.endswith("/" + name.replace("\\", "/"))]
        if named:
            return max(named, key=len), index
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
    """Read an option from the tokens after the script; the last one given wins."""
    names = target.split(",")
    if not all(_OPTION.fullmatch(name) for name in names):
        raise _invalid(f"{label}: {target} must name options, such as --batch or --batch,-b")
    end = len(command)
    if "--" in command[start:]:
        end = command.index("--", start)
    at: int | None = None
    joined = False
    abbreviated = False
    skip = -1
    for index in range(start + 1, end):
        name, equals, _value = command[index].partition("=")
        # argparse accepts a unique prefix of an option. One mapped in its own right
        # is a real option; any other may set this one, so the value is not certain.
        if index != skip and name.startswith("--") and name not in options:
            abbreviated |= any(option.startswith(name) for option in names)
        if index != skip and name in names:
            at, joined = index, bool(equals)
            # A value that looks like the option itself is still its value.
            skip = index + 1 if kind == "arg" and not equals else -1
    if abbreviated:
        return None, "may be abbreviated in the command"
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


def _from_file(root: Path, label: str, target: str, files: dict[str, object]) -> str:
    name, _, key = target.rpartition(":")
    if not name or not key:
        raise _invalid(f"{label}: write file:PATH:KEY, such as file:config.toml:train.lr")
    if name not in files:
        try:
            data = (root / name).read_bytes()
        except OSError as exc:
            detail = exc.strerror or exc.__class__.__name__
            raise StoreError(
                f"{label}: cannot read {name}: {detail}", code=classify_os_error(exc)
            ) from exc
        files[name] = _parse(name, data)
    value = files[name]
    for part in key.split("."):
        if not isinstance(value, dict) or part not in value:
            raise _invalid(f"{label}: {name} has no {key}")
        value = value[part]
    if isinstance(value, str):
        return value
    return json.dumps(value, sort_keys=True, default=str)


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
    except ValueError as exc:  # Undecodable, or not valid TOML or JSON.
        raise StoreError(f"cannot parse {name}: {exc}", code="invalid_input") from exc
    if not isinstance(value, dict):
        raise StoreError(f"{name} must hold an object", code="invalid_input")
    return value


def _invalid(message: str) -> StoreError:
    return StoreError(f"{FILE_NAME}: {message}", code="invalid_input")
