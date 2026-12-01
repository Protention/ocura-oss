# SPDX-License-Identifier: Apache-2.0

"""Values mapped in ocura-oss.toml and read from the command, its files, and environment."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ocura_oss
from ocura_oss import cli, model, observe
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

    def run_train(self, *arguments, **options):
        return ocura_oss.run(
            [sys.executable, "train.py", *arguments], root=self.root, **options
        ).record

    def seen(self, record):
        """Return each observed value, or the reason there is none."""
        return {
            k: item.reason if item.value is None else item.value
            for k, item in record.observed.items()
        }

    def compared(self, source, child, **options):
        baseline = ocura_oss.run([sys.executable, "train.py", *source], root=self.root)
        point = baseline.branch_point.id
        ocura_oss.run(
            [sys.executable, "train.py", *child],
            root=self.root,
            source_branch_point_id=point,
            reason="vary",
            **options,
        )
        return ocura_oss.compare(point, root=self.root).children[0]


class SourceTests(ObserveTestCase):
    def test_arguments_are_read_only_where_they_are_certain(self):
        self.map('batch = "arg:--batch,-b"', 'fast = "flag:--fast"')
        absent = "not in the command"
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
            (["--batch", "2", "--bat", "8"], "may be abbreviated in the command", absent),
            (["--batch", "2", "--fas"], "2", "may be abbreviated in the command"),
        ):
            with self.subTest(arguments=arguments):
                seen = self.seen(self.run_train(*arguments))
                self.assertEqual(seen, {"batch": batch, "fast": fast})

    def test_an_option_mapped_in_its_own_right_is_not_an_abbreviation(self):
        self.map('batch = "arg:--batch"', 'size = "arg:--batch-size"')
        seen = self.seen(self.run_train("--batch-size", "4", "--batch", "2"))
        self.assertEqual(seen, {"batch": "2", "size": "4"})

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
        self.assertTrue(ocura_oss.verify(self.root).ok)

    def test_a_mapping_that_cannot_be_read_stops_the_run_before_launch(self):
        (self.root / "config.toml").write_text("lr = 1\n", "utf-8")
        for line in (
            'x = "file:missing.toml:lr"',
            'x = "file:config.toml:missing"',
            'x = "file:config.yaml:lr"',
            'x = "file:config.toml"',
            'x = "arg:batch"',
            'x = "other:lr"',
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


class SectionTests(ObserveTestCase):
    def test_a_section_applies_only_to_commands_that_name_it(self):
        self.assertIsNone(self.run_train().observed)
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
                found = observe.capture(self.root, ["python", token, "--batch", "8"], ())
                self.assertEqual(found is not None, applies)

    def test_the_command_and_its_environment_do_not_depend_on_the_mapping(self):
        def launched():
            record = self.run_train("--batch", "8")
            return Store(self.root).read_verified_log(record.id), record.command

        plain = launched()
        self.map('batch = "arg:--batch"')
        self.assertEqual(launched(), plain)


class ComparisonTests(ObserveTestCase):
    def test_compare_reports_observed_changes_without_labels(self):
        self.map('batch = "arg:--batch"', 'lr = "arg:--lr"', 'seed = "arg:--seed"')
        delta = self.compared(
            ["--batch", "2", "--lr", "3e-4"], ["--batch", "8", "--lr", "0.0003"]
        ).observed
        self.assertEqual(delta.changed, {"batch": {"source": "2", "child": "8"}})
        self.assertEqual(delta.unchanged, {"lr": "0.0003"})
        # Not observed in either run is not the same as unchanged.
        self.assertEqual(delta.unknown, {"seed": {"source": None, "child": None}})
        self.assertEqual(
            delta.phrase(),
            "changed batch (2 -> 8); unknown seed (not observed -> not observed);"
            " unchanged lr=0.0003",
        )

    def test_compare_reports_a_label_that_differs_from_what_was_observed(self):
        self.map('batch = "arg:--batch"')
        for label, differs in (("4", True), ("8", False), ("8.0", False)):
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
        baseline = ocura_oss.run([sys.executable, "train.py", "--batch", "2"], root=self.root)
        self.map('batch = "arg:-b"')
        point = baseline.branch_point.id
        ocura_oss.run(
            [sys.executable, "train.py", "-b", "2"],
            root=self.root,
            source_branch_point_id=point,
            reason="r",
        )
        delta = ocura_oss.compare(point, root=self.root).children[0].observed
        self.assertEqual(delta.remapped, ("batch",))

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
        ran = json.loads(output("run", "--json", "--", sys.executable, "train.py", "--batch", "3"))
        self.assertEqual(ran["observed"]["batch"]["value"], "3")
        shown = output("show", ran["run_id"])
        self.assertIn("observed: batch '3' (arg:--batch)", shown)
        self.assertIn("observed: lr not observed: not set (env:OBSERVE_GONE)", shown)


class RecoveryTests(ObserveTestCase):
    def test_an_abandoned_attempt_keeps_what_was_observed(self):
        store = Store(self.root)
        seen = {"batch": model.Observed(source="arg:--batch", value="8")}
        attempt = model.Attempt(
            id=model.make_id("run"),
            pathway_id=store.load_ledger().default_pathway_id,
            branch_point_id=model.make_id("branch_point"),
            started_at="2026-01-01T00:00:00+00:00",
            declared_parameters={},
            command=("python",),
            stdout_log=None,
            stderr_log=None,
            output_capture=model.OutputCapture.NONE,
            observed=seen,
        )
        with store._recording(attempt):
            pass
        (recovered,) = store.recover()
        self.assertEqual(store.load_run(recovered.run_id).observed, seen)


if __name__ == "__main__":
    unittest.main()
