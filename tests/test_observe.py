# SPDX-License-Identifier: Apache-2.0

"""Values mapped in ocura-oss.toml and read from the command, its files, and environment."""

import argparse
import contextlib
import dataclasses
import io
import itertools
import json
import os
import sys
import tempfile
import unittest
import venv
from pathlib import Path
from unittest import mock

import ocura_oss
from ocura_oss import cli, model, observe, runner
from ocura_oss.store import Store, StoreError

ECHO = "import json, os, sys; print(json.dumps([sys.argv[1:], sorted(os.environ.items())]))"


class ObserveTestCase(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name) / "proj"
        ocura_oss.initialize(self.root, name="observe")
        (self.root / "train.py").write_text(ECHO, "utf-8")

    def map(self, *lines, section="train.py"):
        text = "\n".join([f'["{section}"]', *lines])
        (self.root / observe.FILE_NAME).write_text(text, "utf-8")

    def run_train(self, *arguments, observe=True, **options):
        return ocura_oss.run(
            [sys.executable, "train.py", *arguments], root=self.root, observe=observe, **options
        ).record

    def logs(self, record):
        read = Store(self.root).read_verified_log
        return [read(record.id, stream=stream) for stream in ("stdout", "stderr")]

    def run_train_point(self):
        return ocura_oss.run(
            [sys.executable, "train.py"], root=self.root, observe=True
        ).branch_point.id

    def seen(self, record):
        """Return each observed value, or the reason there is none."""
        return {
            k: item.reason if item.value is None else item.value
            for k, item in record.observed.items()
        }

    def compared(self, source, child, **options):
        baseline = ocura_oss.run(
            [sys.executable, "train.py", *source], root=self.root, observe=True
        )
        point = baseline.branch_point.id
        ocura_oss.run(
            [sys.executable, "train.py", *child],
            root=self.root,
            observe=True,
            source_branch_point_id=point,
            reason="vary",
            **options,
        )
        return ocura_oss.compare(point, root=self.root).children[0]


