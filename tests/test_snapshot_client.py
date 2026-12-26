"""Read immutable observation membership over the installed service's in-memory MCP transport."""

import asyncio
import runpy
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from test_observation_registry import _attempt, _contract, _evidence

from measure_service import experiments, observations, server
from measure_service.evidence_client import _call
from measure_service.snapshot_client import ObservationReference, collect_observation_snapshot

EXAMPLE = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "examples" / "measurement_replay.py")
)


@pytest.fixture(autouse=True)
def isolated_owner(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(server, "identity", lambda ctx: "chemist")


@pytest.fixture
def pair():
    async def prepare():
        async with create_connected_server_and_client_session(server.mcp) as client:

            async def call(operation, **arguments):
                return await _call(client, "measurement_" + operation, arguments)

            _, original, corrected = await EXAMPLE["setup"](call)
            return EXAMPLE["evidence_reference"](original), EXAMPLE["evidence_reference"](corrected)

    return asyncio.run(prepare())


def test_reopens_both_observations_against_original_attempt_after_revision(pair, tmp_path):
    first, correction = pair
    attempt_id = first["members"][0]["attempt_id"]
    spec = experiments.get_attempt("chemist", attempt_id)["spec"]
    spec["actual_conditions"][0]["value"] = 10
    experiments.revise_attempt(
        "chemist", attempt_id, 1, experiments.AttemptSpec(**spec), "Updated duration", "revision"
    )

    async def inspect():
        async with create_connected_server_and_client_session(server.mcp) as client:
            old = await collect_observation_snapshot(client, first)
            new = await collect_observation_snapshot(client, correction)
            assert old["attempts"] == new["attempts"]
            (attempt,) = old["attempts"]
            assert (attempt["revision"], attempt["latest_revision"]) == (1, 2)
            assert attempt["spec"]["actual_conditions"][0]["value"] == 9
            assert old["experiments"][0]["spec"]["intended_conditions"][0]["value"] == 8
            assert (
                old["observations"][0]["observation"]["assessment"]["analytical_acceptance"]
                == "unknown"
            )
            assert (
                new["observations"][0]["observation"]["assessment"]["analytical_acceptance"]
                == "not_accepted"
            )

    store = tmp_path / "measure.sqlite3"
    before = store.read_bytes()
    asyncio.run(inspect())
    assert store.read_bytes() == before


def test_reference_does_not_grant_access(pair, monkeypatch):
    monkeypatch.setattr(server, "identity", lambda ctx: "other")

    async def inspect():
        async with create_connected_server_and_client_session(server.mcp) as client:
            with pytest.raises(ValueError, match="not found or is not accessible"):
                await collect_observation_snapshot(client, pair[0])

    asyncio.run(inspect())


def test_canonical_order_and_one_entry_per_attempt():
    contract_id = _contract()["contract_id"]
    ids = []
    for key in ["one", "two"]:
        _, attempt = _attempt(contract_id, key=key)
        record = observations.evaluate_observation(
            "chemist", contract_id, attempt["attempt_id"], 1, _evidence(), key + "-evaluation"
        )
        ids.append(record["observation_id"])
    snapshot = observations.create_observation_snapshot("chemist", contract_id, ids, "snapshot")
    ref = EXAMPLE["evidence_reference"](snapshot)

    async def inspect():
        async with create_connected_server_and_client_session(server.mcp) as client:
            bundle = await collect_observation_snapshot(client, ref)
            assert [r["observation_id"] for r in bundle["observations"]] == sorted(ids)
            assert [r["attempt_id"] for r in bundle["attempts"]] == [
                m["attempt_id"] for m in ref["members"]
            ]

    asyncio.run(inspect())
    a, b = ref["members"]
    for members in [
        [b, a],
        [a, a],
        [a, dict(b, attempt_id=a["attempt_id"])],
        [dict(a, attempt_revision=True)],
        [],
    ]:
        with pytest.raises(ValueError):
            ObservationReference.model_validate(dict(ref, members=members))


@pytest.mark.parametrize(
    ("kind", "path", "value"),
    [
        ("observation_snapshot", ("sha256",), "0" * 64),
        ("observation_contract", ("spec", "resolution_threshold"), 99),
        ("observation", ("observation", "attempt", "revision"), True),
        ("observation", ("observation", "input_spec", "observation_origin"), "manual"),
        ("observation", ("observation", "evidence", "observation_origin"), "manual"),
        ("observation", ("observation", "assessment", "analytical_acceptance"), "accepted"),
        ("observation", ("observation", "executable_method", "acquisition_duration_min"), 8),
        ("attempt", ("spec", "actual_conditions", 0, "value"), 8),
        ("method", ("evaluation", "canonical", "acquisition_duration_min"), 8),
        ("experiment", ("spec", "intended_conditions", 0, "value"), 9),
    ],
)
def test_rejects_changed_payload(pair, kind, path, value):
    async def inspect():
        async with create_connected_server_and_client_session(server.mcp) as client:

            class Altered:
                async def call_tool(self, name, arguments):
                    assert name.startswith("measurement_get_")
                    result = await client.call_tool(name, arguments)
                    if name == "measurement_get_" + kind:
                        node = result.structuredContent
                        for part in path[:-1]:
                            node = node[part]
                        node[path[-1]] = value
                    return result

            with pytest.raises(ValueError, match="mismatch"):
                await collect_observation_snapshot(Altered(), pair[0])

    asyncio.run(inspect())
