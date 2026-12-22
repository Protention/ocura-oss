# SPDX-License-Identifier: Apache-2.0
"""Use one ledger from an earlier release and from this version in turn.

Usage: python cross_version.py RELEASE. The release is installed from PyPI into its own
environment; this version is the copy installed for the Python running the script.
The ledger must stay usable from both until it is upgraded.
"""

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import venv
from pathlib import Path
from unittest.mock import patch

from ocura_oss import Store, index, run

ENVIRONMENT = {
    key: value
    for key, value in os.environ.items()
    if key != "PYTHONPATH" and not key.startswith("OCURA_OSS_")
}


def schemas(root: Path) -> set[int]:
    """Return the schema versions of the records under *root*."""
    records = (root / ".ocura-oss").rglob("*.json")
    return {
        json.loads(path.read_text(encoding="utf-8"))["schema_version"]
        for path in records
        if path.name != "settings.json"
    }


def interrupt_recording(root: Path, command: list[str], *, minimal: bool) -> Path:
    """Leave the real journal after launch, just before saving the run."""
    with patch.object(Store, "_save_run", side_effect=KeyboardInterrupt):
        try:
            run(command, root=root, minimal=minimal, observe=not minimal)
        except KeyboardInterrupt:
            pass
        else:
            raise AssertionError("recording was not interrupted")
    (attempt,) = (root / ".ocura-oss" / "attempts").glob("*.json")
    return attempt


