# SPDX-License-Identifier: Apache-2.0

"""Direct process launch, binary log capture, timing, and terminal evidence."""

from __future__ import annotations

import contextlib
import datetime
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import chain
from typing import BinaryIO

from ocura_oss import logstorage, model, observe, supervise
from ocura_oss.context import capture as capture_context
from ocura_oss.errors import ExecutionState, classify_os_error, with_execution
from ocura_oss.store import (
    STATE_DIR_NAME,
    Store,
    StoreError,
    _validate_compression_min_bytes,
    size_and_sha256,
)

_PUMP_CHUNK = 65536
_STOP_TIMEOUT = 5.0

_LAUNCH_CATEGORIES: tuple[tuple[type[BaseException], str], ...] = (
    (FileNotFoundError, "executable_not_found"),
    (PermissionError, "permission_denied"),
    (NotADirectoryError, "not_a_directory"),
    (ValueError, "invalid_argument"),
)


@dataclass(frozen=True)
class RunExecution:
    """Run and terminal branch point produced by one command attempt."""

    record: model.RunRecord
    branch_point: model.BranchPoint
    storage_warnings: tuple[str, ...] = ()


def categorize_launch_error(exc: BaseException) -> str:
    for exception_type, category in _LAUNCH_CATEGORIES:
        if isinstance(exc, exception_type):
            return category
    return "os_error"


