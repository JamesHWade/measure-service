"""End-to-end evidence lineage workflow over stdio MCP without R.

Demonstrates owned specimens and preparations, confirmed/deviated/unavailable
executed settings, uncertainty preservation, result correction, retry replay,
repeated readings versus independent preparations, numeric-importer refusal on
censored data without mutating stored evidence, and restart verification.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from measure_service.evidence_lineage_client import (
    NumericImportDeclinedError,
    collect_evidence_snapshot,
    extract_numeric_table,
)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _server_params(data_dir: str) -> StdioServerParameters:
    env = dict(
        os.environ,
        MEASURE_MCP_TOOL_GROUPS='["discovery", "experiments"]',
        MEASURE_MCP_DATA_DIR=data_dir,
        MEASURE_MCP_IDENTITY="local",
        MEASURE_MCP_R="/not-used-by-registry/R",
    )
    return StdioServerParameters(command=sys.executable, args=["-m", "measure_service"], env=env)


async def _call(client: ClientSession, name: str, arguments: dict) -> dict:
    response = await client.call_tool(name, arguments)
    if response.isError or response.structuredContent is None:
        raise RuntimeError(f"{name} failed: {response.content}")
    return response.structuredContent


async def run(data_dir: str) -> dict:
    store_file = Path(data_dir) / "measure.sqlite3"
    external_binding = {
        "source_system": "synthetic:external-planner",
        "campaign_id": "coating-campaign-1",
        "intent_revision": 1,
        "action_id": "action-cool-6",
        "review_id": "review-demo-1",
    }
    uncertainty = {
        "status": "reported",
        "standard_uncertainty": 200,
        "unit": "kPa",
        "method": "Illustrative repeatability SD",
        "assumptions": "Constant spread under synthetic protocol",
    }

    async with stdio_client(_server_params(data_dir)) as (read, write):
        async with ClientSession(read, write) as client:
            await client.initialize()

            # Register two independent preparations (P01, P02) and one below-limit preparation (P03).
            s01 = await _call(
                client,
                "measurement_register_specimen",
                {
                    "spec": {
                        "specimen_code": "S01",
                        "preparation_id": "P01",
                        "material_label": "Coating formulation A",
                        "source": "synthetic:lab-prep",
                    },
                    "idempotency_key": "spec-s01",
                },
            )
            s02 = await _call(
                client,
                "measurement_register_specimen",
                {
                    "spec": {
                        "specimen_code": "S02",
                        "preparation_id": "P02",
                        "material_label": "Coating formulation A",
                        "source": "synthetic:lab-prep",
                    },
                    "idempotency_key": "spec-s02",
                },
            )
            s03 = await _call(
                client,
                "measurement_register_specimen",
                {
                    "spec": {
                        "specimen_code": "S03",
                        "preparation_id": "P03",
                        "material_label": "Coating formulation A",
                        "source": "synthetic:lab-prep",
                    },
                    "idempotency_key": "spec-s03",
                },
            )

            design = await _call(
                client,
                "measurement_create_experiment",
                {
                    "spec": {
                        "title": "Synthetic coating strength evidence",
                        "source": "manual",
                        "external_binding": external_binding,
                        "intended_conditions": [
                            {"name": "temperature", "value": 140, "unit": "degC"},
                            {"name": "duration", "value": 60, "unit": "min"},
                        ],
                    },
                    "idempotency_key": "design-coating-1",
                },
            )

            # Reading 1 of S01 (P01) with explicitly confirmed and deviated settings.
            a1 = await _call(
                client,
                "measurement_record_attempt",
                {
                    "experiment_id": design["experiment_id"],
                    "spec": {
                        "status": "completed",
                        "evaluator_kind": "manual",
                        "operator_reference": "analyst-1",
                        "batch_reference": "batch-2026-11-01",
                        "run_order": 1,
                        "specimen_id": s01["specimen_id"],
                        "acquisition_reference": "acq-s01-r1",
                        "reading_index": 1,
                        "external_binding": external_binding,
                        "method_reference": "Synthetic coating strength / 1",
                        "condition_records": [
                            {
                                "name": "temperature",
                                "status": "deviated",
                                "value": 141.5,
                                "unit": "degC",
                                "reason": "Oven stabilized 1.5 degC above setpoint",
                                "evidence_source": "instrument_readback",
                            },
                            {
                                "name": "duration",
                                "status": "confirmed",
                                "value": 60,
                                "unit": "min",
                                "evidence_source": "instrument_readback",
                            },
                        ],
                        "raw_artifacts": [
                            {
                                "artifact_kind": "raw_data",
                                "label": "S01-reading-1.raw",
                                "sha256": _sha256_text("raw:S01:1:50000"),
                            }
                        ],
                        "actual_resource_costs": [
                            {
                                "resource": "preparations",
                                "value": 1,
                                "unit": "1",
                                "basis": "measured",
                            }
                        ],
                        "ended_at": "2026-11-01T10:01:00Z",
                    },
                    "idempotency_key": "attempt-s01-r1",
                },
            )
            r1_args = {
                "attempt_id": a1["attempt_id"],
                "expected_attempt_revision": 1,
                "results": [
                    {
                        "metric": "strength",
                        "status": "observed",
                        "unit": "kPa",
                        "value": 50000,
                        "uncertainty": uncertainty,
                        "processing_reference": "calibration-v1",
                    }
                ],
                "idempotency_key": "result-s01-r1-v1",
            }
            r1 = (await _call(client, "measurement_record_results", r1_args))["results"][0]
            # Identical retry returns the exact same result.
            r1_retry = (await _call(client, "measurement_record_results", r1_args))["results"][0]
            if r1_retry != r1:
                raise RuntimeError("Retry did not return identical result")

            snap_original = await _call(
                client,
                "measurement_create_evidence_snapshot",
                {
                    "spec": {
                        "title": "Original reading S01-r1",
                        "result_ids": [r1["result_id"]],
                        "external_binding": external_binding,
                        "expected_origin": "manual",
                        "expected_specimen_ids": [s01["specimen_id"]],
                    },
                    "idempotency_key": "snap-original",
                },
            )

            # Reprocess S01-r1: supersedes r1 while preserving logical_measurement_id.
            r1_corrected = (
                await _call(
                    client,
                    "measurement_record_results",
                    {
                        "attempt_id": a1["attempt_id"],
                        "expected_attempt_revision": 1,
                        "results": [
                            {
                                "metric": "strength",
                                "status": "observed",
                                "unit": "kPa",
                                "value": 49200,
                                "supersedes_result_id": r1["result_id"],
                                "explanation": "Reprocessed with corrected load-cell calibration",
                                "uncertainty": uncertainty,
                                "processing_reference": "calibration-v2",
                            }
                        ],
                        "idempotency_key": "result-s01-r1-v2",
                    },
                )
            )["results"][0]
            snap_corrected = await _call(
                client,
                "measurement_create_evidence_snapshot",
                {
                    "spec": {
                        "title": "Corrected reading S01-r1",
                        "result_ids": [r1_corrected["result_id"]],
                        "external_binding": external_binding,
                        "expected_origin": "manual",
                        "expected_specimen_ids": [s01["specimen_id"]],
                    },
                    "idempotency_key": "snap-corrected",
                },
            )

            # Second reading of the SAME specimen S01 (P01): not a new independent preparation.
            a2 = await _call(
                client,
                "measurement_record_attempt",
                {
                    "experiment_id": design["experiment_id"],
                    "spec": {
                        "status": "completed",
                        "evaluator_kind": "manual",
                        "specimen_id": s01["specimen_id"],
                        "acquisition_reference": "acq-s01-r2",
                        "reading_index": 2,
                        "condition_records": [
                            {
                                "name": "temperature",
                                "status": "confirmed",
                                "value": 140,
                                "unit": "degC",
                            },
                            {"name": "duration", "status": "confirmed", "value": 60, "unit": "min"},
                        ],
                        "ended_at": "2026-11-01T10:02:00Z",
                    },
                    "idempotency_key": "attempt-s01-r2",
                },
            )
            r2 = (
                await _call(
                    client,
                    "measurement_record_results",
                    {
                        "attempt_id": a2["attempt_id"],
                        "expected_attempt_revision": 1,
                        "results": [
                            {
                                "metric": "strength",
                                "status": "observed",
                                "unit": "kPa",
                                "value": 49300,
                                "uncertainty": uncertainty,
                            }
                        ],
                        "idempotency_key": "result-s01-r2",
                    },
                )
            )["results"][0]

            # Independent preparation S02 (P02) with a valid observed zero.
            a3 = await _call(
                client,
                "measurement_record_attempt",
                {
                    "experiment_id": design["experiment_id"],
                    "spec": {
                        "status": "completed",
                        "evaluator_kind": "manual",
                        "specimen_id": s02["specimen_id"],
                        "acquisition_reference": "acq-s02-r1",
                        "reading_index": 1,
                        "condition_records": [
                            {
                                "name": "temperature",
                                "status": "confirmed",
                                "value": 140,
                                "unit": "degC",
                            },
                            {"name": "duration", "status": "confirmed", "value": 60, "unit": "min"},
                        ],
                        "ended_at": "2026-11-02T10:01:00Z",
                    },
                    "idempotency_key": "attempt-s02-r1",
                },
            )
            r3 = (
                await _call(
                    client,
                    "measurement_record_results",
                    {
                        "attempt_id": a3["attempt_id"],
                        "expected_attempt_revision": 1,
                        "results": [
                            {
                                "metric": "strength",
                                "status": "observed",
                                "unit": "kPa",
                                "value": 0,
                                "uncertainty": {
                                    "status": "unavailable",
                                    "reason": "Delaminated specimen with zero measured load",
                                },
                            }
                        ],
                        "idempotency_key": "result-s02-r1",
                    },
                )
            )["results"][0]

            # Mixed snapshot with below-limit result on S03 (P03).
            a4 = await _call(
                client,
                "measurement_record_attempt",
                {
                    "experiment_id": design["experiment_id"],
                    "spec": {
                        "status": "completed",
                        "evaluator_kind": "manual",
                        "specimen_id": s03["specimen_id"],
                        "acquisition_reference": "acq-s03-r1",
                        "reading_index": 1,
                        "condition_records": [
                            {
                                "name": "temperature",
                                "status": "confirmed",
                                "value": 140,
                                "unit": "degC",
                            },
                            {"name": "duration", "status": "confirmed", "value": 60, "unit": "min"},
                        ],
                        "ended_at": "2026-11-03T10:01:00Z",
                    },
                    "idempotency_key": "attempt-s03-r1",
                },
            )
            r4 = (
                await _call(
                    client,
                    "measurement_record_results",
                    {
                        "attempt_id": a4["attempt_id"],
                        "expected_attempt_revision": 1,
                        "results": [
                            {
                                "metric": "strength",
                                "status": "below_limit",
                                "unit": "kPa",
                                "upper_bound": 5000,
                                "explanation": "Below the 5000 kPa reporting limit",
                            }
                        ],
                        "idempotency_key": "result-s03-r1",
                    },
                )
            )["results"][0]

            # Unavailable executed setting: never backfilled from intended 140 degC.
            a5 = await _call(
                client,
                "measurement_record_attempt",
                {
                    "experiment_id": design["experiment_id"],
                    "spec": {
                        "status": "completed",
                        "evaluator_kind": "manual",
                        "specimen_id": s02["specimen_id"],
                        "acquisition_reference": "acq-s02-r2",
                        "reading_index": 2,
                        "condition_records": [
                            {
                                "name": "temperature",
                                "status": "unavailable",
                                "reason": "Oven thermocouple log lost before readback",
                                "evidence_source": "unknown",
                            },
                            {"name": "duration", "status": "confirmed", "value": 60, "unit": "min"},
                        ],
                        "ended_at": "2026-11-02T10:05:00Z",
                    },
                    "idempotency_key": "attempt-s02-r2-unavailable",
                },
            )
            r5 = (
                await _call(
                    client,
                    "measurement_record_results",
                    {
                        "attempt_id": a5["attempt_id"],
                        "expected_attempt_revision": 1,
                        "results": [
                            {
                                "metric": "strength",
                                "status": "observed",
                                "unit": "kPa",
                                "value": 49500,
                            }
                        ],
                        "idempotency_key": "result-s02-r2",
                    },
                )
            )["results"][0]

            snap_positive = await _call(
                client,
                "measurement_create_evidence_snapshot",
                {
                    "spec": {
                        "title": "Positive measured table (correction + repeat + independent prep)",
                        "result_ids": [r1_corrected["result_id"], r2["result_id"], r3["result_id"]],
                        "expected_origin": "manual",
                    },
                    "idempotency_key": "snap-positive",
                },
            )
            snap_mixed = await _call(
                client,
                "measurement_create_evidence_snapshot",
                {
                    "spec": {
                        "title": "Mixed measured + below-limit table",
                        "result_ids": [r3["result_id"], r4["result_id"]],
                        "expected_origin": "manual",
                    },
                    "idempotency_key": "snap-mixed",
                },
            )
            snap_unknown_setting = await _call(
                client,
                "measurement_create_evidence_snapshot",
                {
                    "spec": {
                        "title": "Unavailable executed setting retained with exclusion reason",
                        "result_ids": [r5["result_id"]],
                        "expected_origin": "manual",
                    },
                    "idempotency_key": "snap-unknown-setting",
                },
            )

    # Fresh server process after restart: verify immutability and numeric import behavior.
    before_bytes = store_file.read_bytes()
    async with stdio_client(_server_params(data_dir)) as (read, write):
        async with ClientSession(read, write) as client:
            await client.initialize()
            col_orig = await collect_evidence_snapshot(client, snap_original["snapshot_id"])
            col_corr = await collect_evidence_snapshot(client, snap_corrected["snapshot_id"])
            col_pos = await collect_evidence_snapshot(client, snap_positive["snapshot_id"])
            col_mix = await collect_evidence_snapshot(client, snap_mixed["snapshot_id"])
            col_unk = await collect_evidence_snapshot(client, snap_unknown_setting["snapshot_id"])

    if store_file.read_bytes() != before_bytes:
        raise RuntimeError("Read-only snapshot verification modified the store")

    numeric_rows = extract_numeric_table(col_pos)
    declined_mixed = None
    try:
        extract_numeric_table(col_mix)
    except NumericImportDeclinedError as exc:
        declined_mixed = exc.declined_members
    else:
        raise RuntimeError("Expected numeric importer to decline below_limit member")

    declined_unknown = None
    try:
        extract_numeric_table(col_unk)
    except NumericImportDeclinedError as exc:
        declined_unknown = exc.declined_members
    else:
        raise RuntimeError("Expected numeric importer to decline unavailable executed setting")

    return {
        "original_snapshot_sha256": col_orig["receipt"]["snapshot_sha256"],
        "corrected_snapshot_sha256": col_corr["receipt"]["snapshot_sha256"],
        "logical_measurement_preserved": (
            col_orig["members"][0]["measurement_identity"]["logical_measurement_id"]
            == col_corr["members"][0]["measurement_identity"]["logical_measurement_id"]
        ),
        "predecessor_matches": (
            col_corr["members"][0]["measurement_identity"]["predecessor_result_id"]
            == col_orig["members"][0]["outcome"]["result_id"]
        ),
        "positive_summary": col_pos["receipt"]["summary"],
        "numeric_row_values": [row["value"] for row in numeric_rows],
        "declined_mixed_statuses": [item["status"] for item in declined_mixed],
        "declined_unknown_settings": declined_unknown[0]["reasons"][0]["unavailable_settings"],
    }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="measure-evidence-lineage-") as directory:
        print(json.dumps(asyncio.run(run(directory)), indent=2))
