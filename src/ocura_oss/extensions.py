# SPDX-License-Identifier: Apache-2.0

"""Commands that other installed packages add, run as ``ocura-oss ext NAME``.

A package registers a function under the ``ocura_oss.commands.v1`` entry-point group.
It takes the arguments after the name and returns an exit status. Finding commands
reads package metadata only; a package's code is imported when its command runs.
"""

from __future__ import annotations

import sys
import traceback
from collections.abc import Sequence
from importlib import metadata

from ocura_oss.errors import StoreError
from ocura_oss.model import ModelError

GROUP = "ocura_oss.commands.v1"
EXIT_FAULT = 70  # The command itself broke, whatever statuses it defines.


def installed() -> dict[str, list[str]]:
    """Return each command's name and the packages that provide it."""
    found: dict[str, list[str]] = {}
    for entry in metadata.entry_points(group=GROUP):
        provider = "unknown package"
        if (package := entry.dist) and package.name:  # A broken installation has no name.
            provider = f"{package.name} {package.version}"
        found.setdefault(entry.name, []).append(provider)
    return {name: sorted(found[name]) for name in sorted(found)}


def run(name: str, arguments: Sequence[str], *, debug: bool = False) -> int:
    """Run the one installed command called *name* and return its exit status."""
    entries = list(metadata.entry_points(group=GROUP, name=name))
    if len(entries) != 1:
        problem = f"{len(entries)} packages provide" if entries else "no installed package provides"
        message = f"{problem} the command {name!r}; see `ocura-oss ext --list`"
        raise StoreError(message, code="invalid_input")
    previous = sys.argv
    sys.argv = [f"ocura-oss ext {name}", *arguments]  # What argparse names in its help.
    try:
        status = entries[0].load()(list(arguments))
        if status is not None and (type(status) is not int or not 0 <= status <= 255):
            raise TypeError("a command returns None or an exit status from 0 to 255")
    except (StoreError, ModelError):
        raise  # Such as an unknown run ID, which the CLI reports as it does elsewhere.
    except Exception as exc:
        if debug:
            traceback.print_exc()
        # The message can hold a private value, so only its type is shown unasked.
        hint = "" if debug else f"; see why with `ocura-oss ext --debug {name}`"
        print(f"error: {name} failed: {type(exc).__name__}{hint}", file=sys.stderr)
        return EXIT_FAULT
    finally:
        sys.argv = previous
    return status or 0
