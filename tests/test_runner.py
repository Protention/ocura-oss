# SPDX-License-Identifier: Apache-2.0

import contextlib
import errno
import hashlib
import io
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from ocura_oss import model, runner
from ocura_oss.store import Store, StoreError


@unittest.skipUnless(sys.executable, "requires a Python interpreter")
class RunnerTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        root = Path(self._temporary.name) / "proj"
        self.store = Store(root)
        _, self.pathway = self.store.initialize_state(name="runner tests")

    def test_passing_run_records_evidence_and_separate_logs(self):
        execution = runner.run_command(
            self.store,
            pathway_id=self.pathway.id,
            argv=[sys.executable, "-c", "print('hello'); import sys; sys.stderr.write('oops')"],
            declared_parameters={},
        )
        record = execution.record
        self.assertEqual(record.outcome, model.Outcome.PASSED)
        self.assertEqual(record.return_code, 0)
        self.assertIsNone(record.launch_error_category)
        self.assertGreaterEqual(record.duration_seconds, 0.0)
        model.parse_timestamp(record.started_at, "started_at")
        model.parse_timestamp(record.finished_at, "finished_at")

        stdout_path = self.store.root / record.stdout_log
        stderr_path = self.store.root / record.stderr_log
        self.assertNotEqual(record.stdout_log, record.stderr_log)
        self.assertIn(b"hello", stdout_path.read_bytes())
        self.assertIn(b"oops", stderr_path.read_bytes())
        self.assertEqual(record.stdout_bytes, stdout_path.stat().st_size)
        self.assertEqual(record.stderr_bytes, stderr_path.stat().st_size)

        branch_point = self.store.load_branch_point(execution.branch_point.id)
        self.assertEqual(branch_point.kind, "terminal")
        self.assertTrue(branch_point.branchable)
        self.assertEqual(branch_point.outcome, model.Outcome.PASSED)

    def test_nonzero_run_retains_exact_return_code(self):
        execution = runner.run_command(
            self.store,
            pathway_id=self.pathway.id,
            argv=[sys.executable, "-c", "import sys; sys.exit(7)"],
            declared_parameters={},
        )
        self.assertEqual(execution.record.outcome, model.Outcome.FAILED)
        self.assertEqual(execution.record.return_code, 7)
        self.assertEqual(execution.branch_point.outcome, model.Outcome.FAILED)

    def test_launch_failure_still_creates_terminal_evidence(self):
        missing = "definitely-not-a-real-executable-ocura-oss"
        execution = runner.run_command(
            self.store,
            pathway_id=self.pathway.id,
            argv=[missing],
            declared_parameters={},
        )
        record = execution.record
        self.assertEqual(record.outcome, model.Outcome.LAUNCH_FAILED)
        self.assertIsNone(record.return_code)
        self.assertEqual(record.launch_error_category, "executable_not_found")
        stdout_path = self.store.root / record.stdout_log
        stderr_path = self.store.root / record.stderr_log
        self.assertTrue(stdout_path.is_file())
        self.assertTrue(stderr_path.is_file())
        self.assertEqual(stdout_path.read_bytes(), b"")
        self.assertEqual(stderr_path.read_bytes(), b"")
        branch_point = self.store.load_branch_point(execution.branch_point.id)
        self.assertEqual(branch_point.kind, "terminal")
        self.assertTrue(branch_point.branchable)

    def test_a_bare_name_starts_the_program_that_path_gives(self):
        # Left alone, Windows would start the base Python, which is beside the running one.
        windows = sys.platform == "win32"
        folders = [self.store.root / name for name in ("scripts", "bin")]
        for folder in folders:
            folder.mkdir()
        (folders[0] / "python.py").touch()  # Not a program, though PATHEXT can list .PY.
        program = folders[1] / ("python.cmd" if windows else "python")
        program.write_text("@echo from PATH" if windows else "#!/bin/sh\necho from PATH\n")
        program.chmod(0o755)
        path = os.pathsep.join(folder.name for folder in folders)
        with mock.patch.dict(os.environ, {"PATH": str(self.store.root)}):
            os.putenv("PATH", path)  # Relative to the child, and different from os.environ.
            record = runner.run_command(
                self.store,
                pathway_id=self.pathway.id,
                argv=["python", "-c", "print('another Python')"],
                declared_parameters={},
            ).record
        self.assertEqual(self.store.read_verified_log(run_id=record.id).split(), [b"from", b"PATH"])
        self.assertEqual(record.command[0], "python")
        if windows:
            with (
                mock.patch.dict(os.environ, PATH=str(folders[1])),
                mock.patch.object(runner.observe, "environment", return_value={}),
            ):
                self.assertIsNone(runner.supervise.find_program("python", self.store.root))

    def test_every_attempt_yields_one_run_and_one_terminal_branch_point(self):
        cases = [
            [sys.executable, "-c", "print('ok')"],
            [sys.executable, "-c", "import sys; sys.exit(1)"],
            ["definitely-not-a-real-executable-ocura-oss"],
        ]
        for argv in cases:
            runner.run_command(
                self.store,
                pathway_id=self.pathway.id,
                argv=argv,
                declared_parameters={},
            )
        records = self.store.list_run_records()
        branch_points = self.store.list_branch_points()
        self.assertEqual(len(records), 3)
        self.assertEqual(len(branch_points), 3)
        for branch_point in branch_points:
            self.assertEqual(branch_point.kind, "terminal")
            self.assertTrue(branch_point.branchable)
        self.assertEqual({item.run_id for item in branch_points}, {item.id for item in records})

    def test_unknown_pathway_is_rejected_before_launch(self):
        with self.assertRaises(StoreError):
            runner.run_command(
                self.store,
                pathway_id="pathway-" + "0" * 32,
                argv=[sys.executable, "-c", "print('nope')"],
                declared_parameters={},
            )
        self.assertEqual(self.store.list_run_records(), [])

    def test_declared_parameters_belong_to_the_run_not_the_pathway(self):
        runner.run_command(
            self.store,
            pathway_id=self.pathway.id,
            argv=[sys.executable, "-c", "print('params')"],
            declared_parameters={"batch": "2"},
        )
        records = self.store.list_run_records()
        self.assertEqual(records[0].declared_parameters, {"batch": "2"})
        unchanged = self.store.load_pathway(self.pathway.id)
        self.assertEqual(unchanged.parameters, {})

    def test_command_runs_in_the_project_root(self):
        execution = runner.run_command(
            self.store,
            pathway_id=self.pathway.id,
            argv=[sys.executable, "-c", "import os; print(os.getcwd())"],
            declared_parameters={},
        )
        reported = (self.store.root / execution.record.stdout_log).read_bytes()
        self.assertEqual(Path(reported.decode("utf-8").strip()), self.store.root)

    def test_environment_is_inherited_but_never_serialized(self):
        sentinel_name = "OCURA_OSS_RUNNER_SENTINEL"
        sentinel_value = "secret-sentinel-4242"
        old = os.environ.get(sentinel_name)
        os.environ[sentinel_name] = sentinel_value
        try:
            execution = runner.run_command(
                self.store,
                pathway_id=self.pathway.id,
                argv=[
                    sys.executable,
                    "-c",
                    f"import os; print(os.environ[{sentinel_name!r}])",
                ],
                declared_parameters={},
            )
        finally:
            if old is None:
                del os.environ[sentinel_name]
            else:
                os.environ[sentinel_name] = old

        stdout_log = (self.store.root / execution.record.stdout_log).read_bytes()
        self.assertIn(sentinel_value.encode("utf-8"), stdout_log)
        run_record = (self.store.runs_dir / f"{execution.record.id}.json").read_bytes()
        branch_point_record = (
            self.store.branch_points_dir / f"{execution.branch_point.id}.json"
        ).read_bytes()
        self.assertNotIn(sentinel_value.encode("utf-8"), run_record)
        self.assertNotIn(sentinel_value.encode("utf-8"), branch_point_record)

    def test_large_logs_are_hashed_correctly(self):
        execution = runner.run_command(
            self.store,
            pathway_id=self.pathway.id,
            argv=[
                sys.executable,
                "-c",
                "import sys; sys.stdout.write('line\\n' * 200000)",
            ],
            declared_parameters={},
        )
        stdout_path = self.store.root / execution.record.stdout_log
        data = stdout_path.read_bytes()
        self.assertGreaterEqual(len(data), 1_000_000)
        self.assertEqual(execution.record.stdout_bytes, len(data))
        self.assertEqual(execution.record.stdout_sha256, hashlib.sha256(data).hexdigest())

    def test_unicode_argv_is_preserved_in_the_raw_record(self):
        word = "caf\u00e9-\u00fcmlaut"
        execution = runner.run_command(
            self.store,
            pathway_id=self.pathway.id,
            argv=[sys.executable, "-c", "import sys; print(len(sys.argv[1]))", word],
            declared_parameters={},
        )
        self.assertEqual(execution.record.outcome, model.Outcome.PASSED)
        self.assertIn(word, execution.record.command)
        record = (self.store.runs_dir / f"{execution.record.id}.json").read_text("utf-8")
        self.assertIn(word, record)
        stdout_log = (self.store.root / execution.record.stdout_log).read_bytes()
        self.assertIn(str(len(word)).encode("utf-8"), stdout_log.strip().splitlines()[-1])

    def test_blank_argv_tokens_are_rejected(self):
        for argv in ([], [""], ["ok", ""], [None]):
            with self.subTest(argv=argv), self.assertRaises(StoreError):
                runner.run_command(
                    self.store,
                    pathway_id=self.pathway.id,
                    argv=argv,
                    declared_parameters={},
                )
        self.assertEqual(self.store.list_run_records(), [])

    def test_string_argv_is_rejected_instead_of_split_into_characters(self):
        with self.assertRaisesRegex(StoreError, "argument tokens"):
            runner.run_command(
                self.store,
                pathway_id=self.pathway.id,
                argv="python -V",
                declared_parameters={},
            )
        self.assertEqual(self.store.list_run_records(), [])

    def test_parameter_values_may_contain_equals_signs(self):
        execution = runner.run_command(
            self.store,
            pathway_id=self.pathway.id,
            argv=[sys.executable, "-c", "print('eq')"],
            declared_parameters={"eq": "a=b"},
        )
        self.assertEqual(execution.record.declared_parameters, {"eq": "a=b"})

    def test_failed_run_log_hashes_match_files(self):
        execution = runner.run_command(
            self.store,
            pathway_id=self.pathway.id,
            argv=[
                sys.executable,
                "-c",
                "import sys; sys.stderr.write('err' * 1000); sys.exit(2)",
            ],
            declared_parameters={},
        )
        stderr_data = (self.store.root / execution.record.stderr_log).read_bytes()
        self.assertEqual(execution.record.stderr_bytes, len(stderr_data))
        self.assertEqual(execution.record.stderr_sha256, hashlib.sha256(stderr_data).hexdigest())

    def test_mirror_streams_output_to_terminal_and_log(self):
        import contextlib
        import io

        class Short(io.BytesIO):
            def write(self, data):
                return super().write(data[:3])

        console = Short()

        class BufferedOut:
            def __init__(self, buf):
                self.buffer = buf

        with contextlib.redirect_stdout(BufferedOut(console)):
            execution = runner.run_command(
                self.store,
                pathway_id=self.pathway.id,
                argv=[sys.executable, "-c", "print('tee-marker')"],
                declared_parameters={},
                mirror=True,
            )
        log = (self.store.root / execution.record.stdout_log).read_bytes()
        self.assertIn(b"tee-marker", log)
        self.assertEqual(console.getvalue(), log)
        self.assertEqual(execution.record.outcome, model.Outcome.PASSED)

    def test_mirror_delivers_output_while_the_command_is_still_running(self):
        # The command exits 0 only once the console has received its first line.
        seen = self.store.root / "seen"
        logged_live = []
        child = (
            "import pathlib, sys, time\n"
            "print('early', flush=True)\n"
            "deadline = time.monotonic() + 10\n"
            "while not pathlib.Path('seen').exists():\n"
            "    if time.monotonic() > deadline:\n"
            "        sys.exit(3)\n"
            "    time.sleep(0.01)\n"
        )
        logs_dir = self.store.logs_dir

        class Console(io.BytesIO):
            def write(self, data):
                if b"early" in data:
                    (log,) = logs_dir.glob("*.stdout.log")
                    logged_live.append(log.read_bytes())
                    seen.touch()
                return super().write(data)

        with contextlib.redirect_stdout(types.SimpleNamespace(buffer=Console())):
            execution = runner.run_command(
                self.store,
                pathway_id=self.pathway.id,
                argv=[sys.executable, "-c", child],
                declared_parameters={},
                mirror=True,
            )
        self.assertEqual(execution.record.return_code, 0)
        self.assertEqual(logged_live, [b"early" + os.linesep.encode()])

    def test_a_slow_reader_keeps_no_output_from_the_log(self):
        reading = threading.Event()

        class Pager(io.BytesIO):
            def write(self, data):
                reading.wait(30)
                super().write(data)  # Returns nothing, as a program's own stream may.

        def record():
            child = "import time; print('first', flush=True); time.sleep(0.3); print('last')"
            runner.run_command(
                self.store,
                pathway_id=self.pathway.id,
                argv=[sys.executable, "-c", child],
                declared_parameters={},
                mirror=True,
            )

        pager = Pager()
        with contextlib.redirect_stdout(types.SimpleNamespace(buffer=pager)):
            run = threading.Thread(target=record, daemon=True)
            run.start()
            deadline = time.monotonic() + 30
            while not (saved := self.store.list_run_records()) and time.monotonic() < deadline:
                time.sleep(0.05)
            log = self.store.read_verified_log(saved[0].id, stream="stdout")
            reading.set()
            run.join(30)
        self.assertEqual(log.split(), [b"first", b"last"])
        self.assertEqual(pager.getvalue(), log)

    def test_a_display_that_fails_is_reported_once_the_run_is_recorded(self):
        class Full(io.BytesIO):
            def write(self, data):
                raise OSError(errno.ENOSPC, "No space left on device")

        child = "for _ in range(50): print('a line', flush=True)"
        for stream, problem in (
            (Full(), "No space left"),
            (mock.Mock(write=mock.Mock(return_value=0)), "display accepted no bytes"),
            (io.StringIO(), "string argument"),
        ):
            with (
                self.subTest(problem),
                contextlib.redirect_stdout(types.SimpleNamespace(buffer=stream)),
                self.assertRaisesRegex(StoreError, problem) as caught,
            ):
                runner.run_command(
                    self.store,
                    pathway_id=self.pathway.id,
                    argv=[sys.executable, "-c", child],
                    declared_parameters={},
                    mirror=True,
                )
            self.assertEqual(caught.exception.execution, "recorded")
            log = self.store.read_verified_log(caught.exception.ids["run_id"], stream="stdout")
            self.assertEqual(log.count(b"a line"), 50)

    def test_a_log_that_cannot_be_written_neither_stops_the_command_nor_counts_as_complete(self):
        class Full(io.BytesIO):
            def write(self, data):
                raise OSError(errno.ENOSPC, "No space left on device")

        console = io.BytesIO()
        child = "import time; print('first', flush=True); time.sleep(0.3); print('last')"
        with (
            mock.patch.object(runner, "open", lambda *_, **__: Full(), create=True),
            contextlib.redirect_stdout(types.SimpleNamespace(buffer=console)),
            self.assertRaisesRegex(StoreError, "is incomplete: No space left") as caught,
        ):
            runner.run_command(
                self.store,
                pathway_id=self.pathway.id,
                argv=[sys.executable, "-c", child],
                declared_parameters={},
                mirror=True,
            )
        self.assertEqual(console.getvalue().split(), [b"first", b"last"])
        self.assertEqual(caught.exception.execution, "unknown")
        self.assertEqual(self.store.list_run_records(), [])
        self.assertEqual(len(self.store.list_attempts()), 1)

    def test_a_log_write_that_stalls_does_not_count_as_a_complete_log(self):
        stalled, resumed = threading.Event(), threading.Event()

        class Stalled(io.BytesIO):
            def write(self, data):
                stalled.set()
                resumed.wait(30)
                return super().write(data)

        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as source, os.fdopen(writer, "wb") as pipe:
            pipe.write(b"the end")
            pipe.flush()
            pump = runner._Pump(source, Stalled(), None)
            pump.start()
            self.assertTrue(stalled.wait(30))
            with mock.patch.object(runner, "_STOP_TIMEOUT", 0.05):
                pump.finish_log()
            resumed.set()
            pipe.close()
            runner._poll(lambda: source.closed, time.monotonic() + 5)
        self.assertIsInstance(pump.log_failure, TimeoutError)

    def test_quiet_mode_keeps_output_out_of_the_console(self):
        console = io.StringIO()
        with contextlib.redirect_stdout(console):
            execution = runner.run_command(
                self.store,
                pathway_id=self.pathway.id,
                argv=[sys.executable, "-c", "print('quiet-marker')"],
                declared_parameters={},
                mirror=False,
            )
        self.assertNotIn("quiet-marker", console.getvalue())
        log = (self.store.root / execution.record.stdout_log).read_bytes()
        self.assertIn(b"quiet-marker", log)

    def test_injected_clocks_drive_recorded_times(self):
        import datetime

        fixed_start = datetime.datetime(2026, 3, 1, tzinfo=datetime.UTC)
        ticks = iter([100.0, 102.5])

        execution = runner.run_command(
            self.store,
            pathway_id=self.pathway.id,
            argv=[sys.executable, "-c", "print('timed')"],
            declared_parameters={},
            now=lambda: fixed_start,
            monotonic=lambda: next(ticks),
        )
        self.assertEqual(execution.record.started_at, execution.record.finished_at)
        self.assertEqual(execution.record.duration_seconds, 2.5)


