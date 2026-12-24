# SPDX-License-Identifier: Apache-2.0
"""Check that the installed package starts the programs of the active virtual environment.

Run it as a user runs a script: with the environment activated, or through `uv run`.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PREFIX = ["python", "-c", "import sys; print(sys.prefix)"]
TRAIN = """import argparse, sys
parser = argparse.ArgumentParser()
parser.add_argument("--lr", type=float)
parser.add_argument("--batch", type=int, default=8)
applied = parser.parse_args().batch * 2
print(sys.prefix)
"""
MAPPING = """["train.py"]
lr = "arg:--lr"
batch = "argparse:batch"
applied = "var:applied"
"""


def main(root: Path) -> None:
    ocura = shutil.which("ocura-oss")
    assert ocura and sys.prefix != sys.base_prefix, "no environment with ocura-oss is active"

    def cli(*arguments: str) -> dict:
        done = subprocess.run(
            [ocura, *arguments], cwd=root, capture_output=True, text=True, check=False
        )
        assert done.returncode == 0, (arguments, done.stdout, done.stderr)
        return json.loads(done.stdout)

    def printed(result: dict) -> str:
        return (root / result["stdout_log"]).read_text().strip()

    def check_python(how: str, result: dict) -> None:
        print(f"{how}: {printed(result)}")
        assert os.path.samefile(printed(result), sys.prefix), f"expected {sys.prefix}"

    cli("init", "--json")
    check_python("run", cli("run", "--json", "--", *PREFIX))

    (root / "train.py").write_text(TRAIN)
    (root / "ocura-oss.toml").write_text(MAPPING)
    run = cli("run", "--json", "--observe", "--", "python", "train.py", "--lr", "0.0003")
    check_python("run --observe", run)
    observed = cli("show", run["run_id"], "--json")["run"]["observed"]
    values = {name: item["value"] for name, item in observed.items()}
    assert values == {"lr": "0.0003", "batch": "8", "applied": "16"}, observed

    # On Windows both of these names stand for batch files.
    print("npm:", printed(cli("run", "--json", "--", "npm", "--version")))
    windows = sys.platform == "win32"
    tool = root / "tools" / ("greet.cmd" if windows else "greet")
    tool.parent.mkdir()
    tool.write_text("@echo [%~1] [%~2]\n" if windows else '#!/bin/sh\necho "[$1] [$2]"\n')
    tool.chmod(0o755)
    os.environ["PATH"] += os.pathsep + str(tool.parent)
    greeting = printed(cli("run", "--json", "--", "greet", "hello there", "two"))
    assert greeting == "[hello there] [two]", greeting

    server = subprocess.Popen(
        [ocura, "mcp", "--allow-run", "python"],
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    with server:

        def ask(number: int, method: str, **params: object) -> dict:
            request = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
            print(json.dumps(request), file=server.stdin, flush=True)
            return json.loads(server.stdout.readline())["result"]

        def tool_result(number: int, name: str, **arguments: object) -> dict:
            reply = ask(number, "tools/call", name=name, arguments=arguments)
            return json.loads(reply["content"][0]["text"])

        client = {"name": "ci", "version": "0"}
        ask(1, "initialize", protocolVersion="2025-11-25", capabilities={}, clientInfo=client)
        started = tool_result(2, "run", command=PREFIX)
        check_python("MCP run", tool_result(3, "wait", run=started["run_id"]))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        main(Path(folder))
    print("the active environment's programs ran")
