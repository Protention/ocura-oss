# SPDX-License-Identifier: Apache-2.0

"""State-root resolution, record layout, atomic writes, reads, and listings."""

from __future__ import annotations

import contextlib
import datetime
import errno
import hashlib
import heapq
import json
import os
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Literal, TypeVar

from ocura_oss import index, locking, logstorage, model
from ocura_oss.errors import StoreError as StoreError
from ocura_oss.errors import classify_os_error

STATE_DIR_NAME = ".ocura-oss"

_ENVELOPE_KEYS = {"schema_version", "kind", "payload", "checksum"}
_HASH_CHUNK = 1024 * 1024
_BUSY_RETRIES = 200
_BUSY_DELAY = 0.01
_REPLACE_RETRIES = 25
_SHOWN_MATCHES = 5

_T = TypeVar("_T")

UPGRADE_ENV = "OCURA_OSS_UPGRADE"
# Each setting and its accepted values; the first is the default.
SETTINGS = {"upgrade": ("off", "overwrite"), "compress": ("off", "on"), "index": ("on", "off")}


def check_setting(key: str, value: str) -> None:
    """Raise StoreError unless *value* is one this version accepts for *key*."""
    if key not in SETTINGS or value not in SETTINGS[key]:
        known = "; ".join(f"{name}={'|'.join(values)}" for name, values in SETTINGS.items())
        raise StoreError(
            f"unknown setting {key}={value}; choose from {known}", code="invalid_input"
        )


class NewerRecord(StoreError):
    """A record is intact, but reading it needs a newer version of the package."""

    def __init__(self, message: str, *, needs: tuple[str, ...], payload: dict, checksum: str):
        super().__init__(message, code="newer_record")
        self.needs = needs
        self.payload = payload
        self.checksum = checksum


@dataclass(frozen=True)
class StateVerification:
    """Result of verifying every record and log under a state directory.

    ``running_attempts`` names attempts another live process is still
    recording; they are not problems. ``abandoned_attempts`` names attempts
    whose recording process stopped first; each also appears in ``problems``
    until :meth:`Store.recover` closes it.

    When the state is intact, ``manifest`` holds one ``KIND ID CHECKSUM`` line
    for every verified record, sorted, and ``digest`` is the SHA-256 of those
    lines joined and terminated by newlines. Both are empty otherwise.
    """

    pathways: int
    run_records: int
    branch_points: int
    logs_checked: int
    problems: tuple[tuple[str, str], ...]
    running_attempts: tuple[str, ...] = ()
    # Intact records this version cannot interpret, each with what it needs.
    newer: tuple[tuple[str, str], ...] = ()
    abandoned_attempts: tuple[str, ...] = ()
    manifest: tuple[str, ...] = ()
    digest: str | None = None

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass(frozen=True)
class RecoveredAttempt:
    """One unfinished attempt closed by :meth:`Store.recover`."""

    run_id: str
    branch_point_id: str
    pathway_id: str
    action: model.RecoveryAction


@dataclass(frozen=True)
class LogStorageChange:
    """The result of considering one finalized stream for a storage change."""

    run_id: str
    stream: str
    action: str
    original_bytes: int
    stored_bytes: int
    path: str


@dataclass(frozen=True)
class LogInfo:
    """Verified content identity and readable metadata, without log contents."""

    run_id: str
    stream: str
    outcome: str
    started_at: str
    encoding: str
    original_bytes: int
    stored_bytes: int
    sha256: str
    fingerprint: str
    path: str


@dataclass(frozen=True)
class ListedRun:
    """One finalized run and the terminal branch point a branch can start from."""

    branch_point_id: str
    run: model.RunSummary
    tags: tuple[str, ...] = field(default=(), repr=False)
    command: tuple[str, ...] = field(default=(), repr=False)

    def to_dict(self, *, include_command: bool = False) -> dict:
        listed = {**self.run.to_dict(), "branch_point_id": self.branch_point_id}
        listed["tags"] = list(self.tags)
        if include_command:
            listed["command"] = list(self.command)
        return listed


@dataclass(frozen=True)
class RunPage:
    """Finalized runs ordered by terminal timestamp and ID; logs are not verified.

    ``unfinished_attempts`` counts runs not finished when the page was read.
    Oldest first, they can finish behind its cursor, so a walk is complete only if
    every page reported none. ``newer_runs`` counts runs left out because they
    need a newer version of the package to read. Of runs which no known value
    ruled out, ``unmapped`` counts those lacking a requested mapping, and
    ``unobserved`` those with all mappings but at least one value missing.
    These two counts cover the full query. ``mixed_sources`` and ``mixed_types``
    name filtered keys whose mapping or recorded type varies on this page.
    """

    runs: tuple[ListedRun, ...]
    next_after: str | None
    unfinished_attempts: int
    newer_runs: int = 0
    unobserved: int = 0
    unmapped: int = 0
    mixed_sources: tuple[str, ...] = ()
    mixed_types: tuple[str, ...] = ()

    def to_dict(self, *, include_command: bool = False) -> dict:
        page: dict[str, object] = {
            "runs": [item.to_dict(include_command=include_command) for item in self.runs],
            "next_after": self.next_after,
            "unfinished_attempts": self.unfinished_attempts,
            "newer_runs": self.newer_runs,
            "unobserved": self.unobserved,
            "unmapped": self.unmapped,
            "verification": {"scope": "records", "logs_checked": 0},
        }
        if self.mixed_sources:
            page["mixed_sources"] = list(self.mixed_sources)
        if self.mixed_types:
            page["mixed_types"] = list(self.mixed_types)
        return page


@dataclass(frozen=True)
class RunInspection:
    """One validated run, its pathway and branch point, and the branches made from it.

    ``note`` is the run's editable note and tags, or None when it has neither.
    """

    record: model.RunRecord
    pathway: model.Pathway
    branch_point: model.BranchPoint | None
    children: tuple[model.Pathway, ...]
    note: model.Note | None = None

    def to_dict(self, *, include_command: bool = False) -> dict:
        payload = model.run_to_payload(self.record)
        if not include_command:
            payload.pop("command")
            payload.pop("masked_arguments")
        point = self.branch_point
        return {
            "run": payload,
            "pathway": model.pathway_to_payload(self.pathway),
            "branch_point": None if point is None else model.branch_point_to_payload(point),
            "children": [model.pathway_to_payload(child) for child in self.children],
            "note": None if self.note is None else model.note_to_payload(self.note),
            "verification": {"scope": "record_and_lineage", "logs_checked": 0},
        }


def resolve_root(root: os.PathLike[str] | str | None = None) -> Path:
    """Resolve the project root without changing the process working directory."""
    base = Path(root).expanduser() if root else Path.cwd()
    return base.resolve()


class _StaleIndex(Exception):
    """The index chose a run whose record says otherwise."""


def _observed_filter(item: str | model.ObservedFilter) -> model.ObservedFilter:
    if isinstance(item, model.ObservedFilter):
        return item
    if not isinstance(item, str):
        raise StoreError(
            "an observed filter must be text or an ObservedFilter", code="invalid_input"
        )
    try:
        return model.ObservedFilter.parse(item)
    except model.ValidationError as exc:
        raise StoreError(str(exc), code="invalid_input") from exc


def _observed(record: model.RunRecord) -> dict[str, str | None]:
    return {key: item.value for key, item in (record.observed or {}).items()}


def _passes(item: model.ObservedFilter, values: dict[str, str | None]) -> bool | None:
    """Whether *values* pass, or None when the filtered value was not observed."""
    if item.key not in values:
        return False
    value = values[item.key]
    return None if value is None else item.matches(value)


