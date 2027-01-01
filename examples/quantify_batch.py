"""Quantify a simulated LC batch from its standards, then print every injection.

Pass a path to save the complete result as JSON.
"""

import asyncio
import json
import math
import os
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# Role, concentration in the vial (mg/L) and dilution factor. The simulation
# makes each peak's height proportional to the concentration in the vial.
INJECTIONS = (
    ("standard", 1.0, 1),
    ("standard", 2.0, 1),
    ("standard", 5.0, 1),
    ("standard", 10.0, 1),
    ("blank", 0.0, 1),
    ("qc", 4.0, 1),
    ("unknown", 3.0, 1),
    ("unknown", 6.0, 20),
    ("unknown", 14.0, 1),
)
AXIS = [round(4 + 0.01 * i, 2) for i in range(201)]


def trace(ordinal: int, concentration: float) -> dict:
    """Simulate one noise-free peak at 5 minutes on a flat baseline."""
    return {
        "trace_id": f"injection-{ordinal}",
        "sample_id": f"simulated-{ordinal}",
        "injection_id": f"injection-{ordinal}",
        "channel": "UV 254 nm",
        "separation": "LC",
        "detector": "UV",
        "axis_unit": "min",
        "signal_unit": "mAU",
        "axis": AXIS,
        "signal": [20 * concentration * math.exp(-0.5 * ((x - 5) / 0.06) ** 2) for x in AXIS],
    }


def declaration(ordinal: int, role: str, concentration: float, dilution: int) -> dict:
    """Declare what the analyst knows: standards, QCs and dilutions, not unknowns."""
    known = {"nominal_concentration": concentration} if role in ("standard", "qc") else {}
    return {"ordinal": ordinal, "dilution_factor": dilution} | known


async def run(data_dir: str) -> dict:
    env = dict(
        os.environ,
        MEASURE_MCP_DATA_DIR=data_dir,
        MEASURE_MCP_IDENTITY="local",
        MEASURE_MCP_TOOL_GROUPS="all",
    )
    parameters = StdioServerParameters(
        command=sys.executable, args=["-m", "measure_service"], env=env
    )
    async with stdio_client(parameters) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(name: str, arguments: dict) -> dict:
            response = await client.call_tool(name, arguments)
            if response.isError or response.structuredContent is None:
                raise RuntimeError(f"{name}: {response.content}")
            return response.structuredContent

        traces = [trace(i, row[1]) for i, row in enumerate(INJECTIONS)]
        dataset = await call(
            "measurement_register_dataset",
            {"dataset": {"title": "Simulated LC batch", "traces": traces}},
        )
        batch = await call(
            "measurement_create_chromatogram_batch",
            {
                "batch": {
                    "title": "Simulated LC batch",
                    "method": {"min_prominence": 1},
                    "inputs": [
                        {
                            "dataset_id": dataset["dataset_id"],
                            "trace_id": item["trace_id"],
                            "role": role,
                        }
                        for item, (role, _, _) in zip(traces, INJECTIONS)
                    ],
                },
                "idempotency_key": "quantify-example",
            },
        )
        return await call(
            "measurement_quantify_chromatogram_batch",
            {
                "batch_id": batch["batch_id"],
                "method": {
                    "analyte": "Simulated compound",
                    "concentration_unit": "mg/L",
                    "calibration_revision": "example-1",
                    "retention_window": [4.7, 5.3],
                    "injections": [declaration(i, *row) for i, row in enumerate(INJECTIONS)],
                    "standards_use_same_area_basis": True,
                },
            },
        )


def table(result: dict) -> str:
    """Format one line per injection."""
    lines = [f"{'item':<5}{'role':<10}{'area':>8}{'reported':>10}  outcome"]
    for row in result["injections"]:
        area, reported = row["peak_area"], row["reported_concentration"]
        lines.append(
            f"{row['ordinal']:<5}{row['role']:<10}"
            f"{'-' if area is None else format(area, '.2f'):>8}"
            f"{'-' if reported is None else format(reported, '.2f'):>10}  {row['outcome']}"
        )
    return "\n".join(lines)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="measure-quantify-example-") as directory:
        output = asyncio.run(run(directory))
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(json.dumps(output), encoding="utf-8")
    print(table(output))
    print(json.dumps({"calibration": output["calibration"], "notes": output["notes"]}, indent=2))
