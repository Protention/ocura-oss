# SPDX-License-Identifier: Apache-2.0

"""The index chooses which records a listing reads; the records still give the answer."""

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from ocura_oss import branching, index, model, run
from ocura_oss.store import STATE_DIR_NAME, Store

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "ledger-0.8.0" / "state"
READER = """
import sys
from ocura_oss.store import Store
store = Store(sys.argv[1])
for _ in range(40):
    print(*(item.run.id for item in store.list_runs(limit=None, oldest_first=True).runs))
"""
# Stops without warning after changed pages have reached the file, before the commit.
KILLED = """
import os, sys
from ocura_oss import index
from ocura_oss.store import Store
update = index.Index._bring_up_to_date
def stop(self, connection, *rest):
    connection.execute("PRAGMA cache_size = 1")
    update(self, connection, *rest)
    connection.execute("UPDATE points SET outcome = 'failed'")
    connection.execute("CREATE TABLE unfinished AS SELECT zeroblob(500000)")
    os._exit(9)
index.Index._bring_up_to_date = stop
Store(sys.argv[1]).list_runs()
"""


class IndexTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "project"
        shutil.copytree(FIXTURE, self.root / STATE_DIR_NAME)
        self.store = Store(self.root)
        self.file = self.store.state_dir / index.FILE_NAME
        run([sys.executable, "-c", "raise SystemExit(3)"], root=self.root)
        self.points = sorted(self.store.branch_points_dir.glob("*.json"))

    def listings(self, **options):
        """Ask everything the index answers, the way `runs` and `show` ask it."""
        store = Store(self.root, **options)
        first, oldest = store.list_runs(limit=2), store.list_runs(limit=1, oldest_first=True)
        child = store.list_runs(limit=None).runs[1].run
        return [
            first.to_dict(),
            store.list_runs(limit=2, after=first.next_after).to_dict(),
            store.list_runs(outcome=model.Outcome.FAILED).to_dict(),
            store.list_runs(pathway_id=child.pathway_id, limit=None).to_dict(),
            store.inspect_run(child.id).to_dict(),
            store.list_runs(limit=2, after=oldest.next_after, oldest_first=True).to_dict(),
        ]

    def scanned(self):
        with mock.patch.dict(os.environ, {"OCURA_OSS_INDEX": "off"}):
            return self.listings()

    def sql(self, statement):
        with contextlib.closing(sqlite3.connect(self.file)) as connection, connection:
            return connection.execute(statement).fetchall()

    def test_listings_match_a_scan_and_follow_new_and_changed_records(self):
        expected = self.scanned()
        self.assertFalse(self.file.exists())  # A scan makes none.
        self.assertEqual(self.listings(), expected)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM points"), [(len(self.points),)])
        self.sql("CREATE TABLE kept (x)")

        run([sys.executable, "-c", "print('new')"], root=self.root)
        # A record that needs a later version has no place in the order and is counted.
        envelope = json.loads(self.points[0].read_text("utf-8"))
        checksum = model.checksum_for(5, "branch_point", envelope["payload"])
        later = {**envelope, "schema_version": 5, "checksum": checksum}
        self.points[0].write_text(json.dumps(later), "utf-8")
        # A row is read again when its file's size or modification time has changed.
        self.sql(f"UPDATE points SET outcome = 'failed' WHERE name = '{self.points[1].stem}'")
        os.utime(self.points[1], ns=(1, 1))
        expected = self.scanned()
        self.assertEqual(expected[0]["newer_runs"], 1)
        self.assertEqual(self.listings(), expected)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM kept"), [(0,)])  # The same index.

    def test_a_page_opens_only_the_records_it_returns(self):
        expected = self.listings()[0]
        # Reads every record of a kind, or one that is new to the index.
        with mock.patch.object(Store, "_load_listed", side_effect=AssertionError("read")):
            self.assertEqual(Store(self.root).list_runs(limit=2).to_dict(), expected)

    def test_processes_share_an_index_while_runs_are_added_and_it_is_dropped(self):
        command = [sys.executable, "-c", READER, str(self.root)]
        with ThreadPoolExecutor(4) as pool:
            readers = [
                pool.submit(subprocess.run, command, capture_output=True, text=True, timeout=120)
                for _ in range(4)
            ]
            while not all(reader.done() for reader in readers):
                run([sys.executable, "-c", "print('new')"], root=self.root)
                for _ in range(40):
                    self.store._index().discard()
                    time.sleep(0.002)
        settled = Store(self.root, archive=True).list_runs(limit=None, oldest_first=True)
        everything = [item.run.id for item in settled.runs]
        for reader in readers:
            self.assertEqual((reader.result().returncode, reader.result().stderr), (0, ""))
            pages = [line.split() for line in reader.result().stdout.splitlines()]
            sizes = [len(page) for page in pages]
            self.assertEqual((len(pages), sizes), (40, sorted(sizes)))
            self.assertGreaterEqual(sizes[0], len(self.points))
            for page in pages:  # In finish order, with none skipped.
                self.assertEqual(page, everything[: len(page)])
        self.assertEqual(self.listings(), self.scanned())
        self.assertEqual(self.sql("PRAGMA integrity_check"), [("ok",)])

    def test_a_process_killed_while_writing_leaves_a_usable_index(self):
        expected = self.listings()
        self.sql("CREATE TABLE kept (x)")
        killed = subprocess.run([sys.executable, "-c", KILLED, str(self.root)], check=False)
        self.assertEqual(killed.returncode, 9)
        journal = self.file.with_name(f"{self.file.name}-journal")
        self.assertGreater(journal.stat().st_size, 0)
        self.assertTrue(self.store.verify_state().ok)  # Neither file is evidence.
        self.assertEqual(self.listings(), expected)
        self.assertFalse(journal.exists())
        tables = self.sql("SELECT name FROM sqlite_master WHERE name IN ('kept', 'unfinished')")
        self.assertEqual(tables, [("kept",)])  # Rolled back, not built again.

    def test_a_row_that_disagrees_with_its_record_drops_the_index(self):
        expected = self.listings()
        self.sql("CREATE TABLE kept (x)")
        self.sql("UPDATE points SET outcome = 'failed'")
        self.assertEqual(self.listings(), expected)
        failed = [(len(expected[2]["runs"]),)]
        self.assertEqual(self.sql("SELECT COUNT(*) FROM points WHERE outcome = 'failed'"), failed)
        self.assertEqual(self.sql("SELECT name FROM sqlite_master WHERE name = 'kept'"), [])

    def test_explicit_comparison_checks_indexed_points_and_scans_on_disagreement(self):
        a, b, other = (item.run.id for item in self.store.list_runs(limit=3).runs)
        expected = branching.compare_runs(Store(self.root, archive=True), a, b)
        # Only the two selected point records are needed on a warm index.
        with mock.patch.object(self.store, "_iter_typed", side_effect=AssertionError("scan")):
            self.assertEqual(branching.compare_runs(self.store, a, b), expected)
        # The same number of hits, but one row points to another run.
        self.sql(
            f"UPDATE points SET run_id = CASE run_id WHEN '{a}' THEN '{other}' "
            f"WHEN '{other}' THEN '{a}' ELSE run_id END"
        )
        self.assertEqual(branching.compare_runs(self.store, a, b), expected)
        self.assertFalse(self.file.exists())

    def test_an_index_that_cannot_be_used_means_a_scan(self):
        expected = self.scanned()
        self.assertEqual(self.listings(archive=True), expected)
        self.assertFalse(self.file.exists())  # Archive mode writes nothing.
        with mock.patch.dict(sys.modules, {"sqlite3": None}):
            self.assertEqual(self.listings(), expected)
        self.file.write_bytes(b"not a database " * 100)
        self.assertEqual(self.listings(), expected)
        rows = [(len(self.points),)]
        self.assertEqual(self.sql("SELECT COUNT(*) FROM points"), rows)  # Built again.

        busy = contextlib.closing(sqlite3.connect(self.file))
        with busy as other, mock.patch.object(index, "_BUSY_SECONDS", 0.01):
            other.execute("BEGIN IMMEDIATE")
            self.assertEqual(self.listings(), expected)
        self.sql("DELETE FROM points")
        self.sql(f"PRAGMA user_version = {index.LAYOUT + 1}")
        self.assertEqual(self.listings(), expected)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM points"), [(0,)])  # A later version's.

    def test_observed_filters_read_the_index_and_check_the_records(self):
        # Keep the existing 0.8 runs and explicitly move the fixture copy to
        # schema 4 before starting mapped runs alongside them.
        self.store.upgrade_records()
        (self.root / "t.py").write_text("import sys\nsys.exit('--lr' not in sys.argv)\n")
        mapping = '["t.py"]\nlr = "arg:--lr"\nseed = "arg:--seed"\n'
        (self.root / "ocura-oss.toml").write_text(mapping)
        made = [
            run(
                [sys.executable, "t.py", *(["--lr", lr] if lr else [])],
                root=self.root,
                observe=True,
            ).record
            for lr in ("1e-4", "3e-4", "1e-3", "1", None)
        ]
        self.store.annotate(made[-1].id, add=["unseen"])
        self.store.annotate(made[0].id, add=["seen"])
        other = next(
            item.id for item in self.store.list_pathways() if item.id != made[0].pathway_id
        )
        # A run that needs a later version is left out.
        path = self.store.runs_dir / f"{made[3].id}.json"
        envelope = json.loads(path.read_text("utf-8"))
        checksum = model.checksum_for(5, "run", envelope["payload"])
        path.write_text(json.dumps({**envelope, "schema_version": 5, "checksum": checksum}))
        # Filters, other options, and how many runs pass and were not observed.
        asks = [
            (["lr=1e-4..3e-4"], {}, (2, 1)),
            (["lr=1e-3~1%"], {}, (1, 1)),
            (["lr=1.."], {}, (0, 1)),
            (["lr=1e-4..3e-4", "seed=1"], {}, (0, 3)),  # They would pass, were seed observed.
            (["lr=5"], {"outcome": model.Outcome.FAILED}, (0, 1)),
            (["lr=5"], {"outcome": model.Outcome.PASSED}, (0, 0)),
            (["lr=5"], {"pathway_id": other}, (0, 0)),
            (["lr=5"], {"tag": "unseen"}, (0, 1)),
            (["lr=5"], {"tag": "seen"}, (0, 0)),
        ]

        def pages():
            store = Store(self.root)
            return [store.list_runs(observed=ask, **given).to_dict() for ask, given, _ in asks]

        with mock.patch.dict(os.environ, {"OCURA_OSS_INDEX": "off"}):
            expected = pages()
        counts = [(len(page["runs"]), page["unobserved"]) for page in expected]
        self.assertEqual(counts, [count for *_, count in asks])
        self.assertEqual(expected[0]["unmapped"], len(self.points))
        self.assertEqual(expected[-1]["unmapped"], 0)  # Only the tagged run qualifies.
        self.assertEqual(pages(), expected)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM runs WHERE observed LIKE '%lr%'"), [(4,)])
        self.sql("DROP TABLE runs")
        self.sql("PRAGMA user_version = 1")  # As 0.9 left it.
        self.assertEqual(pages(), expected)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM runs WHERE observed LIKE '%lr%'"), [(4,)])
        self.sql("""UPDATE runs SET observed = '{"lr": "5"}'""")
        # The index chooses runs whose records say otherwise, so they are scanned instead.
        with mock.patch.object(index.Index, "discard"):
            self.assertEqual(Store(self.root).list_runs(observed=["lr=5"]).runs, ())
        self.assertEqual(Store(self.root).list_runs(observed=["lr=5"]).runs, ())
        self.assertEqual(pages(), expected)


if __name__ == "__main__":
    unittest.main()
