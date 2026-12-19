# SPDX-License-Identifier: Apache-2.0

"""Frozen data models, canonical JSON, validation, and summary projections."""

from __future__ import annotations

import datetime
import decimal
import enum
import hashlib
import json
import math
import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Literal

SCHEMA_VERSION = 4
OLDEST_READABLE_SCHEMA = 3
# Features a record may name under ``requires`` that this version understands.
OBSERVED_RECOVERY = "observed-recovery"
FEATURES = frozenset({OBSERVED_RECOVERY})
CHECKSUM_ALGORITHM = "sha256"
TERMINAL_KIND = "terminal"
MASKED_ARGUMENT = "<masked>"

ID_PREFIX_MIN = 4
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_PARAMETER_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
_TAG_PATTERN = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
_PLACEHOLDER_PATTERN = re.compile(r"\{\{|\}\}|\{([A-Za-z_][A-Za-z0-9_.-]*)\}|[{}]")
_GIT_REVISION_PATTERN = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")

# Each record kind and the prefix its identifiers carry.
ID_PREFIXES = {
    "ledger": "ledger",
    "pathway": "pathway",
    "run": "run",
    "branch_point": "branch-point",
}


class ModelError(Exception):
    """Invalid value, payload, or parameter declaration."""


class ValidationError(ModelError):
    """A value failed schema or contract validation."""


class Outcome(enum.StrEnum):
    """Terminal outcome recorded for one command attempt."""

    PASSED = "passed"
    FAILED = "failed"
    LAUNCH_FAILED = "launch_failed"
    INTERRUPTED = "interrupted"
    ABANDONED = "abandoned"


class OutputCapture(enum.StrEnum):
    """Whether a command attempt's stdout and stderr were retained as logs."""

    FULL = "full"
    NONE = "none"


class AttemptState(enum.StrEnum):
    """Whether the process recording an unfinished attempt is still alive."""

    RUNNING = "running"
    ABANDONED = "abandoned"


class RecoveryAction(enum.StrEnum):
    """What closing an unfinished attempt had to do."""

    ABANDONED = "abandoned"
    COMPLETED = "completed"
    CLEARED = "cleared"


class ComparisonState(enum.StrEnum):
    """Evidence completeness reported by a branch comparison."""

    NO_BRANCH = "no_branch"
    PARTIAL = "partial"
    READY = "ready"


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def format_timestamp(value: datetime.datetime) -> str:
    if not isinstance(value, datetime.datetime) or value.tzinfo is None:
        raise ValidationError("timestamps must be timezone-aware")
    return value.astimezone(datetime.UTC).isoformat(timespec="microseconds")