def run_command(
    store: Store,
    *,
    pathway_id: str,
    argv: Sequence[str],
    declared_parameters: Mapping[str, str],
    mirror: bool = False,
    capture: bool = True,
    compress: bool = False,
    compression_min_bytes: int = logstorage.DEFAULT_MIN_BYTES,
    masked_arguments: Iterable[int] = (),
    substitute: bool = False,
    context: bool = False,
    context_files: Iterable[os.PathLike[str] | str] = (),
    observe_values: bool = False,
    observe_sha256: str | None = None,
    minimal: bool = False,
    create_pathway: Callable[[], model.Pathway] | None = None,
    started: Callable[[model.Attempt], None] | None = None,
    now: Callable[[], datetime.datetime] | None = None,
    monotonic: Callable[[], float] | None = None,
) -> RunExecution:
    """Run one command directly and persist its terminal evidence.

    The command runs with shell=False, cwd set to the project root, and the
    caller's inherited environment. No environment keys or values are
    serialized into records, except variables the project maps in
    ``ocura-oss.toml``, as :mod:`ocura_oss.observe` describes. Pass
    ``observe_values=True`` to require a mapping and record its values.
    By default the file is skipped. A minimal run masks all tokens and
    disables capture and mirroring before the attempt is journaled.

    When ``mirror`` is true the command's stdout/stderr are echoed to the
    terminal. When ``capture`` is false no output is retained and the run
    records that it has no logs. ``masked_arguments`` names command token
    positions whose values are replaced by a placeholder in every record; the
    command itself still receives them.

    With ``compress``, completed logs at least ``compression_min_bytes`` large
    are compressed once when this run finishes, if gzip saves at least ten
    percent. Compression failures are returned in ``storage_warnings`` without
    changing the recorded command's outcome.

    The run records its pathway's effective parameters as its own labels;
    ``declared_parameters`` adds to them and wins for a key both name. When
    ``substitute`` is true, ``{KEY}`` in a command token is replaced by that
    label's value.
    ``context`` records the platform and git state at launch, and
    ``context_files`` records the size and digest of each named file.
    ``create_pathway`` is called once these inputs are prepared, and the run is
    recorded on the pathway it returns; ``pathway_id`` then supplies the labels.
    ``started`` is called with the attempt once its command is running, from where a
    stop request is recorded.

    The attempt is journaled before the command launches. A Ctrl+C
    interruption stops the command and is recorded as an ``interrupted``
    run and branch point. If this process stops before it can finalize, the
    journal entry remains and :meth:`Store.recover` closes the attempt as
    ``abandoned``; on Windows and Linux the command is then ended by the
    operating system, as :mod:`ocura_oss.supervise` describes.
    """
    execution: ExecutionState = "not_started"
    ids: dict[str, str] = {}
    try:
        clock = now or model.utc_now
        counter = monotonic or time.monotonic
        _validate_compression_min_bytes(compression_min_bytes)
        if not isinstance(compress, bool):
            raise StoreError("compress must be a boolean", code="invalid_input")
        if not isinstance(minimal, bool):
            raise StoreError("minimal must be a boolean", code="invalid_input")
        if not isinstance(observe_values, bool):
            raise StoreError("observe must be a boolean", code="invalid_input")
        if observe_sha256 is not None and not observe_values:
            raise StoreError("a mapping digest requires --observe", code="invalid_input")
        if isinstance(argv, (str, bytes)):
            raise StoreError(
                "command must be a sequence of argument tokens, not a string", code="invalid_input"
            )
        try:
            tokens = tuple(argv)
        except TypeError:
            tokens = ()
        if not tokens or not all(isinstance(token, str) and token for token in tokens):
            raise StoreError(
                "command must be a nonempty sequence of nonempty strings", code="invalid_input"
            )
        declared = model.validate_parameters(declared_parameters)
        pathway = store.load_pathway(pathway_id)
        parameters = {**pathway.parameters, **declared}
        if minimal:
            if (
                parameters
                or create_pathway is not None
                or pathway_id != store.load_ledger().default_pathway_id
                or substitute
                or context
                or observe_values
                or any(True for _ in context_files)
            ):
                raise StoreError(
                    "minimal recording needs an unlabeled default pathway without a branch,"
                    " substitution, context or observations",
                    code="invalid_input",
                )
            # Still validate explicitly supplied positions, even in minimal mode.
            masked_arguments = chain(masked_arguments, range(len(tokens)))
            capture = mirror = False
        try:
            if substitute:
                tokens, _used = model.substitute_parameters(tokens, parameters)
            recorded_command, masked = model.mask_command(tokens, masked_arguments)
        except model.ValidationError as exc:
            raise StoreError(str(exc), code="invalid_input") from exc
        reading = (
            observe.capture(store, tokens, masked, expected_sha256=observe_sha256)
            if observe_values
            else None
        )
        if observe_values and reading is None:
            raise StoreError(
                "observation requested but no matching nonempty section in ocura-oss.toml",
                code="invalid_input",
            )
        run_context = (
            None
            if minimal
            else capture_context(store.root, environment=context, files=context_files)
        )
        if create_pathway is not None:
            pathway = create_pathway()
            ids["pathway_id"] = pathway.id

        run_id = model.make_id("run")
        branch_point_id = model.make_id("branch_point")
        stdout_path = store.logs_dir / f"{run_id}.stdout.log"
        stderr_path = store.logs_dir / f"{run_id}.stderr.log"
        stdout_log = f"{STATE_DIR_NAME}/logs/{stdout_path.name}" if capture else None
        stderr_log = f"{STATE_DIR_NAME}/logs/{stderr_path.name}" if capture else None
        output_capture = model.OutputCapture.FULL if capture else model.OutputCapture.NONE

        started_at = clock()
        attempt = model.Attempt(
            id=run_id,
            pathway_id=pathway.id,
            branch_point_id=branch_point_id,
            started_at=model.format_timestamp(started_at),
            declared_parameters=parameters,
            command=recorded_command,
            stdout_log=stdout_log,
            stderr_log=stderr_log,
            output_capture=output_capture,
            masked_arguments=masked,
            context=run_context,
            observed=reading.observed if reading else None,
        )
        ids = {"run_id": run_id, "branch_point_id": branch_point_id, "pathway_id": pathway.id}
        storage_warnings: tuple[str, ...] = ()
        with (
            store._recording(attempt),
            supervise.stops_held() as stopped,
            observe.reporting(reading) as launch,
            contextlib.ExitStack() as logs,
        ):
            stdout_handle: BinaryIO | None = None
            stderr_handle: BinaryIO | None = None
            if capture:
                try:
                    stdout_handle = logs.enter_context(
                        open(stdout_path, "xb", opener=logstorage.private_opener)
                    )
                    stderr_handle = logs.enter_context(
                        open(stderr_path, "xb", opener=logstorage.private_opener)
                    )
                except OSError as exc:
                    # Only the first open could have succeeded. Never remove
                    # another file that prevented either exclusive create.
                    logs.close()
                    if stdout_handle is not None:
                        with contextlib.suppress(OSError):
                            stdout_path.unlink(missing_ok=True)
                    store._remove_attempt(attempt.id)
                    detail = exc.strerror or exc.__class__.__name__
                    raise StoreError(
                        f"cannot create log files under {STATE_DIR_NAME}/logs/: {detail}",
                        code=classify_os_error(exc),
                    ) from exc
            started_counter = counter()
            execution = "unknown"
            return_code, launch_category, interrupted = _execute(
                tokens,
                store,
                stdout_handle,
                stderr_handle,
                mirror,
                launch,
                None if started is None else lambda: started(attempt),
                stopped,
            )
            logs.close()
            duration = max(counter() - started_counter, 0.0)
            finished_at = clock()

            if interrupted:
                outcome = model.Outcome.INTERRUPTED
                launch_category = "interrupted"
                return_code = None
            elif launch_category is not None:
                outcome = model.Outcome.LAUNCH_FAILED
            elif return_code == 0:
                outcome = model.Outcome.PASSED
            else:
                outcome = model.Outcome.FAILED

            stdout_size, stdout_digest = size_and_sha256(stdout_path) if capture else (None, None)
            stderr_size, stderr_digest = size_and_sha256(stderr_path) if capture else (None, None)
            record = model.RunRecord(
                id=run_id,
                pathway_id=pathway.id,
                started_at=attempt.started_at,
                finished_at=model.format_timestamp(finished_at),
                duration_seconds=round(duration, 6),
                outcome=outcome,
                return_code=return_code,
                launch_error_category=launch_category,
                declared_parameters=parameters,
                command=recorded_command,
                stdout_log=stdout_log,
                stderr_log=stderr_log,
                stdout_bytes=stdout_size,
                stderr_bytes=stderr_size,
                stdout_sha256=stdout_digest,
                stderr_sha256=stderr_digest,
                output_capture=output_capture,
                masked_arguments=masked,
                context=run_context,
                observed=launch.observed(),
            )
            store._save_run(record)
            branch_point = model.BranchPoint(
                id=branch_point_id,
                pathway_id=pathway.id,
                run_id=record.id,
                created_at=model.format_timestamp(finished_at),
                kind=model.TERMINAL_KIND,
                outcome=outcome,
                branchable=True,
            )
            store._save_branch_point(branch_point)
            execution = "recorded"
            # Only our own finalized streams are considered. The run is already
            # durable, so recovery never treats compressed output as an absent
            # unfinished log. The attempt lock still excludes manual maintenance.
            if capture and compress:
                try:
                    store._change_run_storage(
                        record, min_bytes=compression_min_bytes, eligible_only=True
                    )
                except StoreError as exc:
                    storage_warnings = (f"log compression failed: {exc}",)
                except KeyboardInterrupt:
                    # A stop request ends this optional step, not the finished run.
                    storage_warnings = ("log compression stopped; `compress` can finish it",)
            # Last, and while still holding the attempt's lock: a reader then sees
            # either a live attempt or a complete run and branch point.
            store._remove_attempt(attempt.id)
        return RunExecution(
            record=record, branch_point=branch_point, storage_warnings=storage_warnings
        )
    except (StoreError, model.ValidationError, OSError) as exc:
        raise with_execution(exc, execution, ids)  # noqa: B904 - it sets the cause


