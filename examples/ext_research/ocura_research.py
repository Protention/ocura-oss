# SPDX-License-Identifier: Apache-2.0

"""Two `ocura-oss ext` commands: `hardware` records a run with the machine it
ran on, and `table` writes recorded runs as a Markdown or CSV table."""

from __future__ import annotations

import argparse
import csv
import os
import platform
import shutil
import subprocess
import sys

import ocura_oss
from ocura_oss import Store


def facts() -> dict[str, str]:
    """Return what this machine reports, keyed by environment variable."""
    found = {
        "HW_CPUS": str(os.cpu_count() or ""),
        "HW_MACHINE": platform.machine(),
        "HW_SYSTEM": platform.system(),
    }
    if smi := shutil.which("nvidia-smi"):
        query = [smi, "--query-gpu=name,memory.total", "--format=csv,noheader"]
        try:
            lines = subprocess.run(query, capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            lines = ""
        gpus = [line.strip() for line in lines.splitlines() if line.strip()]
        if gpus:
            found["HW_GPUS"] = str(len(gpus))
            found["HW_GPU"] = gpus[0]  # Such as "NVIDIA A100-SXM4-40GB, 40960 MiB".
    return {key: value for key, value in found.items() if value}


def hardware(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Record a command with this machine's facts.")
    parser.add_argument("--root", default=".", help="project root (default: .)")
    parser.add_argument("--print", action="store_true", help="print the facts and record nothing")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- COMMAND [ARGUMENT ...]")
    args = parser.parse_args(argv)
    found = facts()
    if args.print:
        print("\n".join(f"{key}={value}" for key, value in found.items()))
        return 0
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("give the command to record after --")
    os.environ.update(found)  # The run inherits them; `env:` mappings record them.
    result = ocura_oss.run(command, root=args.root, observe=True, mirror=True)
    print(f"run: {result.record.id} {result.record.outcome.value}")
    return 0 if result.record.outcome.value == "passed" else 1


def rows(root: str, observed: list[str]) -> list[list[str]]:
    """Return a header and one row per finished run, oldest first."""
    store = Store(root)
    records = [
        store.load_run(item.run.id)
        for item in store.list_runs(limit=None, observed=observed, oldest_first=True).runs
    ]
    labels = sorted({key for record in records for key in record.declared_parameters})
    values = sorted({key for record in records for key in record.observed or {}})
    table = [["run", "outcome", "seconds", *(f"{key} (label)" for key in labels), *values]]
    for record in records:
        seen = record.observed or {}
        seconds = record.duration_seconds
        table.append(
            [
                record.id.removeprefix("run-")[:8],
                record.outcome.value,
                "" if seconds is None else f"{seconds:.2f}",
                *(record.declared_parameters.get(key, "") for key in labels),
                *(seen[key].value or "" if key in seen else "" for key in values),
            ]
        )
    return table


def table(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Write recorded runs as a table.")
    parser.add_argument("--root", default=".", help="project root (default: .)")
    parser.add_argument("--csv", action="store_true", help="write CSV instead of Markdown")
    parser.add_argument(
        "--observed", action="append", default=[], help="filter as `runs --observed` does"
    )
    args = parser.parse_args(argv)
    lines = rows(args.root, args.observed)
    if args.csv:
        csv.writer(sys.stdout, lineterminator="\n").writerows(lines)
        return 0
    lines.insert(1, ["---"] * len(lines[0]))
    for line in lines:
        print("| " + " | ".join(cell.replace("|", "\\|") for cell in line) + " |")
    return 0