class SourceTests(ObserveTestCase):
    def test_arguments_are_read_only_where_they_are_certain(self):
        self.map('batch = "arg:--batch,-b"', 'fast = "flag:--fast"')
        absent, unsure = "not in the command", "another token in the command may set it"
        for arguments, batch, fast in (
            (["--batch", "8"], "8", absent),
            (["--batch=8", "--fast"], "8", "true"),
            (["--batch", "2", "-b", "8"], "8", absent),
            (["--batch", "-1"], "-1", absent),
            (["--batch="], "", absent),
            (["--batch", "--batch"], "no readable value", absent),
            (["--batch", "--fast"], "no readable value", "true"),
            (["--batch"], "no readable value", absent),
            (["--fast=no"], absent, "given a value"),
            (["--", "--batch", "8", "--fast"], absent, absent),
            (["--batches", "8", "--faster"], absent, absent),
            (["--batch", "--batch", "8"], "no readable value", absent),
            (["--batch", "2", "--bat", "8"], unsure, absent),
            (["--batch", "2", "--fas"], "2", unsure),
            (["--batch", "2", "-b8"], unsure, absent),
            (["--batch", "2", "-vb8"], unsure, absent),
            (["--batch", "2", "-b=8"], unsure, absent),
            (["--batch", "2", "-batch", "8"], unsure, absent),
            (["--batch", "2", "--no-batch"], unsure, absent),
            (["--fast", "--no-fast"], absent, unsure),
            (["--fast", "--no-f"], absent, unsure),
            (["--fast", "-fast"], absent, unsure),
            (["--batch", "2", "@more.txt", "--fast"], unsure, unsure),
            (["--batch", "@more.txt"], unsure, unsure),
            (["--batch", "2", "--out", "-1", "-", "-v"], "2", absent),
        ):
            with self.subTest(arguments=arguments):
                # Options are read before launch, so no process has to start.
                command = [sys.executable, "train.py", *arguments]
                seen = self.seen(observe.capture(Store(self.root), command, ()))
                self.assertEqual(seen, {"batch": batch, "fast": fast})

    def test_an_option_mapped_in_its_own_right_is_not_an_abbreviation(self):
        self.map('batch = "arg:--batch"', 'size = "arg!:--batch-size"')
        seen = self.seen(self.run_train("--batch-size", "4", "--batch", "2"))
        self.assertEqual(seen, {"batch": "2", "size": "4"})
        seen = self.seen(self.run_train("--batch_size", "4", "--batch", "2"))
        unsure = "another token in the command may set it"
        self.assertEqual(seen, {"batch": "2", "size": unsure})

        self.map('e = "arg:-e"')
        self.assertEqual(self.seen(self.run_train("-e", "2", "-1e5")), {"e": "2"})

    def test_a_recorded_argument_is_what_argparse_read(self):
        parser = argparse.ArgumentParser()
        parser.add_argument("--batch", "-b")
        parser.add_argument("--batch-size")
        parser.add_argument("-v", action="store_true")
        tokens = ("--batch", "--batch=4", "--bat", "--batch-size=6", "-b", "-b8", "-vb9", "-v", "2")
        recorded = 0
        for arguments in itertools.product(tokens, repeat=3):
            with contextlib.redirect_stderr(io.StringIO()):
                try:
                    batch = parser.parse_args(arguments).batch
                except SystemExit:
                    continue
            command = ("python", "train.py", *arguments)
            value, _ = observe._from_command("arg", "--batch,-b", command, 1, (), {"--batch", "-b"})
            if value is not None:
                recorded += 1
                self.assertEqual(value, batch, arguments)
        self.assertGreater(recorded, 20)

    def test_masked_arguments_are_not_recorded(self):
        self.map('batch = "arg:--batch"')
        for arguments, position in ((["--batch", "hid-8"], 3), (["--batch=hid-8"], 2)):
            record = self.run_train(*arguments, masked_arguments=[position])
            self.assertEqual(self.seen(record), {"batch": "masked"})
            stored = (self.root / f".ocura-oss/runs/{record.id}.json").read_text("utf-8")
            self.assertNotIn("hid-8", stored)

    def test_environment_and_files_are_read_and_frozen_in_the_record(self):
        config = self.root / "config.toml"
        config.write_text('[train]\nlr = 3e-4\nname = "a"\nsteps = [1, 2]\nok = true\n', "utf-8")
        (self.root / "more.json").write_text('{"depth": 4}', "utf-8")
        self.map(
            'seed = "env:OBSERVE_SEED"',
            'gone = "env:OBSERVE_GONE"',
            'lr = "file:config.toml:train.lr"',
            'name = "file:config.toml:train.name"',
            'steps = "file:config.toml:train.steps"',
            'ok = "file:config.toml:train.ok"',
            'depth = "file:more.json:depth"',
        )
        with mock.patch.dict(os.environ, {"OBSERVE_SEED": "17"}):
            record = self.run_train()
        config.write_text("[train]\nlr = 1\n", "utf-8")
        loaded = Store(self.root).load_run(record.id)
        self.assertEqual(loaded, record)
        expected = {"seed": "17", "gone": "not set", "lr": "0.0003", "name": "a"}
        expected.update(steps="[1, 2]", ok="true", depth="4")
        self.assertEqual(self.seen(loaded), expected)
        types = {key: item.type for key, item in loaded.observed.items()}
        kept = {"lr": "float", "name": "str", "steps": "list", "ok": "bool", "depth": "int"}
        self.assertEqual(types, {"seed": None, "gone": None, **kept})
        self.assertTrue(ocura_oss.verify(self.root).ok)

    def test_a_mapping_that_cannot_be_read_stops_the_run_before_launch(self):
        (self.root / "config.toml").write_text(
            "lr = 1\naccessKey = 'k'\n[db]\nhost = 'h'\npassword = 'p'\n[[many]]\napiKey = 'k'\n",
            "utf-8",
        )
        outside = self.root.parent / "outside.toml"
        outside.write_text("lr = 1\n", "utf-8")
        for line in (
            'x = "file:config.toml:db"',
            'x = "file:config.toml:many"',
            'x = "file:config.toml:db.password"',
            'x = "file:config.toml:accessKey"',
            f'x = "file:{(self.root / "config.toml").as_posix()}:lr"',
            'x = "file:../outside.toml:lr"',
            f'x = "file:{outside.as_posix()}:lr"',
            'x = "file:a\\u0000.toml:lr"',
            'x = "file:missing.toml:lr"',
            'x = "file:config.toml:missing"',
            'x = "file:config.yaml:lr"',
            'x = "file:config.toml"',
            'x = "arg:batch"',
            'x = "other:lr"',
            'x = "var:a()"',
            'x = "var:api_key"',
            'x = "argparse:api_key"',
            "x = 3",
            '"a b" = "env:SEED"',
            "not toml",
            'x = "env:API_KEY"',
            'x = "arg:--access-token"',
        ):
            with self.subTest(line=line):
                self.map(line)
                (self.root / "config.yaml").write_text("lr: 1\n", "utf-8")
                with self.assertRaises(StoreError) as caught:
                    self.run_train()
                self.assertEqual(caught.exception.execution, "not_started")
        self.assertEqual(Store(self.root).list_run_records(), [])
        self.map('x = "env!:OBSERVE_API_KEY"')
        with mock.patch.dict(os.environ, {"OBSERVE_API_KEY": "public"}):
            self.assertEqual(self.seen(self.run_train()), {"x": "public"})

    def test_a_link_out_of_the_project_is_not_followed(self):
        elsewhere = self.root.parent / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "config.toml").write_text("lr = 1\n", "utf-8")
        link = self.root / "linked"
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(elsewhere), str(link))
        else:
            link.symlink_to(elsewhere)
        self.map('x = "file:linked/config.toml:lr"')
        with self.assertRaisesRegex(StoreError, "not inside the project root"):
            self.run_train()

    def test_the_environment_is_the_one_the_command_inherits(self):
        self.map('x = "env:OBSERVE_NATIVE"')
        os.putenv("OBSERVE_NATIVE", "17")
        self.addCleanup(os.unsetenv, "OBSERVE_NATIVE")
        self.assertNotIn("OBSERVE_NATIVE", os.environ)
        self.assertEqual(self.seen(self.run_train()), {"x": "17"})
        execute = runner._execute

        def later(*arguments):
            os.putenv("OBSERVE_NATIVE", "18")
            return execute(*arguments)

        # What changes after it was read does not reach the command.
        with mock.patch.object(runner, "_execute", later):
            record = self.run_train()
        self.assertEqual(self.seen(record), {"x": "17"})
        self.assertIn(b'["OBSERVE_NATIVE", "17"]', self.logs(record)[0])
        os.unsetenv("OBSERVE_NATIVE")
        self.assertEqual(self.seen(self.run_train()), {"x": "not set"})

    def test_an_environment_that_cannot_be_kept_exactly_is_left_alone(self):
        self.map('e = "env:A"', 'x = "var:X"')
        with mock.patch.object(observe, "environment", return_value=None):
            record = self.run_train()
        self.assertEqual(set(self.seen(record).values()), {"the environment could not be read"})
        self.assertEqual(record.outcome.value, "passed")

    @unittest.skipUnless(sys.platform == "linux", "execve can pass any entries")
    def test_unusual_environment_entries_are_not_rebuilt(self):
        code = "import sys; from ocura_oss import observe; sys.exit(observe.environment() is None)"
        source = str(Path(observe.__file__).parents[1]).encode()
        for extra, refused in (([], 0), ([b"A=1", b"A=2"], 1), ([b"A"], 1), ([b"==A"], 1)):
            import ctypes

            entries = [b"PYTHONPATH=" + source, *extra]
            arguments = [sys.executable.encode(), b"-c", code.encode()]
            lists = [(ctypes.c_char_p * (len(x) + 1))(*x, None) for x in (arguments, entries)]
            child = os.fork()
            if child == 0:
                ctypes.CDLL(None).execve(arguments[0], *lists)
                os._exit(9)
            status = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
            self.assertEqual(status, refused, extra)

    @unittest.skipIf(os.name == "nt", "Windows variables are always text")
    def test_a_value_that_is_not_text_is_not_recorded(self):
        self.map('x = "env:OBSERVE_BYTES"')
        with mock.patch.dict(os.environ, {"OBSERVE_BYTES": os.fsdecode(b"\xff")}):
            self.assertEqual(self.seen(self.run_train()), {"x": "not text that can be recorded"})


