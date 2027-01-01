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
        help="export a saved result file, or a stored result from its ID, without R",
    )
    replay.add_argument(
        "result", metavar="RESULT", help="result file, report directory or, with --store, stored ID"
    )
    replay.add_argument("--store", type=Path, help="local service data directory")
    replay.add_argument("--output", required=True, type=Path, help="new report directory")


async def _call_once(
    parameters: Any, stderr_file: Any, tool: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    async with stdio_client(parameters, errlog=stderr_file) as (read, write):
        async with ClientSession(read, write) as client:
            await client.initialize()
            return await _call(client, tool, arguments)


def _from_store(
    store: Path,
    tool: str,
    arguments: dict[str, Any],
    r: str | None = None,
    r_library: str | None = None,
) -> dict[str, Any]:
    """Call one batch tool of a local server over an existing store."""
    # The server would create a missing store and then report an unknown record.
    if not (store / "measure.sqlite3").is_file():
        raise ValueError(f"{store} is not a service data directory")
    from .client_cli import _private_umask, _start_session

    try:
        with _private_umask(), tempfile.TemporaryDirectory(prefix="measure-quantify-") as temporary:
            parameters, stderr_file = _start_session(
                python=sys.executable,
                store_dir=store.absolute(),
                groups=("batches",),
                schema_profile="function-host/1",
                temporary_root=Path(temporary),
                process_name="server",
                r=r,
                r_library=r_library,
            )
            try:
                return asyncio.run(_call_once(parameters, stderr_file, tool, arguments))
            finally:
                stderr_file.close()
    except Exception as exc:
        raise ValueError(_cause_message(exc) or "Batch quantitation failed") from exc


def _quantify_workflow(args: argparse.Namespace, parser: argparse.ArgumentParser) -> dict[str, Any]:
    r, r_library = _validate_runtime_paths(args, parser)
    _existing_output(args.output)
    encoded = args.method_json.read_bytes()
    if len(encoded) > MAX_METHOD_BYTES:
        raise ValueError("The method file is too large")
    method = BatchQuantitationMethod.model_validate_json(encoded).model_dump(mode="json")
    result = _from_store(
        args.store,
        "measurement_quantify_chromatogram_batch",
        {"batch_id": args.batch_id, "method": method},
        r,
        r_library,
    )
    validate_batch_quantitation(result)
    if result["batch_id"] != args.batch_id:
        raise ValueError("The quantitation response is for another batch")
    return result


def _report_workflow(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return a saved result, with its place in the history when it came from a store."""
    _existing_output(args.output)
    if args.store is None:
        return read_batch_quantitation(Path(args.result)), {}
    record = _from_store(
        args.store,
        "measurement_get_batch_quantitation",
        {"quantitation_id": args.result},
    )
    if record["quantitation_id"] != args.result:
        raise ValueError("The response is for another stored quantitation")
    validate_batch_quantitation(record["result"])
    history = ("quantitation_id", "revision", "superseded_by_quantitation_id")
    return record["result"], {name: record[name] for name in history}


def run(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Run a quantitation command and print a compact JSON receipt."""
    history: dict[str, Any] = {}
    try:
        if args.command == "quantitation-report":
            result, history = _report_workflow(args)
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
    } | history
    print(json.dumps(receipt, ensure_ascii=False))
    return 0