def parse_timestamp(value: object, label: str) -> datetime.datetime:
    if not isinstance(value, str):
        raise ValidationError(f"{label} must be a string")
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError(f"{label} is not an ISO 8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise ValidationError(f"{label} must include a UTC offset")
    return parsed


def make_id(kind: str) -> str:
    if kind not in ID_PREFIXES:
        raise ValidationError(f"unknown id kind: {kind}")
    return f"{ID_PREFIXES[kind]}-{uuid.uuid4().hex}"


def is_valid_id(value: object, kind: str) -> bool:
    if not isinstance(value, str) or kind not in ID_PREFIXES:
        return False
    return re.fullmatch(rf"{re.escape(ID_PREFIXES[kind])}-[0-9a-f]{{32}}", value) is not None


def id_stem(value: object, kind: str) -> str | None:
    """Return ``prefix-HEX`` when *value* abbreviates an id of that kind.

    An abbreviation is at least ``ID_PREFIX_MIN`` of the id's leading
    hexadecimal characters, with or without the prefix in front.
    """
    if not isinstance(value, str):
        return None
    prefix = ID_PREFIXES[kind]
    pattern = rf"(?:{re.escape(prefix)}-)?([0-9a-f]{{{ID_PREFIX_MIN},32}})"
    match = re.fullmatch(pattern, value)
    return None if match is None else f"{prefix}-{match.group(1)}"


def canonical_json(schema_version: int, kind: str, payload: Mapping[str, object]) -> bytes:
    material = {"schema_version": schema_version, "kind": kind, "payload": payload}
    return json.dumps(material, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def checksum_for(schema_version: int, kind: str, payload: Mapping[str, object]) -> dict:
    digest = hashlib.sha256(canonical_json(schema_version, kind, payload)).hexdigest()
    return {"algorithm": CHECKSUM_ALGORITHM, "value": digest}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def _string(value: object, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{label} must be a string")
    if not allow_empty and value == "":
        raise ValidationError(f"{label} must not be empty")
    return value


def _optional_string(value: object, label: str) -> str | None:
    if value is None:
        return None
    return _string(value, label)


def _fields(payload: object, label: str, required: frozenset[str]) -> dict:
    """Return a payload object after checking it carries every required field.

    Fields this version does not know are ignored. Within one schema version a
    record only ever gains optional fields, so records from a newer writer
    stay readable.
    """
    if not isinstance(payload, dict):
        raise ValidationError(f"{label} payload must be an object")
    missing = sorted(required - set(payload))
    _require(not missing, f"{label} payload is missing fields: {', '.join(missing)}")
    return payload


def _integer(value: object, label: str, *, minimum: int | None = None) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValidationError(f"{label} must be an integer")
    if minimum is not None and value < minimum:
        raise ValidationError(f"{label} must be at least {minimum}")
    return value


def _optional_integer(value: object, label: str) -> int | None:
    if value is None:
        return None
    return _integer(value, label)


def _number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{label} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValidationError(f"{label} must be a finite number")
    if number < 0:
        raise ValidationError(f"{label} must not be negative")
    return number


def _boolean(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{label} must be a boolean")
    return value


def _string_mapping(value: object, label: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValidationError(f"{label} must be an object")
    result: dict[str, str] = {}
    for key, item in value.items():
        key_text = _string(key, f"{label} key")
        if _PARAMETER_KEY_PATTERN.fullmatch(key_text) is None:
            raise ValidationError(f"{label} key {key_text!r} is not a valid parameter name")
        result[key_text] = _string(item, f"{label}[{key_text}]")
    return result


def _sha256(value: object, label: str) -> str:
    text = _string(value, label)
    _require(_SHA256_PATTERN.fullmatch(text) is not None, f"{label} must be a sha256 hex digest")
    return text


def _id(value: object, prefix: str, label: str) -> str:
    text = _string(value, label)
    _require(is_valid_id(text, prefix), f"{label} must be a {prefix} id")
    return text


def _outcome(value: object, label: str) -> Outcome:
    text = _string(value, label)
    try:
        return Outcome(text)
    except ValueError as exc:
        choices = ", ".join(item.value for item in Outcome)
        raise ValidationError(f"{label} must be one of: {choices}") from exc


def _output_capture(value: object, label: str) -> OutputCapture:
    text = _string(value, label)
    try:
        return OutputCapture(text)
    except ValueError as exc:
        choices = ", ".join(item.value for item in OutputCapture)
        raise ValidationError(f"{label} must be one of: {choices}") from exc


def _command(payload: dict) -> tuple[tuple[str, ...], tuple[int, ...]]:
    command_value = payload["command"]
    _require(isinstance(command_value, list), "command must be an array")
    _require(len(command_value) > 0, "command must not be empty")
    command = tuple(
        _string(token, f"command[{index}]") for index, token in enumerate(command_value)
    )
    masked_value = payload["masked_arguments"]
    _require(isinstance(masked_value, list), "masked_arguments must be an array")
    masked = tuple(
        _integer(position, f"masked_arguments[{index}]", minimum=0)
        for index, position in enumerate(masked_value)
    )
    _require(list(masked) == sorted(set(masked)), "masked_arguments must be unique and ascending")
    for position in masked:
        _require(
            position < len(command) and command[position] == MASKED_ARGUMENT,
            f"masked_arguments names command[{position}], which is not a masked token",
        )
    return command, masked


def mask_command(
    command: Sequence[str], positions: Iterable[int]
) -> tuple[tuple[str, ...], tuple[int, ...]]:
    """Return the command as recorded, with the tokens at *positions* masked."""
    tokens = list(command)
    masked = set()
    for position in positions:
        if (
            isinstance(position, bool)
            or not isinstance(position, int)
            or not 0 <= position < len(tokens)
        ):
            raise ValidationError(
                f"masked argument {position!r} is not a command token position"
                f" (0 to {len(tokens) - 1})"
            )
        masked.add(position)
        tokens[position] = MASKED_ARGUMENT
    return tuple(tokens), tuple(sorted(masked))


def substitute_parameters(
    command: Sequence[str], parameters: Mapping[str, str]
) -> tuple[tuple[str, ...], dict[str, str]]:
    """Replace ``{KEY}`` in command tokens with parameter values.

    ``{{`` and ``}}`` stand for literal braces. Returns the expanded command
    and the parameters it used, so the recorded labels match what was run.
    """
    used: dict[str, str] = {}

    def expand(match: re.Match[str]) -> str:
        text = match.group(0)
        if text in ("{{", "}}"):
            return text[0]
        key = match.group(1)
        if key is None:
            raise ValidationError(
                f"unbalanced brace in command token {match.string!r};"
                " write {{ or }} for a literal brace"
            )
        if key not in parameters:
            raise ValidationError(f"command placeholder {{{key}}} has no parameter value")
        used[key] = parameters[key]
        return parameters[key]

    return tuple(_PLACEHOLDER_PATTERN.sub(expand, token) for token in command), used


def parse_parameter(token: str) -> tuple[str, str]:
    if not isinstance(token, str):
        raise ValidationError("parameter declarations must be strings")
    key, separator, value = token.partition("=")
    if not separator:
        raise ValidationError(f"malformed parameter {token!r}: expected KEY=VALUE")
    if not key or _PARAMETER_KEY_PATTERN.fullmatch(key) is None:
        raise ValidationError(f"malformed parameter {token!r}: invalid KEY")
    return key, value


def validate_parameters(mapping: Mapping[str, str]) -> dict:
    return _string_mapping(mapping, "parameters")


def parameter_delta(
    source_parameters: Mapping[str, str], child_parameters: Mapping[str, str]
) -> ParameterDelta:
    inherited = {}
    added = {}
    changed = {}
    source_only = {}
    for key in sorted(set(source_parameters) | set(child_parameters)):
        in_source = key in source_parameters
        in_child = key in child_parameters
        if in_source and in_child:
            if source_parameters[key] == child_parameters[key]:
                inherited[key] = child_parameters[key]
            else:
                changed[key] = {
                    "source": source_parameters[key],
                    "child": child_parameters[key],
                }
        elif in_child:
            added[key] = child_parameters[key]
        else:
            source_only[key] = source_parameters[key]
    return ParameterDelta(inherited, added, changed, source_only)


@dataclass(frozen=True)
class Ledger:
    """Project-local state identity and default pathway."""

    id: str
    name: str
    created_at: str
    default_pathway_id: str


# Legacy names remain the same classes, including their constructor fields.


@dataclass(frozen=True)
class Pathway:
    """One lineage of declared parameters and recorded evidence."""

    id: str
    ledger_id: str
    created_at: str
    parent_pathway_id: str | None
    source_branch_point_id: str | None
    reason: str = field(repr=False)
    parameters: Mapping[str, str] = field(repr=False)


@dataclass(frozen=True)
class FileDigest:
    """Size and SHA-256 digest of one file named for context capture."""

    bytes: int
    sha256: str


@dataclass(frozen=True)
class Observed:
    """One value read at launch or reported by the Python program at exit.

    ``source`` is the mapping, such as ``arg:--batch``. ``value`` is ``None`` when it
    could not be observed, and ``reason`` then says why. ``type`` is the value's Python
    type, or None for text that only the command gives a type.
    """

    source: str
    value: str | None = field(repr=False)
    reason: str | None = None
    type: str | None = None


@dataclass(frozen=True)
class ObservedFilter:
    """Which observed values a listing keeps, read from text such as ``lr=1e-5..3e-4``.

    One of ``choices`` must match. Whole numbers match exactly, and other numbers to
    six significant digits, or within ``percent`` of the choice. ``low`` and ``high``
    bound a range, and a value matching an end is inside it. Text that is not a number
    matches exactly.
    """

    key: str
    choices: tuple[str, ...] = ()
    low: str | None = None
    high: str | None = None
    percent: str | None = None

    @classmethod
    def parse(cls, text: str) -> ObservedFilter:
        """Read ``KEY=VALUE``, ``KEY=A,B``, ``KEY=LOW..HIGH``, or ``KEY=VALUE~N%``."""
        key, _, wanted = text.partition("=")
        low, dots, high = wanted.partition("..")
        near, tilde, percent = wanted.rpartition("~")
        if dots:
            found, numbers = cls(key, low=low or None, high=high or None), [low, high]
        elif tilde and percent.endswith("%"):
            found, numbers = cls(key, (near,), percent=percent[:-1]), [near, percent[:-1]]
        else:
            found, numbers = cls(key, tuple(wanted.split(","))), []
        given = [_decimal(item) for item in numbers if item or not dots]
        if (
            not key
            or not all(found.choices)
            or (dots and not given)
            or None in given
            or (dots and len(given) == 2 and given[0] > given[1])  # type: ignore[operator]
            or (found.percent is not None and given[1] < 0)  # type: ignore[operator]
        ):
            raise ValidationError(
                f"observed filter {text!a} must be KEY=VALUE, KEY=A,B, KEY=LOW..HIGH,"
                " or KEY=VALUE~N%, with numbers for a range or a share"
            )
        return found

    def matches(self, value: str) -> bool:
        """Whether an observed *value* passes."""
        number = _decimal(value)
        if self.low is not None or self.high is not None:
            low, high = _decimal(self.low or ""), _decimal(self.high or "")
            return (
                number is not None
                and (low is None or number >= low or self._same(value, number, self.low, low))
                and (high is None or number <= high or self._same(value, number, self.high, high))
            )
        for choice in self.choices:
            wanted = _decimal(choice)
            if number is None or wanted is None:
                if value == choice:
                    return True
            elif self._same(value, number, choice, wanted):
                return True
        return False

    def _same(
        self, value: str, number: decimal.Decimal, text: str | None, wanted: decimal.Decimal
    ) -> bool:
        """Whether a value is the wanted number, as closely as its kind is compared."""
        if self.percent is None and _WHOLE.fullmatch(value) and _WHOLE.fullmatch(text or ""):
            return number == wanted
        share = decimal.Decimal(self.percent or "1e-6") / (100 if self.percent else 1)
        # Rounding the difference cannot matter at six digits.
        with decimal.localcontext(_WIDE):
            try:
                return abs(number - wanted) <= share * abs(wanted)
            except decimal.Overflow:
                return number == wanted


_WHOLE = re.compile(r"[-+]?[0-9]+")
_WIDE = decimal.Context(Emax=decimal.MAX_EMAX, Emin=decimal.MIN_EMIN)


def _decimal(text: str) -> decimal.Decimal | None:
    """Return the number *text* writes, or None. 0012 is not a number, nor is 1e(10**20)."""
    if not _NUMBER.fullmatch(text) or _PADDED.match(text):
        return None
    try:
        return decimal.Decimal(text)
    except decimal.InvalidOperation:
        return None


@dataclass(frozen=True)
class RunContext:
    """Facts about where a command attempt started, captured only on request.

    ``platform`` and the git fields are ``None`` when they were not requested
    or, for git, when the project root is not inside a readable work tree.
    """

    platform: Mapping[str, str] | None
    git_revision: str | None
    git_dirty: bool | None
    files: Mapping[str, FileDigest]


@dataclass(frozen=True)
class RunRecord:
    """One recorded command attempt and its referenced output logs.

    Keep user inputs out of automatic Python display. Explicit access and
    serialization still expose the full record.
    """

    id: str
    pathway_id: str
    started_at: str
    finished_at: str | None
    duration_seconds: float | None
    outcome: Outcome
    return_code: int | None
    launch_error_category: str | None
    declared_parameters: Mapping[str, str] = field(repr=False)
    command: tuple[str, ...] = field(repr=False)
    stdout_log: str | None
    stderr_log: str | None
    stdout_bytes: int | None
    stderr_bytes: int | None
    stdout_sha256: str | None
    stderr_sha256: str | None
    output_capture: OutputCapture = OutputCapture.FULL
    masked_arguments: tuple[int, ...] = ()
    context: RunContext | None = field(default=None, repr=False)
    observed: Mapping[str, Observed] | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Attempt:
    """A command attempt recorded before launch and not yet finalized.

    Its ``id`` is the identifier of the run record that finalizing it writes.
    """

    id: str
    pathway_id: str
    branch_point_id: str
    started_at: str
    declared_parameters: Mapping[str, str] = field(repr=False)
    command: tuple[str, ...] = field(repr=False)
    stdout_log: str | None
    stderr_log: str | None
    output_capture: OutputCapture = OutputCapture.FULL
    masked_arguments: tuple[int, ...] = ()
    context: RunContext | None = field(default=None, repr=False)
    observed: Mapping[str, Observed] | None = field(default=None, repr=False)

    @property
    def run_id(self) -> str:
        return self.id


@dataclass(frozen=True)
class BranchPoint:
    """Terminal evidence boundary that can serve as a branch source."""

    id: str
    pathway_id: str
    run_id: str
    created_at: str
    kind: str
    outcome: Outcome
    branchable: bool


@dataclass(frozen=True)
class Note:
    """A run's editable text and tags.

    A note is commentary, not evidence: it can be changed or removed, and a
    retained manifest does not list it.
    """

    run_id: str
    updated_at: str
    text: str = field(repr=False)
    tags: tuple[str, ...] = field(repr=False)

    @property
    def id(self) -> str:
        return self.run_id  # A note's file is named for its run.


_LOG_FIELDS = (
    "stdout_log",
    "stderr_log",
    "stdout_bytes",
    "stderr_bytes",
    "stdout_sha256",
    "stderr_sha256",
)
_LEDGER_FIELDS = frozenset({"id", "name", "created_at", "default_pathway_id"})
_PATHWAY_FIELDS = frozenset(
    {
        "id",
        "ledger_id",
        "created_at",
        "parent_pathway_id",
        "source_branch_point_id",
        "reason",
        "parameters",
    }
)
_RUN_FIELDS = frozenset(
    {
        "id",
        "pathway_id",
        "started_at",
        "finished_at",
        "duration_seconds",
        "outcome",
        "return_code",
        "launch_error_category",
        "declared_parameters",
        "command",
        "masked_arguments",
        "output_capture",
        *_LOG_FIELDS,
    }
)
_ATTEMPT_FIELDS = frozenset(
    {
        "id",
        "pathway_id",
        "branch_point_id",
        "started_at",
        "declared_parameters",
        "command",
        "masked_arguments",
        "output_capture",
        "stdout_log",
        "stderr_log",
    }
)
_BRANCH_POINT_FIELDS = frozenset(
    {"id", "pathway_id", "run_id", "created_at", "kind", "outcome", "branchable"}
)


def _context_entry(context: RunContext | None) -> dict:
    """Return the optional ``context`` payload field, absent when not captured."""
    if context is None:
        return {}
    git = (
        None
        if context.git_revision is None
        else {"revision": context.git_revision, "dirty": context.git_dirty}
    )
    return {
        "context": {
            "platform": None if context.platform is None else dict(context.platform),
            "git": git,
            "files": {
                path: {"bytes": item.bytes, "sha256": item.sha256}
                for path, item in sorted(context.files.items())
            },
        }
    }


def _context(value: object) -> RunContext | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValidationError("context must be an object")
    platform_value = value.get("platform")
    platform: dict[str, str] | None = None
    if platform_value is not None:
        _require(isinstance(platform_value, dict), "context.platform must be an object")
        platform = {
            _string(key, "context.platform key"): _string(
                item, f"context.platform[{key}]", allow_empty=True
            )
            for key, item in platform_value.items()
        }
    git_value = value.get("git")
    revision: str | None = None
    dirty: bool | None = None
    if git_value is not None:
        _require(isinstance(git_value, dict), "context.git must be an object")
        revision = _string(git_value.get("revision"), "context.git.revision")
        _require(
            _GIT_REVISION_PATTERN.fullmatch(revision) is not None,
            "context.git.revision must be a full hexadecimal object name",
        )
        dirty = _boolean(git_value.get("dirty"), "context.git.dirty")
    files_value = value.get("files", {})
    _require(isinstance(files_value, dict), "context.files must be an object")
    files: dict[str, FileDigest] = {}
    for path, item in files_value.items():
        label = f"context.files[{path}]"
        _require(isinstance(item, dict), f"{label} must be an object")
        files[_string(path, "context.files key")] = FileDigest(
            bytes=_integer(item.get("bytes"), f"{label}.bytes", minimum=0),
            sha256=_sha256(item.get("sha256"), f"{label}.sha256"),
        )
    return RunContext(platform=platform, git_revision=revision, git_dirty=dirty, files=files)


def _observed_entry(observed: Mapping[str, Observed] | None) -> dict:
    """Return the optional ``observed`` payload field, absent without a mapping."""
    if observed is None:
        return {}
    return {"observed": {key: asdict(item) for key, item in sorted(observed.items())}}


def _observed(value: object) -> dict[str, Observed] | None:
    if value is None:
        return None
    _require(isinstance(value, dict), "observed must be an object")
    assert isinstance(value, dict)
    observed = {}
    for key, item in value.items():
        label = f"observed[{key}]"
        _require(isinstance(item, dict), f"{label} must be an object")
        found = item.get("value")
        observed[key] = Observed(
            source=_string(item.get("source"), f"{label}.source"),
            value=None if found is None else _string(found, f"{label}.value", allow_empty=True),
            reason=_optional_string(item.get("reason"), f"{label}.reason"),
            type=_optional_string(item.get("type"), f"{label}.type"),
        )
    return observed


def ledger_to_payload(ledger: Ledger) -> dict:
    return {
        "id": ledger.id,
        "name": ledger.name,
        "created_at": ledger.created_at,
        "default_pathway_id": ledger.default_pathway_id,
    }


def ledger_from_payload(payload: object) -> Ledger:
    payload = _fields(payload, "ledger", _LEDGER_FIELDS)
    return Ledger(
        id=_id(payload["id"], "ledger", "id"),
        name=_string(payload["name"], "name"),
        created_at=format_timestamp(parse_timestamp(payload["created_at"], "created_at")),
        default_pathway_id=_id(payload["default_pathway_id"], "pathway", "default_pathway_id"),
    )


def pathway_to_payload(pathway: Pathway) -> dict:
    return {
        "id": pathway.id,
        "ledger_id": pathway.ledger_id,
        "created_at": pathway.created_at,
        "parent_pathway_id": pathway.parent_pathway_id,
        "source_branch_point_id": pathway.source_branch_point_id,
        "reason": pathway.reason,
        "parameters": dict(pathway.parameters),
    }


def pathway_from_payload(payload: object) -> Pathway:
    payload = _fields(payload, "pathway", _PATHWAY_FIELDS)
    parent = payload["parent_pathway_id"]
    source = payload["source_branch_point_id"]
    if parent is not None:
        _id(parent, "pathway", "parent_pathway_id")
    if source is not None:
        _id(source, "branch_point", "source_branch_point_id")
    return Pathway(
        id=_id(payload["id"], "pathway", "id"),
        ledger_id=_id(payload["ledger_id"], "ledger", "ledger_id"),
        created_at=format_timestamp(parse_timestamp(payload["created_at"], "created_at")),
        parent_pathway_id=parent,
        source_branch_point_id=source,
        reason=_string(payload["reason"], "reason"),
        parameters=_string_mapping(payload["parameters"], "parameters"),
    )


def run_to_payload(record: RunRecord) -> dict:
    return {
        "id": record.id,
        "pathway_id": record.pathway_id,
        "started_at": record.started_at,
        "finished_at": record.finished_at,
        "duration_seconds": record.duration_seconds,
        "outcome": record.outcome.value,
        "return_code": record.return_code,
        "launch_error_category": record.launch_error_category,
        "declared_parameters": dict(record.declared_parameters),
        "command": list(record.command),
        "masked_arguments": list(record.masked_arguments),
        "output_capture": record.output_capture.value,
        "stdout_log": record.stdout_log,
        "stderr_log": record.stderr_log,
        "stdout_bytes": record.stdout_bytes,
        "stderr_bytes": record.stderr_bytes,
        "stdout_sha256": record.stdout_sha256,
        "stderr_sha256": record.stderr_sha256,
        **_context_entry(record.context),
        **_observed_entry(record.observed),
    }


def run_from_payload(payload: object) -> RunRecord:
    payload = _fields(payload, "run", _RUN_FIELDS)
    outcome = _outcome(payload["outcome"], "outcome")
    return_code = _optional_integer(payload["return_code"], "return_code")
    category = _optional_string(payload["launch_error_category"], "launch_error_category")
    command, masked = _command(payload)
    capture = _output_capture(payload["output_capture"], "output_capture")
    captured = capture is OutputCapture.FULL
    _require(
        captured or all(payload[name] is None for name in _LOG_FIELDS),
        "runs without captured output must not carry log fields",
    )
    finished_at: str | None = None
    duration: float | None = None
    if outcome is not Outcome.ABANDONED:
        finished_at = format_timestamp(parse_timestamp(payload["finished_at"], "finished_at"))
        duration = _number(payload["duration_seconds"], "duration_seconds")
    if outcome is Outcome.ABANDONED:
        _require(
            payload["finished_at"] is None and payload["duration_seconds"] is None,
            "abandoned runs must not carry a finish time or duration",
        )
        _require(
            return_code is None and category is None,
            "abandoned runs must not carry a return code or launch error category",
        )
    elif outcome is Outcome.LAUNCH_FAILED:
        _require(
            return_code is None and category is not None,
            "launch_failed runs need a launch error category and no return code",
        )
    elif outcome is Outcome.INTERRUPTED:
        _require(
            category == "interrupted",
            "interrupted runs need the 'interrupted' category",
        )
        _require(
            return_code is None,
            "interrupted runs must not carry a return code",
        )
    else:
        _require(
            return_code is not None and category is None,
            "launched runs need a return code and no launch error category",
        )
        if outcome is Outcome.PASSED:
            _require(return_code == 0, "passed runs require return code 0")
        else:
            _require(return_code != 0, "failed runs require a nonzero return code")
    return RunRecord(
        id=_id(payload["id"], "run", "id"),
        pathway_id=_id(payload["pathway_id"], "pathway", "pathway_id"),
        started_at=format_timestamp(parse_timestamp(payload["started_at"], "started_at")),
        finished_at=finished_at,
        duration_seconds=duration,
        outcome=outcome,
        return_code=return_code,
        launch_error_category=category,
        declared_parameters=_string_mapping(payload["declared_parameters"], "declared_parameters"),
        command=command,
        stdout_log=_string(payload["stdout_log"], "stdout_log") if captured else None,
        stderr_log=_string(payload["stderr_log"], "stderr_log") if captured else None,
        stdout_bytes=(
            _integer(payload["stdout_bytes"], "stdout_bytes", minimum=0) if captured else None
        ),
        stderr_bytes=(
            _integer(payload["stderr_bytes"], "stderr_bytes", minimum=0) if captured else None
        ),
        stdout_sha256=_sha256(payload["stdout_sha256"], "stdout_sha256") if captured else None,
        stderr_sha256=_sha256(payload["stderr_sha256"], "stderr_sha256") if captured else None,
        output_capture=capture,
        masked_arguments=masked,
        context=_context(payload.get("context")),
        observed=_observed(payload.get("observed")),
    )


def attempt_to_payload(attempt: Attempt) -> dict:
    return {
        "id": attempt.id,
        "pathway_id": attempt.pathway_id,
        "branch_point_id": attempt.branch_point_id,
        "started_at": attempt.started_at,
        "declared_parameters": dict(attempt.declared_parameters),
        "command": list(attempt.command),
        "masked_arguments": list(attempt.masked_arguments),
        "output_capture": attempt.output_capture.value,
        "stdout_log": attempt.stdout_log,
        "stderr_log": attempt.stderr_log,
        **_context_entry(attempt.context),
        **_observed_entry(attempt.observed),
        # A reader that ignores observations can inspect a final run, but it
        # would silently discard the values when closing an abandoned attempt.
        **({"requires": [OBSERVED_RECOVERY]} if attempt.observed is not None else {}),
    }


def attempt_from_payload(payload: object) -> Attempt:
    payload = _fields(payload, "attempt", _ATTEMPT_FIELDS)
    command, masked = _command(payload)
    capture = _output_capture(payload["output_capture"], "output_capture")
    captured = capture is OutputCapture.FULL
    _require(
        captured or (payload["stdout_log"] is None and payload["stderr_log"] is None),
        "attempts without captured output must not carry log paths",
    )
    return Attempt(
        id=_id(payload["id"], "run", "id"),
        pathway_id=_id(payload["pathway_id"], "pathway", "pathway_id"),
        branch_point_id=_id(payload["branch_point_id"], "branch_point", "branch_point_id"),
        started_at=format_timestamp(parse_timestamp(payload["started_at"], "started_at")),
        declared_parameters=_string_mapping(payload["declared_parameters"], "declared_parameters"),
        command=command,
        stdout_log=_string(payload["stdout_log"], "stdout_log") if captured else None,
        stderr_log=_string(payload["stderr_log"], "stderr_log") if captured else None,
        output_capture=capture,
        masked_arguments=masked,
        context=_context(payload.get("context")),
        observed=_observed(payload.get("observed")),
    )


_STREAMS = ("stdout", "stderr")
# What a run and an unfinished attempt record about each stream they name.
_STREAM_FIELDS = {"run": ("log", "bytes", "sha256"), "attempt": ("log",)}


def stored_payload(kind: str, payload: Mapping[str, object]) -> dict:
    """Return the format 4 stored form of a payload in the shape the package works with.

    The flat stdout and stderr fields of a run or attempt move into one ``streams``
    map, the single place a record names its files. Every other field, including
    one this version does not recognize, is carried over unchanged, and so is a
    stream a later version added.
    """
    fields = _STREAM_FIELDS.get(kind)
    if fields is None:
        return dict(payload)
    flat = {f"{name}_{field}" for name in _STREAMS for field in fields}
    stored = {key: value for key, value in payload.items() if key not in flat}
    later = payload.get("streams")
    stored["streams"] = {
        **(later if isinstance(later, dict) else {}),
        **{
            name: {field: payload.get(f"{name}_{field}") for field in fields}
            for name in _STREAMS
            if payload.get(f"{name}_log") is not None
        },
    }
    return stored


def working_payload(schema_version: int, kind: str, payload: Mapping[str, object]) -> dict:
    """Return a stored payload of any readable format in the shape the package works with.

    stdout and stderr return to their flat fields; ``streams`` keeps only the
    streams a later version added, for :func:`other_streams`.
    """
    fields = _STREAM_FIELDS.get(kind)
    if fields is None or schema_version < 4:
        return dict(payload)
    streams = payload.get("streams")
    _require(isinstance(streams, dict), "streams must be an object")
    assert isinstance(streams, dict)
    working = dict(payload)
    working["streams"] = {name: entry for name, entry in streams.items() if name not in _STREAMS}
    for name in _STREAMS:
        entry = streams.get(name, {})
        _require(isinstance(entry, dict), f"streams.{name} must be an object")
        for key in fields:
            working[f"{name}_{key}"] = entry.get(key)
    return working


def other_streams(payload: Mapping[str, object]) -> list[tuple[str, int | None, str | None]]:
    """Return ``(log, bytes, sha256)`` for each stream a later version named in a working payload.

    Size and digest are None when the record leaves them out, as an attempt does.
    """
    streams = payload.get("streams") or {}
    _require(isinstance(streams, dict), "streams must be an object")
    assert isinstance(streams, dict)
    found: list[tuple[str, int | None, str | None]] = []
    for name, entry in streams.items():
        label = f"streams.{name}"
        _require(isinstance(entry, dict), f"{label} must be an object")
        size, digest = entry.get("bytes"), entry.get("sha256")
        if size is not None or digest is not None:
            size = _integer(size, f"{label}.bytes", minimum=0)
            digest = _sha256(digest, f"{label}.sha256")
        found.append((_string(entry.get("log"), f"{label}.log"), size, digest))
    return found


def unmet_requirements(schema_version: int, payload: Mapping[str, object]) -> tuple[str, ...]:
    """Name what a record needs that this version lacks; empty when it can be read."""
    if schema_version > SCHEMA_VERSION:
        return (f"schema {schema_version}",)
    required = payload.get("requires", [])
    if not isinstance(required, list) or not all(isinstance(item, str) for item in required):
        return ("a later form of `requires`",)
    return tuple(sorted(item for item in required if item not in FEATURES))


def stream_logs(payload: Mapping[str, object]) -> list[str]:
    """Return the log paths a stored payload names, without interpreting the record."""
    streams = payload.get("streams")
    entries = list(streams.values()) if isinstance(streams, dict) else []
    logs = [entry.get("log") for entry in entries if isinstance(entry, dict)]
    logs += [payload.get("stdout_log"), payload.get("stderr_log")]  # An attempt's names.
    return [log for log in logs if isinstance(log, str)]


def branch_point_to_payload(branch_point: BranchPoint) -> dict:
    return {
        "id": branch_point.id,
        "pathway_id": branch_point.pathway_id,
        "run_id": branch_point.run_id,
        "created_at": branch_point.created_at,
        "kind": branch_point.kind,
        "outcome": branch_point.outcome.value,
        "branchable": branch_point.branchable,
    }


def branch_point_from_payload(payload: object) -> BranchPoint:
    payload = _fields(payload, "branch_point", _BRANCH_POINT_FIELDS)
    kind = _string(payload["kind"], "kind")
    _require(kind == TERMINAL_KIND, f"kind must be {TERMINAL_KIND!r}")
    return BranchPoint(
        id=_id(payload["id"], "branch_point", "id"),
        pathway_id=_id(payload["pathway_id"], "pathway", "pathway_id"),
        run_id=_id(payload["run_id"], "run", "run_id"),
        created_at=format_timestamp(parse_timestamp(payload["created_at"], "created_at")),
        kind=kind,
        outcome=_outcome(payload["outcome"], "outcome"),
        branchable=_boolean(payload["branchable"], "branchable"),
    )


def check_tag(value: object) -> str:
    """Return *value* if it can be a tag: letters, digits, ``_``, ``.`` and ``-``."""
    tag = _string(value, "tag")
    _require(
        _TAG_PATTERN.fullmatch(tag) is not None,
        f"tag {tag!r} must be letters, digits, '_', '.' or '-', and not start with '.' or '-'",
    )
    return tag


def note_to_payload(note: Note) -> dict:
    return {
        "run_id": note.run_id,
        "updated_at": note.updated_at,
        "text": note.text,
        "tags": list(note.tags),
    }


def note_from_payload(payload: object) -> Note:
    payload = _fields(payload, "note", frozenset({"run_id", "updated_at", "text", "tags"}))
    tags = payload["tags"]
    _require(isinstance(tags, list), "tags must be an array")
    return Note(
        run_id=_id(payload["run_id"], "run", "run_id"),
        updated_at=format_timestamp(parse_timestamp(payload["updated_at"], "updated_at")),
        text=_string(payload["text"], "text", allow_empty=True),
        tags=tuple(sorted({check_tag(tag) for tag in tags})),
    )


@dataclass(frozen=True)
class RunSummary:
    """Command outcome fields used in comparisons and public summaries."""

    id: str
    pathway_id: str
    outcome: Outcome
    started_at: str
    duration_seconds: float | None
    return_code: int | None

    @property
    def run_id(self) -> str:
        return self.id

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "pathway_id": self.pathway_id,
            "outcome": self.outcome.value,
            "started_at": self.started_at,
            "duration_seconds": self.duration_seconds,
            "return_code": self.return_code,
        }


def run_summary_from_run(record: RunRecord) -> RunSummary:
    return RunSummary(
        id=record.id,
        pathway_id=record.pathway_id,
        outcome=record.outcome,
        started_at=record.started_at,
        duration_seconds=record.duration_seconds,
        return_code=record.return_code,
    )


@dataclass(frozen=True)
class PathwaySummary:
    id: str
    parent_pathway_id: str | None
    source_branch_point_id: str | None
    created_at: str
    reason: str = field(repr=False)
    parameters: Mapping[str, str] = field(repr=False)
    has_terminal_evidence: bool

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "parent_pathway_id": self.parent_pathway_id,
            "source_branch_point_id": self.source_branch_point_id,
            "created_at": self.created_at,
            "reason": self.reason,
            "parameters": dict(sorted(self.parameters.items())),
            "has_terminal_evidence": self.has_terminal_evidence,
        }


@dataclass(frozen=True)
class BranchPointSummary:
    id: str
    pathway_id: str
    run_id: str
    outcome: Outcome
    created_at: str
    branchable: bool

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "pathway_id": self.pathway_id,
            "run_id": self.run_id,
            "outcome": self.outcome.value,
            "created_at": self.created_at,
            "branchable": self.branchable,
        }


@dataclass(frozen=True)
class ParameterDelta:
    """Declared parameters on both sides and labels unique to either run."""

    inherited: Mapping[str, str]
    added: Mapping[str, str]
    changed: Mapping[str, Mapping[str, str]]
    source_only: Mapping[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "inherited": dict(sorted(self.inherited.items())),
            "added": dict(sorted(self.added.items())),
            "changed": {
                key: dict(sorted(value.items())) for key, value in sorted(self.changed.items())
            },
            **({"source_only": dict(sorted(self.source_only.items()))} if self.source_only else {}),
        }

    def phrase(self) -> str:
        parts = []
        for key, value in sorted(self.added.items()):
            parts.append(f"added {key}={value}")
        for key, delta in sorted(self.changed.items()):
            parts.append(f"changed {key} ({delta['source']} -> {delta['child']})")
        for key, value in sorted(self.source_only.items()):
            parts.append(f"source only {key}={value}")
        for key, value in sorted(self.inherited.items()):
            parts.append(f"inherited {key}={value}")
        return "; ".join(parts) if parts else "(none)"


@dataclass(frozen=True)
class CommandDelta:
    """How a child run's recorded command differs from its source run's.

    ``changes`` pairs the tokens that differ, as ``(source, child)``; an option before
    a changed value is kept with it. ``masked`` means at least one token was recorded
    masked, so its values could not be compared. ``absent_parameters`` are the labels
    the child run added or changed whose values do not appear in its command.
    """

    changes: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]
    masked: bool
    absent_parameters: Mapping[str, str]

    def to_dict(self, *, include_command: bool = False) -> dict:
        payload: dict = {
            "changed": bool(self.changes),
            "masked": self.masked,
            "absent_parameters": dict(sorted(self.absent_parameters.items())),
        }
        if include_command:
            payload["changes"] = [
                {"source": list(source), "child": list(child)} for source, child in self.changes
            ]
        return payload

    def phrase(self, *, include_command: bool = False) -> str:
        if not self.changes:
            return "unchanged outside masked arguments" if self.masked else "unchanged"
        if not include_command:
            return "changed (--command shows how)"
        parts = []
        for source, child in self.changes:
            before, after = " ".join(map(_shown, source)), " ".join(map(_shown, child))
            if source and child:
                parts.append(f"changed {before} -> {after}")
            else:
                parts.append(f"added {after}" if child else f"removed {before}")
        return "; ".join(parts)


def _shown(token: str) -> str:
    """Quote a token that would not read as one word on one line."""
    plain = token.isascii() and token.isprintable() and not set(token) & set(' "')
    return token if token and plain else json.dumps(token)


def command_delta(
    source: RunRecord, child: RunRecord, parameters: ParameterDelta | None = None
) -> CommandDelta:
    import difflib

    # Pairing each token with whether it was masked keeps a real "<masked>" distinct.
    before, after = (
        [(token, index in run.masked_arguments) for index, token in enumerate(run.command)]
        for run in (source, child)
    )
    changes = []
    matcher = difflib.SequenceMatcher(None, before, after, autojunk=False)
    # Matching slows down on many repeated tokens, so equal commands skip it.
    for tag, i1, i2, j1, j2 in matcher.get_opcodes() if before != after else ():
        if tag == "equal":
            continue
        if tag == "replace" and i1 and before[i1 - 1] == after[j1 - 1]:
            kept = source.command[i1 - 1].startswith("-")
            i1, j1 = i1 - kept, j1 - kept
        changes.append((source.command[i1:i2], child.command[j1:j2]))
    labels = {}
    if parameters is not None:
        labels = {**parameters.added, **{k: v["child"] for k, v in parameters.changed.items()}}
    # A masked token might hold the value, so nothing is reported as absent then.
    absent = {} if child.masked_arguments else labels
    known = {key for key, item in (child.observed or {}).items() if item.value is not None}
    return CommandDelta(
        changes=tuple(changes),
        masked=bool(source.masked_arguments or child.masked_arguments),
        absent_parameters={
            key: value
            for key, value in absent.items()
            if key not in known and not _appears(value, child.command)
        },
    )


def _appears(value: str, command: Sequence[str]) -> bool:
    """Whether *value* is in a token as a whole word or number: 4 is not in 48 or -4."""
    if _NUMBER.fullmatch(value):
        number = re.compile(rf"(?<![\w.]){_NUMBER.pattern}(?![\w.])")
        # A short option may be joined to its value, as in -b4.
        plain = (re.sub(r"^-[A-Za-z](?=[-+.0-9])", "", token) for token in command)
        return any(_same_value(value, item) for token in plain for item in number.findall(token))
    pattern = re.compile(rf"(?<![\w.]){re.escape(value)}(?!\w|\.\w)")
    return not value or any(pattern.search(token) for token in command)


@dataclass(frozen=True)
class ObservedDelta:
    """How the values observed for two runs differ, by parameter key.

    ``changed`` and ``unchanged`` hold keys observed in both runs. A value is unchanged
    when its text and type are, and ``changed`` names the types where those differ.
    ``unknown`` holds keys that at least one run did not observe, and those whose text is
    the same while only one run has its type. ``remapped`` names keys read from a
    different source in each run. ``contradicted`` holds the child run's labels that
    differ from what it observed.
    """

    changed: Mapping[str, Mapping[str, str]]
    unchanged: Mapping[str, str]
    unknown: Mapping[str, Mapping[str, str | None]]
    remapped: tuple[str, ...]
    contradicted: Mapping[str, Mapping[str, str]]

    def to_dict(self) -> dict:
        return {
            "changed": {key: dict(value) for key, value in sorted(self.changed.items())},
            "unchanged": dict(sorted(self.unchanged.items())),
            "unknown": {key: dict(value) for key, value in sorted(self.unknown.items())},
            "remapped": list(self.remapped),
            "contradicted": {k: dict(value) for k, value in sorted(self.contradicted.items())},
        }

    def phrase(self) -> str:
        parts = []
        for key, value in sorted(self.changed.items()):
            before, after = (
                _shown(value[side]) + (f" as {value[f'{side}_type']}" if len(value) > 2 else "")
                for side in ("source", "child")
            )
            parts.append(f"changed {key} ({before} -> {after})")
        for key, sides in sorted(self.unknown.items()):
            before, after = (
                "not observed" if side is None else _shown(side)
                for side in (sides["source"], sides["child"])
            )
            parts.append(f"unknown {key} ({before} -> {after})")
        remapped = set(self.remapped)
        for key, reading in sorted(self.unchanged.items()):
            entry = f"{key}={_shown(reading)}"
            if key in remapped:
                parts.append(f"{entry} (same value, different source)")
            else:
                parts.append(f"unchanged {entry}")
        parts += [
            f"{key} was read from a different source"
            for key in self.remapped
            if key not in self.unchanged
        ]
        return "; ".join(parts) if parts else "(none)"


def observed_delta(source: RunRecord, child: RunRecord) -> ObservedDelta | None:
    """Compare what two runs observed, or return None when neither has a mapping."""
    if source.observed is None and child.observed is None:
        return None
    before, after = source.observed or {}, child.observed or {}
    changed: dict[str, dict[str, str]] = {}
    unchanged: dict[str, str] = {}
    unknown: dict[str, dict[str, str | None]] = {}
    for key in sorted(before.keys() | after.keys()):
        (old, was), (new, now) = (
            (side[key].value, side[key].type) if key in side else (None, None)
            for side in (before, after)
        )
        # Text without a type may or may not be the value that a type gives. Only a
        # development version recorded a file's value without one.
        untyped = (was is None) != (now is None) or (
            was is None
            and all(
                key in side and side[key].source.startswith("file:") for side in (before, after)
            )
        )
        if old is None or new is None or (untyped and _same_value(old, new)):
            unknown[key] = {"source": old, "child": new}
        elif was is not None and now is not None and was != now:
            changed[key] = {"source": old, "child": new, "source_type": was, "child_type": now}
        elif old == new:
            unchanged[key] = new
        else:
            changed[key] = {"source": old, "child": new}
    return ObservedDelta(
        changed=changed,
        unchanged=unchanged,
        unknown=unknown,
        remapped=tuple(
            key
            for key in sorted(before.keys() & after.keys())
            if before[key].source != after[key].source
        ),
        contradicted=contradicted_labels(child),
    )


def contradicted_labels(record: RunRecord) -> dict[str, dict[str, str]]:
    """Labels that disagree with this run's own observations."""
    contradicted = {}
    for key, item in (record.observed or {}).items():
        value, kind = item.value, item.type
        if value is None or key not in record.declared_parameters:
            continue
        label = record.declared_parameters[key]
        text = label.lower() if kind in ("bool", "numpy.bool") else label
        if text != value and (kind in ("str", "numpy.str_") or not _same_value(text, value)):
            contradicted[key] = {"label": label, "observed": value}
    return contradicted


_NUMBER = re.compile(r"[-+]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?")
_PADDED = re.compile(r"[-+]?0[0-9]")


def _same_value(one: str, other: str) -> bool:
    """Whether two texts are equal or exactly the same number. 00123 is not a number."""
    if one == other:
        return True
    number = _decimal(one)
    return number is not None and number == _decimal(other)


@dataclass(frozen=True)
class ContextDelta:
    """How the launch context two runs recorded differs.

    ``changed`` maps each recorded fact that differs to its ``source`` and ``child``
    values, None where that run did not record it. A file's value is its SHA-256. It is
    empty unless both runs recorded context. ``both_dirty`` means both work trees had
    uncommitted changes, which a revision does not describe.
    """

    source_recorded: bool
    child_recorded: bool
    changed: Mapping[str, Mapping[str, str | None]]
    both_dirty: bool

    def to_dict(self) -> dict:
        return {
            "source_recorded": self.source_recorded,
            "child_recorded": self.child_recorded,
            "changed": {key: dict(value) for key, value in sorted(self.changed.items())},
            "both_dirty": self.both_dirty,
        }

    def phrase(self) -> str:
        if not (self.source_recorded and self.child_recorded):
            if self.source_recorded or self.child_recorded:
                return f"recorded only for the {'source' if self.source_recorded else 'child'} run"
            return "not recorded"
        parts = []
        for key, value in sorted(self.changed.items()):
            before, after = (
                "not recorded" if side is None else side[:12] if len(side) >= 40 else side
                for side in (value["source"], value["child"])
            )
            parts.append(f"changed {_shown(key)} ({before} -> {after})")
        if self.both_dirty:
            parts.append("both runs had uncommitted changes, which are not compared")
        return "; ".join(parts) if parts else "unchanged"


def context_delta(source: RunContext | None, child: RunContext | None) -> ContextDelta:
    before, after = _context_facts(source), _context_facts(child)
    both = source is not None and child is not None
    return ContextDelta(
        source_recorded=source is not None,
        child_recorded=child is not None,
        changed={
            key: {"source": before.get(key), "child": after.get(key)}
            for key in before.keys() | after.keys()
            if both and before.get(key) != after.get(key)
        },
        both_dirty=both and before.get("git.dirty") == after.get("git.dirty") == "true",
    )


def _context_facts(context: RunContext | None) -> dict[str, str]:
    if context is None:
        return {}
    facts = {f"platform.{key}": value for key, value in (context.platform or {}).items()}
    if context.git_revision is not None:
        facts["git.revision"] = context.git_revision
    if context.git_dirty is not None:
        facts["git.dirty"] = str(context.git_dirty).lower()
    facts.update((f"file:{name}", digest.sha256) for name, digest in context.files.items())
    return facts


@dataclass(frozen=True)
class StreamDelta:
    """Comparison of original stream bytes. Missing capture makes a change unknown."""

    before_bytes: int | None
    after_bytes: int | None
    changed: bool | None

    def to_dict(self) -> dict:
        return asdict(self)

    def phrase(self) -> str:
        if self.changed is None:
            return "unknown (capture missing)"
        state = "changed" if self.changed else "unchanged"
        return f"{state} ({self.before_bytes} -> {self.after_bytes} bytes)"


def output_delta(before: RunRecord, after: RunRecord) -> dict[str, StreamDelta]:
    """Compare sizes and hashes after the caller has verified both runs' logs."""
    result = {}
    for stream, size, digest, new_size, new_digest in (
        (
            "stdout",
            before.stdout_bytes,
            before.stdout_sha256,
            after.stdout_bytes,
            after.stdout_sha256,
        ),
        (
            "stderr",
            before.stderr_bytes,
            before.stderr_sha256,
            after.stderr_bytes,
            after.stderr_sha256,
        ),
    ):
        changed = None
        if digest is not None and new_digest is not None:
            changed = size != new_size or digest != new_digest
        result[stream] = StreamDelta(size, new_size, changed)
    return result


RunRelationship = Literal["same_pathway", "left_from_right", "right_from_left", "no_direct_branch"]


@dataclass(frozen=True)
class RunComparison:
    """Two finished runs in caller order. Their relationship is recorded separately.

    Labels and observations are grouped by name only. A masked command cannot
    be compared. The text and JSON views omit context values and file names.
    """

    left: RunSummary
    right: RunSummary
    relationship: RunRelationship
    parameters: Mapping[str, tuple[str, ...]]
    command: CommandDelta | None = field(repr=False)
    observed: Mapping[str, tuple[str, ...]] | None
    context: ContextDelta = field(repr=False)
    output: Mapping[str, StreamDelta]

    def _context_names(self, *, missing: bool) -> tuple[str, ...]:
        names = {
            "files" if name.startswith("file:") else name
            for name, sides in self.context.changed.items()
            if (None in sides.values()) == missing
        }
        return tuple(sorted(names))

    @property
    def changed_context(self) -> tuple[str, ...]:
        """Facts measured on both sides that differ, grouping file names together."""
        return self._context_names(missing=False)

    @property
    def unknown_context(self) -> tuple[str, ...]:
        """Facts present on one side only when both runs recorded context."""
        return self._context_names(missing=True)

    def to_dict(self, *, include_command: bool = False) -> dict:
        command: dict = {
            "masked": self.command is None,
            "changed": bool(self.command.changes) if self.command else None,
        }
        if self.command and include_command:
            command["changes"] = [
                {"left": list(a), "right": list(b)} for a, b in self.command.changes
            ]
        return {
            "left": self.left.to_dict(),
            "right": self.right.to_dict(),
            "relationship": self.relationship,
            "parameters": {k: list(v) for k, v in self.parameters.items()},
            "command": command,
            "observed": {k: list(v) for k, v in self.observed.items()} if self.observed else None,
            "context": {
                "left_recorded": self.context.source_recorded,
                "right_recorded": self.context.child_recorded,
                "both_dirty": self.context.both_dirty,
                "changed": list(self.changed_context),
                "unknown": list(self.unknown_context),
            },
            "output": {k: v.to_dict() for k, v in self.output.items()},
        }


@dataclass(frozen=True)
class ChildComparison:
    """Comparison of one child pathway with its source run."""

    pathway_id: str
    reason: str = field(repr=False)
    source_branch_point_id: str
    parameters: ParameterDelta = field(repr=False)
    source_run: RunSummary
    child_run: RunSummary | None
    run_parameters: ParameterDelta | None = field(repr=False)
    missing_evidence: bool
    command: CommandDelta | None = field(default=None, repr=False)
    context: ContextDelta | None = field(default=None, repr=False)
    observed: ObservedDelta | None = field(default=None, repr=False)
    output: Mapping[str, StreamDelta] | None = None

    def to_dict(self, *, include_command: bool = False) -> dict:
        command, context = self.command, self.context
        return {
            "pathway_id": self.pathway_id,
            "reason": self.reason,
            "source_branch_point_id": self.source_branch_point_id,
            "parameters": self.parameters.to_dict(),
            "source_run": self.source_run.to_dict(),
            "child_run": self.child_run.to_dict() if self.child_run else None,
            "run_parameters": (self.run_parameters.to_dict() if self.run_parameters else None),
            "command": (command.to_dict(include_command=include_command) if command else None),
            "context": context.to_dict() if context else None,
            "observed": self.observed.to_dict() if self.observed else None,
            "output": {k: v.to_dict() for k, v in self.output.items()} if self.output else None,
            "missing_evidence": self.missing_evidence,
        }


@dataclass(frozen=True)
class ComparisonResult:
    """Comparison state and every child associated with a source branch point."""

    state: ComparisonState
    source_branch_point_id: str
    source_pathway_id: str
    source_run: RunSummary
    children: tuple[ChildComparison, ...]

    def to_dict(self, *, include_command: bool = False) -> dict:
        return {
            "state": self.state.value,
            "source_branch_point_id": self.source_branch_point_id,
            "source_pathway_id": self.source_pathway_id,
            "source_run": self.source_run.to_dict(),
            "children": [child.to_dict(include_command=include_command) for child in self.children],
        }