class ProgramTests(ObserveTestCase):
    """Values that a Python program reports as it ends."""

    def program(self, body, *arguments, source="var:X", launch=("train.py",), **options):
        (self.root / "train.py").write_text(body, "utf-8")
        self.map(f'x = "{source}"', section=launch[-1])
        command = [sys.executable, *launch, *arguments]
        record = ocura_oss.run(command, root=self.root, observe=True, **options).record
        self.assertEqual(Store(self.root).load_run(record.id), record)
        item = record.observed["x"]
        return record, item.reason if item.value is None else (item.type, item.value)

    def test_variables_are_reported_with_their_types(self):
        (self.root / "settings.py").write_text("X = 'lazy'\ndef __getattr__(_): return 1", "utf-8")
        undefined = "not defined when the program ended"
        table = "has type dict, and only plain values and lists are recorded"
        for body, source, expected in (
            ("X = 8", "var:X", ("int", "8")),
            ("X = 2\nX = 3e-4", "var:X", ("float", "0.0003")),
            ("X = True", "var:X", ("bool", "true")),
            ("X = '8'", "var:X", ("str", "8")),
            ("X = (1, 'a')", "var:X", ("tuple", "(1, 'a')")),
            ("X = [1, [None]]", "var:X", ("list", "[1, [None]]")),
            ("class X: y = {'z': 5}", "var:X.y.z", ("int", "5")),
            ("import settings", "var:settings.X", ("str", "lazy")),
            ("import settings", "var:settings:X", ("str", "lazy")),
            ("pass", "var:settings:X", "the program did not import settings"),
            ("import settings", "var:settings:Y", undefined),
            ("pass", "var:X", undefined),
            ("def main(): X = 8\nmain()", "var:X", undefined),
            ("import collections\nX = collections.defaultdict(int)", "var:X.y", undefined),
            ("X = {'password': 'p'}", "var:X", table),
            ("X = [{'password': 'p'}]", "var:X", table.replace("dict", "list")),
            ("X = '\\udcff'", "var:X", "is not text that can be recorded"),
            ("X = 'x' * 65537", "var:X", "is not text that can be recorded"),
            (
                "class X:\n @property\n def y(self): raise ValueError('p')\nX = X()",
                "var:X.y",
                "could not be read: ValueError",
            ),
            (
                "class X:\n @property\n def y(self): raise SystemExit(3)\nX = X()",
                "var:X.y",
                "could not be read: SystemExit",
            ),
        ):
            with self.subTest(body=body, source=source):
                record, seen = self.program(body, source=source)
                self.assertEqual((record.return_code, seen), (0, expected))

    def test_a_number_from_numpy_keeps_its_type(self):
        module = "class generic: pass\nclass float32(generic):\n def item(self): return 0.5\n"
        (self.root / "numpy.py").write_text(module, "utf-8")
        seen = self.program("import numpy\nX = numpy.float32()")[1]
        self.assertEqual(seen, ("numpy.float32", "0.5"))

    def test_only_the_program_itself_reports_and_only_if_it_exits(self):
        ended = "the program did not exit normally"
        unread = "Python was started in a way that ignores the reader, such as -I, -E, or -S"
        eight = ("int", "8")
        worker = "import subprocess, sys; X = 8; subprocess.run([sys.executable, '-c', 'X = 9'])"
        same_file = (
            "import subprocess, sys\nX = len(sys.argv)\n"
            "if X == 1: subprocess.run([sys.executable, 'train.py', 'worker'])"
        )
        for body, launch, expected in (
            ("X = 8; raise SystemExit(3)", ["train.py"], eight),
            ("X = 8; raise RuntimeError", ["train.py"], eight),
            ("import os; X = 8; os.chdir('..')", ["train.py"], eight),
            (worker, ["train.py"], eight),
            ("import os; X = 8; os._exit(0)", ["train.py"], ended),
            # A worker must not inherit the reader that its parent skipped.
            *((same_file, [flag, "train.py"], unread) for flag in ("-I", "-E", "-uS")),
        ):
            with self.subTest(body=body, launch=launch):
                self.assertEqual(self.program(body, launch=launch)[1], expected)
        # Were the reader skipped for a reason that cannot be foreseen, a worker that
        # loads it is still not the process that was launched.
        venv.create(self.root / "venv")
        folder = self.root / "venv" / ("Scripts" if os.name == "nt" else "bin")
        pythons = (sys.executable, str(folder / ("python.exe" if os.name == "nt" else "python")))
        for python in pythons:
            for flag, expected in (("-I", "another process ran Python"), ("-u", ("int", "1"))):
                with (
                    self.subTest(python=python, flag=flag),
                    mock.patch.object(observe, "_unreported", return_value=""),
                    mock.patch.object(sys, "executable", python),
                ):
                    seen = self.program(same_file, launch=[flag, "train.py"])[1]
                    self.assertEqual(seen, expected)
        fork = "import os, sys; X = 8\nif os.fork() == 0: X = 9; sys.exit()\nos.wait(); os._exit(0)"
        if hasattr(os, "fork"):
            self.assertEqual(self.program(fork)[1], ended)
        for name in ("pkg", "app"):
            (self.root / name).mkdir()
            (self.root / name / "__main__.py").write_text("X = 8", "utf-8")
        (self.root / "pkg" / "train.py").write_text("X = 8", "utf-8")
        for launch in (["-m", "pkg.train"], ["-m", "pkg"], ["app"]):
            with self.subTest(launch=launch):
                self.assertEqual(self.program("", launch=launch)[1], eight)
        swapped = "import sys, types\nsys.modules['__main__'] = types.ModuleType('__main__')"
        self.assertEqual(self.program(swapped)[1], "another program ran")
        self.map('x = "var:X"', section=f"{Path(sys.executable).name} cProfile train.py")
        for command, start, reason in (
            (["python", "train.py"], 1, ""),
            (["./train.py"], 0, "Python does not run the script directly"),
            (["python", "train.py", "a"], 1, ""),
            (["py", "dashed.py"], 1, unread),
            (["python", "dashed.py"], 1, ""),
        ):
            (self.root / "dashed.py").write_text("#! python -I\nX = 8", "utf-8")
            self.assertEqual(observe._unreported(self.root, command, start, ()), reason)
        self.assertEqual(observe._unreported(self.root, ["python", "train.py"], 1, [1]), "masked")
        (self.root / "python313._pth").touch()
        embedded = [str(self.root / "python.exe"), "train.py"]
        found = observe._unreported(self.root, embedded, 1, ())
        self.assertEqual(found, unread if os.name == "nt" else "")
        command = [sys.executable, "-m", "cProfile", "-o", "out", "train.py"]
        seen = self.seen(ocura_oss.run(command, root=self.root, observe=True).record)
        self.assertEqual(seen, {"x": "Python does not run the script directly"})

    def test_argparse_results_are_reported_wherever_they_are_kept(self):
        body = (
            "import argparse\ndef main():\n p = argparse.ArgumentParser()\n"
            " p.add_argument('--batch', '-b', type=int, default=2)\n"
            " p.add_subparsers().add_parser('go').add_argument('--x', type=float)\n"
            " p.parse_args()\nmain()"
        )
        absent = "argparse did not return it"
        for arguments, batch, x in (
            ([], ("int", "2"), absent),
            (["--batch", "2", "-b8"], ("int", "8"), absent),
            (["--ba", "9", "go", "--x", "3e-4"], ("int", "9"), ("float", "0.0003")),
            (["-h"], absent, absent),
        ):
            with self.subTest(arguments=arguments):
                for name, expected in (("batch", batch), ("x", x)):
                    _, seen = self.program(body, *arguments, source=f"argparse:{name}")
                    self.assertEqual(seen, expected)
        parser = "import argparse\np = argparse.ArgumentParser()\np.add_argument('--x')\n"
        mixed = parser + "p.add_argument('r', nargs='*')\np.parse_intermixed_args()"
        seen = self.program(mixed, "a", "--x", "1", "b", source="argparse:x")[1]
        self.assertEqual(seen, ("str", "1"))
        self.assertEqual(self.program(mixed, "--y", source="argparse:x")[1], absent)
        nested = (
            "class Load(argparse.Action):\n"
            " def __call__(self, *_): p.parse_args(['--x', '9'])\n"
            "p.add_argument('--load', action=Load)\np.parse_args()"
        )
        seen = self.program(parser + nested, "--load", "a", "--x", "1", source="argparse:x")[1]
        self.assertEqual(seen, ("str", "1"))
        known = parser + "p.set_defaults(x=1)\n"
        for call, expected in (("parse_args", absent), ("parse_known_args", ("int", "1"))):
            seen = self.program(f"{known}p.{call}()", "--no", source="argparse:x")[1]
            self.assertEqual(seen, expected)
        threads = (
            "import argparse, threading\none, two = threading.Event(), threading.Event()\n"
            "class Wait(argparse.Action):\n"
            " def __call__(self, parser, namespace, x, option=None):\n"
            "  namespace.x = x\n"
            "  if x == '2': one.set(); two.wait(20)\n"
            "def run(x):\n p = argparse.ArgumentParser()\n"
            " p.add_argument('--x', action=Wait); p.parse_args(['--x', x])\n"
            "t = threading.Thread(target=run, args=('2',)); t.start(); one.wait(20)\n"
            "run('8'); two.set(); t.join()"
        )
        seen = self.program(threads, source="argparse:x")[1]
        self.assertEqual(seen, "argparse returned different values")
        twice = parser + "for x in '12': p.parse_args(['--x', x])"
        seen = self.program(twice, source="argparse:x")[1]
        self.assertEqual(seen, "argparse returned different values")

    def test_the_program_is_the_same_with_and_without_its_reader(self):
        # A project may have its own version of any module the reader could import.
        for name in ("argparse", "json", "atexit", "ast"):
            (self.root / f"{name}.py").write_text("X = 'project'\n", "utf-8")
        own = self.root / "own"
        own.mkdir()
        body = (
            "import os, sys\nX = 1\n"
            "print(ascii((sorted(os.environ.items()), sys.path)))\n"
            "print(sorted(sys.path_importer_cache))\n"
            "print(sorted(set(sys.modules) - {'atexit'}), len(sys.meta_path))\n"
            "import argparse, json\nprint(argparse.X, json.X, len(sys.meta_path))\n"
        )
        for site, path in (
            (None, None),
            (None, ""),
            ("import os; os.environ['OBSERVE_OWN'] = 'ran'", str(own)),
            ("raise RuntimeError('own')", str(own) + os.pathsep + str(self.root)),
        ):
            if site is not None:
                (own / "sitecustomize.py").write_text(site, "utf-8")
            with self.subTest(site=site, path=path), mock.patch.dict(os.environ):
                os.environ.pop("PYTHONPATH", None)
                # Windows stores characters like these in two units.
                os.environ.update({"A": "\U0001f680", "A\U0001f9d1": "a\U0010ffff=", "B": "="})
                if os.name == "nt":
                    os.environ["C"] = "\ud800"  # Windows keeps half a pair
                if path is not None:
                    os.environ["PYTHONPATH"] = path
                outputs = []
                (self.root / "train.py").write_text(body, "utf-8")
                (self.root / observe.FILE_NAME).unlink(missing_ok=True)
                outputs.append(self.logs(self.run_train(observe=False)))
                for source, expected in (
                    ("env:A", (None, "\U0001f680")),
                    ("var:X", ("int", "1")),
                    ("argparse:x", "argparse did not return it"),
                ):
                    record, seen = self.program(body, source=source)
                    self.assertEqual(seen, expected)
                    outputs.append(self.logs(record))
                self.assertEqual(outputs[1], outputs[0])
                self.assertEqual(outputs[2], outputs[0])
                # The finder that waits for argparse is the one difference, until it is imported.
                self.assertEqual(outputs[3][0].splitlines()[3], outputs[0][0].splitlines()[3])
                self.assertEqual(outputs[3][1], outputs[0][1])

    def test_a_masked_argument_is_not_reported_by_the_program(self):
        quoted = "a\\b'c"
        for value, secret in (
            ("sys.argv[1]", "0012345"),
            ("float(sys.argv[1])", "0012345"),
            ("[float(sys.argv[1])]", "--key=0012345"),
            ("'<' + sys.argv[1]", quoted),
            ("['<', sys.argv[1]]", quoted),
            ("sys.argv[1][:3]", "0012345"),
            ("f'{float(sys.argv[1]):e}'", "0012345"),
            ("str(int(sys.argv[1])) + 'e'", "0012345"),
            ("abs(float(sys.argv[1]))", "-12345"),
        ):
            with self.subTest(value=value):
                body = f"import sys; sys.argv[1] = sys.argv[1].replace('--key=', '')\nX = {value}"
                self.assertEqual(self.program(body, secret, masked_arguments=[2])[1], "masked")

    def test_a_masked_argument_is_not_written_before_the_record_is(self):
        written, folders = [], []

        def stop(launch):
            folders.append(Path(launch.folder))
            files = [path for path in folders[0].rglob("*") if path.is_file()]
            written.extend(path.read_bytes() for path in files)
            raise KeyboardInterrupt

        body = "import sys; X = 'key=' + sys.argv[1]"
        with (
            mock.patch.object(observe.Launch, "observed", stop),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.program(body, "hidden-7", masked_arguments=[2], capture=False)
        self.assertTrue(any(b"'masked'" in data for data in written))
        self.assertFalse(any(b"hidden-7" in data for data in written))
        self.assertFalse(folders[0].exists())

    def test_a_reader_that_cannot_be_prepared_does_not_stop_the_run(self):
        with mock.patch.object(tempfile, "TemporaryDirectory", side_effect=OSError):
            record, seen = self.program("X = 8")
        self.assertEqual((record.outcome.value, seen), ("passed", "Python did not load the reader"))


class SectionTests(ObserveTestCase):
    def test_observe_false_skips_the_project_file_and_preserves_normal_capture(self):
        (self.root / observe.FILE_NAME).write_text("invalid [", "utf-8")
        with mock.patch.object(observe, "capture", side_effect=AssertionError("mapping read")):
            record = self.run_train("--batch", "8", observe=False)
        self.assertIsNone(record.observed)
        self.assertIn(b"--batch", self.logs(record)[0])
        with self.assertRaisesRegex(StoreError, "observe must be a boolean"):
            self.run_train(observe="false")

    def test_no_observe_and_no_capture_are_independent(self):
        self.map('batch = "arg:--batch"')
        for flags, mapped, captured in (
            (["--no-observe"], False, True),
            ([], False, True),
            (["--no-capture"], False, False),
            (["--observe"], True, True),
            (["--observe", "--no-capture"], True, False),
            (["--no-observe", "--no-capture"], False, False),
        ):
            with self.subTest(flags=flags), contextlib.redirect_stdout(io.StringIO()) as stdout:
                code = cli.main(
                    [
                        "run",
                        "--root",
                        str(self.root),
                        "--json",
                        *flags,
                        "--",
                        sys.executable,
                        "train.py",
                        "--batch",
                        "8",
                    ]
                )
                self.assertEqual(code, 0)
                doc = json.loads(stdout.getvalue())
                record = Store(self.root).load_run(doc["run_id"])
                self.assertNotIn("observed", doc)
                self.assertEqual("observation_counts" in doc, mapped)
                if mapped:
                    self.assertEqual(doc["observation_counts"], {"recorded": 1, "unavailable": 0})
                self.assertEqual(record.observed is not None, mapped)
                self.assertEqual(record.stdout_log is not None, captured)

    def test_a_section_applies_only_to_commands_that_name_it(self):
        self.assertIsNone(self.run_train(observe=False).observed)
        for section, token, applies in (
            ("train.py", "train.py", True),
            ("train.py", "./train.py", True),
            ("train.py", "src/train.py", True),
            ("train.py", "src\\train.py", True),
            ("src/train.py", "src/train.py", True),
            ("src/train.py", "train.py", False),
            ("train.py", "pretrain.py", False),
            ("pkg.train", "pkg.train", True),
        ):
            with self.subTest(section=section, token=token):
                self.map('batch = "arg:--batch"', section=section)
                found = observe.capture(Store(self.root), ["python", token, "--batch", "8"], ())
                self.assertEqual(found is not None, applies)

    def test_a_section_applies_to_the_program_that_runs_not_to_its_input(self):
        py, train = sys.executable, "train.py"
        for section, command, at in (
            (train, [py, train], 1),
            (train, ["python3.12", "-u", "-Xdev", "-W", "error", train], 5),
            (train, ["py", "-3.13", train], 2),
            (train, [py, "-Wcm", train], 2),
            (train, [py, "--", train], 2),
            (train, [py, "-u", "--", train], 3),
            (train, ["py", "-V:Company/cm", train], 2),
            (train, ["py", "-3", "-u", train], 3),
            (train, [py, "--check-hash-based-pycs", "always", train], 3),
            (train, [py, "--", "-"], None),
            (train, [py, "--"], None),
            (train, [py, "--version", train], None),
            (train, [py, "--help-all", train], None),
            (train, [py, "-V", train], None),
            (train, [py, "-uh", train], None),
            (train, [py, "-?", train], None),
            (train, ["py", "-0p", train], None),
            (train, ["py", "--list", train], None),
            ("train model.py", [py, "src/train model.py"], 1),
            (train, ["/opt/python3.14t", train], 1),
            (train, ["./train.py"], 0),
            (train, [py, "-m", "py_compile", train], None),
            (train, [py, "-mpy_compile", train], None),
            (train, [py, "-c", "pass", train], None),
            (train, [py, "-", train], None),
            (train, [py, "-X", train], None),
            (train, [py, "lint.py", train], None),
            (train, ["cat", train], None),
            (train, ["torchrun", train], None),
            (train, [py], None),
            ("pkg.train", [py, "-um", "pkg.train"], 2),
            ("torchrun train.py", ["bin/torchrun", "--nproc", "4", train], 3),
            ("torchrun train.py", [py, train], None),
            ("uv run train.py", ["uv.exe", "run", train], 2),
            ("uv run train.py", ["uv", train, "run"], None),
            ("x x", ["x"], None),
        ):
            with self.subTest(section=section, command=command):
                found = observe._section({section: {}}, command)
                self.assertEqual(found, None if at is None else (section, at))

    def test_the_command_and_its_environment_do_not_depend_on_the_mapping(self):
        def launched(*, observe):
            record = self.run_train("--batch", "8", observe=observe)
            return Store(self.root).read_verified_log(record.id), record.command

        plain = launched(observe=False)
        self.map('batch = "arg:--batch"')
        self.assertEqual(launched(observe=True), plain)


class ComparisonTests(ObserveTestCase):
    def test_compare_reports_observed_changes_without_labels(self):
        self.map('batch = "arg:--batch"', 'lr = "arg:--lr"', 'seed = "arg:--seed"')
        delta = self.compared(
            ["--batch", "2", "--lr", "3e-4"], ["--batch", "8", "--lr", "3e-4"]
        ).observed
        self.assertEqual(delta.changed, {"batch": {"source": "2", "child": "8"}})
        self.assertEqual(delta.unchanged, {"lr": "3e-4"})
        # Not observed in either run is not the same as unchanged.
        self.assertEqual(delta.unknown, {"seed": {"source": None, "child": None}})
        self.assertEqual(
            delta.phrase(),
            "changed batch (2 -> 8); unknown seed (not observed -> not observed);"
            " unchanged lr=3e-4",
        )

    def test_text_without_a_type_is_not_called_the_same_as_a_value_with_one(self):
        def delta(*observed):
            records = [dataclasses.replace(record, observed={"x": item}) for item in observed]
            return model.observed_delta(*records).phrase()

        record = self.run_train(observe=False)
        text, file = model.Observed("arg:-x", "8"), model.Observed("file:c.toml:x", "8")
        typed = dataclasses.replace(file, type="str")
        for one, two, expected in (
            (file, typed, "unknown x (8 -> 8)"),
            (file, file, "unknown x (8 -> 8)"),
            (text, text, "unchanged x=8"),
            (file, dataclasses.replace(typed, value="8.0"), "unknown x (8 -> 8.0)"),
            (file, dataclasses.replace(typed, value="9"), "changed x (8 -> 9)"),
        ):
            self.assertEqual(delta(one, two), expected)
        remapped = "unknown x (8 -> 8); x was read from a different source"
        self.assertEqual(delta(text, typed), remapped)

    def test_compare_keeps_the_type_a_file_gives_a_value(self):
        config = self.root / "config.toml"
        self.map('x = "file:config.toml:x"')
        for before, after, label, phrase, differs in (
            ("false", '"false"', "false", "changed x (false as bool -> false as str)", False),
            ("1", "1.0", "1", "changed x (1 as int -> 1.0 as float)", False),
            ('"00123"', '"123"', "00123", "changed x (00123 -> 123)", True),
            ('"1.0"', '"1.0"', "1", "unchanged x=1.0", True),
            ("3e-4", "0.0003", "3e-4", "unchanged x=0.0003", False),
            ("true", "true", "True", "unchanged x=true", False),
        ):
            with self.subTest(before=before, after=after):
                config.write_text(f"x = {before}\n", "utf-8")
                point = self.run_train_point()
                config.write_text(f"x = {after}\n", "utf-8")
                ocura_oss.run(
                    [sys.executable, "train.py"],
                    root=self.root,
                    observe=True,
                    source_branch_point_id=point,
                    reason="r",
                    parameters={"x": label},
                )
                delta = ocura_oss.compare(point, root=self.root).children[0].observed
                self.assertEqual(delta.phrase(), phrase)
                self.assertEqual("x" in delta.contradicted, differs)

    def test_compare_reports_a_label_that_differs_from_what_was_observed(self):
        self.map('batch = "arg:--batch"')
        for label, differs in (("4", True), ("8", False), ("8.0", False), ("08", True)):
            with self.subTest(label=label):
                child = self.compared(
                    ["--batch", "2"], ["--batch", "8"], parameters={"batch": label}
                )
                expected = {"batch": {"label": label, "observed": "8"}} if differs else {}
                self.assertEqual(child.observed.contradicted, expected)
                self.assertEqual(child.command.absent_parameters, {})

    def test_large_integers_are_not_rounded_together(self):
        self.map('seed = "arg:--seed"')
        delta = self.compared(["--seed", "9007199254740993"], ["--seed", "9007199254740992"])
        self.assertIn("seed", delta.observed.changed)

    def test_compare_names_a_key_that_was_remapped(self):
        self.map('batch = "arg:--batch"')
        baseline = ocura_oss.run(
            [sys.executable, "train.py", "--batch", "2"], root=self.root, observe=True
        )
        self.map('batch = "arg:-b"')
        point = baseline.branch_point.id
        ocura_oss.run(
            [sys.executable, "train.py", "-b", "2"],
            root=self.root,
            observe=True,
            source_branch_point_id=point,
            reason="r",
        )
        delta = ocura_oss.compare(point, root=self.root).children[0].observed
        self.assertEqual(delta.remapped, ("batch",))
        self.assertEqual(delta.phrase(), "batch=2 (same value, different source)")

    def test_the_cli_shows_observed_values(self):
        self.map('batch = "arg:--batch"', 'lr = "env:OBSERVE_GONE"')
        self.compared(["--batch", "2"], ["--batch", "8"], parameters={"batch": "4"})

        def output(*arguments):
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(
                    cli.main([arguments[0], "--root", str(self.root), *arguments[1:]]), 0
                )
            return stdout.getvalue()

        compared = output("compare")
        self.assertIn("observed: changed batch (2 -> 8)", compared)
        self.assertIn("label differs: batch=4, observed '8'", compared)
        ran = json.loads(
            output("run", "--observe", "--json", "--", sys.executable, "train.py", "--batch", "3")
        )
        self.assertNotIn("observed", ran)
        self.assertEqual(ran["observation_counts"], {"recorded": 1, "unavailable": 1})
        detail = json.loads(output("show", "--json", ran["run_id"]))
        self.assertEqual(detail["run"]["observed"]["batch"]["value"], "3")
        shown = output("show", ran["run_id"])
        self.assertIn("observed: batch '3' (arg:--batch)", shown)
        self.assertIn("observed: lr not observed: not set (env:OBSERVE_GONE)", shown)
        self.assertIn(ran["run_id"], output("runs", "--observed", "batch=3"))
        self.assertIn("runs not observed: 3", output("runs", "--observed", "lr=1"))

    def test_search_separates_missing_mappings_from_missing_readings_in_mixed_history(self):
        self.run_train(observe=False)  # Older history, with no mappings.
        self.map('batch = "arg:--batch"')
        self.run_train("--batch", "9")  # Known mismatch even though seed was not mapped.
        self.run_train("--batch", "8")
        self.map('batch = "arg:--batch"', 'seed = "arg:--seed"')
        self.run_train("--batch", "8", observe=False)
        self.run_train("--batch", "8")  # Missing reading for a mapped seed.
        matched = self.run_train("--batch", "8", "--seed", "1")
        filters = ["batch=8", "seed=1"]
        for store in (Store(self.root, archive=True), Store(self.root), Store(self.root)):
            page = store.list_runs(observed=filters)
            self.assertEqual([item.run.id for item in page.runs], [matched.id])
            self.assertEqual((page.unmapped, page.unobserved), (3, 1))
            self.assertEqual(page.to_dict()["unmapped"], 3)
            self.assertEqual(store.list_runs().unmapped, 0)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = cli.main(
                ["runs", "--root", str(self.root), "--observed", "batch=8", "--observed", "seed=1"]
            )
        self.assertEqual(code, 0)
        self.assertIn("runs not observed: 1", out.getvalue())
        self.assertIn("runs missing a mapping: 3", out.getvalue())

    def test_only_filtered_keys_on_the_returned_page_report_source_and_type_differences(self):
        path = self.root / "PRIVATE.toml"
        feature = 'feature = "file:PRIVATE.toml:enabled"'
        path.write_text("enabled = false", "utf-8")
        self.map(feature, 'batch = "arg:--size"', 'also = "arg:--size"')
        a = self.run_train("--size", "128", capture=False)
        b = self.run_train("--size", "128", capture=False)
        path.write_text('enabled = "false"\nsize = 128', "utf-8")
        self.map(feature, 'batch = "arg:-b"', 'also = "file:PRIVATE.toml:size"')
        c = self.run_train("-b", "128", capture=False)
        filters = ["feature=false", "batch=128", "also=128", "batch=128"]
        store = Store(self.root)
        store.annotate(a.id, add=["early"])
        store.annotate(b.id, add=["early"])
        page = store.list_runs(observed=filters)
        self.assertEqual([entry.run.id for entry in page.runs], [c.id, b.id, a.id])
        self.assertEqual(page.mixed_sources, ("also", "batch"))
        self.assertEqual(page.mixed_types, ("also", "feature"))  # Untyped to int, bool to str.
        self.assertEqual(page.to_dict()["mixed_sources"], ["also", "batch"])
        self.assertEqual(page.to_dict()["mixed_types"], ["also", "feature"])
        self.assertNotIn("PRIVATE", json.dumps(page.to_dict()))
        self.assertEqual(store.list_runs(observed=["feature=false"]).mixed_sources, ())
        self.assertEqual(store.list_runs(observed=["batch=128"]).mixed_types, ())
        first = store.list_runs(observed=filters, limit=2, oldest_first=True)
        self.assertIsNotNone(first.next_after)
        for homogeneous in (
            first,
            store.list_runs(observed=filters, after=first.next_after, oldest_first=True),
            store.list_runs(observed=filters, tag="early"),
            store.list_runs(observed=["batch=0"]),
            store.list_runs(),
        ):
            self.assertNotIn("mixed_sources", homogeneous.to_dict())
            self.assertNotIn("mixed_types", homogeneous.to_dict())
        self.assertEqual(Store(self.root, archive=True).list_runs(observed=filters), page)
        with mock.patch.dict(os.environ, {"OCURA_OSS_INDEX": "off"}):
            self.assertEqual(Store(self.root).list_runs(observed=filters), page)
        args = ["runs", "--root", str(self.root), "--all"]
        for item in filters:
            args += ["--observed", item]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(args), 0)
        self.assertIn("different sources on this page: also, batch", out.getvalue())
        self.assertIn("different recorded types on this page: also, feature", out.getvalue())
        self.assertNotIn("PRIVATE", out.getvalue())

    def test_observed_filters_take_ranges_shares_and_float_precision(self):
        for text, value, expected in (
            ("lr=1e-5..3e-4", "0.0003", True),
            ("lr=1e-5..3e-4", "0.00031", False),
            ("lr=1e-5..3e-4", "0.0003000000142492354", True),  # float32 at the upper end
            ("d=0.7..", "0.699999988079071", True),  # and below the lower one
            ("batch=..64", "64.001", False),
            ("lr=..1e-3", "1e-9", True),
            ("lr=1e-4..", "x", False),
            ("lr=1e-4..", "1e-5", False),
            ("lr=3e-4~5%", "0.000314", True),
            ("lr=3e-4~5%", "0.0003155", False),
            ("lr=0.1", "0.10000000149011612", True),
            ("lr=0.1", "0.1001", False),
            ("lr=1e5", "100000", True),
            ("batch=32,64", "64", True),
            ("batch=32", "32.0", True),
            ("batch=32", "0032", False),
            ("seed=12345678901234567890123", "12345678901234567890124", False),
            ("fast=true", "True", False),
            ("name=a~b", "a~b", True),
            ("x=5", "1e99999999999999999999", False),  # too large to be a number
            ("x=-9e999999999999999999~5%", "9e999999999999999999", False),
        ):
            with self.subTest(text=text, value=value):
                self.assertEqual(model.ObservedFilter.parse(text).matches(value), expected)
        for text in ("lr", "=3", "lr=", "lr=..", "lr=3..1", "lr=a..", "lr=3~-5%", "b=1,,2"):
            with self.subTest(text=text), self.assertRaises(model.ValidationError):
                model.ObservedFilter.parse(text)