def _execute(
    tokens: tuple[str, ...],
    store: Store,
    stdout_handle: BinaryIO | None,
    stderr_handle: BinaryIO | None,
    mirror: bool,
    launch: observe.Launch | None = None,
    started: Callable[[], None] | None = None,
    stopped: Callable[[], bool] = lambda: False,
) -> tuple[int | None, str | None, bool]:
    """Launch the process, drain its output, and normalize how it ended.

    A missing log handle means that stream is not retained. *stopped* says whether a
    stop request was held back during the launch, and holds back no more. Returns
    ``(return_code, launch_category, interrupted)``.
    """
    echo_out = getattr(sys.stdout, "buffer", None) if mirror else None
    echo_err = getattr(sys.stderr, "buffer", None) if mirror else None
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "flush"):
            stream.flush()

    tether = supervise.Tether()
    try:
        process = tether.launch(
            list(tokens),
            cwd=str(store.root),
            env=launch.environment if launch else None,
            stdout=subprocess.PIPE if mirror else (stdout_handle or subprocess.DEVNULL),
            stderr=subprocess.PIPE if mirror else (stderr_handle or subprocess.DEVNULL),
            shell=False,
        )
    except (OSError, ValueError) as exc:
        return None, categorize_launch_error(exc), stopped()
    if launch is not None:
        launch.process = process.pid

    interrupted = False
    finished = False
    return_code: int | None = None
    pumps: list[threading.Thread] = []
    if mirror:
        assert process.stdout is not None and process.stderr is not None
        pumps.append(
            threading.Thread(
                target=_pump, args=(process.stdout, stdout_handle, echo_out), daemon=True
            )
        )
        pumps.append(
            threading.Thread(
                target=_pump, args=(process.stderr, stderr_handle, echo_err), daemon=True
            )
        )
        for thread in pumps:
            thread.start()

    try:
        if stopped():
            raise KeyboardInterrupt
        if started is not None:
            started()
        return_code = _wait_for(process)
        finished = True
    except KeyboardInterrupt:
        # Stop requests can arrive between polls, not only during a sleep.
        interrupted = True
        finished = False
        _stop_process(process)
        return_code = None
    finally:
        # First, so that nothing the command started still holds the output pipes.
        tether.release(command_finished=finished)
        for thread in pumps:
            thread.join(timeout=_STOP_TIMEOUT)
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                with contextlib.suppress(OSError, ValueError):
                    stream.close()

    return return_code, None, interrupted


