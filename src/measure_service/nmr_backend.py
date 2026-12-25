"""Optional isolated subprocess adapter for the measure_methods.nmr verification engine.

Mirrors ``optimizer_backend.py``: the service process validates and hashes bounded
JSON inputs, then invokes an isolated CPU-only Python sidecar running
``python -m measure_service.nmr_worker`` with single-threaded math libraries and
blind file-access isolation. No cheminformatics or ML dependencies are imported
into the core ``measure-service`` process, and no fallback is substituted if the
configured backend or requested forward engine is unavailable.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .storage import canonical, sha256

REQUEST_SCHEMA = "measure-service-nmr-request/1"
RESPONSE_SCHEMA = "measure-service-nmr-response/1"
FAILURE_DIAGNOSTICS_PROFILE = "measure-service-nmr-failure/1"
NMR_PYTHON_ENV = "MEASURE_NMR_PYTHON"
MAX_REQUEST_BYTES = 1_048_576
MAX_RESPONSE_BYTES = 2_097_152
SIDECAR_TIMEOUT_SECONDS = 90

_NMR_PACKAGE_DIR = Path(__file__).resolve().parent.parent / "measure_methods" / "nmr"
_NMR_WORKER_PATH = Path(__file__).resolve().parent / "nmr_worker.py"


class NMRBackendError(RuntimeError):
    """The configured NMR verification sidecar failed or is unavailable."""

    def __init__(self, message: str, *, diagnostics: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.diagnostics = diagnostics


def _source_sha256_manifest() -> dict[str, str]:
    manifest: dict[str, str] = {}
    if _NMR_PACKAGE_DIR.is_dir():
        for py_file in sorted(_NMR_PACKAGE_DIR.glob("*.py")):
            manifest[f"measure_methods/nmr/{py_file.name}"] = hashlib.sha256(
                py_file.read_bytes()
            ).hexdigest()
    if _NMR_WORKER_PATH.is_file():
        manifest["measure_service/nmr_worker.py"] = hashlib.sha256(
            _NMR_WORKER_PATH.read_bytes()
        ).hexdigest()
    return manifest


def resolve_nmr_python() -> tuple[str | None, str]:
    """Resolve the sidecar Python executable without importing rdkit in-process."""
    configured = os.environ.get(NMR_PYTHON_ENV, "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        if not candidate.is_file():
            return None, f"{NMR_PYTHON_ENV} does not point to an executable file"
        return str(candidate), "configured_env"
    return sys.executable, "service_interpreter"


def _sidecar_env() -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONHASHSEED": "0",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
    }
    for passthrough in (
        "MEASURE_NMR_CHECKPOINT_DIR",
        "MEASURE_NMR_DEVICE",
        "NMR_BENCHMARK_DATA_DIR",
        "PYTHONPATH",
    ):
        val = os.environ.get(passthrough)
        if val:
            env[passthrough] = val
    # Ensure src/ is importable when running from an editable or separate interpreter
    src_root = str(_NMR_PACKAGE_DIR.parent.parent)
    existing_pp = env.get("PYTHONPATH", "")
    if src_root not in existing_pp.split(os.pathsep):
        env["PYTHONPATH"] = f"{src_root}{os.pathsep}{existing_pp}" if existing_pp else src_root
    return env


def run_nmr_sidecar(operation: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Execute one bounded NMR sidecar operation and return result plus provenance."""
    request = {
        "schema": REQUEST_SCHEMA,
        "operation": operation,
        "payload": payload,
    }
    raw_request = canonical(request).encode("utf-8")
    req_digest = hashlib.sha256(raw_request).hexdigest()
    source_hashes = _source_sha256_manifest()

    if len(raw_request) > MAX_REQUEST_BYTES:
        raise NMRBackendError(
            "NMR verification request exceeds the bounded payload size limit",
            diagnostics={
                "profile": FAILURE_DIAGNOSTICS_PROFILE,
                "phase": "request_size",
                "category": "oversized_request",
                "request_sha256": req_digest,
                "request_bytes": len(raw_request),
            },
        )

    python_exe, resolution_mode = resolve_nmr_python()
    if python_exe is None:
        raise NMRBackendError(
            f"NMR verification sidecar interpreter is unavailable ({resolution_mode})",
            diagnostics={
                "profile": FAILURE_DIAGNOSTICS_PROFILE,
                "phase": "runtime_resolution",
                "category": "runtime_missing",
                "request_sha256": req_digest,
                "reason": resolution_mode,
            },
        )

    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            [python_exe, "-m", "measure_service.nmr_worker"],
            input=raw_request,
            capture_output=True,
            timeout=SIDECAR_TIMEOUT_SECONDS,
            env=_sidecar_env(),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        elapsed = round(time.monotonic() - t0, 4)
        raise NMRBackendError(
            f"NMR verification sidecar timed out after {SIDECAR_TIMEOUT_SECONDS}s",
            diagnostics={
                "profile": FAILURE_DIAGNOSTICS_PROFILE,
                "phase": "process_timeout",
                "category": "timeout",
                "request_sha256": req_digest,
                "subprocess_elapsed_seconds": elapsed,
            },
        ) from exc
    except OSError as exc:
        raise NMRBackendError(
            f"Failed to launch NMR verification sidecar: {exc}",
            diagnostics={
                "profile": FAILURE_DIAGNOSTICS_PROFILE,
                "phase": "process_launch",
                "category": "launch_error",
                "request_sha256": req_digest,
            },
        ) from exc

    elapsed = round(time.monotonic() - t0, 4)
    stdout_bytes = proc.stdout or b""
    stderr_bytes = proc.stderr or b""

    if len(stdout_bytes) > MAX_RESPONSE_BYTES:
        raise NMRBackendError(
            "NMR verification sidecar response exceeds the bounded byte limit",
            diagnostics={
                "profile": FAILURE_DIAGNOSTICS_PROFILE,
                "phase": "response_size",
                "category": "oversized_response",
                "request_sha256": req_digest,
                "response_bytes": len(stdout_bytes),
                "subprocess_elapsed_seconds": elapsed,
            },
        )

    try:
        decoded_text = stdout_bytes.decode("utf-8")
        parsed = json.loads(decoded_text) if decoded_text.strip() else None
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NMRBackendError(
            "NMR verification sidecar returned invalid JSON",
            diagnostics={
                "profile": FAILURE_DIAGNOSTICS_PROFILE,
                "phase": "response_parse",
                "category": "invalid_json",
                "request_sha256": req_digest,
                "returncode": proc.returncode,
                "response_bytes": len(stdout_bytes),
                "stderr_bytes": len(stderr_bytes),
                "subprocess_elapsed_seconds": elapsed,
            },
        ) from exc

    if proc.returncode != 0 or not isinstance(parsed, dict) or "error" in parsed:
        err_obj = parsed.get("error") if isinstance(parsed, dict) else None
        err_msg = (
            f"{err_obj.get('type', 'Error')}: {err_obj.get('message', 'Unknown sidecar error')}"
            if isinstance(err_obj, dict)
            else f"NMR sidecar exited with status {proc.returncode}"
        )
        category = (
            "runtime_missing"
            if ("RDKit is required" in err_msg or "NumPy and SciPy are required" in err_msg)
            else "nonzero_exit"
        )
        raise NMRBackendError(
            err_msg,
            diagnostics={
                "profile": FAILURE_DIAGNOSTICS_PROFILE,
                "phase": "process_exit",
                "category": category,
                "request_sha256": req_digest,
                "returncode": proc.returncode,
                "response_bytes": len(stdout_bytes),
                "stderr_bytes": len(stderr_bytes),
                "subprocess_elapsed_seconds": elapsed,
            },
        )

    if parsed.get("schema") != RESPONSE_SCHEMA or parsed.get("operation") != operation:
        raise NMRBackendError(
            "NMR verification sidecar returned an unexpected response envelope",
            diagnostics={
                "profile": FAILURE_DIAGNOSTICS_PROFILE,
                "phase": "response_validation",
                "category": "invalid_response",
                "request_sha256": req_digest,
                "subprocess_elapsed_seconds": elapsed,
            },
        )

    result = parsed.get("result")
    if not isinstance(result, dict):
        raise NMRBackendError(
            "NMR verification sidecar returned a non-object result payload",
            diagnostics={
                "profile": FAILURE_DIAGNOSTICS_PROFILE,
                "phase": "response_validation",
                "category": "invalid_result",
                "request_sha256": req_digest,
                "subprocess_elapsed_seconds": elapsed,
            },
        )

    resp_digest = sha256(result)
    provenance: dict[str, Any] = {
        "request_schema": REQUEST_SCHEMA,
        "response_schema": RESPONSE_SCHEMA,
        "operation": operation,
        "resolution_mode": resolution_mode,
        "blind_isolation": bool(parsed.get("blind_isolation", False)),
        "request_sha256": req_digest,
        "response_sha256": resp_digest,
        "source_sha256": source_hashes,
        "subprocess_elapsed_seconds": elapsed,
    }
    neural_model = result.get("neural_model_provenance")
    if neural_model is not None:
        provenance["neural_model"] = neural_model
    return {
        "result": result,
        "provenance": provenance,
    }
