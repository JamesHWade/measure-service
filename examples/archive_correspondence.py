"""Save two assignment revisions, restart, export and reopen both in a fresh store."""

import asyncio
import json
import math
import os
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from measure_service.batch_bundle import write_bundle
from measure_service.batch_restore import restore_bundle
from measure_service.batch_snapshot_client import collect_batch_snapshot
from measure_service.evidence_client import _call
from measure_service.storage import canonical

# Declared peaks, in minutes and mAU min. The original table has a transcription
# error in the last peak. The synthetic signal below uses the corrected location.
PEAKS = [
    ("A", "zero", 4.00, 0),
    ("A", "x", 5.00, 31),
    ("A", "only", 6.00, 12),
    ("B", "zero", 4.00, 8),
    ("B", "y", 4.99, 40),
    ("B", "z", 5.40, 39),
]


def trace(run):
    axis = [3.5 + i / 100 for i in range(301)]
    return {
        "trace_id": run,
        "sample_id": run,
        "injection_id": run,
        "channel": "UV 254 nm",
        "separation": "LC",
        "detector": "UV",
        "axis_unit": "min",
        "signal_unit": "mAU",
        "axis": axis,
        "signal": [
            sum(
                area * math.exp(-0.5 * ((t - center) / 0.05) ** 2) / (0.05 * math.sqrt(2 * math.pi))
                for injection, _, center, area in PEAKS
                if injection == run
            )
            for t in axis
        ],
    }


def spec(corrected):
    return {
        "assignment_revision": "corrected" if corrected else "original",
        "observations": [
            {
                "run_id": run,
                "feature_id": feature,
                "area": area,
                "location": 5.01 if feature == "z" and not corrected else location,
            }
            for run, feature, location, area in PEAKS
        ],
    }


@asynccontextmanager
async def session(directory, *, calculate=False):
    env = dict(
        os.environ,
        MEASURE_MCP_DATA_DIR=str(directory),
        MEASURE_MCP_TOOL_GROUPS="all",
        MEASURE_MCP_IDENTITY="local",
    )
    if not calculate:
        env["MEASURE_MCP_R"] = str(directory / "no-r")
    server = StdioServerParameters(command=sys.executable, args=["-m", "measure_service"], env=env)
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        await client.initialize()
        yield client


async def run(root):
    save = "measurement_save_batch_correspondence"
    async with session(root / "source", calculate=True) as client:
        dataset = await _call(
            client,
            "measurement_register_dataset",
            {
                "dataset": {"title": "Simulated LC", "traces": [trace("A"), trace("B")]},
            },
        )
        batch = await _call(
            client,
            "measurement_create_chromatogram_batch",
            {
                "batch": {
                    "title": "Peak matches",
                    "method": {"min_prominence": 1},
                    "inputs": [
                        {"dataset_id": dataset["dataset_id"], "trace_id": run, "role": "unknown"}
                        for run in ("A", "B")
                    ],
                },
                "idempotency_key": "batch",
            },
        )
        scope = {"batch_id": batch["batch_id"], "manifest_sha256": batch["manifest_sha256"]}
        request = scope | {"spec": spec(False), "idempotency_key": "first"}
        first = await _call(client, save, request)
        second = await _call(
            client,
            save,
            scope
            | {
                "spec": spec(True),
                "idempotency_key": "second",
                "supersedes_correspondence_id": first["correspondence_id"],
                "reason": "Corrected the location of B/z from 5.01 to 5.40 min.",
            },
        )

    async with session(root / "source") as client:
        if await _call(client, save, request) != first:
            raise ValueError("Retry did not return the original assignment")
        snapshot = await collect_batch_snapshot(
            client, batch["batch_id"], batch["revision"], "self_contained"
        )

    archive = root / "evidence.zip"
    write_bundle(snapshot, archive)
    receipt = restore_bundle(archive, root / "restored")
    async with session(root / "restored") as client:
        history = await _call(
            client, "measurement_list_batch_correspondences", {"batch_id": receipt["new_batch_id"]}
        )
        for stored in (first, second):
            local_id = receipt["correspondence_map"][stored["correspondence_id"]]
            reopened = await _call(
                client, "measurement_get_batch_correspondence", {"correspondence_id": local_id}
            )
            if any(canonical(reopened[k]) != canonical(stored[k]) for k in ("spec", "result")):
                raise ValueError("Restored peak inputs or evidence changed")
    return {
        "revisions": [item["assignment_revision"] for item in history["items"]],
        "original_area": first["result"]["assignments"][0]["area"],
        "missing": next(
            row["area"]
            for row in first["result"]["matrix"]
            if row["assignment_status"] == "missing"
        ),
        "peak_x": [
            next(
                row["assignment_status"]
                for row in record["result"]["assignments"]
                if row["feature_id"] == "x"
            )
            for record in (first, second)
        ],
        "evidence_sha256": [item["evidence_sha256"] for item in history["items"]],
    }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        print(json.dumps(asyncio.run(run(Path(directory))), indent=2))
