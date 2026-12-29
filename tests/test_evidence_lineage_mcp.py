"""MCP tool, verified client collector and example tests for evidence lineage."""

from __future__ import annotations

import asyncio
import copy
import os
import runpy
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from measure_service.evidence_lineage_client import (
    NumericImportDeclinedError,
    collect_evidence_snapshot,
    extract_numeric_table,
)


def _params(data_dir: Path) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "measure_service"],
        env=dict(
            os.environ,
            MEASURE_MCP_TOOL_GROUPS='["discovery", "experiments"]',
            MEASURE_MCP_DATA_DIR=str(data_dir),
            MEASURE_MCP_IDENTITY="local",
            MEASURE_MCP_R="/nonexistent/R",
        ),
    )


def test_evidence_lineage_example_runs_over_stdio_without_r(tmp_path: Path):
    example = runpy.run_path(str(Path(__file__).parents[1] / "examples" / "evidence_lineage.py"))
    report = asyncio.run(example["run"](str(tmp_path)))
    assert report["logical_measurement_preserved"] is True
    assert report["predecessor_matches"] is True
    assert report["positive_summary"]["independent_preparation_count"] == 2
    assert report["positive_summary"]["repeated_specimen_readings"] == 1
    assert report["positive_summary"]["refit_decision_required"] is True
    assert report["numeric_row_values"] == [49200, 49300, 0]
    assert report["declined_mixed_statuses"] == ["below_limit"]
    assert report["declined_unknown_settings"] == ["temperature"]


