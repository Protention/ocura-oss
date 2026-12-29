# SPDX-License-Identifier: Apache-2.0

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from ocura_oss import Store, StoreError, cli, compare_runs, initialize, mcp, run

MODERN = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}


class McpServerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        initialize(self.root)
        script = "print('alpha'); print('beta'); print('gamma')"
        self.record = run([sys.executable, "-c", script], root=self.root).record
        self.server = mcp.Server(cli.main, self.root)

    def ask(self, method, params=None):
        request = {"jsonrpc": "2.0", "id": 7, "method": method, "params": params or {}}
        return self.server.answer(json.dumps(request).encode())

    def call(self, name, **arguments):
        result = self.ask("tools/call", {"name": name, "arguments": arguments})["result"]
        return result["content"][0]["text"], result["isError"]

    def test_a_client_that_opens_with_initialize_lists_and_calls_tools(self):
        requests = [
            {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"method": "notifications/initialized"},
            {"id": 2, "method": "ping"},
            {"id": 3, "method": "tools/list"},
            {"id": 4, "method": "tools/call", "params": {"name": "runs"}},
        ]
        sent = "".join(json.dumps({"jsonrpc": "2.0", **item}) + "\n" for item in requests)
        served = subprocess.run(
            [sys.executable, "-m", "ocura_oss", "mcp", "--root", str(self.root)],
            input=sent.encode(),
            capture_output=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(served.returncode, 0, served.stderr)
        # Stdout holds one reply per request and nothing else; the notification has none.
        opened, pinged, listed, called = (
            json.loads(line)["result"] for line in served.stdout.splitlines()
        )
        self.assertEqual(opened["protocolVersion"], "2025-06-18")
        self.assertEqual(pinged, {})
        self.assertEqual(
            [tool["name"] for tool in listed["tools"]],
            ["runs", "show", "logs", "compare", "verify", "attempts", "note", "tag"],
        )
        page = json.loads(called["content"][0]["text"])
        self.assertEqual([item["id"] for item in page["runs"]], [self.record.id])

    def test_a_request_that_names_its_version_needs_no_handshake(self):
        found = self.ask("server/discover", {"_meta": MODERN})["result"]
        self.assertEqual(found["resultType"], "complete")
        self.assertIn("2026-07-28", found["supportedVersions"])
        shown = self.ask(
            "tools/call",
            {"name": "show", "arguments": {"run": self.record.id[:8]}, "_meta": MODERN},
        )["result"]
        self.assertEqual(shown["resultType"], "complete")
        self.assertEqual(json.loads(shown["content"][0]["text"])["run"]["id"], self.record.id)

        other = {**MODERN, "io.modelcontextprotocol/protocolVersion": "1900-01-01"}
        refused = self.ask("tools/list", {"_meta": other})["error"]
        self.assertEqual((refused["code"], refused["data"]["requested"]), (-32022, "1900-01-01"))
        # Without a version, this method does not exist: the client falls back to initialize.
        self.assertEqual(self.ask("server/discover")["error"]["code"], -32601)

    def test_logs_returns_the_end_of_the_output_or_the_matching_lines(self):
        text, failed = self.call("logs", run=self.record.id, tail=2)
        self.assertEqual((text.split(), failed), (["beta", "gamma"], False))
        text, _failed = self.call("logs", run=self.record.id, search="amm")
        self.assertEqual(text.split(), ["3:gamma"])
        text, failed = self.call("logs", run=self.record.id, tail=0)
        self.assertEqual((json.loads(text)["error"]["code"], failed), ("invalid_input", True))

    def test_runs_accepts_old_cursors_and_can_also_browse_backwards(self):
        command = [sys.executable, "-c", "pass"]
        pivot = run(command, root=self.root).branch_point.id
        last = run(command, root=self.root).record
        for options, expected in (({}, last), ({"newest_first": True}, self.record)):
            text, failed = self.call("runs", after=pivot, **options)
            self.assertFalse(failed)
            self.assertEqual([r["id"] for r in json.loads(text)["runs"]], [expected.id])

    def test_runs_flags_mixed_readings_without_returning_values_or_sources(self):
        (self.root / "task.py").write_text("pass", "utf-8")
        for value, source in (("false", "a"), ('"false"', "b")):
            (self.root / "PRIVATE.toml").write_text(f"{source} = {value}", "utf-8")
            (self.root / "ocura-oss.toml").write_text(
                f'["task.py"]\nfeature = "file:PRIVATE.toml:{source}"', "utf-8"
            )
            run([sys.executable, "task.py"], root=self.root, observe=True)
        text, failed = self.call("runs", observed=["feature=false"], newest_first=True)
        self.assertFalse(failed)
        self.assertNotIn("PRIVATE", text)
        self.assertNotIn('"false"', text)
        page = json.loads(text)
        self.assertEqual(page["mixed_sources"], ["feature"])
        self.assertEqual(page["mixed_types"], ["feature"])
        self.assertEqual(page["unmapped"], 1)
        self.assertEqual(page, Store(self.root).list_runs(observed=["feature=false"]).to_dict())

    def test_compare_accepts_two_run_ids_and_matches_the_python_summary(self):
        other = run([sys.executable, "-c", "print('private')"], root=self.root)
        ids = [other.record.id, self.record.id]
        expected = compare_runs(*ids, root=self.root)
        for detailed in (False, True):
            text, failed = self.call("compare", runs=[i[:16] for i in ids], command=detailed)
            self.assertFalse(failed)
            self.assertEqual(json.loads(text), expected.to_dict(include_command=detailed))
            self.assertEqual("private" in text, detailed)
        for invalid in ([], ids[:1], [*ids, ids[0]], [ids[0], "--help"], [False, ids[1]]):
            text, failed = self.call("compare", runs=invalid)
            self.assertEqual((json.loads(text)["error"]["code"], failed), ("invalid_input", True))
        self.assertTrue(self.call("compare", runs=ids, **{"from": other.branch_point.id})[1])
        self.assertEqual(json.loads(self.call("compare")[0])["state"], "no_branch")

    def test_a_refused_call_is_an_error_and_a_check_that_finds_problems_is_not(self):
        for arguments in ({"run": "ffff"}, {"run": self.record.id, "root": "elsewhere"}, {}):
            text, failed = self.call("show", **arguments)
            self.assertTrue(failed and json.loads(text)["error"]["message"], arguments)
        unknown = self.ask("tools/call", {"name": "run", "arguments": {}})
        self.assertEqual(unknown["error"]["code"], -32602)

        store = Store(self.root)
        store.resolve_log_path(self.record, "stdout").unlink()
        text, failed = self.call("verify")
        self.assertEqual((json.loads(text)["status"], failed), ("failed", False))

    def test_note_and_tag_edit_a_runs_note_unless_the_server_reads_an_archive(self):
        text, _failed = self.call("tag", tags=["diverged", "baseline"], run=self.record.id[:8])
        self.assertEqual(json.loads(text)["note"]["tags"], ["baseline", "diverged"])
        self.call("tag", run=self.record.id, tags=["baseline"], remove=True)
        self.call("note", text="--lr was too high", run=self.record.id)  # Not read as an option.
        note = json.loads(self.call("show", run=self.record.id)[0])["note"]
        self.assertEqual((note["text"], note["tags"]), ("--lr was too high", ["diverged"]))
        self.assertTrue(self.call("runs", observed=["lr=1", "lr=3..1"])[1])  # Each is passed on.
        page = json.loads(self.call("runs", tag="diverged", command=True)[0])
        self.assertEqual([item["id"] for item in page["runs"]], [self.record.id])
        self.assertEqual(page["runs"][0]["command"], list(self.record.command))
        for tags in ([3], [], ["two words"]):  # Refused by the server, the parser, the store.
            text, failed = self.call("tag", run=self.record.id, tags=tags)
            self.assertEqual((json.loads(text)["error"]["code"], failed), ("invalid_input", True))

        self.server = mcp.Server(cli.main, self.root, archive=True)
        text, failed = self.call("note", run=self.record.id, text="")
        self.assertEqual((json.loads(text)["error"]["code"], failed), ("invalid_state", True))
        self.assertEqual(json.loads(self.call("show", run=self.record.id)[0])["note"], note)


class McpLaunchTests(unittest.TestCase):
    """A server started with --allow-run."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        initialize(self.root)
        (self.root / "job.py").write_text(
            "import sys, time\nprint(sys.argv[1], flush=True)\ntime.sleep(float(sys.argv[2]))\n"
        )
        self.start = [sys.executable, "job.py"]
        self.server = mcp.Server(cli.main, self.root, allowed=[self.start])
        self.addCleanup(self.server.close)

    ask, call = McpServerTests.ask, McpServerTests.call

    def result(self, name, **arguments):
        text, failed = self.call(name, **arguments)
        return json.loads(text), failed

    def test_a_permitted_command_is_recorded_and_can_be_branched(self):
        first, failed = self.result("run", command=[*self.start, "one", "0"], param=["n=1"])
        self.assertEqual((first["outcome"], failed), ("passed", False))
        self.assertEqual(self.call("logs", run=first["run_id"])[0].split(), ["one"])
        second, failed = self.result(
            "run",
            command=[*self.start, "{n}", "0"],
            param=["n=2"],
            substitute=True,
            reason="--try two",
            **{"from": first["branch_point_id"]},
        )
        self.assertFalse(failed, second)
        self.assertEqual(self.call("logs", run=second["run_id"])[0].split(), ["2"])
        shown = self.result("show", run=second["run_id"])[0]
        self.assertEqual(shown["pathway"]["reason"], "--try two")
        with mock.patch.object(mcp, "_FIRST_WAIT", 0):
            refused, failed = self.result("run", command=self.start, reason="no source")
        self.assertEqual((refused["error"]["execution"], failed), ("not_started", True))

    def test_other_commands_are_refused_before_anything_starts(self):
        for command in ([], self.start[:1], [sys.executable, "-c", "1"], ["--", *self.start]):
            refused, failed = self.result("run", command=command)
            self.assertEqual((refused["error"]["code"], failed), ("invalid_input", True))
        self.assertEqual(Store(self.root).list_runs().runs, ())
        for text in ("", "   ", "'open"):
            with self.assertRaises(StoreError):
                mcp.words(text)
        quoted = r'"C:\Program Files\py.exe" train.py'
        self.assertEqual(mcp.words(quoted), (r"C:\Program Files\py.exe", "train.py"))
        with self.assertRaises(StoreError):
            mcp.Server(cli.main, self.root, archive=True, allowed=[self.start])

    @mock.patch.dict("os.environ", PYTHONIOENCODING="utf-16-le")
    def test_the_commands_encoding_does_not_split_its_ids(self):
        result, failed = self.result("run", command=[*self.start, "one", "0"])
        self.assertEqual((result["outcome"], failed), ("passed", False))

    def test_a_long_run_is_reported_while_it_goes_on_and_can_be_stopped(self):
        with mock.patch.object(mcp, "_FIRST_WAIT", 0):
            long = self.result("run", command=[*self.start, "long", "600"])[0]
            short = self.result("run", command=[*self.start, "short", "1"])[0]
        self.assertEqual(long["state"], "running")
        self.assertIn(long["run_id"], self.call("attempts")[0])
        done = self.result("wait", run=short["run_id"])[0]
        self.assertEqual((done["run_id"], done["outcome"]), (short["run_id"], "passed"))
        waited = self.result("wait", run=long["run_id"][:12], seconds=0)[0]
        self.assertEqual(waited["state"], "running")
        stopped = self.result("stop", run=long["run_id"])[0]
        self.assertEqual((stopped["run_id"], stopped["outcome"]), (long["run_id"], "interrupted"))
        for arguments in ({"run": "ffff"}, {"run": long["run_id"], "seconds": 51}):
            self.assertTrue(self.result("wait", **arguments)[1])
        self.assertTrue(Store(self.root).verify_state().ok)

    def served(self, *names, answered):
        """Start a long run, call *names* on it, and leave after *answered* replies."""
        sink = io.BytesIO()

        def replies():
            lines = sink.getvalue().splitlines()
            return [json.loads(json.loads(x)["result"]["content"][0]["text"]) for x in lines]

        def call(name, **arguments):
            params = {"name": name, "arguments": arguments}
            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
            return json.dumps(request).encode()

        def client():
            yield call("run", command=[*self.start, "long", "600"])
            while not replies():
                time.sleep(0.01)
            for name in names:
                yield call(name, run=replies()[0]["run_id"])
            while len(replies()) < answered:
                time.sleep(0.01)

        with mock.patch.object(mcp, "_FIRST_WAIT", 0):
            self.server.serve(client(), sink)
        return replies()

    def test_a_stop_is_not_held_up_by_a_wait(self):
        _, *ended = self.served("wait", "stop", answered=3)
        self.assertEqual([reply.get("outcome") for reply in ended], ["interrupted"] * 2)

    def test_a_run_still_going_is_stopped_when_the_client_leaves(self):
        started, waited = self.served("wait", answered=1)
        self.assertEqual(waited.get("outcome"), "interrupted")
        # Nothing starts once the client has left.
        late = self.result("run", command=[*self.start, "late", "0"])[0]
        self.assertEqual(late["error"]["code"], "invalid_state")
        (listed,) = Store(self.root).list_runs().runs
        self.assertEqual((listed.run.id, listed.run.outcome), (started["run_id"], "interrupted"))

    @unittest.skipUnless(sys.platform == "win32", "only Windows runs these through cmd.exe")
    def test_batch_files_are_refused_because_their_arguments_could_run_commands(self):
        for name in ("train.bat", r".\Train.CMD", "train.bat. "):
            with self.assertRaisesRegex(StoreError, "batch file"):
                mcp.Server(cli.main, self.root, allowed=[[name, "fast"]])
        # A bare name can stand for one, at the start or by the time a client uses it.
        path = os.pathsep.join([str(self.root), os.environ["PATH"]])
        with mock.patch.dict(os.environ, {"PATH": path}):
            self.server = mcp.Server(cli.main, self.root, allowed=[["ocura-tool"]])
            (self.root / "ocura-tool.cmd").write_text("@echo %1")
            refused, failed = self.result("run", command=["ocura-tool", "&echo", "ran"])
            self.assertEqual((refused["error"]["code"], failed), ("invalid_input", True))
            with self.assertRaisesRegex(StoreError, "batch file"):
                mcp.Server(cli.main, self.root, allowed=[["ocura-tool"]])


if __name__ == "__main__":
    unittest.main()
