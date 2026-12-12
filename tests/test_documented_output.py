# SPDX-License-Identifier: Apache-2.0

"""The `compare` output shown in the README and the overview is what the CLI prints."""

import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

from ocura_oss import cli

REPO = Path(__file__).resolve().parents[1]
DOCUMENTS = ("README.md", "docs/index.md")
BLOCK = re.compile(r"```text\n(comparison: .*?)```", re.DOTALL)


def shape(text):
    """IDs, durations, platform newlines and Python's error text vary."""
    text = re.sub(r"[0-9a-f]{32}", "<id>", text)
    text = re.sub(r"\b[1-9]\d* bytes\)", "<n> bytes)", text)
    text = re.sub(r"\([1-9]\d* ->", "(<n> ->", text)
    return re.sub(r"\d+\.\d{6}s", "<seconds>", text)


class DocumentedCompareOutputTests(unittest.TestCase):
    def invoke(self, root, *arguments, expected=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main([arguments[0], "--root", str(root), *arguments[1:]])
        self.assertEqual(code, expected, stderr.getvalue())
        return stdout.getvalue()

    def documented_workflow(self, root):
        """Run the commands the documents list above the output block."""
        self.invoke(root, "init")
        check = (
            "run",
            "--json",
            "--context-file",
            "settings.json",
            "--",
            sys.executable,
            "-m",
            "json.tool",
            "settings.json",
        )
        settings = root / "settings.json"
        settings.write_text("[1,2,]\n", encoding="ascii")
        failed = json.loads(self.invoke(root, *check, expected=1))
        settings.write_text("[1,2]\n", encoding="ascii")
        fixed = json.loads(self.invoke(root, *check))
        return self.invoke(root, "compare", failed["run_id"], fixed["run_id"])

    def test_documents_show_what_compare_prints(self):
        with tempfile.TemporaryDirectory() as temporary:
            printed = self.documented_workflow(Path(temporary) / "proj")
        for name in DOCUMENTS:
            with self.subTest(document=name):
                blocks = BLOCK.findall((REPO / name).read_text(encoding="utf-8"))
                self.assertEqual(len(blocks), 1, f"{name} should show one compare result")
                self.assertEqual(shape(blocks[0]), shape(printed))


if __name__ == "__main__":
    unittest.main()
