# SPDX-License-Identifier: Apache-2.0

"""Stop requests, a killed recorder, and what a finished command leaves running."""

import _thread
import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from ocura_oss import api, runner, supervise
from ocura_oss.model import Outcome
from ocura_oss.store import Store

WAIT_SECONDS = 30.0

# Appends to a file, and prints, for as long as it lives, so a test can tell whether it does.
BEAT = (
    "import sys, time\n"
    "while True:\n"
    "    with open(sys.argv[1], 'ab') as stream:\n"
    "        stream.write(b'.')\n"
    "    print('beat', flush=True)\n"
    "    time.sleep(0.05)\n"
)
# Starts a beat of its own and reports its process id; a third argument keeps it waiting.
START_BEAT = (
    "import subprocess, sys, time\n"
    f"beat = subprocess.Popen([sys.executable, '-c', {BEAT!r}, sys.argv[1]],\n"
    "    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
    "with open(sys.argv[2], 'w') as stream:\n"
    "    stream.write(str(beat.pid))\n"
    "if len(sys.argv) > 3:\n"
    "    time.sleep(120)\n"
)


def wait_until(condition, message):
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting until {message}")


def size(path):
    try:
        return path.stat().st_size
    except OSError:
        return 0


def is_quiet(path):
    before = size(path)
    time.sleep(0.5)
    return size(path) == before


def use_default_handlers(test):
    """Start from the default handlers, whatever the test runner inherited."""
    for number in supervise._STOP_SIGNALS:
        test.addCleanup(signal.signal, number, signal.signal(number, signal.SIG_DFL))


class StopRequestHandlerTests(unittest.TestCase):
    def setUp(self):
        use_default_handlers(self)

    def handlers(self):
        return [signal.getsignal(number) for number in supervise._STOP_SIGNALS]

    def test_each_stop_request_is_delivered_as_a_keyboard_interrupt(self):
        for number in supervise._STOP_SIGNALS:
            with (
                self.subTest(signal=number.name),
                supervise.stop_requests_interrupt(),
                self.assertRaises(KeyboardInterrupt),
            ):
                signal.raise_signal(number)
                time.sleep(1)  # a handler runs between bytecodes

    def test_handlers_are_restored_afterwards(self):
        before = self.handlers()
        with supervise.stop_requests_interrupt():
            self.assertEqual(self.handlers(), [signal.default_int_handler] * len(before))
        self.assertEqual(self.handlers(), before)

    def test_an_ignored_or_handled_signal_is_left_alone(self):
        number = supervise._STOP_SIGNALS[-1]
        for handler in (signal.SIG_IGN, lambda _number, _frame: None):
            with self.subTest(handler=handler):
                signal.signal(number, handler)
                with supervise.stop_requests_interrupt():
                    self.assertIs(signal.getsignal(number), handler)
                self.assertIs(signal.getsignal(number), handler)

    def test_nothing_is_installed_outside_the_main_thread(self):
        seen = []

        def enter():
            with supervise.stop_requests_interrupt():
                seen.extend(self.handlers())

        thread = threading.Thread(target=enter)
        thread.start()
        thread.join()
        self.assertNotIn(signal.default_int_handler, seen)

    def test_a_launch_hook_is_used_only_on_linux_and_never_beside_other_threads(self):
        self.assertEqual(
            "preexec_fn" in supervise.Tether().popen_options(), sys.platform == "linux"
        )
        beside = []
        thread = threading.Thread(target=lambda: beside.append(supervise.Tether().popen_options()))
        thread.start()
        thread.join()
        self.assertNotIn("preexec_fn", beside[0])


