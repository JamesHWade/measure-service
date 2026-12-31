"""Installed local workflows that export batch quantitation results."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import stdio_client

from .batch_quantitation import BatchQuantitationMethod
from .batch_quantitation_report import (
    read_batch_quantitation,
    validate_batch_quantitation,
    write_batch_quantitation,
)
from .dad_cli import _cause_message, _existing_output, _validate_runtime_paths
from .evidence_client import _call

COMMANDS = ("quantify-batch", "quantitation-report")
MAX_METHOD_BYTES = 64_000


def add_commands(subparsers: Any) -> None:
    """Register the quantitation and report-replay subcommands."""
    quantify = subparsers.add_parser(
        "quantify-batch",
        help="quantify a stored batch and export its table, calibration and report",
    )
    quantify.add_argument("batch_id", metavar="BATCH_ID", help="ID of a batch in the store")
    quantify.add_argument(
        "method_json",
        metavar="METHOD_JSON",
        type=Path,
        help="JSON file with the method object of measurement_quantify_chromatogram_batch",
    )
    quantify.add_argument("--store", required=True, type=Path, help="local service data directory")
    quantify.add_argument("--output", required=True, type=Path, help="new report directory")
    quantify.add_argument("--r", type=Path, help="absolute R executable")
    quantify.add_argument("--r-library", type=Path, help="absolute R library directory")

    replay = subparsers.add_parser(
        "quantitation-report",
        help="export a saved quantitation result without starting a service",
    )
    replay.add_argument("result_json", metavar="RESULT_JSON", type=Path)
    replay.add_argument("--output", required=True, type=Path, help="new report directory")


async def _quantify(
    parameters: Any, stderr_file: Any, batch_id: str, method: dict[str, Any]
) -> dict[str, Any]:
    async with stdio_client(parameters, errlog=stderr_file) as (read, write):
        async with ClientSession(read, write) as client:
            await client.initialize()
            result = await _call(
                client,
                "measurement_quantify_chromatogram_batch",
                {"batch_id": batch_id, "method": method},
            )
    validate_batch_quantitation(result)
    if result["batch_id"] != batch_id:
        raise ValueError("The quantitation response is for another batch")
    return result


def _quantify_workflow(args: argparse.Namespace, parser: argparse.ArgumentParser) -> dict[str, Any]:
    r, r_library = _validate_runtime_paths(args, parser)
    _existing_output(args.output)
    # The server would create a missing store and then report an unknown batch.
    if not (args.store / "measure.sqlite3").is_file():
        raise ValueError(f"{args.store} is not a service data directory")
    encoded = args.method_json.read_bytes()
    if len(encoded) > MAX_METHOD_BYTES:
        raise ValueError("The method file is too large")
    method = BatchQuantitationMethod.model_validate_json(encoded).model_dump(mode="json")
    from .client_cli import _private_umask, _start_session

    try:
        with _private_umask(), tempfile.TemporaryDirectory(prefix="measure-quantify-") as temporary:
            parameters, stderr_file = _start_session(
                python=sys.executable,
                store_dir=args.store.absolute(),
                groups=("batches",),
                schema_profile="function-host/1",
                temporary_root=Path(temporary),
                process_name="server",
                r=r,
                r_library=r_library,
            )
            try:
                return asyncio.run(_quantify(parameters, stderr_file, args.batch_id, method))
            finally:
                stderr_file.close()
    except Exception as exc:
        raise ValueError(_cause_message(exc) or "Batch quantitation failed") from exc


def run(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Run a quantitation command and print a compact JSON receipt."""
    try:
        if args.command == "quantitation-report":
            _existing_output(args.output)
            result = read_batch_quantitation(args.result_json)
        else:
            result = _quantify_workflow(args, parser)
        write_batch_quantitation(result, args.output)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(str(exc) or "Batch quantitation failed", file=sys.stderr)
        return 1
    receipt = {
        "batch_id": result["batch_id"],
        "result_sha256": result["result_sha256"],
        "outcome_counts": result["outcome_counts"],
        "output": str(args.output),
    }
    print(json.dumps(receipt, ensure_ascii=False))
    return 0
