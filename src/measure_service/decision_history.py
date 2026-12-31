"""One host-configured, read-only decision history request over stdin/stdout."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from .bo_campaign_client import (
    Cursor,
    _check_client,
    _identifier,
    _unique_fields,
    collect_bo_decision_evidence,
    list_bo_decisions,
)
from .bounded_json import preflight_json
from .decision_client import DecisionMismatch, DecisionReceipt
from .snapshot_client import collect_observation_snapshot
from .storage import canonical, registry_connection, sha256

_MAX_REQUEST = 16_384


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    campaign_id: str


class _List(_Request):
    op: Literal["list"]
    cursor: Cursor | None = None


class _Read(_Request):
    op: Literal["read"]
    receipt: DecisionReceipt


def _resolution(record):
    evidence = record["observation"]["evidence"]
    (result,) = (
        item["resolution_result"] for item in evidence["analytes"] if item["analyte_id"] == "B"
    )
    if (
        result["metric"] != "resolution"
        or result["analyte_reference"] != "B"
        or result["attempt_id"] != record["attempt_id"]
        or result["attempt_revision"] != record["attempt_revision"]
        or sha256(result["outcome"]) != result["input_sha256"]
    ):
        raise DecisionMismatch("Unexpected resolution binding")
    return result


def original_report(original):
    """The single-attempt chromatography report supported by this reader."""
    (old,) = original["observations"]
    result = _resolution(old)
    return {
        "decision": original["decision"],
        "decision_sha256": original["decision_sha256"],
        "original_acceptance": old["observation"]["assessment"]["analytical_acceptance"],
        "original_result": result["result_id"],
        "original_resolution_b": result["normalized_value"],
        "intended": original["experiments"][0]["spec"]["intended_conditions"],
        "actual": original["attempts"][0]["spec"]["actual_conditions"],
    }


def correction_fields(original, updated):
    """Compare two verified snapshots before exposing any corrected fields."""
    (old,) = original["observations"]
    (new,) = updated["observations"]
    identity = ("contract_id", "experiment_id", "attempt_id", "attempt_revision")
    if any(old[k] != new[k] for k in identity):
        raise DecisionMismatch("The correction concerns a different attempt")
    if new["observation"]["evidence"]["observation_origin"] != original["decision"]["origin"]:
        raise DecisionMismatch("The correction changed the evidence origin")
    for name in ("experiments", "attempts"):
        if original[name][0]["input_sha256"] != updated[name][0]["input_sha256"]:
            raise DecisionMismatch("The correction changed the settings")
    result = _resolution(new)
    prior = result["outcome"]["supersedes_result_id"]
    if prior != _resolution(old)["result_id"] or prior == result["result_id"]:
        raise DecisionMismatch("The correction did not supersede the original value")
    return {
        "corrected_acceptance": new["observation"]["assessment"]["analytical_acceptance"],
        "correction": snapshot_reference(updated["snapshot"]),
        "supersedes_result": prior,
        "corrected_result": result["result_id"],
        "corrected_resolution_b": result["normalized_value"],
    }


def snapshot_reference(snapshot):
    return {
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot_sha256": snapshot["sha256"],
        "contract_id": snapshot["contract_id"],
        "members": snapshot["members"],
    }


def _successor(record):
    """Find the direct B result successor and exactly one snapshot citing it.

    The service started by this adapter uses the local stdio principal. This
    read-only lookup uses that same owner and never selects by date or value.
    """
    result = _resolution(record)
    with registry_connection() as con:
        row = con.execute(
            """SELECT r.payload, r.digest, s.id, s.digest AS successor_digest,
                      s.payload AS successor_payload, s.attempt_id, s.attempt_revision,
                      s.metric, s.analyte_reference
               FROM experiment_results r
               LEFT JOIN experiment_results s ON s.owner=r.owner AND s.supersedes_id=r.id
               WHERE r.owner='local' AND r.id=? AND r.attempt_id=? AND r.attempt_revision=?
                 AND r.metric='resolution' AND r.analyte_reference='B'""",
            (result["result_id"], record["attempt_id"], record["attempt_revision"]),
        ).fetchone()
        if (
            not row
            or row["digest"] != result["input_sha256"]
            or sha256(json.loads(row["payload"])) != row["digest"]
        ):
            raise DecisionMismatch("Missing or changed source result")
        if row["id"] is None:
            return None
        if (
            any(
                row[k] != result[k]
                for k in ("attempt_id", "attempt_revision", "metric", "analyte_reference")
            )
            or sha256(json.loads(row["successor_payload"])) != row["successor_digest"]
        ):
            raise DecisionMismatch("Changed result lineage")
        matches = con.execute(
            """SELECT m.snapshot_id FROM analytical_observations o
               JOIN observation_snapshot_members m ON m.owner=o.owner AND m.observation_id=o.id
               WHERE o.owner='local' AND o.contract_id=? AND o.experiment_id=?
                 AND o.attempt_id=? AND o.attempt_revision=?
                 AND EXISTS (
                   SELECT 1 FROM json_each(o.payload, '$.input_spec.analytes') a
                   WHERE json_extract(a.value, '$.analyte_id')='B'
                     AND json_extract(a.value, '$.resolution_result_id')=?
                 ) LIMIT 2""",
            (
                record["contract_id"],
                record["experiment_id"],
                record["attempt_id"],
                record["attempt_revision"],
                row["id"],
            ),
        ).fetchall()
    if len(matches) != 1:
        raise DecisionMismatch("No unique snapshot for the corrected result")
    return matches[0]["snapshot_id"], row["id"], row["successor_digest"]


def _missing(view):
    (record,) = view["observations"]
    return record["observation"]["evidence"]["required_analytes_without_declared_evidence"]


async def read_history(client, measurements, receipt):
    """Join a verified decision with the unique direct correction in this local registry."""
    original = await collect_bo_decision_evidence(client, measurements, receipt)
    response = {
        "version": "measurement-history/1",
        "report": original_report(original),
        "original_missing_analytes": _missing(original),
        "correction_status": "none",
    }
    # A secondary lookup can fail independently. Never return a partial correction.
    try:
        linked = _successor(original["observations"][0])
        if linked is None:
            return response
        from .observations import get_observation_snapshot

        snapshot_id, result_id, digest = linked
        snapshot = get_observation_snapshot("local", snapshot_id)
        updated = await collect_observation_snapshot(measurements, snapshot_reference(snapshot))
        fields = correction_fields(original, updated)
        result = _resolution(updated["observations"][0])
        if (result["result_id"], result["input_sha256"]) != (result_id, digest):
            raise DecisionMismatch("Corrected result differs from the stored successor")
        missing = _missing(updated)
    except Exception:
        response["correction_status"] = "unavailable"
    else:
        response["report"].update(fields)
        response["corrected_missing_analytes"] = missing
        response["correction_status"] = "verified"
    return response


def _check_receipt(receipt, campaign_id, retained):
    scope = receipt.scope
    if scope.campaign_id != campaign_id:
        raise DecisionMismatch("Different campaign")
    if (
        retained is not None
        and (scope.decision_id, scope.decision_revision)
        == (retained.scope.decision_id, retained.scope.decision_revision)
        and receipt != retained
    ):
        raise DecisionMismatch("Conflicting receipt")


async def _read_local(client, request, directory):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-m", "measure_service"],
        env={
            "MEASURE_MCP_DATA_DIR": directory,
            "MEASURE_MCP_IDENTITY": "local",
            "MEASURE_MCP_TOOL_GROUPS": '["methods","experiments","observations"]',
        },
    )
    async with (
        stdio_client(parameters) as (reader, writer),
        ClientSession(reader, writer) as measurements,
    ):
        await measurements.initialize()
        try:
            return await read_history(client, measurements, request.receipt.model_dump())
        except (DecisionMismatch, ValidationError):
            return {"error": "mismatch"}


def _decode(data, max_bytes=_MAX_REQUEST):
    if len(data) > max_bytes:
        raise ValueError("Oversized request")
    value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields)
    preflight_json(value, "history request", max_bytes=max_bytes, fail=ValueError)
    return value


@asynccontextmanager
async def _session(campaign):
    """Resolve one linked campaign and its trusted host settings for this request."""
    _identifier(campaign)
    directory = os.environ["MEASURE_MCP_DATA_DIR"]
    key = os.environ["MEASURE_BO_API_KEY"]
    root = os.environ["MEASURE_BO_API_ROOT"]
    if not Path(directory).is_absolute() or not root.endswith("/api/v1/"):
        raise ValueError("Invalid host configuration")
    if campaign != os.environ.get("MEASURE_BO_CAMPAIGN_ID", campaign):
        raise DecisionMismatch("Different linked campaign")
    retained = None
    if "MEASURE_HISTORY_RECEIPT" in os.environ:
        retained = DecisionReceipt.model_validate(
            _decode(os.environ["MEASURE_HISTORY_RECEIPT"].encode())
        )
        if retained.scope.campaign_id != campaign:
            raise DecisionMismatch("Receipt from another campaign")

    async with httpx.AsyncClient(
        base_url=root,
        headers={"X-API-Key": key, "Cache-Control": "no-store"},
        trust_env=False,
        timeout=10,
    ) as client:
        _check_client(client)
        yield client, directory, retained


async def _run(raw):
    request = (_List if raw.get("op") == "list" else _Read).model_validate(raw)
    campaign = request.campaign_id
    async with _session(campaign) as (client, directory, retained):
        if isinstance(request, _List):
            page = await list_bo_decisions(client, campaign, request.cursor)
            for item in page["items"]:
                _check_receipt(DecisionReceipt.model_validate(item["receipt"]), campaign, retained)
            return page
        _check_receipt(request.receipt, campaign, retained)
        return await _read_local(client, request, directory)


def _exchange(run, max_bytes=_MAX_REQUEST):
    try:
        request = _decode(sys.stdin.buffer.read(max_bytes + 1), max_bytes)
        result = asyncio.run(run(request))
        output = canonical(result)
    except (DecisionMismatch, ValidationError):
        output = canonical({"error": "mismatch"})
    except Exception:
        # Never pass planner bodies, filesystem paths or transport exceptions to the host.
        output = canonical({"error": "unavailable"})
    sys.stdout.buffer.write(output.encode("utf-8") + b"\n")


def main():
    _exchange(_run)


if __name__ == "__main__":
    main()
