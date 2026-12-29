# SPDX-License-Identifier: Apache-2.0

"""The caller chooses what enters the record before a command starts."""

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ocura_oss
from ocura_oss import Store, StoreError, cli, observe


class RecordingChoiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        ocura_oss.initialize(self.root)
        self.store = Store(self.root)
        self.config = self.root / "ocura-oss.toml"
        self.config.write_text('["job.py"]\nfruit="env:OSS_SAMPLE_FRUIT"\n', "utf-8")
        self.value = "clockwork-pear-015"
        self.command = [sys.executable, "job.py", self.value]
        (self.root / "job.py").write_text(
            "import sys\nprint(sys.argv[1])\nprint(sys.argv[1],file=sys.stderr)\n", "utf-8"
        )

    def invoke(self, *flags, status=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(
                ["run", "--json-errors", "--root", str(self.root), *flags, "--", *self.command]
            )
        self.assertEqual(code, status)
        return json.loads(out.getvalue())

    def test_a_new_mapping_cannot_activate_itself(self):
        with patch.object(observe, "capture", side_effect=AssertionError("unexpected file read")):
            self.assertIsNone(ocura_oss.run(self.command, root=self.root).record.observed)
            self.command.extend(["--observe", "--observe-sha256", "abc"])
            self.assertNotIn("observation_counts", self.invoke())
        self.config.write_text("invalid [", "utf-8")
        self.assertEqual(self.invoke()["outcome"], "passed")
        self.assertEqual(self.invoke("--observe", status=2)["error"]["execution"], "not_started")

    def test_invalid_mapping_and_input_file_diagnostics_do_not_repeat_document_text(self):
        duplicate = f"[{self.value}]\n[{self.value}]\n"
        for source in (self.config, self.root / "settings.toml"):
            with self.subTest(source=source.name):
                self.config.write_text('["job.py"]\nsize="file:settings.toml:size"', "utf-8")
                source.write_text(duplicate, "utf-8")
                reply = self.invoke("--observe", status=2)["error"]
                self.assertEqual(reply["execution"], "not_started")
                self.assertIn(source.name, reply["message"])
                self.assertNotIn(self.value, json.dumps(reply))
        self.assertFalse(self.store.list_attempts())
        self.assertFalse(self.store.list_run_records())

    def test_terminal_summary_suppresses_output_in_minimal_mode_and_counts_mappings(self):
        for flags in (["--minimal"], ["--observe", "--no-capture", "--quiet"]):
            with self.subTest(flags=flags):
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "ocura_oss",
                        "run",
                        "--root",
                        str(self.root),
                        *flags,
                        "--",
                        *self.command,
                    ],
                    env={**os.environ, "OSS_SAMPLE_FRUIT": self.value},
                    capture_output=True,
                    timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn(self.value.encode(), result.stdout + result.stderr)
                self.assertEqual(result.stdout, b"")
                self.assertIn(b"output: not captured", result.stderr)
                if "--minimal" in flags:
                    self.assertNotIn(b"recording under", result.stderr)
                    self.assertNotIn(b"mapped values", result.stderr)
                else:
                    self.assertIn(b"mapped values: 1 recorded, 0 unavailable", result.stderr)
        self.assertFalse(list(self.store.logs_dir.iterdir()))

    def test_observations_are_available_in_detail_without_echoing_values_in_the_summary(self):
        with patch.dict(os.environ, {"OSS_SAMPLE_FRUIT": self.value}):
            data = self.invoke("--observe", "--no-capture")
        self.assertNotIn(self.value, json.dumps(data))
        self.assertEqual(data["observation_counts"], {"recorded": 1, "unavailable": 0})
        self.assertEqual(self.store.load_run(data["run_id"]).observed["fruit"].value, self.value)

    def test_text_metadata_cannot_add_lines_or_terminal_controls_to_a_report(self):
        text = "first\nsecond\rthird\tlast"
        base = ocura_oss.run(self.command, root=self.root)
        child = ocura_oss.run(
            self.command,
            root=self.root,
            source_branch_point_id=base.branch_point.id,
            reason=text,
            parameters={"label": text},
        )
        self.store.annotate(child.record.id, text=text)
        for args in (
            ["pathways"],
            ["show", base.record.id],
            ["show", child.record.id],
            ["compare", "--from", base.branch_point.id],
        ):
            with self.subTest(args=args), contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(cli.main([*args, "--root", str(self.root)]), 0)
                self.assertNotIn(text, output.getvalue())
                self.assertIn(r"first\nsecond\rthird\tlast", output.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as output:
            argv = ["show", child.record.id, "--json", "--root", str(self.root)]
            self.assertEqual(cli.main(argv), 0)
            self.assertEqual(json.loads(output.getvalue())["note"]["text"], text)
        self.assertEqual(self.store.load_note(child.record.id).text, text)
        self.assertEqual(self.store.load_pathway(child.record.pathway_id).reason, text)
        self.assertEqual(self.store.load_run(child.record.id).declared_parameters["label"], text)
        self.assertTrue(self.store.verify_state().ok)

    def test_python_display_is_a_summary_even_if_the_record_has_sensitive_details(self):
        marker = "fixture-copper"
        path = self.root / "fixture-input"
        path.write_text("1", "utf-8")
        baseline = ocura_oss.run(self.command, root=self.root)
        with patch.dict(os.environ, {"OSS_SAMPLE_FRUIT": marker}):
            result = ocura_oss.run(
                self.command,
                root=self.root,
                observe=True,
                parameters={"batch": "fixture-label"},
                source_branch_point_id=baseline.branch_point.id,
                reason="fixture-reason",
                context_files=[path],
            )
        key = result.record.id
        self.store.annotate(key, text="fixture-note", add=["fixture-tag"])
        self.assertIn(key, repr(result))
        self.assertIn("passed", repr(result))
        inspection = self.store.inspect_run(key)
        for obj in (result, inspection, ocura_oss.compare(root=self.root), result.record.observed):
            self.assertNotIn("fixture-", repr(obj))
            self.assertNotIn(self.value, repr(obj))
        self.assertEqual(result.record.command[-1], self.value)
        self.assertEqual(result.record.observed["fruit"].value, marker)
        self.assertIn(marker, json.dumps(inspection.to_dict()))
        self.assertIn("fixture-note", json.dumps(inspection.to_dict()))

    def test_validate_all_source_names_before_reading_a_value(self):
        with (
            patch.object(observe, "environment", side_effect=AssertionError("copied environment")),
            patch.object(observe, "_from_file", side_effect=AssertionError("read file")),
            patch("ocura_oss.runner._execute", side_effect=AssertionError("launched")),
        ):
            for invalid in (
                'last="env:MY_API_TOKEN"',
                'last="env:DATABASE_URL"',
                'last="env:SESSION_ID"',
                'last="arg:--authorization"',
                'last="file:app.json:db.connectionString"',
                'password="env:COLOR"',
                'last="var:invalid()"',
                'last="arg:invalid"',
                'last="env:ONE\\nTWO"',
            ):
                with self.subTest(invalid=invalid):
                    self.config.write_text(
                        '["job.py"]\nfruit="env:OSS_SAMPLE_FRUIT"\n'
                        'count="file:input.json:count"\n' + invalid,
                        "utf-8",
                    )
                    refused = self.invoke("--observe", status=2)["error"]
                    self.assertEqual(refused["execution"], "not_started")
                    self.assertNotIn("\n", refused["message"])
        self.assertFalse(self.store.list_attempts())
        self.assertFalse(self.store.list_run_records())

    def test_masked_copies_never_enter_the_journal_record_or_observation_index(self):
        self.config.write_text(
            '["job.py"]\nfruit="env:OSS_SAMPLE_FRUIT"\n'
            'shape="file:input.json:shape"\ncount="file:input.json:count"\n'
            'size="file:input.json:size"\n',
            "utf-8",
        )
        (self.root / "input.json").write_text(
            json.dumps({"shape": "prefix-" + self.value, "count": 12.0, "size": 8}), "utf-8"
        )
        with (
            patch.dict(os.environ, {"OSS_SAMPLE_FRUIT": self.value}),
            patch.object(Store, "_save_run", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            ocura_oss.run(
                [sys.executable, "job.py", "--color=" + self.value, "0012"],
                root=self.root,
                observe=True,
                capture=False,
                masked_arguments=[2, 3],
            )
        (pending,) = self.store.list_attempts()
        for key in ["fruit", "shape", "count"]:
            item = pending[0].observed[key]
            self.assertEqual((item.value, item.reason, item.type), (None, "masked", None))
        self.assertEqual(pending[0].observed["size"].value, "8")
        self.assertNotIn(
            self.value, next(self.store.attempts_dir.glob("*.json")).read_text("utf-8")
        )
        (closed,) = self.store.recover()
        self.assertEqual(self.store.load_run(closed.run_id).observed, pending[0].observed)
        page = self.store.list_runs(observed=["fruit=" + self.value])
        self.assertFalse(page.runs)
        self.assertEqual(page.unobserved, 1)
        for path in self.store.state_dir.rglob("*"):
            if path.is_file():
                self.assertNotIn(self.value.encode(), path.read_bytes())
        self.assertTrue(self.store.verify_state().ok)

    def test_unapproved_or_malformed_digest_does_not_consult_project_inputs(self):
        with (
            patch.object(observe, "_parse", side_effect=AssertionError("parsed inputs")),
            patch.object(observe, "environment", side_effect=AssertionError("copied environment")),
            patch("ocura_oss.runner.capture_context", side_effect=AssertionError("read context")),
        ):
            for options in (
                {"observe_sha256": "0" * 64},
                {"observe": True, "observe_sha256": "bad"},
            ):
                with self.assertRaises(StoreError) as caught:
                    ocura_oss.run(self.command, root=self.root, context_files=["job.py"], **options)
                self.assertEqual(caught.exception.code, "invalid_input")
                self.assertEqual(caught.exception.execution, "not_started")
        self.assertFalse(self.store.list_run_records())
        self.assertFalse(self.store.list_attempts())

    def test_digest_change_stops_before_parsing_or_launching(self):
        digest = hashlib.sha256(self.config.read_bytes()).hexdigest()
        self.invoke("--observe", "--observe-sha256", digest.upper())
        self.config.write_text("new data", "utf-8")
        with (
            patch.object(observe, "_parse", side_effect=AssertionError("parsed")),
            patch("ocura_oss.runner._execute", side_effect=AssertionError("launched")),
        ):
            refused = self.invoke("--observe", "--observe-sha256", digest, status=2)
            self.assertIn("changed", refused["error"]["message"])
            self.assertEqual(refused["error"]["execution"], "not_started")
        self.assertEqual(len(self.store.list_run_records()), 1)
        self.assertFalse(self.store.list_attempts())

    def test_explicit_observation_requires_a_match_before_launch(self):
        with patch("ocura_oss.runner._execute", side_effect=AssertionError("launched")):
            for body in ('["other.py"]\nfruit="env:OSS_SAMPLE_FRUIT"\n', '["job.py"]', ""):
                self.config.write_text(body, "utf-8")
                with self.assertRaisesRegex(StoreError, "matching"):
                    ocura_oss.run(self.command, root=self.root, observe=True)
            self.config.unlink()
            for flags in (
                ["--observe"],
                ["--obs"],
                ["--observe", "--no-observe"],
                ["--observe-sha256", "0" * 64],
            ):
                self.assertEqual(self.invoke(*flags, status=2)["error"]["execution"], "not_started")

    def test_minimal_covers_the_journal_recovery_and_final_run(self):
        first = self.invoke("--minimal")
        with (
            patch.object(Store, "_save_run", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            ocura_oss.run(self.command, root=self.root, minimal=True, mirror=True)
        (pending,) = self.store.list_attempts()
        self.assertEqual(pending[0].command, ("<masked>",) * 3)
        (abandoned,) = self.store.recover()
        for key in (first["run_id"], abandoned.run_id):
            record = self.store.load_run(key)
            self.assertEqual(record.command, ("<masked>",) * 3)
            self.assertEqual(record.masked_arguments, (0, 1, 2))
            self.assertEqual(record.output_capture.value, "none")
            self.assertIsNone(record.observed)
            self.assertIsNone(record.context)
        pair = ocura_oss.compare_runs(first["run_id"], abandoned.run_id, root=self.root)
        self.assertIsNone(pair.to_dict()["command"]["changed"])
        self.assertIsNone(pair.output["stdout"].changed)
        self.assertTrue(self.store.verify_state().ok)
        for file in self.store.state_dir.rglob("*"):
            if file.is_file():
                self.assertNotIn(self.value.encode(), file.read_bytes())

    def test_minimal_rejects_other_sources_before_creating_a_branch_or_running(self):
        point = self.invoke("--minimal")["branch_point_id"]
        branch = ocura_oss.branch(
            point, root=self.root, reason="test", parameters={"fruit": self.value}
        )
        with patch("ocura_oss.runner._execute", side_effect=AssertionError("launched")):
            for flags in (
                ["--from", point, "--reason", "test"],
                ["--param", "fruit=" + self.value],
                ["--context"],
                ["--context-file", "job.py"],
                ["--pathway", branch.id],
                ["--observe"],
                ["--substitute"],
            ):
                reply = self.invoke("--minimal", *flags, status=2)
                self.assertNotIn(self.value, json.dumps(reply))
                self.assertEqual(reply["error"]["execution"], "not_started")
        self.assertEqual(len(self.store.list_pathways()), 2)
        self.assertEqual(len(self.store.list_run_records()), 1)
        self.assertFalse(self.store.list_attempts())