def test_mcp_pagination_capabilities_and_tampered_client_rejection(tmp_path: Path):
    async def exercise():
        async with stdio_client(_params(tmp_path)) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()

                async def call(name: str, arguments: dict) -> dict:
                    response = await client.call_tool(name, arguments)
                    assert not response.isError, response.content
                    assert response.structuredContent is not None
                    return response.structuredContent

                caps = await call("measurement_registry_capabilities", {})
                assert caps["evidence_lineage"]["snapshot_profile"] == "measure-evidence-snapshot/1"
                assert caps["evidence_lineage"]["specimen_profile"] == "measure-specimen/1"

                s1 = await call(
                    "measurement_register_specimen",
                    {
                        "spec": {
                            "specimen_code": "S1",
                            "preparation_id": "P1",
                            "material_label": "Mat",
                            "source": "manual",
                        },
                        "idempotency_key": "s1",
                    },
                )
                s2 = await call(
                    "measurement_register_specimen",
                    {
                        "spec": {
                            "specimen_code": "S2",
                            "preparation_id": "P2",
                            "material_label": "Mat",
                            "source": "manual",
                        },
                        "idempotency_key": "s2",
                    },
                )
                assert (await call("measurement_list_specimens", {}))["count"] == 2

                exp = await call(
                    "measurement_create_experiment",
                    {
                        "spec": {
                            "title": "MCP evidence test",
                            "source": "manual",
                            "intended_conditions": [{"name": "temp", "value": 25, "unit": "degC"}],
                        },
                        "idempotency_key": "exp",
                    },
                )
                result_ids = []
                for idx, spec_rec in enumerate((s1, s2), 1):
                    att = await call(
                        "measurement_record_attempt",
                        {
                            "experiment_id": exp["experiment_id"],
                            "spec": {
                                "status": "completed",
                                "specimen_id": spec_rec["specimen_id"],
                                "reading_index": 1,
                                "condition_records": [
                                    {
                                        "name": "temp",
                                        "status": "confirmed",
                                        "value": 25,
                                        "unit": "degC",
                                    }
                                ],
                            },
                            "idempotency_key": f"att-{idx}",
                        },
                    )
                    res = (
                        await call(
                            "measurement_record_results",
                            {
                                "attempt_id": att["attempt_id"],
                                "expected_attempt_revision": 1,
                                "results": [
                                    {
                                        "metric": "response",
                                        "status": "observed",
                                        "unit": "1",
                                        "value": idx * 10,
                                    }
                                ],
                                "idempotency_key": f"res-{idx}",
                            },
                        )
                    )["results"][0]
                    result_ids.append(res["result_id"])

                snap = await call(
                    "measurement_create_evidence_snapshot",
                    {
                        "spec": {"title": "Paged snapshot", "result_ids": result_ids},
                        "idempotency_key": "snap-1",
                    },
                )
                assert (await call("measurement_list_evidence_snapshots", {}))["count"] == 1

                # Collect across 1-member pages and verify all registry links
                collected = await collect_evidence_snapshot(
                    client, snap["snapshot_id"], limit=1, verify_registry_links=True
                )
                assert len(collected["members"]) == 2
                rows = extract_numeric_table(collected)
                assert [r["value"] for r in rows] == [10, 20]

                # Client rejects tampered member digest
                class TamperingClient:
                    async def call_tool(self, name, arguments):
                        res = await client.call_tool(name, arguments)
                        if name == "measurement_read_evidence_snapshot_members":
                            tampered = copy.deepcopy(res.structuredContent)
                            tampered["members"][0]["outcome"]["value"] = 999999
                            res.structuredContent = tampered
                        return res

                with pytest.raises(ValueError, match="digest does not match"):
                    await collect_evidence_snapshot(TamperingClient(), snap["snapshot_id"], limit=1)

                # All six non-observed states are declined cleanly by extract_numeric_table
                non_obs_att = await call(
                    "measurement_record_attempt",
                    {
                        "experiment_id": exp["experiment_id"],
                        "spec": {
                            "status": "completed",
                            "specimen_id": s1["specimen_id"],
                            "reading_index": 2,
                            "condition_records": [
                                {"name": "temp", "status": "confirmed", "value": 25, "unit": "degC"}
                            ],
                        },
                        "idempotency_key": "att-non-obs",
                    },
                )
                non_obs = (
                    await call(
                        "measurement_record_results",
                        {
                            "attempt_id": non_obs_att["attempt_id"],
                            "expected_attempt_revision": 1,
                            "results": [
                                {
                                    "metric": "m1",
                                    "status": "censored",
                                    "unit": "kPa",
                                    "lower_bound": 100,
                                    "upper_bound": 500,
                                    "explanation": "Interval censored",
                                },
                                {
                                    "metric": "m2",
                                    "status": "not_detected",
                                    "unit": "kPa",
                                    "explanation": "No peak",
                                },
                                {
                                    "metric": "m3",
                                    "status": "missing",
                                    "unit": "kPa",
                                    "explanation": "Lost channel",
                                },
                                {
                                    "metric": "m4",
                                    "status": "failed",
                                    "unit": "kPa",
                                    "explanation": "Sensor fault",
                                },
                                {
                                    "metric": "m5",
                                    "status": "infeasible",
                                    "unit": "kPa",
                                    "explanation": "Out of instrument range",
                                },
                            ],
                            "idempotency_key": "res-non-obs",
                        },
                    )
                )["results"]
                snap_non_obs = await call(
                    "measurement_create_evidence_snapshot",
                    {
                        "spec": {
                            "title": "Non-observed states",
                            "result_ids": [r["result_id"] for r in non_obs],
                        },
                        "idempotency_key": "snap-non-obs",
                    },
                )
                col_non_obs = await collect_evidence_snapshot(
                    client, snap_non_obs["snapshot_id"], limit=2
                )
                with pytest.raises(NumericImportDeclinedError) as exc_info:
                    extract_numeric_table(col_non_obs)
                assert [d["status"] for d in exc_info.value.declined_members] == [
                    "censored",
                    "not_detected",
                    "missing",
                    "failed",
                    "infeasible",
                ]
                assert exc_info.value.declined_members[0]["lower_bound"] == 100
                assert exc_info.value.declined_members[0]["upper_bound"] == 500

    asyncio.run(exercise())
