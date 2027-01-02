# SPDX-License-Identifier: Apache-2.0

"""Operating-system file locks that show whether a recording process is alive.

A lock is tied to an open file, so the operating system releases it when the
holder exits for any reason, including a forced kill.

A recorder holds its lock exclusively for as long as it records. A reader asks
whether a recorder is alive by taking the same lock shared: that succeeds
unless an exclusive holder exists, and any number of readers can hold it at
once. One reader's probe therefore never looks like a recorder to another.

Outside Windows the recorded command inherits the lock. Should its recorder be
killed, the lock lasts until the command has ended too.

Locks are advisory and reliable on local filesystems only.
"""

from __future__ import annotations

import contextlib
import errno
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path

_WAIT_STEP = 0.01
_WAIT_LIMIT = 10.0
_REMOVE_LIMIT = 2.0
_READER_GRACE = 0.25


class LockUnavailable(OSError):
    """The system refused a lock for a reason other than another holder."""


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    # msvcrt.locking can only lock exclusively, so the shared probe needs
    # LockFileEx. Both kinds go through it to keep one lock implementation.
    _FAIL_IMMEDIATELY = 0x1
    _EXCLUSIVE = 0x2
    _LOCK_BUSY = (33, 997)  # ERROR_LOCK_VIOLATION, ERROR_IO_PENDING

    class _Overlapped(ctypes.Structure):
        _fields_ = (
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        )

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.LockFileEx.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    )
    _kernel32.LockFileEx.restype = wintypes.BOOL
    _kernel32.UnlockFileEx.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    )
    _kernel32.UnlockFileEx.restype = wintypes.BOOL

    def _try_lock(descriptor: int, *, shared: bool = False) -> bool:
        flags = _FAIL_IMMEDIATELY | (0 if shared else _EXCLUSIVE)
        if _kernel32.LockFileEx(
            msvcrt.get_osfhandle(descriptor), flags, 0, 1, 0, ctypes.byref(_Overlapped())
        ):
            return True
        error = ctypes.get_last_error()
        if error in _LOCK_BUSY:
            return False
        raise LockUnavailable(0, ctypes.FormatError(error), None, error)

    def _unlock(descriptor: int) -> None:
        _kernel32.UnlockFileEx(
            msvcrt.get_osfhandle(descriptor), 0, 1, 0, ctypes.byref(_Overlapped())
        )

    def _is_current(descriptor: int, path: Path) -> bool:
        # Windows refuses to remove a file that is open, so the name still
        # refers to the file this descriptor locked.
        return True

    def _release(descriptor: int, path: Path) -> None:
        _unlock(descriptor)
        os.close(descriptor)
        # A reader probing this lock holds the file open for an instant, and
        # Windows will not remove it until that reader lets go.
        deadline = time.monotonic() + _REMOVE_LIMIT
        while True:
            try:
                os.unlink(path)
            except FileNotFoundError:
                return
            except OSError:
                if time.monotonic() > deadline:
                    return
                time.sleep(_WAIT_STEP)
            else:
                return

else:
    import fcntl

    _LOCK_BUSY = (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES)

    def _try_lock(descriptor: int, *, shared: bool = False) -> bool:
        kind = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        try:
            fcntl.flock(descriptor, kind | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in _LOCK_BUSY:
                return False
            raise LockUnavailable(exc.errno, exc.strerror) from exc
        return True

    def _unlock(descriptor: int) -> None:
        with contextlib.suppress(OSError):
            fcntl.flock(descriptor, fcntl.LOCK_UN)

    def _is_current(descriptor: int, path: Path) -> bool:
        # Another process may have removed the file between our open and our
        # lock; a lock on a removed file is invisible to every later reader.
        try:
            return os.path.samestat(os.fstat(descriptor), os.stat(path))
        except OSError:
            return False

    def _release(descriptor: int, path: Path) -> None:
        # Removing the name while still holding the lock leaves no moment at
        # which the file exists unlocked.
        with contextlib.suppress(OSError):
            os.unlink(path)
        os.close(descriptor)


def is_held(path: Path) -> bool:
    """Return whether a live recorder holds the lock file at *path*.

    Other readers asking the same question at the same moment do not count.
    """
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        if not _try_lock(descriptor, shared=True):
            return True
        _unlock(descriptor)
        return False
    except LockUnavailable:
        # Nothing here can show a recorder has gone, so never assume it has.
        return True
    finally:
        os.close(descriptor)


@contextlib.contextmanager
def hold(path: Path, *, wait_limit: float | None = _WAIT_LIMIT) -> Iterator[int]:
    """Create and hold the lock file at *path* until the block exits.

    The file is removed on exit. If the process dies first, the file remains
    but the operating system drops the lock, so :func:`is_held` reports false.
    ``wait_limit=None`` waits until the owner releases it, for storage changes
    whose duration depends on the size of a log. :class:`LockUnavailable` means
    there is no owner to wait for: the filesystem refused the lock.
    """
    descriptor = _acquire(path, wait_limit)
    if descriptor is None:
        raise TimeoutError(f"could not lock {path.name}")
    try:
        yield descriptor
    finally:
        _release(descriptor, path)


@contextlib.contextmanager
def try_hold(path: Path) -> Iterator[bool]:
    """Hold the lock file at *path* if no live recorder does; yield whether held.

    A reader's probe shares the lock for an instant, while a recorder keeps it
    for as long as its command runs. Waiting briefly tells the two apart, so a
    passing reader does not make an abandoned lock look owned.
    """
    descriptor = _acquire(path, _READER_GRACE)
    if descriptor is None:
        yield False
        return
    try:
        yield True
    finally:
        _release(descriptor, path)


def _acquire(path: Path, limit: float | None) -> int | None:
    """Take the lock exclusively within *limit* seconds, or return ``None``."""
    deadline = time.monotonic() + limit if limit is not None else None
    while True:
        descriptor = _open_lock(path)
        try:
            while not _try_lock(descriptor):
                if deadline is not None and time.monotonic() > deadline:
                    os.close(descriptor)
                    return None
                time.sleep(_WAIT_STEP)
            if _is_current(descriptor, path):
                return descriptor
        except BaseException:
            os.close(descriptor)
            raise
        os.close(descriptor)


def _open_lock(path: Path) -> int:
    """Tolerate a Windows lock name still being removed by its previous owner."""
    deadline = time.monotonic() + _READER_GRACE
    while True:
        try:
            return os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        except PermissionError:
            # Frequent storage readers expose a short open/delete handoff on
            # Windows. Bound retries so a genuine access denial still raises.
            if sys.platform != "win32" or time.monotonic() >= deadline:
                raise
            time.sleep(_WAIT_STEP)
