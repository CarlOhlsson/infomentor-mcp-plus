"""Reentrant thread/process locking for the local guardian session."""
from __future__ import annotations

import asyncio
import errno
import os
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import ClassVar

if os.name == "nt":
    import msvcrt
else:
    import fcntl


def _open_lock_file(path: Path) -> int:
    flags = os.O_CREAT | os.O_RDWR
    if os.name == "nt":
        # The file inherits the Windows directory ACL.
        return os.open(path, flags | os.O_BINARY, 0o600)
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _try_lock(fd: int) -> None:
    if os.name != "nt":
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    os.lseek(fd, 0, os.SEEK_SET)
    try:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError as exc:
        if exc.errno == errno.EACCES:
            raise BlockingIOError(exc.errno, exc.strerror) from exc
        raise


def _unlock(fd: int) -> None:
    if os.name == "nt":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


class SessionLockTimeout(Exception):
    """Another local operation held the shared session lock too long."""


class SessionLock:
    """Coordinate access through a persistent lock file."""

    _shared: ClassVar[dict[Path, SessionLock]] = {}
    _shared_guard: ClassVar[threading.Lock] = threading.Lock()

    @classmethod
    def shared(cls, path: Path) -> SessionLock:
        """Share one reentrant mutex across stores for the same lock path."""
        with cls._shared_guard:
            if path not in cls._shared:
                cls._shared[path] = cls(path)
            return cls._shared[path]

    def __init__(self, path: Path) -> None:
        self.path = path
        self._thread_lock = threading.RLock()
        self._depth = 0

    @contextmanager
    def acquire(self, timeout: float = 30.0):
        deadline = time.monotonic() + timeout
        message = "InfoMentor session is busy in another operation; retry after it finishes."
        if not self._thread_lock.acquire(timeout=max(0.0, timeout)):
            raise SessionLockTimeout(message)
        descriptor = None
        try:
            if self._depth:
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                return
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = _open_lock_file(self.path)
            while True:
                try:
                    _try_lock(descriptor)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise SessionLockTimeout(message) from None
                    time.sleep(min(0.05, max(0, deadline - time.monotonic())))
            self._depth = 1
            try:
                yield
            finally:
                self._depth = 0
                _unlock(descriptor)
        finally:
            try:
                if descriptor is not None:
                    os.close(descriptor)
            finally:
                self._thread_lock.release()

    @asynccontextmanager
    async def acquire_async(self, timeout: float = 30.0):
        """Use a separate descriptor without holding a thread lock across awaits.

        This lock is intentionally not reentrant. Callers use the store's
        unlocked persistence primitives while holding it. Sync operations
        and other processes contend on the same lock file.
        """
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = _open_lock_file(self.path)
        try:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout
            while True:
                try:
                    _try_lock(descriptor)
                    break
                except BlockingIOError:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        raise SessionLockTimeout(
                            "Session is busy; retry after the current operation."
                        ) from None
                    await asyncio.sleep(min(0.05, remaining))
            try:
                yield
            finally:
                _unlock(descriptor)
        finally:
            os.close(descriptor)
