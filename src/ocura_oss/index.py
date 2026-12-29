# SPDX-License-Identifier: Apache-2.0

"""A disposable SQLite index of branch point and run records.

The JSON records are the ledger. The index says where each branch point falls in
finish order, and what each run observed, so a listing opens the records it returns
instead of every record. Each row is keyed to its record file's size and modification
time, and a file that is new or changed is read again. When the index cannot be used,
callers scan the records.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sqlite3

FILE_NAME = "index.sqlite"
LAYOUT = 2
_BUSY_SECONDS = 2.0
# Each table's facts follow a record's name, size, and modification time.
_TABLES = {
    "points": "created_at TEXT, pathway_id TEXT, outcome TEXT, run_id TEXT",
    "runs": "pathway_id TEXT, outcome TEXT, observed TEXT",
}

# created_at, pathway_id, outcome, run_id for a branch point, and pathway_id, outcome,
# and its observed values as JSON for a run.
Facts = tuple[str, ...]
Reader = Callable[[Path], Facts | None]


class Unavailable(Exception):
    """The index cannot answer now; scan the records instead."""


class Index:
    """The index of the branch point and run directories.

    Each reader returns a record file's facts, or None for a record this version
    cannot read; such a record is tried again on every use.
    """

    def __init__(self, path: Path, points: tuple[Path, Reader], runs: tuple[Path, Reader]) -> None:
        self.path = path
        self._sources = {"points": points, "runs": runs}

    def page(
        self,
        *,
        low: tuple[str, str] | None,
        high: tuple[str, str] | None,
        pathway_id: str | None,
        outcome: str | None,
        limit: int | None,
        run_ids: frozenset[str] | None,
        oldest_first: bool,
        include_finalized: bool,
    ) -> tuple[list[str], int, set[str]]:
        """Return branch point IDs in finish order, and how many records have no place in it.

        They lie between *low* and *high*. *run_ids* keeps the branch points of those runs.
        For missing-observation counts, also return finalized run IDs across all pages.
        """
        where: list[str] = ["created_at IS NOT NULL"]
        values: list[str] = []
        for column, value in (("pathway_id", pathway_id), ("outcome", outcome)):
            if value is not None:
                where.append(f"{column} = ?")
                values.append(value)
        for side, place in ((">", low), ("<", high)):
            if place is not None:
                where.append(f"(created_at {side} ? OR (created_at = ? AND name {side} ?))")
                values += [place[0], *place]
        chosen, way = " AND ".join(where), "ASC" if oldest_first else "DESC"
        order = f"ORDER BY created_at {way}, name {way} LIMIT ?"
        query = f"SELECT name, run_id FROM points WHERE {chosen} {order}"
        with self._synced("points") as connection:
            # A list of runs is matched here, so SQL cannot cut the page short.
            bound = -1 if limit is None or run_ids is not None else limit
            found = connection.execute(query, [*values, bound])
            names = [name for name, run in found if run_ids is None or run in run_ids][:limit]
            (unplaced,) = connection.execute(
                "SELECT COUNT(*) FROM points WHERE created_at IS NULL"
            ).fetchone()
            finalized: set[str] = set()
            if include_finalized:
                placed = connection.execute("SELECT run_id FROM points WHERE run_id IS NOT NULL")
                finalized = {run_id for (run_id,) in placed}
        return names, unplaced, finalized

    def of_runs(self, run_ids: tuple[str, ...]) -> list[str]:
        """Find all terminal point IDs for the selected runs in a single sync."""
        marks = ", ".join("?" for _ in run_ids)
        with self._synced("points") as connection:
            query = f"SELECT name FROM points WHERE run_id IN ({marks})"
            return [name for (name,) in connection.execute(query, run_ids)]

    def runs(self) -> list[Facts]:
        """Return each readable run's ID, pathway, outcome, and observed values as JSON."""
        with self._synced("runs") as connection:
            query = "SELECT name, pathway_id, outcome, observed FROM runs"
            return connection.execute(query + " WHERE outcome IS NOT NULL").fetchall()

    def discard(self) -> None:
        """Remove the index file; the next use builds a new one."""
        with contextlib.suppress(OSError):
            self.path.unlink()

    @contextlib.contextmanager
    def _synced(self, table: str) -> Iterator[sqlite3.Connection]:
        """Open the index with a row in *table* for every record file as it is now."""
        try:
            with os.scandir(self._sources[table][0]) as entries:
                listed = {
                    entry.name[:-5]: (entry.stat().st_size, entry.stat().st_mtime_ns)
                    for entry in entries
                    if entry.name.endswith(".json")
                }
        except OSError as exc:
            raise Unavailable from exc
        if not listed:
            raise Unavailable  # Nothing to order yet, so no file either.
        try:
            import sqlite3
        except ImportError as exc:  # Some Python builds leave it out.
            raise Unavailable from exc
        database: Path | str = self.path
        if os.name == "posix":
            # SQLite normally creates a group/world-readable file. Create it
            # privately first and open without creation if it vanishes meanwhile.
            # Never open and close an existing SQLite descriptor behind SQLite's
            # back, since that can drop locks held by another connection.
            try:
                with contextlib.suppress(FileExistsError):
                    os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
                if table == "runs" and self.path.stat().st_mode & 0o077:
                    # Scan the records instead of adding observations to a
                    # shared cache. Its owner decides whether to change its mode.
                    raise Unavailable
            except OSError as exc:
                raise Unavailable from exc
            database = self.path.as_uri() + "?mode=rw"
        try:
            connection = sqlite3.connect(
                database, timeout=_BUSY_SECONDS, isolation_level=None, uri=os.name == "posix"
            )
            with contextlib.closing(connection):
                connection.execute("BEGIN IMMEDIATE")
                self._bring_up_to_date(connection, table, listed)
                connection.execute("COMMIT")
                yield connection
        except sqlite3.OperationalError as exc:  # Busy, read-only, or it cannot be opened.
            raise Unavailable from exc
        except sqlite3.DatabaseError as exc:  # Not a database, or a damaged one.
            self.discard()
            raise Unavailable from exc

    def _bring_up_to_date(
        self, connection: sqlite3.Connection, table: str, listed: dict[str, tuple[int, int]]
    ) -> None:
        (layout,) = connection.execute("PRAGMA user_version").fetchone()
        if layout > LAYOUT:
            raise Unavailable  # A later version's index: left for that version.
        if layout < LAYOUT:
            for name, columns in _TABLES.items():
                connection.execute(f"DROP TABLE IF EXISTS {name}")
                connection.execute(
                    f"CREATE TABLE {name} (name TEXT PRIMARY KEY, size INTEGER,"
                    f" mtime INTEGER, {columns}) WITHOUT ROWID"
                )
            connection.execute("CREATE INDEX finish ON points (created_at, name)")
            connection.execute(f"PRAGMA user_version = {LAYOUT}")
        # A record that could not be read has no facts, and is read again next time.
        first = _TABLES[table].split()[0]
        known = {
            name: (size, mtime) if placed else None
            for name, size, mtime, placed in connection.execute(
                f"SELECT name, size, mtime, {first} IS NOT NULL FROM {table}"
            )
        }
        directory, read = self._sources[table]
        width = _TABLES[table].count(",") + 1
        gone = [(name,) for name in known.keys() - listed.keys()]
        rows = [
            (name, *status, *(read(directory / f"{name}.json") or (None,) * width))
            for name, status in listed.items()
            if known.get(name) != status
        ]
        marks = ", ".join("?" * (width + 3))
        connection.executemany(f"DELETE FROM {table} WHERE name = ?", gone)
        connection.executemany(f"INSERT OR REPLACE INTO {table} VALUES ({marks})", rows)