def main(release: str) -> None:
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary).resolve()
        venv.create(work / "old", with_pip=True)
        python = str(work / "old" / ("Scripts" if os.name == "nt" else "bin") / "python")
        old = (python, "-m", "ocura_oss")
        package = f"ocura-oss=={release}"
        subprocess.run([python, "-m", "pip", "install", "--quiet", package], check=True)
        # This version keeps its index from the first listing on, so the release meets one.
        new = (sys.executable, "-m", "ocura_oss")
        root = work / "project"
        root.mkdir()

        def text(version: tuple[str, ...], *arguments: str) -> str:
            done = subprocess.run(
                [*version, *arguments],
                cwd=root,
                env=ENVIRONMENT,
                capture_output=True,
                text=True,
                check=False,
            )
            assert done.returncode == 0, (version, arguments, done.stdout, done.stderr)
            return done.stdout

        def result(version: tuple[str, ...], *arguments: str) -> dict:
            return json.loads(text(version, arguments[0], "--json", *arguments[1:]))

        def record(version: tuple[str, ...], source: dict | None, value: str) -> dict:
            origin = ["--from", source["branch_point_id"], "--reason", "next"] if source else []
            workload = ["--", sys.executable, "-c", f"print({value})"]
            return result(version, "run", *origin, *workload)

        def check(
            version: tuple[str, ...], runs: list[dict], *, minimal: tuple[str, ...] = ()
        ) -> None:
            assert result(version, "verify")["status"] == "ok"
            order = ["--oldest-first"] if version == new else []  # The only order up to 0.10.
            listed = [item["id"] for item in result(version, "runs", "--all", *order)["runs"]]
            assert [key for key in listed if key in minimal] == list(minimal), listed
            logged = [key for key in listed if key not in minimal]
            assert logged == [item["run_id"] for item in runs], listed
            for value, item in enumerate(runs, 1):
                assert text(version, "logs", item["run_id"]).split() == [str(value)]

        assert release in text(old, "--version"), "the earlier release is not the one asked for"
        result(old, "init", "--name", "shared")
        runs = [record(old, None, "1")]
        written = schemas(root)

        # This version records into the earlier release's ledger and leaves it readable there.
        runs.append(record(new, runs[-1], "2"))
        text(new, "note", runs[0]["run_id"], "kept")
        check(new, runs)
        assert schemas(root) == written, schemas(root)
        assert (root / ".ocura-oss" / "index.sqlite").is_file()
        check(old, runs)
        # Each version must also cope with an index that the other one started.
        database = root / ".ocura-oss" / index.FILE_NAME
        for first, second in ((old, new), (new, old)):
            database.unlink(missing_ok=True)
            check(first, runs)
            check(second, runs)
            with contextlib.closing(sqlite3.connect(database)) as connection:
                assert connection.execute("PRAGMA user_version").fetchone() == (index.LAYOUT,)
        runs.append(record(old, runs[-1], "3"))
        (work / "manifest").write_text(text(old, "manifest"), encoding="utf-8")
        check(new, runs)
        text(new, "verify", "--against", str(work / "manifest"))
        pair = result(new, "compare", runs[0]["run_id"], runs[2]["run_id"])
        assert pair["output"]["stdout"]["changed"] is True, pair
        assert pair["relationship"] == "no_direct_branch", pair

        (root / "train.py").write_text("print(4)\n", encoding="utf-8")
        (root / "ocura-oss.toml").write_text(
            '["train.py"]\nbatch = "arg:--batch"\n', encoding="utf-8"
        )
        command = [sys.executable, "train.py", "--batch", "8"]
        if written == {3}:
            refused = subprocess.run(
                [*new, "run", "--json-errors", "--observe", "--", *command],
                cwd=root,
                env=ENVIRONMENT,
                text=True,
                capture_output=True,
                check=False,
            )
            assert refused.returncode == 2 and "--no-observe" in refused.stderr, refused
            assert json.loads(refused.stdout)["error"]["execution"] == "not_started"
        runs.append(result(new, "run", "--no-observe", "--", *command))
        assert "observation_counts" not in runs[-1] and schemas(root) == written
        check(old, runs)

        # The earlier release must read and recover minimal attempts without
        # seeing the command text, creating output logs or upgrading history.
        quiet = result(new, "run", "--minimal", "--", *command)
        pending = interrupt_recording(root, command, minimal=True)
        assert "train.py" not in pending.read_text("utf-8")
        result(old, "recover")
        assert not pending.exists()
        for run_id, status in ((quiet["run_id"], "passed"), (pending.stem, "abandoned")):
            saved = result(old, "show", run_id, "--command")["run"]
            assert saved["outcome"] == status
            assert saved["command"] == ["<masked>"] * len(command)
            assert saved["output_capture"] == "none" and saved["stdout_log"] is None
            assert saved["stderr_log"] is None
        assert schemas(root) == written
        assert result(old, "verify")["status"] == result(new, "verify")["status"] == "ok"

        # Upgrading keeps every run and its ID, and leaves all records in one schema.
        text(new, "settings", "upgrade=overwrite")
        runs.append(record(new, runs[-1], "5"))
        check(new, runs, minimal=(quiet["run_id"], pending.stem))
        assert len(schemas(root)) == 1, schemas(root)
        assert result(new, "show", runs[0]["run_id"])["note"]["text"] == "kept"

        # A release that cannot keep a mapped attempt's values must leave the attempt alone.
        attempt = interrupt_recording(root, command, minimal=False)
        journal = attempt.read_bytes()
        recovery = subprocess.run(
            [*old, "recover"],
            cwd=root,
            env=ENVIRONMENT,
            text=True,
            capture_output=True,
            check=False,
        )
        if release in ("0.8.0", "0.9.0"):
            assert recovery.returncode == 2, recovery
            if written == {4}:
                assert "observed-recovery" in recovery.stderr, recovery
            assert attempt.read_bytes() == journal
            assert not (root / ".ocura-oss" / "runs" / attempt.name).exists()
            result(new, "recover")
        else:
            assert recovery.returncode == 0, recovery
        saved = result(new, "show", attempt.stem)["run"]
        assert saved["outcome"] == "abandoned" and saved["observed"]["batch"]["value"] == "8"
        assert text(new, "logs", attempt.stem).strip() == "4"
        assert result(new, "verify")["status"] == "ok"
        if written == {4}:
            assert result(old, "verify")["status"] == "ok"
            assert result(old, "show", attempt.stem)["run"]["outcome"] == "abandoned"
            assert result(new, "show", attempt.stem)["run"] == saved
    print(f"ledger shared with ocura-oss {release}: passed")


if __name__ == "__main__":
    main(sys.argv[1])
