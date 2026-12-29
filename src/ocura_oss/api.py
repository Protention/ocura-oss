# SPDX-License-Identifier: Apache-2.0

"""Supported programmatic workflows for Ocura OSS."""

from __future__ import annotations

import functools
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ocura_oss import branching, logstorage, model, runner
from ocura_oss.demo import DemoReport
from ocura_oss.demo import run_demo as _run_demo
from ocura_oss.errors import with_execution
from ocura_oss.model import ComparisonResult, Ledger, Pathway, RunComparison
from ocura_oss.runner import RunExecution
from ocura_oss.store import RecoveredAttempt, StateVerification, Store, StoreError

_Root = os.PathLike[str] | str | None


@dataclass(frozen=True)
class Initialization:
    """State created by :func:`initialize`."""

    root: Path
    ledger: Ledger
    pathway: Pathway


def initialize(root: _Root = None, *, name: str = "ocura-oss") -> Initialization:
    """Create one ledger and its default pathway under a project root.

    The operation refuses to replace an existing ``.ocura-oss/`` directory.
    When *root* is omitted, the current working directory is used.
    """
    store = Store(root)
    ledger, pathway = store.initialize_state(name=name)
    return Initialization(root=store.root, ledger=ledger, pathway=pathway)


def run(
    command: Sequence[str],
    *,
    root: _Root = None,
    pathway_id: str | None = None,
    source_branch_point_id: str | None = None,
    reason: str | None = None,
    parameters: Mapping[str, str] | None = None,
    mirror: bool = False,
    capture: bool = True,
    compress: bool | None = None,
    compression_min_bytes: int = logstorage.DEFAULT_MIN_BYTES,
    masked_arguments: Iterable[int] = (),
    substitute: bool = False,
    context: bool = False,
    context_files: Iterable[os.PathLike[str] | str] = (),
    observe: bool = False,
    observe_sha256: str | None = None,
    minimal: bool = False,
    _started: Callable[[model.Attempt], None] | None = None,
) -> RunExecution:
    """Run a trusted local command and record terminal evidence.

    The ledger's default pathway is used when *pathway_id* is omitted. A command
    failure is represented by the returned run's outcome and does not raise
    an exception. Invalid state or input raises :class:`StoreError`.

    With ``minimal=True`` every command token is masked, capture and mirroring are
    disabled, and only the default pathway without labels can be used. This excludes
    context, substitution, new branches and observations. IDs, outcome, timing and
    token count remain. The child still receives the complete command.

    Pass ``observe=True`` to require a matching ``ocura-oss.toml`` section
    and record its mapped values. Otherwise the file is skipped. With observation
    enabled, ``observe_sha256`` checks the exact mapping bytes against a digest
    supplied by the caller before any mapped values are read.
    Pass ``capture=False`` to retain no stdout or stderr; the run then records
    that it has no logs. *masked_arguments* lists zero-based positions in
    *command* whose values are replaced by a placeholder in every record. The
    command still receives the real values.

    Logs stay raw unless ``compress=True``, or ``compress`` is left as ``None`` and
    the project's ``compress`` setting is ``on``: completed logs of at least
    ``compression_min_bytes`` (default 1 MiB) are then losslessly compressed once,
    when this saves at least ten percent. Read original output with
    ``Store.read_verified_log()``. Storage errors appear in the returned
    ``storage_warnings`` and do not change the command's recorded outcome.

    The run records its pathway's effective parameters together with
    *parameters*, which wins for a key both name. With ``substitute=True``,
    ``{KEY}`` in a command token is replaced by the value recorded for that
    key. ``context=True`` records the
    platform and git state at launch; *context_files* names files whose size
    and digest are recorded. Neither is captured unless requested.

    With ``source_branch_point_id`` and a nonblank ``reason``, create a child
    pathway from that verified source, then run the command there. This conflicts
    with ``pathway_id``. *parameters* supplies the child's overrides of the source
    pathway's parameters; source-run-only labels are not inherited. The result is
    the same ``RunExecution`` as an ordinary run. The child is created only after
    the run's inputs are checked. A later storage or execution failure can leave it
    in place. Its identity is retained in ``StoreError.ids``; inspect it before
    deciding whether to continue explicitly with ``pathway_id``. Repeating the
    combined call creates another child.
    """
    known_ids: dict[str, str] = {}
    if isinstance(parameters, Mapping):
        parameters = dict(parameters)
    try:
        if source_branch_point_id is None and reason is not None:
            raise StoreError("reason requires source_branch_point_id", code="invalid_input")
        if source_branch_point_id is not None:
            if pathway_id is not None:
                raise StoreError(
                    "source_branch_point_id cannot be combined with pathway_id",
                    code="invalid_input",
                )
            if not model.is_valid_id(source_branch_point_id, "branch_point"):
                raise StoreError(
                    "source_branch_point_id must be a full branch point id", code="invalid_input"
                )
            if not isinstance(reason, str) or not reason.strip():
                raise StoreError(
                    "source_branch_point_id requires a nonblank reason", code="invalid_input"
                )
            known_ids["source_branch_point_id"] = source_branch_point_id
        store = _required_store(root)
        store.upgrade_if_enabled()
        if compress is None:
            compress = store.setting("compress") == "on"
        create_child = None
        if source_branch_point_id is None:
            selected_pathway = (
                store.load_ledger().default_pathway_id if pathway_id is None else pathway_id
            )
        else:
            source, _source_run, parent = branching.load_verified_source(
                store, source_branch_point_id
            )
            selected_pathway = parent.id
            assert isinstance(reason, str)
            create_child = functools.partial(
                branching.create_child_pathway,
                store,
                source_branch_point=source,
                source_pathway=parent,
                reason=reason,
                overrides={} if parameters is None else parameters,
            )
    except (StoreError, OSError, model.ValidationError) as exc:
        raise with_execution(exc, "not_started", known_ids)  # noqa: B904 - it sets the cause
    try:
        return runner.run_command(
            store,
            pathway_id=selected_pathway,
            argv=command,
            declared_parameters={} if parameters is None else parameters,
            mirror=mirror,
            capture=capture,
            compress=compress,
            compression_min_bytes=compression_min_bytes,
            masked_arguments=masked_arguments,
            substitute=substitute,
            context=context,
            context_files=context_files,
            observe_values=observe,
            observe_sha256=observe_sha256,
            minimal=minimal,
            create_pathway=create_child,
            started=_started,
        )
    except StoreError as exc:
        exc.ids = {**known_ids, **exc.ids}
        raise


