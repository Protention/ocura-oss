# SPDX-License-Identifier: Apache-2.0

"""Check access on creation, recovery, and use of a pre-existing shared cache."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ocura_oss
from ocura_oss import Store, StoreError, index, model


class RecordingStorageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        if os.name == "posix":
            self.addCleanup(os.umask, os.umask(0o022))
        ocura_oss.initialize(self.root)
        self.store = Store(self.root)
        self.command = [sys.executable, "-c", "print('text')"]

    def test_existing_log_is_neither_overwritten_nor_removed_on_open_failure(self):
        run = model.make_id("run")
        point = model.make_id("branch_point")
        stderr = self.store.logs_dir / f"{run}.stderr.log"
        stderr.write_bytes(b"keep")
        with (
            patch.object(model, "make_id", side_effect=[run, point]),
            patch("ocura_oss.runner._execute", side_effect=AssertionError("launched")),
            self.assertRaises(StoreError) as caught,
        ):
            ocura_oss.run(self.command, root=self.root)
        self.assertEqual(caught.exception.execution, "not_started")
        self.assertEqual(stderr.read_bytes(), b"keep")
        self.assertFalse((self.store.logs_dir / f"{run}.stdout.log").exists())
        self.assertFalse(self.store.list_attempts())

    def test_failed_attempt_write_stops_before_launch_even_in_minimal_mode(self):
        with (
            patch.object(Store, "_write_record", side_effect=PermissionError("write refused")),
            patch("ocura_oss.runner._execute", side_effect=AssertionError("launched")),
            self.assertRaises(StoreError) as caught,
        ):
            ocura_oss.run(self.command, root=self.root, minimal=True)
        self.assertEqual(caught.exception.execution, "not_started")
        self.assertFalse(self.store.list_attempts())
        self.assertFalse(self.store.list_run_records())
        self.assertFalse(list(self.store.logs_dir.iterdir()))

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits")
    def test_new_ledger_logs_cache_and_recovered_empty_logs_are_owner_only(self):
        record = ocura_oss.run(self.command, root=self.root).record
        self.store.annotate(record.id, text="local note")
        self.store.list_runs()
        state = self.store.state_dir
        self.assertTrue((state / index.FILE_NAME).is_file())
        with (
            patch("ocura_oss.runner._execute", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            ocura_oss.run(self.command, root=self.root)
        (pending,) = self.store.list_attempts()
        # The recorder can stop between journaling and opening either log.
        for stream in ("stdout", "stderr"):
            (self.store.logs_dir / f"{pending[0].id}.{stream}.log").unlink()
        (abandoned,) = self.store.recover()
        self.assertEqual(self.store.read_verified_log(abandoned.run_id), b"")
        for item in [state, *state.rglob("*")]:
            if item.name != ".gitignore":
                with self.subTest(item=item):
                    expected = 0o700 if item.is_dir() else 0o600
                    self.assertEqual(stat.S_IMODE(item.stat().st_mode), expected)

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits")
    def test_no_observation_written_to_a_shared_cache_and_no_permission_changes(self):
        state = self.store.state_dir
        state.chmod(0o755)
        cache = state / index.FILE_NAME
        cache.touch()
        cache.chmod(0o644)
        value = "fixture-mint-331"
        (self.root / "ocura-oss.toml").write_text(
            '["job.py"]\ncolor = "env:OSS_FIXTURE_COLOR"\n', "utf-8"
        )
        (self.root / "job.py").write_text("print(42)", "utf-8")
        with patch.dict(os.environ, {"OSS_FIXTURE_COLOR": value}):
            run = ocura_oss.run([sys.executable, "job.py"], root=self.root, observe=True).record
        matches = self.store.list_runs(observed=["color=" + value])
        self.assertEqual([item.run.id for item in matches.runs], [run.id])
        self.assertNotIn(value.encode(), cache.read_bytes())
        self.assertEqual(stat.S_IMODE(cache.stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o755)
        self.assertEqual(
            stat.S_IMODE(self.store.resolve_log_path(run, "stdout").stat().st_mode), 0o600
        )
        self.assertTrue(self.store.verify_state().ok)
