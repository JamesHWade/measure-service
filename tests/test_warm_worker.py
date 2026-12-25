"""The standby R process must change how long an analysis takes and nothing else."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from measure_service import analysis_runtime as runtime
from measure_service.warm_worker import STANDBY_ENV, Standby, WarmProcess

# Stands in for R: reports its process id and the request, one request per process.
LAUNCHER = """#!{python}
import json, os, sys
open(os.path.join({log!r}, str(os.getpid())), "w").close()
request = sys.stdin.read()
if not request:
    sys.exit(0)
stale = os.path.join({log!r}, "stale")
if os.path.exists(stale):
    os.remove(stale)
    sys.exit(75)
print(json.dumps({{"ok": True, "result": {{"pid": os.getpid(), "echo": json.loads(request)}}}}))
"""


@pytest.fixture
def standby(monkeypatch):
    fresh = Standby(runtime.MAX_R_WORKERS)
    monkeypatch.delenv(STANDBY_ENV, raising=False)
    monkeypatch.setattr(runtime, "standby", fresh)
    fresh.enable()
    yield fresh
    fresh.disable()


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    log = tmp_path / "started"
    log.mkdir()
    path = tmp_path / "R"
    path.write_text(LAUNCHER.format(python=sys.executable, log=str(log)))
    path.chmod(0o700)
    monkeypatch.setenv("MEASURE_MCP_R", str(path))
    return log


def _started(log: Path, count: int) -> set[str]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        names = {item.name for item in log.iterdir() if item.name.isdigit()}
        if len(names) >= count:
            return names
        time.sleep(0.02)
    raise AssertionError(f"Expected {count} processes")


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def test_each_request_gets_its_own_process_started_ahead_of_time(launcher, standby):
    first = runtime.run_worker({"operation": "a"})
    waiting = _started(launcher, 2) - {str(first["pid"])}
    second = runtime.run_worker({"operation": "b"})
    assert waiting == {str(second["pid"])}
    assert second["echo"] == {"operation": "b"}
    assert first.worker_sha256 == second.worker_sha256


def test_changed_environment_or_worker_is_never_served_by_the_standby(
    launcher, standby, tmp_path, monkeypatch
):
    worker = tmp_path / "worker.R"
    worker.write_text("one")
    runtime.run_worker({"operation": "a"}, worker_path=worker)
    old = _started(launcher, 2)

    worker.write_text("two")
    result = runtime.run_worker({"operation": "a"}, worker_path=worker)
    assert str(result["pid"]) not in old

    old = _started(launcher, 4)
    monkeypatch.setenv("R_LIBS", "/another/library")
    result = runtime.run_worker({"operation": "a"}, worker_path=worker)
    assert str(result["pid"]) not in old


def test_replaced_executable_is_never_served_by_the_standby(launcher, standby, tmp_path):
    runtime.run_worker({"operation": "a"})
    old = _started(launcher, 2)
    replacement = tmp_path / "new-R"
    replacement.write_text((tmp_path / "R").read_text() + "\n")
    replacement.chmod(0o700)
    replacement.replace(tmp_path / "R")
    assert str(runtime.run_worker({"operation": "b"})["pid"]) not in old


def test_idle_and_running_processes_share_one_limit(launcher, standby):
    source = b""
    environment = dict(os.environ)
    command = os.environ["MEASURE_MCP_R"]
    with standby.analysis(command, source, environment) as first:
        assert first is None
        waiting = standby._idle
        assert waiting is not None
        with standby.analysis(command, source, environment) as second:
            # The second analysis takes the standby and no third process starts.
            assert second is waiting
            assert standby._idle is None
            second.close()
        assert standby._idle is not None


def test_stale_packages_fall_back_to_a_cold_run(launcher, standby):
    runtime.run_worker({"operation": "a"})
    _started(launcher, 2)
    (launcher / "stale").touch()
    assert runtime.run_worker({"operation": "b"})["echo"] == {"operation": "b"}


def test_dead_or_disabled_standby_is_harmless(launcher, standby):
    runtime.run_worker({"operation": "a"})
    _started(launcher, 2)
    waiting = standby._idle
    waiting._process.kill()
    waiting._process.wait(timeout=5)
    assert runtime.run_worker({"operation": "b"})["echo"] == {"operation": "b"}

    _started(launcher, 4)
    pid = standby._idle._process.pid
    directory = Path(standby._idle._directory.name)
    standby.disable()
    assert _gone(pid)
    assert not directory.exists()


def test_idle_process_expires(launcher, standby, monkeypatch):
    monkeypatch.setattr("measure_service.warm_worker.IDLE_SECONDS", 0.2)
    runtime.run_worker({"operation": "a"})
    pid = standby._idle._process.pid
    deadline = time.monotonic() + 10
    while standby._idle is not None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert standby._idle is None
    while not _gone(pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert _gone(pid)


def test_operator_setting(monkeypatch):
    monkeypatch.setenv(STANDBY_ENV, "0")
    pool = Standby(runtime.MAX_R_WORKERS)
    pool.enable()
    assert not pool.enabled
    monkeypatch.setenv(STANDBY_ENV, "yes")
    with pytest.raises(ValueError, match="must be 0 or 1"):
        pool.enable()


def test_standby_stops_when_the_service_is_killed(launcher, tmp_path):
    code = (
        "from measure_service import analysis_runtime as r;"
        "r.standby.enable(); r.run_worker({'operation': 'a'});"
        "print(r.standby._idle._process.pid, flush=True);"
        "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    pid = int(result.stdout)
    deadline = time.monotonic() + 10
    while not _gone(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    status = Path(f"/proc/{pid}/stat")
    # A container without an init process keeps the exited child as a zombie.
    assert _gone(pid) or (status.exists() and status.read_text().split()[2] == "Z")


@pytest.mark.r_backend
def test_warm_and_cold_results_are_identical(standby, monkeypatch):
    binary = os.environ.get("MEASURE_MCP_TEST_R")
    if not binary:
        pytest.skip("Set MEASURE_MCP_TEST_R to the qualified R executable")
    monkeypatch.setenv("MEASURE_MCP_R", binary)
    trace = {
        "trace_id": "t",
        "sample_id": "s",
        "injection_id": "i",
        "channel": "c",
        "separation": "LC",
        "detector": "UV",
        "axis_unit": "min",
        "signal_unit": "mAU",
        "axis": [index / 50 for index in range(501)],
        "signal": [2.718281828 ** (-((index / 50 - 5) ** 2) / 0.02) for index in range(501)],
    }
    cold = runtime.process_chromatogram(trace, {})
    warm = runtime.process_chromatogram(trace, {})
    assert json.dumps(cold, sort_keys=True) == json.dumps(warm, sort_keys=True)


@pytest.mark.r_backend
def test_package_installed_ahead_of_the_loaded_one_is_noticed(tmp_path):
    binary = os.environ.get("MEASURE_MCP_TEST_R")
    if not binary:
        pytest.skip("Set MEASURE_MCP_TEST_R to the qualified R executable")
    library = tmp_path / "library"
    library.mkdir()
    environment = runtime._worker_environment() | {"R_LIBS": str(library)}
    source = (runtime.ROOT / "worker.R").read_bytes()
    request = json.dumps({"operation": "capabilities"})

    assert WarmProcess(binary, source, environment).run(request, 60).returncode == 0
    waiting = WarmProcess(binary, source, environment)
    time.sleep(8)  # Long enough to load the packages from the usual library.
    package = library / "recipes"
    (package / "Meta").mkdir(parents=True)
    (package / "DESCRIPTION").write_text("Package: recipes\nVersion: 99.0\n")
    assert waiting.run(request, 60).returncode == runtime.STALE_EXIT_STATUS
