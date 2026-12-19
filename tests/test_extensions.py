# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ocura_oss import cli, extensions

MODULE = """
import argparse
def main(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    parser.add_argument("words", nargs="*")
    args = parser.parse_args(argv)
    print(args.json, args.words)
    return len(args.words)
def broken(argv):
    raise ValueError("a private value")
def unknown(argv):
    from ocura_oss import Store
    Store(".").resolve_id(argv[0], "run")
def wrong(argv):
    return "done"
"""


class ExtTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.site = Path(temporary.name)
        self.enterContext(mock.patch.object(sys, "path", [str(self.site), *sys.path]))
        self.enterContext(mock.patch.dict(sys.modules))
        (self.site / "ext_sample.py").write_text(MODULE)
        self.package("sample-one", "echo = ext_sample:main", "broken = ext_sample:broken")

    def package(self, name, *commands):
        info = self.site / f"{name.replace('-', '_')}-1.2.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.2\n")
        (info / "entry_points.txt").write_text("\n".join([f"[{extensions.GROUP}]", *commands]))

    def ext(self, *arguments, before=()):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                status = cli.main([*before, "ext", *arguments])
            except SystemExit as exc:
                status = exc.code
        return status, out.getvalue(), err.getvalue()

    def test_every_argument_after_the_name_reaches_the_command(self):
        for before in ((), ("--json-errors",)):
            result = self.ext("echo", "--json", "a", "--", "-b", before=before)
            self.assertEqual(result[:2], (2, "True ['a', '-b']\n"))
        status, out, _ = self.ext("echo", "--help")
        self.assertEqual(status, 0)
        self.assertIn("usage: ocura-oss ext echo", out)

    def test_listing_names_providers_without_importing_them(self):
        self.package("sample-two", "echo = missing_module:main")
        status, out, _ = self.ext("--list", "--json")
        listed = {row["name"]: row["providers"] for row in json.loads(out)["commands"]}
        self.assertEqual((status, listed["broken"]), (0, ["sample-one 1.2"]))
        self.assertEqual(listed["echo"], ["sample-one 1.2", "sample-two 1.2"])
        self.assertNotIn("ext_sample", sys.modules)
        status, _, err = self.ext("echo")
        self.assertEqual(status, 2)
        self.assertIn("2 packages provide", err)

    def test_a_command_that_breaks_is_reported_without_its_message(self):
        self.package("sample-two", "wrong = ext_sample:wrong", "gone = missing_module:main")
        for name, error in (
            ("broken", "ValueError"),
            ("wrong", "TypeError"),
            ("gone", "ModuleNotFoundError"),
        ):
            status, _, err = self.ext(name)
            self.assertEqual(status, extensions.EXIT_FAULT)
            self.assertIn(f"{name} failed: {error}", err)
        self.assertNotIn("private", self.ext("broken")[2])
        self.assertIn("private", self.ext("--debug", "broken")[2])

    def test_an_error_from_ocura_reads_as_it_does_in_other_commands(self):
        self.package("sample-two", "unknown = ext_sample:unknown")
        status, _, err = self.ext("unknown", "zz")
        self.assertEqual(status, 2)
        self.assertIn("malformed run identifier", err)

    def test_a_name_or_a_list_is_required(self):
        for arguments in ((), ("nope",), ("--list", "echo")):
            self.assertEqual(self.ext(*arguments)[0], 2)


if __name__ == "__main__":
    unittest.main()
