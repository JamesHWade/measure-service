"""Read one frozen planner decision and a later correction over separate sessions.

This local example serves one synthetic planner record and no write operations.
It reuses the installed measurement service over stdio. Run it from a checkout.
"""

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp import FastMCP
from measurement_replay import client_session, evidence_reference, session, setup

from measure_service.decision_client import DecisionScope, collect_decision_evidence
from measure_service.snapshot_client import collect_observation_snapshot
from measure_service.storage import canonical, sha256


def serve_example(path):
    """Small read-only fixture. The local file is supplied by this script's parent."""
    server = FastMCP("decision-example")
    state = json.loads(path.read_text(encoding="utf-8"))

    @server.tool()
    def read_decision(scope: dict[str, Any]) -> dict[str, Any]:
        if canonical(scope) != canonical(state["decision"]["scope"]):
            raise ValueError("Unavailable decision")
        return state["decision"]

    server.run(transport="stdio")


async def inspect(directory, locator, correction):
    planner = StdioServerParameters(
        command=sys.executable,
        args=[str(Path(__file__).resolve()), "--fixture", str(directory / "planner.json")],
    )
    async with (
        stdio_client(planner) as (read, write),
        ClientSession(read, write) as client,
        client_session(str(directory), ["methods", "experiments", "observations"]) as measurements,
    ):
        await client.initialize()

        async def read_decision(scope):
            result = await client.call_tool("read_decision", {"scope": scope})
            if result.isError or result.structuredContent is None:
                raise ValueError("The planner declined the read")
            return result.structuredContent

        original = await collect_decision_evidence(
            read_decision,
            measurements,
            scope=DecisionScope.model_validate(locator["scope"]),
            decision_sha256=locator["decision_sha256"],
        )
        updated = await collect_observation_snapshot(measurements, correction)

    old, new = [view["observations"][0] for view in (original, updated)]
    identity = ("contract_id", "experiment_id", "attempt_id", "attempt_revision")
    if any(old[k] != new[k] for k in identity):
        raise ValueError("The correction concerns a different attempt")

    if new["observation"]["evidence"]["observation_origin"] != original["decision"]["origin"]:
        raise ValueError("The correction changed the evidence origin")

    for name in ("experiments", "attempts"):
        if original[name][0]["input_sha256"] != updated[name][0]["input_sha256"]:
            raise ValueError("The correction changed the settings")

    def resolution_b(record):
        analytes = record["observation"]["evidence"]["analytes"]
        return next(item["resolution_result"] for item in analytes if item["analyte_id"] == "B")

    if resolution_b(new)["outcome"]["supersedes_result_id"] != resolution_b(old)["result_id"]:
        raise ValueError("The correction did not supersede the original value")
    return {
        "decision": original["decision"],
        "decision_sha256": original["decision_sha256"],
        "original_acceptance": old["observation"]["assessment"]["analytical_acceptance"],
        "corrected_acceptance": new["observation"]["assessment"]["analytical_acceptance"],
        "correction": evidence_reference(updated["snapshot"]),
        "original_result": resolution_b(old)["result_id"],
        "supersedes_result": resolution_b(new)["outcome"]["supersedes_result_id"],
        "corrected_result": resolution_b(new)["result_id"],
        "original_resolution_b": resolution_b(old)["normalized_value"],
        "corrected_resolution_b": resolution_b(new)["normalized_value"],
        "intended": original["experiments"][0]["spec"]["intended_conditions"],
        "actual": original["attempts"][0]["spec"]["actual_conditions"],
    }


async def run(directory):
    plan = directory / "planner.json"
    receipt = directory / "receipt.json"
    store = directory / "measure.sqlite3"

    def retain(decision, experiment, attempt):
        decision["version"] = "measurement-decision/2"
        decision["scope"]["decision_revision"] = 1
        (member,) = decision["evidence"]["members"]
        decision["inputs"] = [
            {
                "observation_id": member["observation_id"],
                "experiment_id": experiment["experiment_id"],
                "experiment_input_sha256": experiment["input_sha256"],
                "attempt_input_sha256": attempt["input_sha256"],
            }
        ]
        plan.write_text(canonical({"decision": decision, "pending": []}), encoding="utf-8")
        receipt.write_text(
            canonical({"scope": decision["scope"], "decision_sha256": sha256(decision)}),
            encoding="utf-8",
        )

    async with session(str(directory), ["methods", "experiments", "observations"]) as call:
        _, _, corrected = await setup(call, on_decision=retain)

    def contents():
        return tuple(file.read_bytes() for file in (plan, receipt, store))

    before = contents()
    reports = []
    for _ in range(2):
        locator = json.loads(receipt.read_text(encoding="utf-8"))
        reports.append(await inspect(directory, locator, evidence_reference(corrected)))
        if contents() != before:
            raise RuntimeError("A read changed the stored planner, receipt or measurement data")
    if reports[0] != reports[1]:
        raise RuntimeError("The evidence changed after restart")
    return reports[0]


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--fixture":
        serve_example(Path(sys.argv[2]))
    else:
        with tempfile.TemporaryDirectory(prefix="decision-history-") as path:
            print(json.dumps(asyncio.run(run(Path(path))), indent=2))
