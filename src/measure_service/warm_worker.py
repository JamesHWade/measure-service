"""Keep one R process loaded and waiting, so that an analysis need not wait for R.

Most of a short analysis is R loading its packages. A standby process does that
ahead of time, then blocks on stdin. It serves one request and exits, so each
analysis still starts from a clean R session and nothing carries over.

A standby is used only if it was started from the same worker source, R
executable, environment and working directory. The worker itself checks that no
loaded package has been reinstalled since, and otherwise asks for a cold run.
The library default is off; the long-running server turns it on.
"""

from __future__ import annotations

import atexit
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

STANDBY_ENV = "MEASURE_MCP_R_STANDBY"
IDLE_SECONDS = 15 * 60


class WarmProcess:
    """One idle R process that has read its private copy of the worker."""

    def __init__(self, command: str, source: bytes, environment: dict[str, str]) -> None:
        self.key = (command, source, tuple(sorted(environment.items())), os.getcwd())
        self.started = time.monotonic()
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
    """At most one idle process, replaced each time it is taken."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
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
        self._replace(None)

    def discard(self) -> None:
        self._replace(None)

    def take(self, command: str, source: bytes, environment: dict[str, str]) -> WarmProcess | None:
        """Hand over a matching idle process. Any other idle process is stopped."""
        idle = self._replace(None, close=False)
        if idle is None:
            return None
        key = (command, source, tuple(sorted(environment.items())), os.getcwd())
        if idle.key == key and idle.alive():
            return idle
        idle.close()
        return None

    def prepare(self, command: str, source: bytes, environment: dict[str, str]) -> None:
        """Start the next standby. Failure is left for the next analysis to report."""
        if not self.enabled:
            return
        with self._lock:
            if self._idle is not None:
                return
        try:
            process = WarmProcess(command, source, environment)
        except OSError:
            return
        self._replace(process)
        if not self.enabled:
            self._replace(None)

    def _replace(self, process: WarmProcess | None, *, close: bool = True) -> WarmProcess | None:
        with self._lock:
            previous, self._idle = self._idle, process
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if process is not None:
                self._timer = threading.Timer(IDLE_SECONDS, self._expire, args=(process,))
                self._timer.daemon = True
                self._timer.start()
        if close and previous is not None:
            previous.close()
        return previous

    def _expire(self, process: WarmProcess) -> None:
        with self._lock:
            if self._idle is not process:
                return
            self._idle = None
            self._timer = None
        process.close()


standby = Standby()
