# SPDX-License-Identifier: Apache-2.0

"""Run the example `ext` commands against a temporary project."""

import contextlib
import importlib.util
import io
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ocura_oss import Store, initialize

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "ext_research"


def load_commands():
    spec = importlib.util.spec_from_file_location("ocura_research", EXAMPLE / "ocura_research.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(EXAMPLE.is_dir(), "repository-only ext example")
class ExtResearchExampleTests(unittest.TestCase):
    def setUp(self):
        self.commands = load_commands()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        initialize(self.root)
        for name in ("train.py", "ocura-oss.toml"):
            shutil.copy(EXAMPLE / name, self.root / name)
        self.enterContext(mock.patch.dict(os.environ))

    def call(self, command, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = command(["--root", str(self.root), *argv])
        return status, out.getvalue()

    def test_hardware_records_the_machine_and_table_lists_it(self):
        status, _ = self.call(
            self.commands.hardware, "--", sys.executable, "train.py", "--lr", "0.3"
        )
        self.assertEqual(status, 0)
        (listed,) = Store(self.root).list_runs(observed=[f"cpus={os.cpu_count()}"]).runs
        observed = Store(self.root).load_run(listed.run.id).observed
        self.assertEqual(observed["lr"].value, "0.3")
        self.assertEqual(observed["machine"].source, "env:HW_MACHINE")

        status, _ = self.call(
            self.commands.hardware, "--", sys.executable, "train.py", "--lr", "0.5"
        )
        self.assertEqual(status, 0)
        status, text = self.call(self.commands.table, "--csv")
        self.assertEqual(status, 0)
        header, row, last = text.splitlines()
        self.assertEqual(header, "run,outcome,seconds,cpus,gpu,gpus,lr,machine,system")
        self.assertTrue(row.startswith(f"{listed.run.id[4:12]},passed,"))
        self.assertIn(",0.5,", last)

    def test_a_gpu_is_recorded_only_when_nvidia_smi_answers(self):
        answer = SimpleNamespace(stdout="NVIDIA Test GPU, 24576 MiB\nNVIDIA Test GPU, 24576 MiB\n")
        with (
            mock.patch.object(self.commands.shutil, "which", return_value="nvidia-smi"),
            mock.patch.object(self.commands.subprocess, "run", return_value=answer),
        ):
            found = self.commands.facts()
        self.assertEqual(found["HW_GPUS"], "2")
        self.assertEqual(found["HW_GPU"], "NVIDIA Test GPU, 24576 MiB")
        with mock.patch.object(self.commands.shutil, "which", return_value=None):
            self.assertNotIn("HW_GPU", self.commands.facts())


if __name__ == "__main__":
    unittest.main()