def _wait_for(process: subprocess.Popen) -> int:
    """Poll until the process exits, in short sleeps so a stop request is noticed.

    A timed ``Popen.wait`` is avoided: on Windows before Python 3.11.9 and 3.12.3, an
    interrupt that lands in one waits for the command without limit. This loop keeps
    its own frame because Python 3.11 and 3.12 can miss a handler in the same function
    when an interrupt lands on the jump back to the loop's start.
    """
    pause = 0.0005
    while (code := process.poll()) is None:
        time.sleep(pause)
        pause = min(pause * 2, 0.05)
    return code


def _stop_process(process: subprocess.Popen) -> None:
    with contextlib.suppress(OSError):
        process.terminate()
    try:
        process.wait(timeout=_STOP_TIMEOUT)
    except Exception:  # noqa: BLE001 - a stuck child must never block evidence
        with contextlib.suppress(OSError):
            process.kill()
        with contextlib.suppress(Exception):
            process.wait(timeout=_STOP_TIMEOUT)


def _pump(source: BinaryIO, sink: BinaryIO | None, echo: BinaryIO | None) -> None:
    """Copy one output stream to its log file and, optionally, the console.

    Each read returns what the command has written so far: ``source.read`` would
    hold output back until a whole chunk had arrived or the command had exited.
    """
    try:
        while chunk := os.read(source.fileno(), _PUMP_CHUNK):
            if sink is not None:
                try:
                    sink.write(chunk)
                    sink.flush()
                except (OSError, ValueError):
                    break
            if echo is not None:
                with contextlib.suppress(OSError, ValueError):
                    echo.write(chunk)
                    echo.flush()
    finally:
        with contextlib.suppress(OSError, ValueError):
            source.close()
