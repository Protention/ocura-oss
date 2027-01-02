# SPDX-License-Identifier: Apache-2.0
"""Check on a Mac what the test suite leaves out: a terminal, a pipeline, `lsof`, an app's PATH.

Run it as a user runs a script: with the environment activated.
"""

import contextlib
import json
import os
import pty
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

OCURA = shutil.which("ocura-oss") or sys.exit("no environment with ocura-oss is active")
# Shows for at most a minute that it is alive.
BEAT = """import os, time
with open("pid", "w") as stream:
    stream.write(str(os.getpid()))
end = time.monotonic() + 60
while time.monotonic() < end:
    with open("beat", "a") as stream:
        stream.write(".")
    time.sleep(0.1)
"""


def wait_until(condition: Callable[[], object], what: str) -> None:
    end = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < end, f"timed out waiting until {what}"
        time.sleep(0.05)


def ask(root: Path, *arguments: str) -> dict:
    done = subprocess.run([OCURA, *arguments, "--json"], cwd=root, capture_output=True, check=False)
    return json.loads(done.stdout)


def project(folder: Path, name: str) -> Path:
    root = folder / name
    root.mkdir()
    (root / "beat.py").write_text(BEAT)
    ask(root, "init")
    return root


def is_quiet(root: Path) -> bool:
    size = (root / "beat").stat().st_size
    time.sleep(0.5)
    return (root / "beat").stat().st_size == size


def press_ctrl_c(screen: int) -> None:
    os.write(screen, b"\x03")


def check_terminal(root: Path, leave: Callable[[int], object]) -> None:
    """Start a run in a terminal of its own and end it as a person does."""
    pid, screen = pty.fork()
    if not pid:
        os.chdir(root)
        os.execv(OCURA, [OCURA, "run", "--", "python", "beat.py"])
    wait_until((root / "beat").exists, "the command starts")
    leave(screen)
    with contextlib.suppress(OSError):  # A Mac holds up the exit until this is read.
        while os.read(screen, 4096):
            pass
    status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    outcomes = [item["outcome"] for item in ask(root, "runs")["runs"]]
    assert (status, outcomes) == (1, ["interrupted"]), (status, outcomes)
    assert is_quiet(root) and ask(root, "attempts")["attempts"] == [], "something is left"


def check_killed_recorder(root: Path) -> None:
    """Nothing closes a run while its command goes on, and `lsof` names that command."""
    recorder = subprocess.Popen([OCURA, "run", "--quiet", "--", "python", "beat.py"], cwd=root)
    wait_until((root / "beat").exists, "the command starts")
    recorder.kill()
    recorder.wait()
    (attempt,) = ask(root, "attempts")["attempts"]
    assert attempt["state"] == "running" and ask(root, "recover")["recovered"] == [], attempt
    lock = f".ocura-oss/attempts/{attempt['id']}.lock"
    named = subprocess.run(["lsof", "-t", lock], cwd=root, capture_output=True, check=True)
    assert named.stdout.split() == [(root / "pid").read_bytes()], named
    os.kill(int(named.stdout), signal.SIGKILL)
    wait_until(lambda: ask(root, "recover")["recovered"], "the run can be closed")
    assert ask(root, "verify")["status"] == "ok"


def check_paused_reader(root: Path) -> None:
    """A pager left on its first page for longer than `run` waits cuts nothing off."""
    command = f"'{OCURA}' run -- python -c \"print('x' * 127999)\" | (sleep 7; wc -c)"
    shown = subprocess.run(["sh", "-c", command], cwd=root, capture_output=True, check=True)
    (log,) = (root / ".ocura-oss" / "logs").glob("*.stdout.log")
    assert int(shown.stdout) == log.stat().st_size == 128000, (shown.stdout, log.stat().st_size)


def check_app(root: Path) -> None:
    """A client opened from the Dock gets launchd's PATH, so it needs full paths."""
    label, out = "ocura-oss.ci.path", root / "environment"
    submit = ["launchctl", "submit", "-l", label, "-o", str(out), "--", "/usr/bin/env"]
    subprocess.run(submit, check=True)
    try:
        wait_until(lambda: out.exists() and "PATH=" in out.read_text(), "launchd runs env")
    finally:
        subprocess.run(["launchctl", "remove", label], check=False)
    path = next(line[5:] for line in out.read_text().splitlines() if line.startswith("PATH="))
    print("launchd's PATH:", path)
    assert shutil.which("ocura-oss", path=path) is None, path
    call = {"name": "run", "arguments": {"command": [sys.executable, "-c", "print('hi')"]}}
    client = {"name": "ci", "version": "0"}
    opening = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": client}
    requests = [("initialize", opening), ("tools/call", call)]
    with subprocess.Popen(
        [OCURA, "mcp", "--root", str(root), "--allow-run", sys.executable],
        cwd="/",
        env={"PATH": path, "HOME": os.environ["HOME"]},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as server:
        for number, (method, params) in enumerate(requests, 1):
            request = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
            print(json.dumps(request), file=server.stdin, flush=True)
            reply = json.loads(server.stdout.readline())["result"]
    assert json.loads(reply["content"][0]["text"])["outcome"] == "passed", reply


def main(folder: Path) -> None:
    for name, check in (
        ("Ctrl+C in a terminal", lambda root: check_terminal(root, press_ctrl_c)),
        ("a closed terminal window", lambda root: check_terminal(root, os.close)),
        ("a killed recorder", check_killed_recorder),
        ("a paused reader", check_paused_reader),
        ("an app opened from the Dock", check_app),
    ):
        check(project(folder, name.replace(" ", "-")))
        print("passed:", name, flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        main(Path(folder).resolve())
