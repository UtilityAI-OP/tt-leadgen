"""
Minimal portable cross-process file lock — no third-party dependency, so
it bundles cleanly into the PyInstaller .exe.

Uses advisory locking (fcntl on POSIX, msvcrt on Windows) on a dedicated
`.lock` file. Advisory locks are released automatically when the process
exits, so a crash mid-scan won't leave a permanently stuck lock the way an
O_EXCL "lock file exists" scheme would.

Usage:
    with FileLock(path + ".lock"):
        ... read-modify-write ...
"""
import os
import time

try:  # POSIX
    import fcntl

    _PLATFORM = "posix"
except ImportError:  # Windows
    import msvcrt

    _PLATFORM = "windows"


class FileLock:
    def __init__(self, lock_path: str, timeout: float = 30.0, poll: float = 0.05):
        self.lock_path = lock_path
        self.timeout = timeout
        self.poll = poll
        self._fd = None

    def acquire(self) -> None:
        # Open (creating if needed) a handle we hold for the lock's lifetime.
        self._fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                if _PLATFORM == "posix":
                    fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    msvcrt.locking(self._fd, msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(self._fd)
                    self._fd = None
                    raise TimeoutError(
                        f"Could not acquire lock {self.lock_path} within {self.timeout}s"
                    )
                time.sleep(self.poll)

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            if _PLATFORM == "posix":
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            else:
                msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(self._fd)
            self._fd = None

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release()