def branch(
    source_branch_point_id: str,
    *,
    reason: str,
    root: _Root = None,
    parameters: Mapping[str, str] | None = None,
) -> Pathway:
    """Create a metadata-only child pathway from verified terminal evidence."""
    store = _required_store(root)
    store.upgrade_if_enabled()
    source_branch_point, _source_run, source_pathway = branching.load_verified_source(
        store, source_branch_point_id
    )
    return branching.create_child_pathway(
        store,
        source_branch_point=source_branch_point,
        source_pathway=source_pathway,
        reason=reason,
        overrides={} if parameters is None else parameters,
    )


def compare(source_branch_point_id: str | None = None, *, root: _Root = None) -> ComparisonResult:
    """Compare a verified source run with child pathway evidence.

    Omitting the source selects the newest branch point referenced by
    a child pathway after the complete state passes verification. A state with
    no child pathways selects its newest terminal branch point.
    """
    store = _required_store(root)
    return branching.compare(store, source_branch_point_id)


def compare_runs(left_run_id: str, right_run_id: str, *, root: _Root = None) -> RunComparison:
    """Compare two different finished runs by full ID, in the order given.

    Check their records, lineage and captured logs. No branch is required.
    """
    return branching.compare_runs(_required_store(root), left_run_id, right_run_id)


def verify(root: _Root = None, *, against: Iterable[str] | None = None) -> StateVerification:
    """Recheck every state record and every log referenced by a recorded run.

    Pass *against* a manifest retained from an earlier verification to also
    require that each of its records is still present and unchanged.
    """
    return _required_store(root).verify_state(against=against)


def recover(root: _Root = None) -> tuple[RecoveredAttempt, ...]:
    """Close every attempt whose recording process stopped before finalizing it.

    An attempt with no recorded outcome becomes an ``abandoned`` run. Attempts
    that a live process is still recording are left alone.
    """
    return _required_store(root).recover()


def run_demo(root: os.PathLike[str] | str) -> DemoReport:
    """Run the retained demonstration in a new directory."""
    return _run_demo(Path(root))


def _required_store(root: _Root) -> Store:
    store = Store(root)
    store.require()
    return store