class Store:
    """Read and verify Ocura OSS state under one project root.

    The documented loading, listing, initialization, verification, and
    recovery methods form the provisional low-level API. Record writing
    remains internal to the package workflows.
    """

    def __init__(
        self, root: os.PathLike[str] | str | None = None, *, archive: bool = False
    ) -> None:
        self.root = resolve_root(root)
        self.archive = archive
        self._unlocked_reads = False
        self.state_dir = self.root / STATE_DIR_NAME
        self.pathways_dir = self.state_dir / "pathways"
        self.runs_dir = self.state_dir / "runs"
        self.branch_points_dir = self.state_dir / "branch-points"
        self.attempts_dir = self.state_dir / "attempts"
        self.logs_dir = self.state_dir / "logs"
        self.notes_dir = self.state_dir / "notes"
        self.ledger_path = self.state_dir / "ledger.json"
        self.settings_path = self.state_dir / "settings.json"

    def exists(self) -> bool:
        """Return whether the state directory exists."""
        return self.state_dir.exists()

    def require(self) -> None:
        """Require an initialized ledger under this project root."""
        self._check_archive()
        if self.ledger_path.is_file():
            return
        old_record = self.state_dir / "den.json"
        if old_record.is_file():
            # Releases before 0.8 named the ledger record den.json.
            self._read_envelope(old_record, "ledger")
        missing = f"no Ocura OSS state found under {self.root}"
        if self.state_dir.exists():
            raise StoreError(
                f"{missing}: {STATE_DIR_NAME}/ exists but has no ledger record",
                code="invalid_state",
            )
        for parent in self.root.parents:
            # os.path.isfile reports an unreadable ancestor as absent on every Python.
            if os.path.isfile(parent / STATE_DIR_NAME / "ledger.json"):
                raise StoreError(
                    f"{missing}; there is state under {parent}: use that as the root,"
                    " or run `ocura-oss init` to create new state here",
                    code="state_not_found",
                )
        raise StoreError(
            f"{missing}; run `ocura-oss init` there to create it", code="state_not_found"
        )

    def settings(self) -> dict[str, str]:
        """Return the settings stored for this project; empty when none were set."""
        stored = self._stored_settings()
        return {key: stored[key] for key in SETTINGS if stored.get(key) in SETTINGS[key]}

    def _stored_settings(self) -> dict:
        try:
            stored = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StoreError(f"unreadable settings file: {self.settings_path}") from exc
        if not isinstance(stored, dict):
            raise StoreError(f"settings file must hold an object: {self.settings_path}")
        return stored

    def setting(self, key: str) -> str:
        """Return a setting: the project's value, else the environment's, else the default."""
        chosen = self.settings().get(key)
        if chosen is None:
            chosen = os.environ.get(f"OCURA_OSS_{key.upper()}")
        return chosen if chosen in SETTINGS[key] else SETTINGS[key][0]

    def set_setting(self, key: str, value: str) -> None:
        """Store one project setting."""
        self._require_writable()
        check_setting(key, value)
        # Values this version does not know are a later version's: they are kept.
        text = json.dumps({**self._stored_settings(), key: value}, indent=2) + "\n"
        _atomic_write_bytes(self.settings_path, text.encode("utf-8"))

    def older_format(self) -> int | None:
        """Return the ledger record's format when this version would write a newer one.

        An upgrade rewrites the ledger record last, so this stays set until every
        record has been converted.
        """
        version = self._read_stored(self.ledger_path, "ledger")[0]
        return version if version < model.SCHEMA_VERSION else None

    def upgrade_if_enabled(self) -> tuple[int, int] | None:
        """Upgrade an older ledger in place when its ``upgrade`` setting is ``overwrite``."""
        if self.archive or self.setting("upgrade") != "overwrite" or self.older_format() is None:
            return None
        return self.upgrade_records()

    def upgrade_records(self) -> tuple[int, int]:
        """Rewrite records of an older format in the current one; logs are not touched.

        Each record is replaced atomically and the conversion is deterministic, so
        a stopped or concurrent upgrade leaves every record readable and a later
        one finishes the work. Returns ``(converted, busy)``: a busy record could
        not be replaced now, or belongs to a run an earlier version is still
        recording and will write in its own format. Either holds the ledger
        record back, so the next upgrade picks up what is left.
        """
        self._require_writable()
        directories = (
            (self.pathways_dir, "pathway"),
            (self.runs_dir, "run"),
            (self.branch_points_dir, "branch_point"),
            (self.notes_dir, "note"),
        )

        def convert(*chosen: tuple[Path, str]) -> tuple[int, int]:
            converted = busy = 0
            for path, kind in chosen or [
                (path, kind)
                for directory, kind in directories
                for path in sorted(directory.glob("*.json"))
            ]:
                try:
                    version, payload, _checksum = self._read_stored(path, kind)
                except StoreError as exc:
                    # Damaged or newer records stay as they are, for verify to report.
                    busy += exc.code in ("permission_denied", "io_error")
                    continue
                if version >= model.SCHEMA_VERSION:
                    continue
                try:
                    working = model.working_payload(version, kind, payload)
                    self._write_record(path, kind, working, schema=model.SCHEMA_VERSION)
                    converted += 1
                except OSError:
                    busy += 1
            return converted, busy

        converted, busy = convert()
        busy += self._older_recorders()
        if not busy:
            converted += convert((self.ledger_path, "ledger"))[0]
            # A `branch` or a short run may have written the older format during
            # the pass above; from here on new records are written in this one.
            converted += convert()[0]
        return converted, busy

    def _older_recorders(self) -> int:
        """Count runs still being recorded by a version that writes an older format."""
        count = 0
        for lock in self.attempts_dir.glob("*.lock"):
            if locking.is_held(lock):
                try:
                    version = self._read_stored(lock.with_suffix(".json"), "attempt")[0]
                except StoreError:
                    version = 0  # Not written yet, or unreadable: assume an older writer.
                count += version < model.SCHEMA_VERSION
        return count

    def _check_archive(self) -> None:
        count = sum(1 for _ in self.attempts_dir.glob("*.json")) if self.archive else 0
        if count:
            raise StoreError(
                f"archive has {count} unfinished attempt(s); list them without archive mode"
                " and recover them on a writable copy"
            )

    def _require_writable(self) -> None:
        if self.archive:
            raise StoreError("archive mode does not permit ledger changes")

    def resolve_id(self, value: str, kind: Literal["pathway", "run", "branch_point"]) -> str:
        """Return the full identifier that *value* names.

        A full identifier is returned as given, whether or not its record
        exists. Anything shorter must be at least four of an identifier's
        leading hexadecimal characters, with or without the kind word, and
        must match exactly one stored record of that kind.
        """
        if model.is_valid_id(value, kind):
            return value
        stem = model.id_stem(value, kind)
        if stem is None:
            raise StoreError(
                f"malformed {_label(kind)} identifier: {value!r}; give the full id or at least"
                f" {model.ID_PREFIX_MIN} of its leading hexadecimal characters",
                code="invalid_input",
            )
        matches = sorted(
            path.stem
            for path in self._kind_dir(kind).glob(f"{stem}*.json")
            if model.is_valid_id(path.stem, kind)
        )
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise StoreError(
                f"no {_label(kind)} identifier starts with {stem}", code="record_not_found"
            )
        shown = ", ".join(matches[:_SHOWN_MATCHES])
        if len(matches) > _SHOWN_MATCHES:
            shown += f", and {len(matches) - _SHOWN_MATCHES} more"
        raise StoreError(
            f"{_label(kind)} identifier prefix {stem} is ambiguous; it matches"
            f" {len(matches)} records: {shown}",
            code="ambiguous_id",
        )

    def load_ledger(self) -> model.Ledger:
        """Load and validate the ledger record."""
        payload = self._read_envelope(self.ledger_path, "ledger")
        try:
            return model.ledger_from_payload(payload)
        except model.ValidationError as exc:
            raise StoreError(
                f"invalid ledger record ledger.json: {exc}", code="integrity_error"
            ) from exc

    def load_pathway(self, pathway_id: str) -> model.Pathway:
        """Load a pathway and validate its ledger and lineage references."""
        return self._load_pathway(pathway_id, frozenset(), {})

    # Each loader below takes the records already validated during the same
    # operation. A child pathway reaches its parent both directly and through
    # its source branch point, so without them every generation doubles the work.

    def _load_pathway(
        self, pathway_id: str, seen_ids: frozenset[str], validated: dict[str, object]
    ) -> model.Pathway:
        known = validated.get(pathway_id)
        if isinstance(known, model.Pathway):
            return known
        pathway = self._load_structural("pathway", pathway_id, model.pathway_from_payload)
        if pathway_id in seen_ids:
            raise StoreError("cyclic lineage reference in state records", code="integrity_error")
        seen = seen_ids | {pathway_id}
        ledger = self.load_ledger()
        if pathway.ledger_id != ledger.id:
            raise StoreError(
                f"pathway {pathway_id} references an unknown ledger", code="integrity_error"
            )
        if (pathway.parent_pathway_id is None) != (pathway.source_branch_point_id is None):
            raise StoreError(
                f"pathway {pathway_id} must set parent pathway and source branch point together",
                code="integrity_error",
            )
        if pathway.parent_pathway_id is not None:
            self._load_pathway(pathway.parent_pathway_id, seen, validated)
        if pathway.source_branch_point_id is not None:
            source = self._load_branch_point(pathway.source_branch_point_id, seen, validated)
            if (
                pathway.parent_pathway_id is not None
                and source.pathway_id != pathway.parent_pathway_id
            ):
                raise StoreError(
                    f"pathway {pathway_id} source branch point is not on its parent pathway",
                    code="integrity_error",
                )
        validated[pathway_id] = pathway
        return pathway

    def load_run(self, run_id: str) -> model.RunRecord:
        """Load a run and validate its pathway reference."""
        return self._load_run(run_id, frozenset(), {})

    def _load_run(
        self, run_id: str, seen_ids: frozenset[str], validated: dict[str, object]
    ) -> model.RunRecord:
        known = validated.get(run_id)
        if isinstance(known, model.RunRecord):
            return known
        record = self._load_structural("run", run_id, model.run_from_payload)
        if run_id in seen_ids:
            raise StoreError("cyclic lineage reference in state records", code="integrity_error")
        self._load_pathway(record.pathway_id, seen_ids | {run_id}, validated)
        validated[run_id] = record
        return record

    def load_branch_point(self, branch_point_id: str) -> model.BranchPoint:
        """Load a branch point and validate its run, pathway, and outcome."""
        return self._load_branch_point(branch_point_id, frozenset(), {})

    def _load_branch_point(
        self, branch_point_id: str, seen_ids: frozenset[str], validated: dict[str, object]
    ) -> model.BranchPoint:
        known = validated.get(branch_point_id)
        if isinstance(known, model.BranchPoint):
            return known
        branch_point = self._load_structural(
            "branch_point", branch_point_id, model.branch_point_from_payload
        )
        if branch_point_id in seen_ids:
            raise StoreError("cyclic lineage reference in state records", code="integrity_error")
        seen = seen_ids | {branch_point_id}
        try:
            record = self._load_run(branch_point.run_id, seen, validated)
        except NewerRecord:
            # The branch point still places its run on a pathway, so what follows
            # from a run this version cannot read keeps a lineage that can be checked.
            self._load_pathway(branch_point.pathway_id, seen, validated)
            validated[branch_point_id] = branch_point
            return branch_point
        if record.pathway_id != branch_point.pathway_id:
            raise StoreError(
                f"branch point {branch_point_id} and its run disagree on the pathway",
                code="integrity_error",
            )
        if record.outcome is not branch_point.outcome:
            raise StoreError(
                f"branch point {branch_point_id} outcome disagrees with its run",
                code="integrity_error",
            )
        validated[branch_point_id] = branch_point
        return branch_point

    def _save_ledger(self, ledger: model.Ledger) -> None:
        self._write_record(self.ledger_path, "ledger", model.ledger_to_payload(ledger))

    def _save_pathway(self, pathway: model.Pathway) -> None:
        path = self._record_path(self.pathways_dir, pathway.id, "pathway")
        self._write_record(path, "pathway", model.pathway_to_payload(pathway))

    def _save_run(self, record: model.RunRecord) -> None:
        path = self._record_path(self.runs_dir, record.id, "run")
        self._write_record(path, "run", model.run_to_payload(record))

    def _save_branch_point(self, branch_point: model.BranchPoint) -> None:
        path = self._record_path(self.branch_points_dir, branch_point.id, "branch_point")
        self._write_record(path, "branch_point", model.branch_point_to_payload(branch_point))

    def _attempt_path(self, attempt_id: str) -> Path:
        return self._record_path(self.attempts_dir, attempt_id, "run")

    def _attempt_lock(self, attempt_id: str) -> Path:
        return self._attempt_path(attempt_id).with_suffix(".lock")

    @contextlib.contextmanager
    def _recording(self, attempt: model.Attempt) -> Iterator[int]:
        """Journal an attempt for as long as this process is recording it.

        The lock is taken before the record is written and outlives it, so a
        reader that finds the record unlocked knows its recorder is gone.
        """
        self._require_writable()
        self.attempts_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with locking.hold(self._attempt_lock(attempt.id)) as lock:
            self._write_record(
                self._attempt_path(attempt.id), "attempt", model.attempt_to_payload(attempt)
            )
            yield lock

    def _remove_attempt(self, attempt_id: str) -> None:
        self._require_writable()
        _remove_file(self._attempt_path(attempt_id))

    def list_attempts(self) -> list[tuple[model.Attempt, model.AttemptState]]:
        """Return unfinished attempts with their state, in start order.

        An attempt is ``running`` while a live process is recording it and
        ``abandoned`` once that process has stopped without finalizing it.
        Finalized attempts are runs and are not listed.
        """
        # Reading the ledger first rejects state this version cannot read, even
        # when no attempt record is present to reveal it.
        self.load_ledger()
        problems: list[tuple[str, str]] = []
        attempts = self._scan_attempts(problems)
        if problems:
            record, problem = problems[0]
            raise StoreError(f"{record}: {problem}")
        attempts.sort(key=lambda item: (item[0].started_at, item[0].id))
        return attempts

    def recover(
        self, *, now: Callable[[], datetime.datetime] | None = None
    ) -> tuple[RecoveredAttempt, ...]:
        """Close every unfinished attempt whose recording process has stopped.

        An attempt with no recorded outcome becomes an ``abandoned`` run with
        a terminal branch point; whatever output it had captured is measured and
        retained. Its outcome, finish time, and duration are not known and are
        not invented. An attempt whose run was already written only has its
        missing branch point completed or its leftover journal entry cleared.
        Attempts another live process is still recording are left alone.

        Recover only after the command itself has stopped: a command that
        outlived its recorder can keep writing to logs measured here.
        """
        self._require_writable()
        self.require()
        self.load_ledger()
        clock = now or model.utc_now
        recovered: list[RecoveredAttempt] = []
        if not self.attempts_dir.is_dir():
            return ()
        for path in sorted(self.attempts_dir.glob("*.json")):
            with locking.try_hold(path.with_suffix(".lock")) as held:
                if not held or not path.exists():
                    continue
                attempt = self._load_listed(path, "attempt", model.attempt_from_payload)
                recovered.append(self._close_attempt(attempt, clock))
        for lock in sorted(self.attempts_dir.glob("*.lock")):
            if not lock.with_suffix(".json").exists():
                # Holding a lock file removes it on release; one still held
                # belongs to a run that has not written its record yet.
                with locking.try_hold(lock):
                    pass
        return tuple(recovered)

    def _close_attempt(
        self, attempt: model.Attempt, clock: Callable[[], datetime.datetime]
    ) -> RecoveredAttempt:
        run_path = self._record_path(self.runs_dir, attempt.id, "run")
        branch_point_path = self._record_path(
            self.branch_points_dir, attempt.branch_point_id, "branch_point"
        )
        if run_path.is_file():
            record = self.load_run(attempt.id)
            action = (
                model.RecoveryAction.CLEARED
                if branch_point_path.is_file()
                else model.RecoveryAction.COMPLETED
            )
            created_at = record.finished_at or model.format_timestamp(clock())
        else:
            record = self._abandoned_run(attempt)
            self._save_run(record)
            action = model.RecoveryAction.ABANDONED
            created_at = model.format_timestamp(clock())
        if not branch_point_path.is_file():
            self._save_branch_point(
                model.BranchPoint(
                    id=attempt.branch_point_id,
                    pathway_id=record.pathway_id,
                    run_id=record.id,
                    created_at=created_at,
                    kind=model.TERMINAL_KIND,
                    outcome=record.outcome,
                    branchable=True,
                )
            )
        self._remove_attempt(attempt.id)
        return RecoveredAttempt(
            run_id=record.id,
            branch_point_id=attempt.branch_point_id,
            pathway_id=record.pathway_id,
            action=action,
        )

    def _abandoned_run(self, attempt: model.Attempt) -> model.RunRecord:
        measured: list[tuple[int, str]] = []
        for relative in (attempt.stdout_log, attempt.stderr_log):
            if relative is None:
                continue
            path = self._evidence_path(attempt.id, relative)
            try:
                # A recorder stopped before opening a log captured nothing.
                open(path, "ab", opener=logstorage.private_opener).close()
                measured.append(size_and_sha256(path))
            except OSError as exc:
                raise StoreError(f"attempt {attempt.id} log is unreadable: {relative}") from exc
        captured = len(measured) == 2
        return model.RunRecord(
            id=attempt.id,
            pathway_id=attempt.pathway_id,
            started_at=attempt.started_at,
            finished_at=None,
            duration_seconds=None,
            outcome=model.Outcome.ABANDONED,
            return_code=None,
            launch_error_category=None,
            declared_parameters=attempt.declared_parameters,
            command=attempt.command,
            stdout_log=attempt.stdout_log,
            stderr_log=attempt.stderr_log,
            stdout_bytes=measured[0][0] if captured else None,
            stderr_bytes=measured[1][0] if captured else None,
            stdout_sha256=measured[0][1] if captured else None,
            stderr_sha256=measured[1][1] if captured else None,
            output_capture=attempt.output_capture,
            masked_arguments=attempt.masked_arguments,
            context=attempt.context,
            observed=attempt.observed,
        )

    def list_pathways(self) -> list[model.Pathway]:
        """Return validated pathways in creation order."""
        records = self._list_typed(self.pathways_dir, "pathway", model.pathway_from_payload)
        records.sort(key=lambda item: (item.created_at, item.id))
        return records

    def list_run_records(self) -> list[model.RunRecord]:
        """Return validated runs in start order."""
        records = self._list_typed(self.runs_dir, "run", model.run_from_payload)
        records.sort(key=lambda item: (item.started_at, item.id))
        return records

    def list_runs(
        self,
        *,
        pathway_id: str | None = None,
        outcome: model.Outcome | None = None,
        after: str | None = None,
        limit: int | None = 100,
        tag: str | None = None,
        observed: Iterable[str | model.ObservedFilter] = (),
        oldest_first: bool = False,
    ) -> RunPage:
        """Page finalized runs, newest first, by terminal branch point timestamp and ID.

        Each returned run's records and lineage are checked; log contents are not.
        Every branch point record's envelope and fields are checked too, unless
        the ledger has an index: then those outside the page are read only when
        their files are new or changed. *after* is a page's ``next_after`` branch
        point, and continues from there. With *oldest_first* it gives the runs that
        finished since; one still unfinished when a page is read can finish behind
        its cursor. ``limit=None`` returns every match. *tag* keeps
        the runs whose note carries that tag, and *observed* those whose observed
        values pass every filter, such as ``"lr=1e-5..3e-4"``.
        """
        filters = tuple(map(_observed_filter, observed))
        page = (pathway_id, outcome, after, limit, tag, filters, oldest_first)
        try:
            return self._list_runs(*page, scan=False)
        except _StaleIndex:
            return self._list_runs(*page, scan=True)

    def _list_runs(
        self,
        pathway_id: str | None,
        outcome: model.Outcome | None,
        after: str | None,
        limit: int | None,
        tag: str | None,
        filters: tuple[model.ObservedFilter, ...],
        oldest_first: bool,
        *,
        scan: bool,
    ) -> RunPage:
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000
        ):
            raise StoreError("run page limit must be between 1 and 1000", code="invalid_input")
        if outcome is not None and not isinstance(outcome, model.Outcome):
            raise StoreError("outcome must be an Outcome value", code="invalid_input")
        self.require()
        self.load_ledger()
        if pathway_id is not None:
            self.load_pathway(pathway_id)
        low = high = None  # The page lies between these places in finish order.
        if after is not None:
            high = _finish_order(
                self._load_structural("branch_point", after, model.branch_point_from_payload)
            )
        if oldest_first:
            # Read before the scan. A run this page could miss either has an attempt
            # now or is stamped at or after now, which only later pages list. Newest
            # first, no later page would, so a page keeps every run it finds.
            low, high = high, (model.format_timestamp(model.utc_now()), "")
        unfinished = sum(1 for _ in self.attempts_dir.glob("*.json"))
        tagged = None
        if tag is not None:
            notes = self._iter_typed(self.notes_dir, "note", model.note_from_payload)
            tagged = frozenset(note.run_id for note in notes if tag in note.tags)
        unobserved: set[str] = set()
        unmapped: set[str] = set()
        if filters:
            tagged, unobserved, unmapped = self._observed_runs(
                filters, pathway_id, outcome, tagged, scan
            )

        def wanted(point: model.BranchPoint) -> bool:
            place = _finish_order(point)
            return (
                (pathway_id is None or point.pathway_id == pathway_id)
                and (outcome is None or point.outcome is outcome)
                and (tagged is None or point.run_id in tagged)
                and (low is None or place > low)
                and (high is None or place < high)
            )

        ahead = None if limit is None else limit + 1
        # Missing readings are totals across all pages, including only runs with
        # a terminal point. A newly published run record can still lack its point.
        count_missing = bool(unobserved or unmapped)
        chosen = self._indexed_page(
            wanted, pathway_id, outcome, low, high, ahead, tagged, oldest_first, count_missing
        )
        if chosen is None:
            newer_files: list[Path] = []
            finalized: set[str] = set()

            def candidates() -> Iterator[model.BranchPoint]:
                for point in self._iter_typed(
                    self.branch_points_dir,
                    "branch_point",
                    model.branch_point_from_payload,
                    newer_files,
                ):
                    if count_missing:
                        finalized.add(point.run_id)
                    if wanted(point):
                        yield point

            if ahead is None:
                ordered = sorted(candidates(), key=_finish_order, reverse=not oldest_first)
            else:
                pick = heapq.nsmallest if oldest_first else heapq.nlargest
                ordered = pick(ahead, candidates(), key=_finish_order)
            chosen = ordered, len(newer_files), finalized
        selected, unplaced, finalized = chosen
        shown = selected[:limit]
        more = len(selected) > len(shown)
        validated: dict[str, object] = {}
        runs = []
        keys = {item.key for item in filters}
        first: dict[str, model.Observed] = {}
        mixed_sources: set[str] = set()
        mixed_types: set[str] = set()
        # A branch point that needs a newer version cannot be placed in the order,
        # so the first page counts it.
        newer = 0 if after else unplaced
        for point in shown:
            try:
                self._load_branch_point(point.id, frozenset(), validated)
                record = self._load_run(point.run_id, frozenset(), validated)
            except NewerRecord:
                newer += 1  # verify names each record and what it needs.
                continue
            if not scan and {_passes(item, _observed(record)) for item in filters} - {True}:
                found = self._index()
                if found is not None:
                    found.discard()  # It disagrees with the record, so scan instead.
                raise _StaleIndex
            # Use only checked matches on this page. The index holds just the values.
            if keys and record.observed:
                for key in keys:
                    reading = record.observed[key]
                    previous = first.setdefault(key, reading)
                    if reading.source != previous.source:
                        mixed_sources.add(key)
                    if reading.type != previous.type:
                        mixed_types.add(key)
            note = self._shown_note(record.id)
            summary = model.run_summary_from_run(record)
            tags = () if note is None else note.tags
            runs.append(ListedRun(point.id, summary, tags, record.command))
        return RunPage(
            runs=tuple(runs),
            next_after=shown[-1].id if more else None,
            unfinished_attempts=unfinished,
            newer_runs=newer,
            unobserved=len(unobserved & finalized),
            unmapped=len(unmapped & finalized),
            mixed_sources=tuple(sorted(mixed_sources)),
            mixed_types=tuple(sorted(mixed_types)),
        )

    def _observed_runs(
        self,
        filters: tuple[model.ObservedFilter, ...],
        pathway_id: str | None,
        outcome: model.Outcome | None,
        among: frozenset[str] | None,
        scan: bool,
    ) -> tuple[frozenset[str], set[str], set[str]]:
        """Select matches and distinguish a missing reading from an absent mapping."""
        rows = None
        found = None if scan else self._index()
        if found is not None:
            with contextlib.suppress(index.Unavailable):
                rows = [
                    (run_id, pathway, result, json.loads(values))
                    for run_id, pathway, result, values in found.runs()
                ]
        if rows is None:
            records = self._iter_typed(self.runs_dir, "run", model.run_from_payload)
            rows = [
                (item.id, item.pathway_id, item.outcome.value, _observed(item)) for item in records
            ]
        passed: set[str] = set()
        unobserved: set[str] = set()
        unmapped: set[str] = set()
        keys = {item.key for item in filters}
        for run_id, pathway, result, values in rows:
            if (
                pathway_id not in (None, pathway)
                or (outcome is not None and outcome.value != result)
                or (among is not None and run_id not in among)
            ):
                continue
            states = {_passes(item, values) for item in filters if item.key in values}
            if False in states:
                continue  # A known mismatch rules out the run regardless of missing values.
            if not keys.issubset(values):
                unmapped.add(run_id)
            elif None in states:
                unobserved.add(run_id)
            else:
                passed.add(run_id)
        return frozenset(passed), unobserved, unmapped

    def inspect_run(self, run_id: str) -> RunInspection:
        """Load one run with its lineage, terminal branch point, and child pathways.

        Scans pathway records to find the relationships, and branch point records
        unless the ledger has an index; reads no logs. The branch point is ``None``
        while the run is unfinished.
        """
        self.require()
        validated: dict[str, object] = {}
        record = self._load_run(run_id, frozenset(), validated)
        found = next(self._terminal_points(run_id), None)
        branch_point = None
        children: tuple[model.Pathway, ...] = ()
        if found is not None:
            branch_point = self._load_branch_point(found.id, frozenset(), validated)
            children = tuple(
                item for item in self.list_pathways() if item.source_branch_point_id == found.id
            )
        return RunInspection(
            record=record,
            pathway=self._load_pathway(record.pathway_id, frozenset(), validated),
            branch_point=branch_point,
            children=children,
            note=self._shown_note(run_id),
        )

    def load_note(self, run_id: str) -> model.Note | None:
        """Return a run's note and tags, or None when it has neither."""
        path = self._record_path(self.notes_dir, run_id, "run")
        if not path.is_file():
            return None
        return self._load_listed(path, "note", model.note_from_payload)

    def _shown_note(self, run_id: str) -> model.Note | None:
        # A note a later version wrote is left out here; `verify` names it.
        with contextlib.suppress(NewerRecord):
            return self.load_note(run_id)
        return None

    def annotate(
        self,
        run_id: str,
        *,
        text: str | None = None,
        add: Iterable[str] = (),
        remove: Iterable[str] = (),
    ) -> model.Note:
        """Change a finished run's note: replace its text, add tags, or remove tags.

        The note is the one record meant to be edited. It is rewritten in place,
        keeps no earlier text, and is removed once it holds no text and no tags.
        The run's own record is never touched.
        """
        self._require_writable()
        self.load_run(run_id)
        try:
            added = {model.check_tag(tag) for tag in add}
        except model.ValidationError as exc:
            raise StoreError(str(exc), code="invalid_input") from exc
        if text is not None and not isinstance(text, str):
            raise StoreError("note text must be a string", code="invalid_input")
        path = self._record_path(self.notes_dir, run_id, "run")
        self.notes_dir.mkdir(mode=0o700, exist_ok=True)
        # Two changes at once are applied one after the other, so neither is lost.
        with locking.hold(path.with_suffix(".lock")):
            current = self.load_note(run_id)
            note = model.Note(
                run_id=run_id,
                updated_at=model.format_timestamp(model.utc_now()),
                text=(current.text if current else "") if text is None else text,
                tags=tuple(sorted((set(current.tags if current else ()) | added) - set(remove))),
            )
            if note.text or note.tags:
                self._write_record(path, "note", model.note_to_payload(note))
            else:
                _remove_file(path)
        return note

    def _index(self) -> index.Index | None:
        """Return the branch point index, unless this store must not keep one."""
        if self.archive or self.setting("index") == "off":
            return None
        return index.Index(
            self.state_dir / index.FILE_NAME,
            (self.branch_points_dir, self._point_facts),
            (self.runs_dir, self._run_facts),
        )

    def _point_facts(self, path: Path) -> index.Facts | None:
        try:
            point = self._load_listed(path, "branch_point", model.branch_point_from_payload)
        except NewerRecord:
            return None
        return point.created_at, point.pathway_id, point.outcome.value, point.run_id

    def _run_facts(self, path: Path) -> index.Facts | None:
        try:
            record = self._load_listed(path, "run", model.run_from_payload)
        except NewerRecord:
            return None
        return record.pathway_id, record.outcome.value, json.dumps(_observed(record))

    def _indexed_page(
        self,
        wanted: Callable[[model.BranchPoint], bool],
        pathway_id: str | None,
        outcome: model.Outcome | None,
        low: tuple[str, str] | None,
        high: tuple[str, str] | None,
        limit: int | None,
        run_ids: frozenset[str] | None,
        oldest_first: bool,
        count_missing: bool,
    ) -> tuple[list[model.BranchPoint], int, set[str]] | None:
        """Choose a page's branch points through the index; None means scan the records."""
        found = self._index()
        if found is None:
            return None
        try:
            names, unplaced, finalized = found.page(
                low=low,
                high=high,
                pathway_id=pathway_id,
                outcome=None if outcome is None else outcome.value,
                limit=limit,
                run_ids=run_ids,
                oldest_first=oldest_first,
                include_finalized=count_missing,
            )
            points = [self._indexed_point(name) for name in names]
        except (index.Unavailable, NewerRecord):
            return None
        # The index only chooses which records to read. A record that does not say
        # what the index holds for it means the index is wrong, so it is dropped.
        ordered = sorted(points, key=_finish_order, reverse=not oldest_first)
        if not all(map(wanted, points)) or points != ordered:
            found.discard()
            return None
        return points, unplaced, finalized

    def _indexed_point(self, branch_point_id: str) -> model.BranchPoint:
        return self._load_structural(
            "branch_point", branch_point_id, model.branch_point_from_payload
        )

    def _terminal_points(self, *run_ids: str) -> Iterator[model.BranchPoint]:
        """Find the terminal points of specific runs, checking every indexed hit."""
        wanted = set(run_ids)
        found = self._index()
        # A first comparison already has two IDs. It can scan once without
        # building a database. Reuse one when runs or show has prepared it.
        if found is not None and (len(wanted) == 1 or found.path.is_file()):
            try:
                names = found.of_runs(run_ids)
                # A missing point or duplicate may be genuine. Check the files
                # directly in either case before reporting incomplete evidence.
                if len(names) == len(wanted):
                    selected = [self._indexed_point(name) for name in names]
                    if {point.run_id for point in selected} == wanted:
                        yield from selected
                        return
                    found.discard()
            except (index.Unavailable, NewerRecord):
                pass
        points = self._iter_typed(
            self.branch_points_dir, "branch_point", model.branch_point_from_payload
        )
        yield from (point for point in points if point.run_id in wanted)

    def list_branch_points(self) -> list[model.BranchPoint]:
        """Return validated branch points in reverse creation order."""
        records = self._list_typed(
            self.branch_points_dir, "branch_point", model.branch_point_from_payload
        )
        records.sort(key=lambda item: (item.created_at, item.id), reverse=True)
        return records

    def has_terminal_evidence(self, pathway_id: str) -> bool:
        """Return whether a run on the pathway has a matching terminal point."""
        return pathway_id in self._finalized_pathways()

    def _finalized_pathways(self) -> set[str]:
        """Check run and point membership once for all pathways, without reading logs."""
        runs = {run.id: (run.pathway_id, run.outcome) for run in self.list_run_records()}
        return {
            point.pathway_id
            for point in self.list_branch_points()
            if runs.get(point.run_id) == (point.pathway_id, point.outcome)
        }

    def verify_run_evidence(self, record: model.RunRecord) -> None:
        """Verify one run's recorded logs.

        Each log must stay directly inside ``.ocura-oss/logs/``, exist on disk,
        and match the recorded byte count and SHA-256 digest. Raises
        StoreError on the first failing log. A run recorded without output
        capture has no logs to verify.
        """
        for relative, recorded_size, recorded_digest in _recorded_logs(record):
            self._verify_log(record.id, relative, recorded_size, recorded_digest)

    def resolve_log_path(
        self, record: model.RunRecord, stream: Literal["stdout", "stderr"]
    ) -> Path:
        """Resolve the physical raw or gzip file after containment checks.

        Call :meth:`verify_run_evidence` first when the log's recorded size and
        digest must also be checked. Use :meth:`read_verified_log` to consume
        original bytes whose size and digest are checked as part of the same
        read. A returned ``.gz`` path contains encoded bytes.
        Raises StoreError for a run recorded without output capture.
        """
        relative = _recorded_log(record, stream)[0]
        with self._log_guard(record.id, relative) as path:
            return logstorage.physical_path(path)

    def log_files(self, record: model.RunRecord) -> dict[str, str]:
        """Return each captured log's current file, relative to the project root.

        A log stored as gzip is the recorded path plus ``.gz``. Only the paths and
        the files' presence are checked: nothing is read, verified, or locked.
        Unsafe or unreadable paths raise StoreError.
        """
        files: dict[str, str] = {}
        for stream, (relative, _size, _digest) in zip(
            ("stdout", "stderr"), _recorded_logs(record), strict=False
        ):
            with _log_failures(record.id, relative):
                path = self._evidence_path(record.id, relative)
                files[stream] = _stored_path(relative, logstorage.physical_path(path), path)
        return files

    def read_verified_log(
        self,
        run_id: str,
        *,
        stream: Literal["stdout", "stderr"] = "stdout",
    ) -> bytes:
        """Read one complete log and verify the exact bytes returned.

        Loads the stored run and validates its lineage, then checks the selected
        log's containment, byte count, and SHA-256 digest. Missing, unreadable, or
        inconsistent evidence raises StoreError. The other log and the rest of
        the ledger are not verified. The complete log is held in memory; decoding
        and interpretation are left to the caller. A run recorded without
        output capture has no log to read and raises StoreError.
        """
        record = self.load_run(run_id)
        relative, size, digest = _recorded_log(record, stream)
        with self._log_guard(run_id, relative) as path:
            _physical, data = logstorage.read_verified(path, size, digest, collect=True)
        assert data is not None
        return data

    @contextlib.contextmanager
    def open_verified_log(
        self,
        run_id: str,
        *,
        stream: Literal["stdout", "stderr"] = "stdout",
        offset: int = 0,
        length: int | None = None,
    ) -> Iterator[BinaryIO]:
        """Open an exact verified snapshot with bounded RAM for large logs.

        The complete selected stream is checked before yielding. Only the requested
        original-byte window is retained; file positions are relative to that
        window. Large windows use OS temporary storage, removed on close. The
        snapshot stays valid if backing storage changes.
        """
        record = self.load_run(run_id)
        relative, size, digest = _recorded_log(record, stream)
        with self._log_guard(run_id, relative) as path:
            snapshot = logstorage.verified_snapshot(
                path, size, digest, offset=offset, length=length
            )
        with snapshot:
            yield snapshot

    def _verify_log(
        self, run_id: str, relative: str, recorded_size: int, recorded_digest: str
    ) -> Path:
        with self._log_guard(run_id, relative) as path:
            physical, _data = logstorage.read_verified(path, recorded_size, recorded_digest)
        return physical

    @contextlib.contextmanager
    def _log_guard(self, run_id: str, relative: str, *, change: bool = False) -> Iterator[Path]:
        """Serialize cooperating readers and storage changes of one logical log."""
        with _log_failures(run_id, relative):
            path = self._evidence_path(run_id, relative)
            if self.archive:
                self._check_archive()
                yield path
            else:
                with contextlib.ExitStack() as stack:
                    if change or not self._unlocked_reads:
                        try:
                            lock_dir = self.state_dir / "log-locks"
                            lock_dir.mkdir(mode=0o700, exist_ok=True)
                            if lock_dir.resolve().parent != self.state_dir.resolve():
                                raise StoreError("log lock directory escapes the state directory")
                            lock = locking.hold(lock_dir / f"{path.name}.lock", wait_limit=None)
                            stack.enter_context(lock)
                        except OSError as exc:
                            denied = exc.errno == errno.EROFS or isinstance(
                                exc, (PermissionError, locking.LockUnavailable)
                            )
                            if change or not denied:
                                raise
                            # No usable lock here: read as 0.6 did; bytes are still verified.
                            self._unlocked_reads = True
                    yield path

    def log_info(
        self,
        run_id: str,
        *,
        stream: Literal["stdout", "stderr"] = "stdout",
    ) -> LogInfo:
        """Verify a stream and describe its physical storage and original identity."""
        record = self.load_run(run_id)
        relative, size, digest = _recorded_log(record, stream)
        with self._log_guard(run_id, relative) as path:
            physical, _data = logstorage.read_verified(path, size, digest)
            return LogInfo(
                run_id=run_id,
                stream=stream,
                outcome=record.outcome.value,
                started_at=record.started_at,
                encoding="raw" if physical == path else "gzip",
                original_bytes=size,
                stored_bytes=physical.stat().st_size,
                sha256=digest,
                fingerprint=f"{stream}/{run_id[4:12]}/sha256:{digest[:12]}",
                path=_stored_path(relative, physical, path),
            )

    def compress_logs(
        self,
        *,
        run_id: str | None = None,
        min_bytes: int = logstorage.DEFAULT_MIN_BYTES,
        dry_run: bool = False,
    ) -> tuple[LogStorageChange, ...]:
        """Losslessly compact finalized logs without rewriting evidence records.

        Streams below *min_bytes*, or saving less than ten percent, stay raw.
        Unfinished attempts are skipped. A dry run measures exact compression
        without publishing or removing log files.
        """
        _validate_compression_min_bytes(min_bytes)
        return self._change_log_storage(run_id, restore=False, min_bytes=min_bytes, dry_run=dry_run)

    def decompress_logs(
        self, *, run_id: str | None = None, dry_run: bool = False
    ) -> tuple[LogStorageChange, ...]:
        """Restore raw logs for ordinary tools and readers without gzip support."""
        return self._change_log_storage(run_id, restore=True, min_bytes=0, dry_run=dry_run)

    def _change_log_storage(
        self, run_id: str | None, *, restore: bool, min_bytes: int, dry_run: bool
    ) -> tuple[LogStorageChange, ...]:
        self._require_writable()
        self.require()
        self.load_ledger()
        records = [self.load_run(run_id)] if run_id is not None else self.list_run_records()
        # A run removes its attempt after writing its branch point. Checking in that
        # order keeps a run finishing during this scan from looking incomplete.
        finished = [record for record in records if not self._attempt_path(record.id).exists()]
        terminal_runs = {point.run_id for point in self.list_branch_points()}
        changes: list[LogStorageChange] = []
        for listed in finished:
            record = self.load_run(listed.id)
            if record.id not in terminal_runs:
                raise StoreError(f"run {record.id} has no terminal branch point")
            changes.extend(
                self._change_run_storage(
                    record, restore=restore, min_bytes=min_bytes, dry_run=dry_run
                )
            )
        return tuple(changes)

    def _change_run_storage(
        self,
        record: model.RunRecord,
        *,
        restore: bool = False,
        min_bytes: int = logstorage.DEFAULT_MIN_BYTES,
        dry_run: bool = False,
        eligible_only: bool = False,
    ) -> tuple[LogStorageChange, ...]:
        self._require_writable()
        changes: list[LogStorageChange] = []
        if record.output_capture is model.OutputCapture.NONE:
            return ()
        for stream in ("stdout", "stderr"):
            relative, size, digest = _recorded_log(record, stream)
            if eligible_only and size < min_bytes:
                continue
            with self._log_guard(record.id, relative, change=True) as path:
                if restore:
                    result = logstorage.restore(path, size, digest, dry_run=dry_run)
                else:
                    result = logstorage.compress(
                        path, size, digest, min_bytes=min_bytes, dry_run=dry_run
                    )
                changes.append(
                    LogStorageChange(
                        run_id=record.id,
                        stream=stream,
                        action=result.action,
                        original_bytes=result.original_bytes,
                        stored_bytes=result.stored_bytes,
                        path=_stored_path(relative, result.path, path),
                    )
                )
        return tuple(changes)

    def verify_state(self, *, against: Iterable[str] | None = None) -> StateVerification:
        """Verify every state record and every log referenced by a valid run.

        Also reports files under ``.ocura-oss/logs/`` that no record references,
        runs without exactly one terminal branch point, and abandoned attempts.
        Returns a report whose ``problems`` list is empty when the state is
        fully intact; ``logs_checked`` counts the individual logs that actually
        passed verification. A missing or unreadable ledger raises StoreError,
        because nothing can be verified without it.

        Other processes may record runs under the same root while this runs.
        An attempt a live process is still recording is reported in
        ``running_attempts`` and is not a problem; its logs are not checked
        until it is finalized.

        *against* is a manifest retained from an earlier verification. Each of
        its entries must still be present unchanged; records added since are
        allowed. Kept somewhere this state's writers cannot reach, it detects
        records that were later rewritten together with their checksums.
        """
        self._check_archive()
        retained = _parse_manifest(against)
        ledger = self.load_ledger()
        problems: list[tuple[str, str]] = []
        manifest = [
            _manifest_line("ledger", ledger.id, self._read_stored(self.ledger_path, "ledger")[2])
        ]
        newer: list[tuple[str, NewerRecord]] = []
        # Understood records whose lineage runs through a newer one.
        beyond: list[tuple[str, str]] = []
        # Shared by every lineage check below, so each record is validated once.
        validated: dict[str, object] = {}
        # A run writes its attempt before its logs and its run before its
        # branch point, and removes the attempt last. Reading in that same order
        # never mistakes a run in progress for damage.
        log_entries = sorted(self.logs_dir.iterdir()) if self.logs_dir.is_dir() else []
        # Streams a later version named beside stdout and stderr, by run ID.
        others: dict[str, list[tuple[str, int | None, str | None]]] = {}

        def read_attempt(payload: dict) -> model.Attempt:
            attempt = model.attempt_from_payload(payload)
            others[attempt.id] = model.other_streams(payload)
            return attempt

        def read_run(payload: dict) -> model.RunRecord:
            record = model.run_from_payload(payload)
            others[record.id] = model.other_streams(payload)
            return record

        attempts = self._scan_attempts(problems, newer, read_attempt)
        pathways = self._scan_records(
            self.pathways_dir, "pathway", model.pathway_from_payload, problems, manifest, newer
        )
        records = self._scan_records(self.runs_dir, "run", read_run, problems, manifest, newer)
        branch_points = self._scan_records(
            self.branch_points_dir,
            "branch_point",
            model.branch_point_from_payload,
            problems,
            manifest,
            newer,
        )
        for pathway in pathways:
            try:
                self._load_pathway(pathway.id, frozenset(), validated)
            except NewerRecord as exc:
                beyond.append((f"{pathway.id}.json", f"refers to a newer record: {exc}"))
            except StoreError as exc:
                problems.append((f"{pathway.id}.json", str(exc)))
        logs_checked = 0
        referenced_logs: set[Path] = set()
        running: list[str] = []
        abandoned: list[str] = []
        for attempt, state in attempts:
            label = f"attempts/{attempt.id}.json"
            if state is model.AttemptState.RUNNING:
                running.append(attempt.id)
            else:
                abandoned.append(attempt.id)
                problems.append(
                    (label, "attempt was not finalized; run `ocura-oss recover` to close it")
                )
            later = [log for log, _size, _digest in others.get(attempt.id, [])]
            for relative in (attempt.stdout_log, attempt.stderr_log, *later):
                if relative is None:
                    continue
                try:
                    referenced_logs.add(self._evidence_path(attempt.id, relative))
                except StoreError as exc:
                    problems.append((label, str(exc)))
        for record in records:
            try:
                self._load_run(record.id, frozenset(), validated)
            except NewerRecord as exc:
                beyond.append((f"{record.id}.json", f"refers to a newer record: {exc}"))
            except StoreError as exc:
                problems.append((f"{record.id}.json", str(exc)))
            for relative, size_field, digest_field in [
                *_recorded_logs(record),
                *others.get(record.id, []),
            ]:
                try:
                    referenced_logs.add(self._evidence_path(record.id, relative))
                    if size_field is None or digest_field is None:
                        continue  # A later stream that records no digest is only named.
                    self._verify_log(record.id, relative, size_field, digest_field)
                    logs_checked += 1
                except StoreError as exc:
                    # A log in a later version's encoding is left for that version.
                    unread = beyond if exc.code == "newer_record" else problems
                    unread.append((f"{record.id}.json", str(exc)))
        # A newer record's logs belong to it even though their contents go unchecked.
        covered = {attempt.id for attempt, _state in attempts}
        for name, found in newer:
            covered.add(str(found.payload.get("run_id")))
            for relative in model.stream_logs(found.payload):
                with contextlib.suppress(StoreError):
                    referenced_logs.add(self._evidence_path(name, relative))
        self._report_orphaned_logs(log_entries, referenced_logs, problems)
        for branch_point in branch_points:
            try:
                self._load_branch_point(branch_point.id, frozenset(), validated)
            except NewerRecord as exc:
                beyond.append((f"{branch_point.id}.json", f"refers to a newer record: {exc}"))
            except StoreError as exc:
                problems.append((f"{branch_point.id}.json", str(exc)))
        self._report_missing_branch_points(records, branch_points, covered, problems)
        # Notes are editable, so they are checked for damage and left out of the manifest.
        later_notes: list[tuple[str, NewerRecord]] = []
        recorded = {record.id for record in records} | {name[:-5] for name, _exc in newer}
        for note in self._scan_records(
            self.notes_dir, "note", model.note_from_payload, problems, None, later_notes, "notes/"
        ):
            if note.run_id not in recorded:
                problems.append((f"notes/{note.run_id}.json", "note names a run with no record"))
        known = [item.id for item in pathways] + [name[:-5] for name, _exc in newer]
        if ledger.default_pathway_id not in known:
            problems.append(("ledger.json", "default pathway record is missing"))
        manifest.sort()
        current = set(manifest)
        for entry in retained:
            if entry not in current:
                kind, record_id, _checksum = entry.split(" ")
                problems.append(
                    (
                        f"{record_id}.json",
                        f"retained {_label(kind)} record is missing or was changed",
                    )
                )
        intact = not problems
        return StateVerification(
            pathways=len(pathways),
            run_records=len(records),
            branch_points=len(branch_points),
            logs_checked=logs_checked,
            problems=tuple(problems),
            running_attempts=tuple(running),
            abandoned_attempts=tuple(abandoned),
            newer=(
                *((name, ", ".join(exc.needs)) for name, exc in (*newer, *later_notes)),
                *beyond,
            ),
            manifest=tuple(manifest) if intact else (),
            digest=manifest_digest(manifest) if intact else None,
        )

    def initialize_state(
        self,
        *,
        name: str,
    ) -> tuple[model.Ledger, model.Pathway]:
        """Create one ledger and one default pathway; fail if state already exists."""
        self._require_writable()
        if self.exists():
            raise StoreError(f"cannot initialize: state directory already exists: {self.state_dir}")
        if not isinstance(name, str) or not name.strip():
            raise StoreError("ledger name must not be blank", code="invalid_input")
        created_at = model.format_timestamp(model.utc_now())
        ledger = model.Ledger(
            id=model.make_id("ledger"),
            name=name,
            created_at=created_at,
            default_pathway_id=model.make_id("pathway"),
        )
        pathway = model.Pathway(
            id=ledger.default_pathway_id,
            ledger_id=ledger.id,
            created_at=created_at,
            parent_pathway_id=None,
            source_branch_point_id=None,
            reason="default pathway",
            parameters={},
        )
        try:
            # Creating the directory is the claim: of two racing initializers,
            # exactly one succeeds.
            # Restrict access at creation. Leave existing ledgers and the
            # project directory's own sharing settings alone.
            self.state_dir.mkdir(mode=0o700, parents=True)
        except FileExistsError:
            raise StoreError(
                f"cannot initialize: state directory already exists: {self.state_dir}"
            ) from None
        # Keep ordinary Git adds from collecting arguments, notes, and logs.
        # Write inside the new ledger before it holds any project data.
        with (self.state_dir / ".gitignore").open("xb") as ignore:
            ignore.write(b"*\n")
        for directory in (
            self.pathways_dir,
            self.runs_dir,
            self.branch_points_dir,
            self.attempts_dir,
            self.logs_dir,
        ):
            directory.mkdir(mode=0o700)
        self._save_ledger(ledger)
        self._save_pathway(pathway)
        return ledger, pathway

    def _kind_dir(self, kind: str) -> Path:
        dirs = {"pathway": self.pathways_dir, "run": self.runs_dir}
        return dirs.get(kind, self.branch_points_dir)

    def _record_path(self, directory: Path, record_id: str, prefix: str) -> Path:
        if not model.is_valid_id(record_id, prefix):
            raise StoreError(f"malformed {prefix} identifier: {record_id!r}", code="invalid_input")
        return directory / f"{record_id}.json"

    def _load_structural(self, kind: str, record_id: str, converter: Callable[[dict], _T]) -> _T:
        path = self._record_path(self._kind_dir(kind), record_id, kind)
        payload = self._read_envelope(path, kind)
        try:
            record = converter(payload)
        except model.ValidationError as exc:
            raise StoreError(
                f"invalid {_label(kind)} record {record_id}.json: {exc}", code="integrity_error"
            ) from exc
        if getattr(record, "id", None) != record_id:
            raise StoreError(
                f"{_label(kind)} record {record_id}.json payload id does not match its filename",
                code="integrity_error",
            )
        return record

    def _read_envelope(self, path: Path, expected_kind: str) -> dict:
        """Read a record of any readable format in the shape the package works with."""
        version, payload, _checksum = self._read_stored(path, expected_kind)
        try:
            return model.working_payload(version, expected_kind, payload)
        except model.ValidationError as exc:
            raise StoreError(
                f"invalid {_label(expected_kind)} record {path.name}: {exc}", code="integrity_error"
            ) from exc

    def _read_stored(self, path: Path, expected_kind: str) -> tuple[int, dict, str]:
        """Check a record's envelope; return its format, stored payload, and checksum."""
        if not path.is_file():
            raise StoreError(
                f"missing {_label(expected_kind)} record: {path}", code="record_not_found"
            )
        retries = 0 if expected_kind == "attempt" else _REPLACE_RETRIES
        try:
            while True:
                try:
                    raw = path.read_bytes()
                    break
                except PermissionError:
                    # Windows briefly denies reading a record an upgrade is replacing.
                    if not retries:
                        raise
                    retries -= 1
                    time.sleep(_BUSY_DELAY)
            data = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            code = classify_os_error(exc) if isinstance(exc, OSError) else "integrity_error"
            raise StoreError(
                f"malformed {_label(expected_kind)} record {path.name}: unreadable", code=code
            ) from exc
        later = _later_schema(data, raw, f"{_label(expected_kind)} record {path.name}")
        if not isinstance(data, dict) or set(data) != _ENVELOPE_KEYS:
            if later:
                raise later  # A later schema may change the envelope too.
            raise StoreError(
                f"malformed {_label(expected_kind)} record {path.name}: unexpected envelope",
                code="integrity_error",
            )
        schema_version = data["schema_version"]
        if isinstance(schema_version, bool) or not isinstance(schema_version, int):
            raise StoreError(
                f"malformed {_label(expected_kind)} record {path.name}: bad schema version",
                code="integrity_error",
            )
        if schema_version < model.OLDEST_READABLE_SCHEMA:
            writers = {1: ("0.4 and earlier", "0.5"), 2: ("0.5 to 0.7", "0.8")}
            hint = ""
            if schema_version in writers:
                written, below = writers[schema_version]
                hint = (
                    f"; Ocura OSS {written} wrote this state, and this version cannot"
                    f' read or convert it. Keep using "ocura-oss<{below}" for it, or move'
                    f" {STATE_DIR_NAME} aside and run `ocura-oss init`"
                )
            raise StoreError(
                f"unsupported schema version {schema_version} in {_label(expected_kind)} record"
                f" {path.name}{hint}",
                code="unsupported_schema",
            )
        if data["kind"] != expected_kind:
            raise StoreError(
                f"kind mismatch in {_label(expected_kind)} record {path.name}: {data['kind']!r}",
                code="integrity_error",
            )
        checksum = data["checksum"]
        if (
            not isinstance(checksum, dict)
            or set(checksum) != {"algorithm", "value"}
            or checksum["algorithm"] != model.CHECKSUM_ALGORITHM
        ):
            if later:
                raise later
            raise StoreError(
                f"malformed checksum in {_label(expected_kind)} record {path.name}",
                code="integrity_error",
            )
        expected = model.checksum_for(schema_version, data["kind"], data["payload"])["value"]
        if checksum["value"] != expected:
            raise StoreError(
                f"checksum mismatch in {_label(expected_kind)} record {path.name}",
                code="integrity_error",
            )
        if not isinstance(data["payload"], dict):
            if later:
                raise later
            raise StoreError(
                f"malformed {_label(expected_kind)} record {path.name}: payload must be an object",
                code="integrity_error",
            )
        needs = model.unmet_requirements(schema_version, data["payload"])
        if needs:
            # Its checksum holds, so it is intact: only its meaning is out of reach.
            raise NewerRecord(
                f"{_label(expected_kind)} record {path.name} needs a newer ocura-oss"
                f" ({', '.join(needs)})",
                needs=needs,
                payload=data["payload"],
                checksum=checksum["value"],
            )
        return schema_version, data["payload"], checksum["value"]

    def _ledger_schema(self) -> int:
        """Return the schema this ledger's records are written in.

        A ledger an earlier version wrote keeps that version's schema until it is
        upgraded, so that version can still read everything recorded into it.
        """
        try:
            stored = self._read_stored(self.ledger_path, "ledger")[0]
        except StoreError as exc:
            if exc.code != "record_not_found":
                raise  # Unreadable just now: a guess could write what 0.8 cannot read.
            return model.SCHEMA_VERSION  # No ledger yet: a new one starts current.
        return min(stored, model.SCHEMA_VERSION)

    def _write_record(
        self, path: Path, kind: str, payload: dict, *, schema: int | None = None
    ) -> None:
        self._require_writable()
        schema = self._ledger_schema() if schema is None else schema
        if schema >= 4:
            payload = model.stored_payload(kind, payload)
        envelope = {
            "schema_version": schema,
            "kind": kind,
            "payload": payload,
            "checksum": model.checksum_for(schema, kind, payload),
        }
        text = json.dumps(envelope, ensure_ascii=False, indent=2) + "\n"
        _atomic_write_bytes(path, text.encode("utf-8"))

    def _list_typed(self, directory: Path, kind: str, converter: Callable[[dict], _T]) -> list[_T]:
        # Without this, state from before 0.8 would list as empty directories.
        self.require()
        return list(self._iter_typed(directory, kind, converter))

    def _iter_typed(
        self,
        directory: Path,
        kind: str,
        converter: Callable[[dict], _T],
        newer: list[Path] | None = None,
    ) -> Iterator[_T]:
        for path in directory.glob("*.json"):
            try:
                yield self._load_listed(path, kind, converter)
            except NewerRecord:
                if newer is not None:
                    newer.append(path)

    def _load_listed(
        self,
        path: Path,
        kind: str,
        converter: Callable[[dict], _T],
        manifest: list[str] | None = None,
    ) -> _T:
        try:
            version, stored, checksum = self._read_stored(path, kind)
            payload = model.working_payload(version, kind, stored)
        except NewerRecord:
            raise
        except model.ValidationError as exc:
            raise StoreError(
                f"invalid {_label(kind)} record {path.name}: {exc}", code="integrity_error"
            ) from exc
        except StoreError as exc:
            raise StoreError(
                f"invalid {_label(kind)} record {path.name}: {exc}",
                code=exc.code,
                execution=exc.execution,
                ids=exc.ids,
                recovery=exc.recovery,
            ) from exc
        try:
            record = converter(payload)
        except model.ValidationError as exc:
            raise StoreError(
                f"invalid {_label(kind)} record {path.name}: {exc}", code="integrity_error"
            ) from exc
        if getattr(record, "id", None) != path.stem:
            raise StoreError(
                f"{_label(kind)} record {path.name} payload id does not match its filename",
                code="integrity_error",
            )
        if manifest is not None:
            manifest.append(_manifest_line(kind, path.stem, checksum))
        return record

    def _scan_records(
        self,
        directory: Path,
        kind: str,
        converter: Callable[[dict], _T],
        problems: list[tuple[str, str]],
        manifest: list[str] | None = None,
        newer: list[tuple[str, NewerRecord]] | None = None,
        prefix: str = "",
    ) -> list[_T]:
        """Collect valid records and report invalid ones instead of raising.

        A record that needs a newer version is intact, not invalid: it goes to
        *newer* and into the manifest, and is left out of the result.
        """
        records: list[_T] = []
        if not directory.is_dir():
            return records
        for path in sorted(directory.glob("*.json")):
            try:
                records.append(self._load_listed(path, kind, converter, manifest))
            except NewerRecord as exc:
                if newer is not None:
                    newer.append((prefix + path.name, exc))
                if manifest is not None:
                    manifest.append(_manifest_line(kind, path.stem, exc.checksum))
            except StoreError as exc:
                problems.append((prefix + path.name, str(exc)))
        return records

    def _load_attempt(
        self,
        path: Path,
        convert: Callable[[dict], model.Attempt] = model.attempt_from_payload,
    ) -> model.Attempt | None:
        """Read an attempt record, or return None if its run finalized meanwhile.

        Windows can briefly deny reads of a record that its finishing run is
        removing, so a denied read is retried while the record still exists.
        """
        retries = _BUSY_RETRIES
        while True:
            try:
                return self._load_listed(path, "attempt", convert)
            except StoreError as exc:
                if not path.exists():
                    return None
                if exc.code != "permission_denied" or not retries:
                    raise
            retries -= 1
            time.sleep(_BUSY_DELAY)

    def _scan_attempts(
        self,
        problems: list[tuple[str, str]],
        newer: list[tuple[str, NewerRecord]] | None = None,
        convert: Callable[[dict], model.Attempt] = model.attempt_from_payload,
    ) -> list[tuple[model.Attempt, model.AttemptState]]:
        """Collect unfinished attempts and whether each is still being recorded."""
        attempts: list[tuple[model.Attempt, model.AttemptState]] = []
        if not self.attempts_dir.is_dir():
            return attempts
        for path in sorted(self.attempts_dir.glob("*.json")):
            try:
                attempt = self._load_attempt(path, convert)
            except StoreError as exc:
                if isinstance(exc, NewerRecord) and newer is not None:
                    newer.append((f"attempts/{path.name}", exc))
                else:
                    problems.append((f"attempts/{path.name}", str(exc)))
                continue
            if attempt is None:
                continue
            if locking.is_held(self._attempt_lock(attempt.id)):
                attempts.append((attempt, model.AttemptState.RUNNING))
            elif path.exists():
                # The record is removed before its lock is released, so an
                # unlocked record that still exists was left by a dead recorder.
                attempts.append((attempt, model.AttemptState.ABANDONED))
        return attempts

    def _report_orphaned_logs(
        self,
        log_entries: list[Path],
        referenced_logs: set[Path],
        problems: list[tuple[str, str]],
    ) -> None:
        """Report entries under the logs directory that no record references."""
        for entry in log_entries:
            # Resolve the containing directory, not a file being renamed by
            # concurrent compression/restoration. Windows can resolve an open
            # file handle to its temporary name during an atomic rename.
            logical = entry.parent.resolve() / entry.name
            if logical in referenced_logs:
                continue
            # A gzip is the physical representation of the logical .log path
            # retained in the run. Both copies can exist across a crashed
            # storage transition; _verify_log checks both in that case. A log
            # in a later version's encoding belongs to its run the same way.
            recorded = logical.with_suffix("")
            if recorded in referenced_logs and (
                entry.suffix == ".gz" or logstorage.newer_encoding(recorded) == logical
            ):
                continue
            if entry.is_dir():
                problems.append((f"logs/{entry.name}", "unexpected directory under logs/"))
            else:
                problems.append(
                    (
                        f"logs/{entry.name}",
                        "orphaned file: no run record references this log",
                    )
                )

    def _report_missing_branch_points(
        self,
        records: list[model.RunRecord],
        branch_points: list[model.BranchPoint],
        attempt_ids: set[str],
        problems: list[tuple[str, str]],
    ) -> None:
        """Report runs that do not have exactly one terminal branch point."""
        counts: dict[str, int] = {}
        for branch_point in branch_points:
            counts[branch_point.run_id] = counts.get(branch_point.run_id, 0) + 1
        missing: list[model.RunRecord] = []
        for record in records:
            count = counts.get(record.id, 0)
            if count > 1:
                problems.append((f"{record.id}.json", f"run has {count} branch points"))
            elif count == 0 and record.id not in attempt_ids:
                missing.append(record)
        # A run that began after the attempts were listed may sit between its
        # run and its branch point. Its attempt record is removed only once the
        # branch point exists, so check the record first and the branch points after.
        missing = [record for record in missing if not self._attempt_path(record.id).exists()]
        if not missing:
            return
        current = {
            branch_point.run_id
            for branch_point in self._scan_records(
                self.branch_points_dir, "branch_point", model.branch_point_from_payload, []
            )
        }
        for record in missing:
            if record.id not in current:
                problems.append((f"{record.id}.json", "run has no terminal branch point"))

    def _evidence_path(self, run_id: str, relative: str) -> Path:
        """Resolve a recorded log path; reject paths outside the logs dir."""
        if not isinstance(relative, str) or not relative:
            raise StoreError(f"run {run_id} has an empty log path", code="integrity_error")
        posix = PurePosixPath(relative)
        if posix.is_absolute() or ".." in posix.parts:
            raise StoreError(
                f"run {run_id} log path escapes the state directory: {relative}",
                code="integrity_error",
            )
        candidate = self.root / Path(*posix.parts)
        parent = candidate.parent.resolve()
        if parent != self.logs_dir.resolve():
            raise StoreError(
                f"run {run_id} log path does not point inside .ocura-oss/logs/: {relative}",
                code="integrity_error",
            )
        if candidate.is_symlink():
            raise StoreError(
                f"run {run_id} log path must not be a symlink: {relative}", code="integrity_error"
            )
        # Never resolve the mutable final filename. Its canonical directory
        # and literal basename also give every reader/writer the same lock.
        return parent / candidate.name