class RecorderTests(unittest.TestCase):
    def setUp(self):
        use_default_handlers(self)
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name) / "proj"
        self.store = Store(self.root)
        self.store.initialize_state(name="supervision tests")
        self.beat = Path(self._temporary.name) / "beat"
        self.pid_file = Path(self._temporary.name) / "beat.pid"
        self.addCleanup(self.stop_started_beat)

    def record(self, script, *arguments, setup="", **options):
        """Start `ocura-oss run` on a script in its own process and return that recorder."""
        recorder_command = [sys.executable, "-m", "ocura_oss"]
        if setup:
            recorder_command = [
                sys.executable,
                "-c",
                setup + "\nfrom ocura_oss.cli import main; raise SystemExit(main(sys.argv[1:]))",
            ]
        recorder = subprocess.Popen(
            recorder_command
            + ["run", "--root", str(self.root), "--json", "--"]
            + [sys.executable, "-c", script, *(str(argument) for argument in arguments)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **options,
        )
        self.addCleanup(self.reap, recorder)
        wait_until(lambda: size(self.beat) > 0, "the command starts")
        return recorder

    def send_stop(self, recorder):
        if sys.platform != "win32":
            recorder.send_signal(signal.SIGTERM)
            return
        try:
            os.kill(recorder.pid, signal.CTRL_BREAK_EVENT)
        except OSError as exc:
            self.skipTest(f"no console to deliver Ctrl+Break through: {exc}")

    def reap(self, recorder):
        if recorder.poll() is None:
            recorder.kill()
        with contextlib.suppress(Exception):
            recorder.communicate(timeout=WAIT_SECONDS)

    def stop_started_beat(self):
        """End a beat that the command started, in case it outlived the test."""
        if self.pid_file.is_file():
            with contextlib.suppress(OSError, ValueError):
                os.kill(int(self.pid_file.read_text()), signal.SIGTERM)
            wait_until(lambda: is_quiet(self.beat), "the started beat stops")

    def assert_interrupted(self, recorder):
        stdout, stderr = recorder.communicate(timeout=WAIT_SECONDS)
        self.assertEqual(recorder.returncode, 1, stderr.decode(errors="replace"))
        result = json.loads(stdout)
        self.assertEqual(result["outcome"], "interrupted")
        self.assertEqual(result["launch_error_category"], "interrupted")
        self.assertTrue(is_quiet(self.beat), "the command is still running")
        self.assertEqual(self.store.list_attempts(), [])
        self.assertTrue(self.store.verify_state().ok)

    def test_interrupts_between_wait_calls_record_the_run_and_stop_descendants(self):
        for boundary in ("between polls", "completed wait"):
            with self.subTest(boundary=boundary), mock.patch.object(supervise, "Tether") as factory:
                tether = factory.return_value
                process = tether.launch.return_value
                process.stdout = process.stderr = None
                process.poll.side_effect = [None, 0] if boundary == "between polls" else [0]
                injected = False

                def interrupt_at_boundary(frame, event, _argument, boundary=boundary):
                    nonlocal injected
                    waiting = (runner._execute.__code__, runner._wait_for.__code__)
                    if frame.f_code in waiting and event == "line":
                        reached = (
                            frame.f_locals.get("code", 0) is None
                            if boundary == "between polls"
                            else frame.f_locals.get("return_code") is not None
                        )
                        if reached and not injected:
                            injected = True
                            raise KeyboardInterrupt
                    return interrupt_at_boundary

                previous_trace = sys.gettrace()
                try:
                    sys.settrace(interrupt_at_boundary)
                    try:
                        result = api.run(["simulated-command"], root=self.root)
                    except KeyboardInterrupt:
                        self.fail(f"first interruption escaped from {boundary}")
                finally:
                    sys.settrace(previous_trace)
                self.assertTrue(injected, f"did not reach {boundary}")
                process.terminate.assert_called_once_with()
                tether.release.assert_called_once_with(command_finished=False)
                self.assertEqual(result.record.outcome.value, "interrupted")
                self.assertEqual(result.record.launch_error_category, "interrupted")
                self.assertIsNone(result.record.return_code)
                self.assertEqual(self.store.list_attempts(), [])
                self.assertTrue(self.store.verify_state().ok)

    def test_a_stop_request_during_launch_is_recorded_once_the_command_is_held(self):
        launch = supervise.Tether.launch
        for command, started in (
            ([sys.executable, "-c", BEAT, self.beat], True),
            (["absent"], False),
        ):
            processes = []

            def stopped_midway(tether, *arguments, processes=processes, **options):
                signal.raise_signal(signal.SIGINT)
                processes.append(launch(tether, *arguments, **options))
                return processes[-1]

            with (
                self.subTest(started=started),
                mock.patch.object(supervise.Tether, "launch", stopped_midway),
            ):
                result = api.run([str(part) for part in command], root=self.root)
                self.assertEqual(result.record.outcome.value, "interrupted")
                self.assertEqual([item.poll() is None for item in processes], [False] * started)
                self.assertEqual(self.store.list_attempts(), [])
                self.assertIs(signal.getsignal(signal.SIGINT), signal.default_int_handler)

    def test_interrupts_while_polling_are_caught_wherever_they_land(self):
        class Polling:
            stdout = stderr = None

            def __init__(self):
                self.timer = threading.Timer(0.0005, _thread.interrupt_main)
                self.stopped = False

            def poll(self):
                if self.stopped:
                    return 0
                if not self.timer.is_alive() and self.timer.ident is None:
                    self.timer.start()
                return None

            def wait(self, timeout=None):
                return 0

            def terminate(self):
                self.stopped = True

        with mock.patch.object(supervise, "Tether") as factory:
            factory.return_value.launch.side_effect = lambda *_args, **_options: Polling()
            for _ in range(100):
                try:
                    _, _, interrupted = runner._execute(
                        ("simulated-command",), mock.Mock(root=self.root), None, None, False
                    )
                except KeyboardInterrupt:
                    self.fail("an interrupt escaped while polling")
                self.assertTrue(interrupted)

    def test_second_interrupt_during_stop_leaves_an_attempt_for_recovery(self):
        with mock.patch.object(supervise, "Tether") as factory:
            tether = factory.return_value
            process = tether.launch.return_value
            process.stdout = process.stderr = None
            process.poll.side_effect = process.wait.side_effect = KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                api.run(["simulated-command"], root=self.root)
            process.terminate.assert_called_once_with()
            tether.release.assert_called_once_with(command_finished=False)
            self.assertEqual(self.store.list_run_records(), [])
            self.assertEqual(len(self.store.list_attempts()), 1)
            self.assertEqual(len(api.recover(self.root)), 1)
            tether.launch.assert_called_once()
        self.assertEqual(self.store.list_run_records()[0].outcome.value, "abandoned")
        self.assertTrue(self.store.verify_state().ok)

    @unittest.skipUnless(os.name == "posix", "SIGTERM and SIGHUP are POSIX stop requests")
    def test_a_stop_signal_stops_the_command_and_records_the_run(self):
        for number in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=number.name):
                self.beat.unlink(missing_ok=True)
                recorder = self.record(BEAT, self.beat)
                recorder.send_signal(number)
                self.assert_interrupted(recorder)

    @unittest.skipUnless(sys.platform == "win32", "Ctrl+Break is a Windows console event")
    def test_ctrl_break_stops_the_command_and_records_the_run(self):
        recorder = self.record(BEAT, self.beat, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        self.send_stop(recorder)
        self.assert_interrupted(recorder)

    def test_a_stop_request_ends_a_run_whose_output_nobody_reads(self):
        windows = sys.platform == "win32"
        child = "import time; print('x' * 1_000_000, flush=True); time.sleep(120)"
        recorder = subprocess.Popen(
            [sys.executable, "-m", "ocura_oss", "run", "--root", str(self.root)]
            + ["--", sys.executable, "-c", child],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if windows else 0,
        )
        self.addCleanup(self.reap, recorder)
        logs = self.root / ".ocura-oss" / "logs"
        wait_until(
            lambda: any(size(log) and is_quiet(log) for log in logs.glob("*.stdout.log")),
            "nothing takes the output any more",
        )
        self.send_stop(recorder)
        self.assertEqual(recorder.wait(timeout=WAIT_SECONDS), 1)
        (run,) = self.store.list_run_records()
        self.assertEqual(run.outcome, Outcome.INTERRUPTED)
        self.assertEqual(self.store.list_attempts(), [])

    @unittest.skipUnless(
        sys.platform in ("win32", "linux"),
        "macOS cannot end a command when its recorder is killed",
    )
    def test_a_killed_recorder_takes_its_command_with_it(self):
        # tests/test_attempts.py covers the abandoned attempt this leaves and its recovery.
        if sys.platform == "win32":
            # A job also covers what the command started; Linux covers the command itself.
            ready = self.root / "attached"
            setup = f"""
import sys, time
from pathlib import Path
from ocura_oss import supervise
attach = supervise.Tether.attach
def delayed(self, process):
    deadline = time.monotonic() + 0.5
    while not Path({str(self.pid_file)!r}).exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    attach(self, process)
    Path({str(ready)!r}).touch()
supervise.Tether.attach = delayed
"""
            recorder = self.record(START_BEAT, self.beat, self.pid_file, "stay", setup=setup)
            wait_until(ready.exists, "the delayed job attachment completes")
        else:
            recorder = self.record(BEAT, self.beat)
        recorder.kill()
        recorder.communicate(timeout=WAIT_SECONDS)
        wait_until(lambda: is_quiet(self.beat), "the command stops with its recorder")

    def test_a_finished_command_leaves_what_it_started_running(self):
        recorder = self.record(START_BEAT, self.beat, self.pid_file)
        stdout, stderr = recorder.communicate(timeout=WAIT_SECONDS)
        self.assertEqual(recorder.returncode, 0, stderr.decode(errors="replace"))
        self.assertEqual(json.loads(stdout)["outcome"], "passed")
        # The recorder has exited; the beat its command started must still be growing.
        before = size(self.beat)
        wait_until(lambda: size(self.beat) > before, "the started beat is still alive")

    def test_a_program_left_running_does_not_cost_the_command_its_result(self):
        # Like a server, it holds both output pipes, prints to one and is silent on the other.
        start = START_BEAT.replace(", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL", "")
        console = types.SimpleNamespace(buffer=io.BytesIO())
        with (
            mock.patch.object(runner, "_STOP_TIMEOUT", 0.5),
            contextlib.redirect_stdout(console),
            contextlib.redirect_stderr(console),
        ):
            command = [sys.executable, "-c", start, str(self.beat), str(self.pid_file)]
            done = api.run(command, root=self.root, mirror=True)
        self.assertIs(done.record.outcome, Outcome.PASSED)
        self.assertTrue(self.store.verify_state().ok)
        before = size(self.beat)
        wait_until(lambda: size(self.beat) > before, "the program is still running")

    @unittest.skipUnless(sys.platform == "win32", "Windows suspended launch fallback")
    def test_unavailable_windows_supervision_still_runs_the_command_once(self):
        for helper, failure in (
            ("_job_for", {"return_value": None}),
            ("_resume", {"side_effect": OSError("unavailable")}),
        ):
            with self.subTest(helper=helper), mock.patch.object(supervise, helper, **failure):
                self.beat.unlink(missing_ok=True)
                result = api.run(
                    [
                        sys.executable,
                        "-c",
                        "import sys; open(sys.argv[1], 'ab').write(b'.')",
                        str(self.beat),
                    ],
                    root=self.root,
                )
                self.assertEqual(result.record.outcome.value, "passed")
                self.assertEqual(self.beat.read_bytes(), b".")
                self.assertFalse(self.store.list_attempts())
                self.assertTrue(self.store.verify_state().ok)

    @unittest.skipUnless(sys.platform == "linux", "Linux pre-exec hook fallback")
    def test_a_run_in_a_subinterpreter_finishes_and_verifies(self):
        try:
            import _interpreters as interpreters
        except ImportError:
            import _xxsubinterpreters as interpreters

            interpreter = interpreters.create(isolated=False)
        else:
            interpreter = interpreters.create("legacy")
        self.addCleanup(interpreters.destroy, interpreter)
        error = interpreters.run_string(
            interpreter,
            f"""
import sys
sys.path.insert(0, {str(Path(supervise.__file__).resolve().parents[1])!r})
from ocura_oss import run, verify, Store
root = {str(self.root)!r}
result = run([sys.executable, '-c', 'pass'], root=root)
assert result.record.outcome.value == 'passed', result.record.outcome
assert verify(root).ok
assert not Store(root).list_attempts()
""",
        )
        self.assertIsNone(error, str(error))


if __name__ == "__main__":
    unittest.main()
