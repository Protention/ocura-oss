# SPDX-License-Identifier: Apache-2.0

"""Explicit comparisons select exactly two runs, regardless of branch or retry order."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from dataclasses import replace

from ocura_oss import (
    Store,
    StoreError,
    StreamDelta,
    branch,
    cli,
    compare,
    compare_runs,
    initialize,
    model,
    run,
)


class CompareRunsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = initialize(directory.name).root
        self.store = Store(self.root)

    def record(self, script="pass", **kwargs):
        return run([sys.executable, "-c", script], root=self.root, **kwargs)

    def invoke(self, *args, expected=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(["compare", "--root", str(self.root), *args])
        self.assertEqual(code, expected, stderr.getvalue())
        return stdout.getvalue()

    def test_independent_runs_with_the_same_command_and_same_length_output(self):
        path = self.root / "data"
        script = "import sys; sys.stdout.buffer.write(open('data', 'rb').read())"
        path.write_bytes(b"a\xff")
        first = self.record(script, parameters={"seed": "42", "count": "1"}).record
        path.write_bytes(b"b\x00")
        second = self.record(script, parameters={"count": "2", "new": "yes"}).record
        path.unlink()
        ids = first.id, second.id
        result = compare_runs(*ids, root=self.root)
        self.assertFalse((self.store.state_dir / "index.sqlite").exists())
        self.assertEqual(result.relationship, "same_pathway")
        self.assertEqual(result.parameters["changed"], ("count",))
        self.assertEqual(result.parameters["left_only"], ("seed",))
        self.assertEqual(result.parameters["right_only"], ("new",))
        self.assertEqual(result.output["stdout"], StreamDelta(2, 2, True))
        self.assertEqual(result.output["stderr"], StreamDelta(0, 0, False))
        self.assertEqual(
            json.loads(self.invoke("--json", first.id[4:16], second.id[:16])), result.to_dict()
        )
        printed = self.invoke(*ids)
        self.assertIn("command: unchanged", printed)
        self.assertIn("stdout: changed (2 -> 2 bytes)", printed)
        self.assertIn("stderr: unchanged (0 -> 0 bytes)", printed)
        self.assertIn("left only seed", printed)
        self.assertIn("right only new", printed)
        self.assertIn("ocura-oss compare RUN_A RUN_B", self.invoke())
        self.assertEqual(json.loads(self.invoke("--json"))["state"], "no_branch")

    def test_an_earlier_retry_is_never_replaced_by_a_newer_run(self):
        source = self.record(parameters={"seed": "7"})
        point = source.branch_point.id
        child = branch(point, reason="repeat", root=self.root)
        partial = compare(point, root=self.root).children[0]
        self.assertIsNone(partial.to_dict()["output"])
        failed = self.record("raise SystemExit(9)", pathway_id=child.id).record
        retry = self.record(pathway_id=child.id).record
        other = self.record().record
        pair = compare_runs(source.record.id, failed.id, root=self.root)
        self.assertEqual(pair.relationship, "right_from_left")
        self.assertEqual((pair.right.id, pair.right.return_code), (failed.id, 9))
        self.assertIn("exit 9", self.invoke(source.record.id, failed.id))
        reverse = compare_runs(failed.id, source.record.id, root=self.root)
        self.assertEqual(reverse.relationship, "left_from_right")
        self.assertEqual(reverse.parameters["right_only"], ("seed",))
        # Another run on the parent pathway is not the actual branch source.
        unrelated = compare_runs(other.id, retry.id, root=self.root)
        self.assertEqual(unrelated.relationship, "no_direct_branch")
        latest = compare(root=self.root).children[0]
        self.assertEqual(latest.child_run.id, retry.id)
        self.assertEqual(latest.run_parameters.to_dict()["source_only"], {"seed": "7"})
        self.assertEqual(latest.output, pair.output)
        text = self.invoke()
        self.assertIn("source only seed=7", text)
        self.assertIn(source.record.id, text)
        self.assertIn(retry.id, text)
        self.assertNotIn(other.id, text)

    def test_missing_capture_never_counts_as_empty_or_equal(self):
        first, second = (self.record(capture=False).record for _ in range(2))
        empty = self.record().record
        for a, b in ((first, second), (first, empty), (empty, second)):
            pair = compare_runs(a.id, b.id, root=self.root)
            self.assertEqual(
                pair.output["stdout"], StreamDelta(a.stdout_bytes, b.stdout_bytes, None)
            )
            self.assertIsNone(pair.to_dict()["output"]["stderr"]["changed"])
            self.assertIn("unknown (capture missing)", self.invoke(a.id, b.id))

    def test_gzip_and_raw_data_compare_by_original_verified_bytes(self):
        script = "import sys; sys.stderr.buffer.write(b'xyz' * 2000)"
        raw = self.record(script).record
        zipped = self.record(script, compress=True, compression_min_bytes=1).record
        path = self.store.resolve_log_path(zipped, "stderr")
        self.assertEqual(path.suffix, ".gz")
        pair = compare_runs(raw.id, zipped.id, root=self.root)
        self.assertEqual(pair.output["stderr"], StreamDelta(6000, 6000, False))
        path.write_bytes(path.read_bytes()[:-4])
        with self.assertRaises(StoreError):
            compare_runs(raw.id, zipped.id, root=self.root)

    def test_default_output_omits_values_arguments_notes_reasons_and_logs(self):
        (self.root / "task.py").write_text("print('PRIVATE-log')", "utf-8")
        (self.root / "ocura-oss.toml").write_text(
            '["task.py"]' + "\n" + 'batch = "arg:--batch"', "utf-8"
        )
        path = self.root / "data.csv"
        command = [sys.executable, "task.py", "--batch"]
        path.write_text("before", "utf-8")
        left = run(
            [*command, "PRIVATE-left"],
            root=self.root,
            observe=True,
            context_files=["data.csv"],
            parameters={"batch": "PRIVATE-label"},
        )
        path.write_text("after", "utf-8")
        right = run(
            [*command, "PRIVATE-right"],
            root=self.root,
            observe=True,
            context_files=["data.csv"],
            parameters={"batch": "PRIVATE-other"},
            source_branch_point_id=left.branch_point.id,
            reason="PRIVATE-reason",
        )
        ids = left.record.id, right.record.id
        self.store.annotate(ids[0], text="PRIVATE-note")
        result = compare_runs(*ids, root=self.root)
        self.assertEqual(result.changed_context, ("file:data.csv",))
        self.assertIn("  context: changed file:data.csv\n", self.invoke(*ids))
        self.assertEqual(result.observed["changed"], ("batch",))
        self.assertEqual(result.observed["left_mismatch"], ("batch",))
        self.assertEqual(result.observed["right_mismatch"], ("batch",))
        self.assertNotIn("PRIVATE", self.invoke(*ids) + self.invoke(*ids, "--json") + repr(result))
        detailed = json.loads(self.invoke(*ids, "--json", "--command"))
        self.assertEqual(detailed, result.to_dict(include_command=True))
        self.assertEqual(
            detailed["command"]["changes"],
            [{"left": ["--batch", "PRIVATE-left"], "right": ["--batch", "PRIVATE-right"]}],
        )
        self.assertNotIn("PRIVATE-log", self.invoke(*ids, "--command"))

    def test_same_value_from_different_sources_is_qualified_without_disclosing_it(self):
        (self.root / "task.py").write_text("pass", "utf-8")
        mapping = self.root / "ocura-oss.toml"
        ids = []
        for name, size in (("before", "2"), ("after", "4")):
            mapping.write_text(
                f'["task.py"]\nbatch = "arg:--{name}"\nsize = "arg:--{name}-size"\n'
                'seed = "arg:--seed"',
                "utf-8",
            )
            args = [f"--{name}", "PRIVATE", f"--{name}-size", size, "--seed", "1"]
            attempt = run([sys.executable, "task.py", *args], root=self.root, observe=True)
            ids.append(attempt.record.id)
        text = self.invoke(*ids)
        self.assertIn("batch (same value, different source)", text)
        self.assertEqual(text.count("batch"), 1)
        self.assertIn("unchanged seed", text)
        self.assertIn("changed size", text)
        self.assertIn("remapped size", text)
        raw = self.invoke("--json", *ids)
        self.assertNotIn("PRIVATE", text + raw)
        self.assertNotIn("--before", text + raw)
        observed = json.loads(raw)["observed"]
        self.assertEqual(observed["unchanged"], ["batch", "seed"])
        self.assertEqual(observed["remapped"], ["batch", "size"])

    def test_a_new_mapping_is_unknown_against_an_existing_run_in_either_order(self):
        (self.root / "task.py").write_text("pass", "utf-8")
        command = [sys.executable, "task.py", "--batch", "8"]
        first = run(command, root=self.root)
        (self.root / "ocura-oss.toml").write_text('["task.py"]\nbatch = "arg:--batch"', "utf-8")
        second = run(
            command,
            root=self.root,
            source_branch_point_id=first.branch_point.id,
            reason="observe",
            observe=True,
        )
        for a, b in ((first, second), (second, first)):
            pair = compare_runs(a.record.id, b.record.id, root=self.root)
            self.assertEqual(pair.observed["unknown"], ("batch",))
        child = compare(root=self.root).children[0]
        self.assertEqual(child.observed.unknown["batch"], {"source": None, "child": "8"})

    def test_changing_which_files_were_recorded_does_not_imply_their_bytes_changed(self):
        # A terminal may be unable to show the second, or let it reorder its text.
        names = ["left.txt", "\u6570\u636e\u202e.txt"]
        for name in names:
            (self.root / name).write_text("same", "utf-8")
        a, b = (self.record(context_files=[name]).record for name in names)
        context = json.loads(self.invoke(a.id, b.id, "--json"))["context"]
        self.assertEqual(context["changed"], [])
        self.assertEqual(context["unknown"], [f"file:{name}" for name in names])
        text = self.invoke(a.id, b.id)
        self.assertIn('recorded on one side only (file:left.txt, "file:', text)
        self.assertNotIn("changed file", text)
        self.assertTrue(text.isascii(), text)

    def test_masking_on_either_side_withholds_the_command_even_with_command_requested(self):
        masked = self.record("print('masked')", masked_arguments=[2]).record
        visible = self.record("print('VISIBLE')").record
        for ids in ((masked.id, visible.id), (visible.id, masked.id)):
            text = self.invoke(*ids, "--command")
            self.assertNotIn("VISIBLE", text)
            self.assertIn("unknown (masked)", text)
            doc = json.loads(self.invoke(*ids, "--json", "--command"))
            self.assertEqual(doc["command"], {"masked": True, "changed": None})

    def test_a_bad_log_on_either_side_stops_comparison_without_partial_output(self):
        left, right = self.record().record, self.record().record
        for record in (left, right):
            for stream in ("stdout", "stderr"):
                path = self.store.resolve_log_path(record, stream)
                path.write_bytes(b"damaged")
                self.assertEqual(self.invoke(left.id, right.id, expected=2), "")
                path.write_bytes(b"")
        # A bad log outside the pair only blocks automatic selection.
        third = self.record().record
        self.store.resolve_log_path(third, "stdout").unlink()
        self.invoke(left.id, right.id)
        self.invoke(expected=2)

    def test_unfinished_duplicate_and_inconsistent_terminal_points_are_rejected(self):
        left = self.record()
        child = branch(left.branch_point.id, reason="child", root=self.root)
        right = self.record(pathway_id=child.id)
        ids = left.record.id, right.record.id
        point = right.branch_point
        path = self.store.branch_points_dir / f"{point.id}.json"
        self.store.list_runs()  # Warm the index before changing the branch points.
        duplicate = replace(point, id=model.make_id("branch_point"))
        self.store._save_branch_point(duplicate)
        with self.assertRaisesRegex(StoreError, "multiple branch points"):
            compare_runs(*ids, root=self.root)
        (self.store.branch_points_dir / f"{duplicate.id}.json").unlink()
        path.unlink()
        with self.assertRaisesRegex(StoreError, "no terminal branch point"):
            compare_runs(*ids, root=self.root)
        with self.assertRaisesRegex(StoreError, "no terminal branch point"):
            compare(left.branch_point.id, root=self.root)
        self.assertFalse(self.store.has_terminal_evidence(child.id))
        for mode in ("on", "off"):
            self.store.set_setting("index", mode)
            page = self.store.list_runs(observed=["x=8"])
            self.assertEqual(page.unmapped, 1)  # Only the parent is finished.
        self.store._save_branch_point(replace(point, outcome=model.Outcome.FAILED))
        with self.assertRaisesRegex(StoreError, "outcome disagrees"):
            compare_runs(*ids, root=self.root)

    def test_archive_never_writes_and_damaged_records_are_rejected(self):
        left, right = self.record().record, self.record().record

        def files():
            return {p: p.read_bytes() if p.is_file() else None for p in self.root.rglob("*")}

        original = files()
        self.invoke(left.id, right.id, "--archive")
        self.assertEqual(files(), original)
        for record in (left, right):
            path = self.store.runs_dir / f"{record.id}.json"
            path.write_bytes(path.read_bytes().replace(b"passed", b"failed"))
            failure = json.loads(self.invoke(left.id, right.id, "--json-errors", expected=2))
            self.assertEqual(failure["error"]["code"], "integrity_error")
            path.write_bytes(original[path])

    def test_invalid_pairs_cannot_fall_back_to_branch_comparison(self):
        left = self.record()
        a, b = left.record.id, self.record().record.id
        for args in (
            (a,),
            (a, b, a),
            (a, a[:16]),
            (a, left.branch_point.id),
            (a, b, "--from", left.branch_point.id),
        ):
            with self.subTest(args=args):
                failure = json.loads(self.invoke("--json-errors", *args, expected=2))["error"]
                self.assertEqual(failure["code"], "invalid_input")
                self.assertEqual(failure["execution"], "not_applicable")
        with self.assertRaisesRegex(StoreError, "malformed run"):
            compare_runs(a[:16], b, root=self.root)