class _FakeProcess:
    def __init__(self):
        import io

        self.pid = 12345
        empty = io.BytesIO(b"")
        self.stdout = empty
        self.stderr = io.BytesIO(b"")
        self._polls = 0
        self.terminated = False

    def poll(self):
        self._polls += 1
        if self._polls == 1:
            raise KeyboardInterrupt
        return -2

    def wait(self, timeout=None):
        return -2

    def terminate(self):
        self.terminated = True


class InterruptedEvidenceTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        root = Path(self._temporary.name) / "proj"
        self.store = Store(root)
        _, self.pathway = self.store.initialize_state(name="interruption tests")

    def test_keyboard_interrupt_records_interrupted_evidence(self):
        from unittest import mock

        with mock.patch.object(runner.supervise.Tether, "launch", return_value=_FakeProcess()):
            execution = runner.run_command(
                self.store,
                pathway_id=self.pathway.id,
                argv=["fake-child"],
                declared_parameters={},
                mirror=False,
            )
        record = execution.record
        self.assertEqual(record.outcome, model.Outcome.INTERRUPTED)
        self.assertIsNone(record.return_code)
        self.assertEqual(record.launch_error_category, "interrupted")
        branch_point = self.store.load_branch_point(execution.branch_point.id)
        self.assertEqual(branch_point.outcome, model.Outcome.INTERRUPTED)
        self.assertEqual(branch_point.kind, "terminal")
        self.assertTrue(branch_point.branchable)
        for relative in (record.stdout_log, record.stderr_log):
            self.assertTrue((self.store.root / relative).is_file())
        report = self.store.verify_state()
        self.assertTrue(report.ok, report.problems)

    def test_interrupted_payload_coherence(self):
        digest = hashlib.sha256(b"").hexdigest()
        run_id = model.make_id("run")
        valid = model.RunRecord(
            id=run_id,
            pathway_id=self.pathway.id,
            started_at="2026-01-01T00:00:00.000000+00:00",
            finished_at="2026-01-01T00:00:01.000000+00:00",
            duration_seconds=1.0,
            outcome=model.Outcome.INTERRUPTED,
            return_code=None,
            launch_error_category="interrupted",
            declared_parameters={},
            command=("x",),
            stdout_log=f".ocura-oss/logs/{run_id}.stdout.log",
            stderr_log=f".ocura-oss/logs/{run_id}.stderr.log",
            stdout_bytes=0,
            stderr_bytes=0,
            stdout_sha256=digest,
            stderr_sha256=digest,
        )
        self.store._save_run(valid)
        loaded = self.store.load_run(run_id)
        self.assertIs(loaded.outcome, model.Outcome.INTERRUPTED)

        wrong_category = model.run_to_payload(valid)
        wrong_category["launch_error_category"] = "something_else"
        with self.assertRaises(model.ValidationError):
            model.run_from_payload(wrong_category)

        with_return_code = model.run_to_payload(valid)
        with_return_code["return_code"] = 15
        with self.assertRaises(model.ValidationError):
            model.run_from_payload(with_return_code)


if __name__ == "__main__":
    unittest.main()
