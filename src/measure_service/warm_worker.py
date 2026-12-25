"""Keep one R process loaded and waiting, so that an analysis need not wait for R.

Most of a short analysis is R loading its packages. A standby process does that
ahead of time, then blocks on stdin. It serves one request and exits, so each
analysis still starts from a clean R session and nothing carries over.

A standby is used only if the worker source, R executable, environment and
working directory are still those it was started with. The worker itself checks that no
loaded package has been reinstalled since, and otherwise asks for a cold run.
The library default is off; the long-running server turns it on.
"""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

STANDBY_ENV = "MEASURE_MCP_R_STANDBY"
IDLE_SECONDS = 15 * 60


def _identity(command: str, source: bytes, environment: dict[str, str]) -> tuple:
    """Everything that decides which program an analysis would run in now."""
    located = shutil.which(command, path=environment.get("PATH"))
    executable = None
    if located is not None:
        path = os.path.realpath(located)
        status = os.stat(path)
        executable = (path, status.st_ino, status.st_size, status.st_mtime_ns)
    return (command, executable, source, tuple(sorted(environment.items())), os.getcwd())


class WarmProcess:
    """One idle R process that has read its private copy of the worker."""

    def __init__(self, command: str, source: bytes, environment: dict[str, str]) -> None:
        self.identity = _identity(command, source, environment)
        self._directory = tempfile.TemporaryDirectory(prefix="measure-r-worker-")
        try:
            snapshot = Path(self._directory.name) / "worker.R"
            snapshot.write_bytes(source)
            snapshot.chmod(0o400)
            self._process = subprocess.Popen(
                [command, "--vanilla", "--slave", "-f", str(snapshot)],
                env=environment,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        except BaseException:
            self._directory.cleanup()
            raise

    def alive(self) -> bool:
        return self._process.poll() is None

    def run(self, request: str, timeout: float) -> subprocess.CompletedProcess[str]:
        try:
            stdout, stderr = self._process.communicate(request, timeout=timeout)
            return subprocess.CompletedProcess(
                self._process.args, self._process.returncode, stdout, stderr
            )
        finally:
            self.close()

    def close(self) -> None:
        if self.alive():
            self._process.kill()
        self._process.communicate()
        self._directory.cleanup()


class Standby:
    """At most one idle process, within the limit on R processes.

    The idle process and the running analyses together never exceed ``limit``. An
    analysis that starts while a standby waits uses that process or stops it, so
    the standby never costs an analysis its place.
    """

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._lock = threading.RLock()
        self._running = 0
        self._idle: WarmProcess | None = None
        self._timer: threading.Timer | None = None
        self.enabled = False

    def enable(self) -> None:
        """Turn the standby on for this process, unless the operator set it to 0."""
        value = os.environ.get(STANDBY_ENV, "1").strip()
        if value not in {"0", "1"}:
            raise ValueError(f"{STANDBY_ENV} must be 0 or 1")
        if value == "1" and not self.enabled:
            self.enabled = True
            atexit.register(self.disable)

    def disable(self) -> None:
        self.enabled = False
        self.discard()

    def discard(self) -> None:
        with self._lock:
            idle = self._release_idle()
        if idle is not None:
            idle.close()

    @contextmanager
    def analysis(
        self, command: str, source: bytes, environment: dict[str, str]
    ) -> Iterator[WarmProcess | None]:
        """Count one analysis and hand it the idle process if that one matches."""
        with self._lock:
            idle = self._release_idle()
            if idle is not None and not (
                idle.identity == _identity(command, source, environment) and idle.alive()
            ):
                idle.close()
                idle = None
            self._running += 1
            # Load the next process while this one computes.
            self._prepare(command, source, environment)
        try:
            yield idle
        finally:
            with self._lock:
                self._running -= 1
                self._prepare(command, source, environment)

    def _prepare(self, command: str, source: bytes, environment: dict[str, str]) -> None:
        if not self.enabled or self._idle is not None or self._running >= self._limit:
            return
        try:
            process = WarmProcess(command, source, environment)
        except OSError:
            return  # The next analysis reports why R cannot start.
        self._idle = process
        self._timer = threading.Timer(IDLE_SECONDS, self._expire, args=(process,))
        self._timer.daemon = True
        self._timer.start()

    def _release_idle(self) -> WarmProcess | None:
        idle, self._idle = self._idle, None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        return idle

    def _expire(self, process: WarmProcess) -> None:
        with self._lock:
            if self._idle is not process:
                return
            self._release_idle()
        process.close()