def _label(kind: str) -> str:
    """Return a record kind as messages print it."""
    return kind.replace("_", " ")


def _validate_compression_min_bytes(value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise StoreError(
            "compression minimum bytes must be a nonnegative integer", code="invalid_input"
        )


def size_and_sha256(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as stream:
        while chunk := stream.read(_HASH_CHUNK):
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


def sha256_of_file(path: Path) -> str:
    return size_and_sha256(path)[1]


def manifest_digest(entries: Iterable[str]) -> str:
    """Return the SHA-256 of manifest entries, sorted and newline-terminated."""
    text = "".join(f"{entry}\n" for entry in sorted(entries))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _manifest_line(kind: str, record_id: str, checksum: str) -> str:
    return f"{kind} {record_id} {checksum}"


def _parse_manifest(lines: Iterable[str] | None) -> list[str]:
    """Normalize retained manifest lines; blank lines and ``#`` comments are skipped.

    A manifest that was supplied but lists nothing is an error. It would check
    no record, and an empty file is what a failed export leaves behind.
    """
    if lines is None:
        return []
    entries: list[str] = []
    for raw in lines:
        line = raw.strip() if isinstance(raw, str) else ""
        if not line or line.startswith("#"):
            continue
        parts = line.split(" ")
        if (
            len(parts) != 3
            or not model.is_valid_id(parts[1], parts[0])
            or len(parts[2]) != 64
            or set(parts[2]) - set("0123456789abcdef")
        ):
            raise StoreError(f"malformed manifest entry: {line!r}", code="invalid_input")
        entries.append(line)
    if not entries:
        raise StoreError(
            "retained manifest lists no records, so it cannot check any", code="invalid_input"
        )
    return entries


def _finish_order(branch_point: model.BranchPoint) -> tuple[str, str]:
    return branch_point.created_at, branch_point.id


def _later_schema(data: object, raw: bytes, label: str) -> NewerRecord | None:
    """Return the error for a record in a schema after this version's, else None.

    A later schema may lay out the whole envelope differently, so only its
    version is read.
    """
    if not isinstance(data, dict):
        return None
    version = data.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool):
        return None
    if version <= model.SCHEMA_VERSION:
        return None
    payload, checksum = data.get("payload"), data.get("checksum")
    value = checksum.get("value") if isinstance(checksum, dict) else None
    if not isinstance(value, str) or len(value) != 64 or set(value) - set("0123456789abcdef"):
        value = hashlib.sha256(raw).hexdigest()  # Still a manifest line that detects change.
    return NewerRecord(
        f"{label} needs a newer ocura-oss (schema {version})",
        needs=(f"schema {version}",),
        payload=payload if isinstance(payload, dict) else {},
        checksum=value,
    )


def _recorded_logs(record: model.RunRecord) -> list[tuple[str, int, str]]:
    """Return ``(path, bytes, sha256)`` for each log a run recorded."""
    logs: list[tuple[str, int, str]] = []
    for relative, size, digest in (
        (record.stdout_log, record.stdout_bytes, record.stdout_sha256),
        (record.stderr_log, record.stderr_bytes, record.stderr_sha256),
    ):
        if relative is not None and size is not None and digest is not None:
            logs.append((relative, size, digest))
    return logs


@contextlib.contextmanager
def _log_failures(run_id: str, relative: str) -> Iterator[None]:
    """Report a log's storage failures as StoreError."""
    try:
        yield
    except logstorage.LogStorageError as exc:
        raise StoreError(
            f"run {run_id} {exc}: {relative}", code=exc.code, ids={"run_id": run_id}
        ) from (exc.__cause__ or exc)
    except (OSError, ValueError, TimeoutError) as exc:
        code = classify_os_error(exc) if isinstance(exc, OSError) else "io_error"
        raise StoreError(
            f"run {run_id} log is unreadable: {relative}", code=code, ids={"run_id": run_id}
        ) from exc


def _stored_path(relative: str, physical: Path, path: Path) -> str:
    """Name a log's current file from its recorded path, which a linked directory keeps."""
    return relative if physical == path else f"{relative}.gz"


def _recorded_log(record: model.RunRecord, stream: str) -> tuple[str, int, str]:
    if stream not in ("stdout", "stderr"):
        raise StoreError("log stream must be 'stdout' or 'stderr'", code="invalid_input")
    logs = _recorded_logs(record)
    if len(logs) != 2:
        raise StoreError(f"run {record.id} was recorded without output capture")
    return logs[0] if stream == "stdout" else logs[1]


def _remove_file(path: Path) -> None:
    """Remove a file that a concurrent reader may briefly hold open.

    Windows refuses to remove an open file, so a reader verifying the state
    at that instant would otherwise make the removal fail.
    """
    for _ in range(_BUSY_RETRIES):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            time.sleep(_BUSY_DELAY)
    path.unlink(missing_ok=True)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(
        dir=str(path.parent), prefix=f"{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise
