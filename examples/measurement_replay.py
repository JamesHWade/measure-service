"""Reopen two immutable assessments of one simulated attempt after a restart.

Setup writes synthetic data to a temporary store. Replay uses only read tools.
IDs are local to this run. No campaign or instrument is involved.
"""

import asyncio
import json
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from jsonschema import Draft202012Validator
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# The reader gets its scope from the example configuration, never from the response.
SCOPE = {
    "planner": "fixture",
    "campaign_id": "resolution-review",
    "campaign_revision": 3,
    "intent_revision": 1,
    "action_id": "scout-1",
    "decision_id": "review-1",
}
SCHEMA = Path(__file__).with_name("measurement_decision.schema.json")
VALIDATOR = Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))


def evidence_reference(snapshot):
    return {
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot_sha256": snapshot["sha256"],
        "contract_id": snapshot["contract_id"],
        "members": snapshot["members"],
    }


def check_binding(decision, scope, snapshot):
    """Compare an offline response with the requested scope and separately fetched evidence."""
    VALIDATOR.validate(decision)
    if decision["scope"] != scope:
        raise ValueError("Decision is outside the requested campaign or revision")
    if decision["evidence"] != evidence_reference(snapshot):
        raise ValueError("Decision does not reference this exact observation snapshot")


@asynccontextmanager
async def client_session(directory, groups):
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "measure_service"],
        env={
            "MEASURE_MCP_DATA_DIR": directory,
            "MEASURE_MCP_TOOL_GROUPS": json.dumps(groups),
            "MEASURE_MCP_IDENTITY": "local",
        },
    )
    async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        yield client


@asynccontextmanager
async def session(directory, groups):
    async with client_session(directory, groups) as client:

        async def call(operation, **arguments):
            response = await client.call_tool("measurement_" + operation, arguments)
            if response.isError or response.structuredContent is None:
                raise RuntimeError(f"{operation} failed with {response.content}")
            return response.structuredContent

        yield call


def duration(minutes):
    return [{"name": "acquisition_duration", "value": minutes, "unit": "min"}]


async def setup(call, *, on_decision=None):
    contract = await call(
        "register_observation_contract",
        title="Three required analytes",
        spec={
            "required_analytes": ["A", "B", "C"],
            "resolution_definition": "caller-declared/1",
            "resolution_threshold": 1.5,
            "max_acquisition_duration_min": 10,
            "runtime_preference_min": 5,
        },
        idempotency_key="contract",
    )
    experiment = await call(
        "create_experiment",
        spec={
            "title": "Eight-minute target",
            "source": "synthetic example",
            "observation_contract_id": contract["contract_id"],
            "intended_conditions": duration(8),
        },
        idempotency_key="experiment",
    )
    method = await call(
        "register_method",
        title="Nine-minute simulation",
        declaration={
            "time_unit": "min",
            "flow_unit": "mL/min",
            "solvents": ["A"],
            "program": {
                "kind": "isocratic",
                "acquisition_duration": 9,
                "state": {"flow": 0.4, "solvent_fractions": {"A": 1.0}},
            },
        },
        idempotency_key="method",
    )
    attempt = await call(
        "record_attempt",
        experiment_id=experiment["experiment_id"],
        spec={
            "status": "completed",
            "evaluator_kind": "simulator",
            "fidelity": 1.0,
            "executable_method_id": method["method_id"],
            "actual_conditions": duration(9),
        },
        idempotency_key="attempt",
    )
    binding = {
        "attempt_id": attempt["attempt_id"],
        "expected_attempt_revision": attempt["revision"],
    }
    rows = [
        {"analyte_reference": a, "metric": m, "status": "observed", "unit": u, "value": v}
        for a, rt in [("A", 2), ("B", 4)]
        for m, u, v in [("retention_time", "min", rt), ("resolution", "1", 1.6)]
    ]
    saved = await call("record_results", **binding, results=rows, idempotency_key="results")
    ids = [row["result_id"] for row in saved["results"]]

    async def freeze(label):
        observed = await call(
            "evaluate_observation",
            **binding,
            contract_id=contract["contract_id"],
            spec={
                "fidelity_role": "high",
                "observation_origin": "simulator_latent",
                "analytes": [
                    {
                        "analyte_id": a,
                        "assignment": "confirmed",
                        "assignment_evidence": "Synthetic label",
                        "retention_result_id": ids[i],
                        "resolution_result_id": ids[i + 1],
                    }
                    for a, i in [("A", 0), ("B", 2)]
                ],
            },
            idempotency_key=label,
        )
        return await call(
            "create_observation_snapshot",
            contract_id=contract["contract_id"],
            observation_ids=[observed["observation_id"]],
            idempotency_key=label + "-snapshot",
        )

    original = await freeze("original")
    # Freeze a synthetic planner response before the corrected value exists.
    decision = json.dumps(
        {
            "version": "measurement-decision/1",
            "scope": SCOPE,
            "policy": "require-all-analytes/1",
            "origin": "simulator_latent",
            "evidence": evidence_reference(original),
            "alternatives": ["accept_method", "review_evidence", "revise_method"],
            "choice": "review_evidence",
            "reason": "C has no assignment. Analytical acceptance is unknown.",
            "remaining_min": 12,
        }
    )
    if on_decision is not None:
        on_decision(json.loads(decision), experiment, attempt)
    correction = dict(rows[-1], value=0, supersedes_result_id=ids[-1], explanation="Reprocessing")
    changed = await call(
        "record_results", **binding, results=[correction], idempotency_key="change"
    )
    ids[-1] = changed["results"][0]["result_id"]
    return decision, original, await freeze("corrected")


async def replay(call, frozen, original, corrected):
    decision = json.loads(frozen)
    report = {"decision": decision}
    for label, expected in [("original", original), ("corrected", corrected)]:
        snapshot = await call("get_observation_snapshot", snapshot_id=expected["snapshot_id"])
        if snapshot != expected:
            raise ValueError("Snapshot changed across restart")
        if label == "original":
            check_binding(decision, SCOPE, snapshot)
        (member,) = snapshot["members"]
        record = await call("get_observation", observation_id=member["observation_id"])
        if record["contract_id"] != snapshot["contract_id"] or any(
            record[k] != value for k, value in member.items()
        ):
            raise ValueError("Observation differs from its snapshot member")
        data = record["observation"]
        evidence = data["evidence"]
        assessment = data["assessment"]
        if decision["origin"] != evidence["observation_origin"]:
            raise ValueError("Evidence origin changed")
        result = next(a for a in evidence["analytes"] if a["analyte_id"] == "B")[
            "resolution_result"
        ]
        identity = {
            "contract_id": record["contract_id"],
            "experiment_id": record["experiment_id"],
            "attempt_id": record["attempt_id"],
            "attempt_revision": record["attempt_revision"],
            "origin": evidence["observation_origin"],
        }
        if label == "original":
            report.update(identity)
        elif any(report[k] != v for k, v in identity.items()):
            raise ValueError("Correction belongs to a different attempt or evidence source")
        report[label] = {
            "snapshot_id": snapshot["snapshot_id"],
            "snapshot_sha256": snapshot["sha256"],
            "observation_id": record["observation_id"],
            "evidence_sha256": record["evidence_sha256"],
            "assessment_sha256": record["assessment_sha256"],
            "result_id": result["result_id"],
            "supersedes_result_id": result["outcome"].get("supersedes_result_id"),
            "resolution_b": result["normalized_value"],
            "missing_analytes": evidence["required_analytes_without_declared_evidence"],
            "analytical_acceptance": assessment["analytical_acceptance"],
            "feasible": assessment["feasible"],
            "runtime_preference_satisfied": assessment["runtime_preference_satisfied"],
        }

    first = report["original"]
    if first["analytical_acceptance"] != "unknown" or first["missing_analytes"] != ["C"]:
        raise ValueError("Original evidence does not support the recorded reason")
    if report["corrected"]["supersedes_result_id"] != report["original"]["result_id"]:
        raise ValueError("The correction must refer to the original result")
    design = await call("get_experiment", experiment_id=report["experiment_id"])
    attempt = await call(
        "get_attempt", attempt_id=report["attempt_id"], revision=report["attempt_revision"]
    )
    if (
        attempt["experiment_id"] != design["experiment_id"]
        or attempt["revision"] != report["attempt_revision"]
    ):
        raise ValueError("Attempt does not match the selected experiment revision")
    for key, conditions in [
        ("intended_min", design["spec"]["intended_conditions"]),
        ("actual_min", attempt["spec"]["actual_conditions"]),
    ]:
        (report[key],) = (
            c["value"]
            for c in conditions
            if c["name"] == "acquisition_duration" and c["unit"] == "min"
        )
    return report


async def run():
    with tempfile.TemporaryDirectory(prefix="measure-replay-") as directory:
        async with session(directory, ["methods", "experiments", "observations"]) as call:
            frozen, original, corrected = await setup(call)
        store = Path(directory) / "measure.sqlite3"
        before = store.read_bytes()
        async with session(directory, ["experiments", "observations"]) as call:
            report = await replay(call, frozen, original, corrected)
        if store.read_bytes() != before:
            raise RuntimeError("Replay changed the synthetic store")
        return report


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run()), indent=2))