class RecoveryTests(ObserveTestCase):
    def test_only_mapped_pending_attempts_require_observation_aware_recovery(self):
        self.map('batch = "arg:--batch"')
        store = Store(self.root)
        for mapped in (False, True):
            with (
                mock.patch.object(Store, "_save_run", side_effect=KeyboardInterrupt),
                self.assertRaises(KeyboardInterrupt),
            ):
                self.run_train("--batch", "8", observe=mapped)
            (path,) = store.attempts_dir.glob("*.json")
            original = path.read_bytes()
            payload = json.loads(original)["payload"]
            self.assertEqual(payload.get("requires"), ["observed-recovery"] if mapped else None)
            if mapped:
                with mock.patch.object(model, "FEATURES", frozenset()):
                    with self.assertRaisesRegex(StoreError, "observed-recovery"):
                        store.recover()
                    self.assertEqual(path.read_bytes(), original)
                    self.assertFalse((store.runs_dir / path.name).exists())
            (closed,) = store.recover()
            final = json.loads((store.runs_dir / path.name).read_bytes())["payload"]
            self.assertNotIn("requires", final)
            self.assertEqual("observed" in final, mapped)
            if mapped:
                self.assertEqual(self.seen(store.load_run(closed.run_id)), {"batch": "8"})
            self.assertTrue(store.verify_state().ok)

    def test_an_abandoned_attempt_keeps_what_was_observed(self):
        self.map('batch = "arg:--batch"', 'x = "var:X"')
        with (
            mock.patch.object(runner, "_execute", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.run_train("--batch", "8")
        store = Store(self.root)
        (recovered,) = store.recover()
        seen = self.seen(store.load_run(recovered.run_id))
        self.assertEqual(seen, {"batch": "8", "x": "the run was not finished"})


if __name__ == "__main__":
    unittest.main()
