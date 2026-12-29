"""Verified MCP collector and strict numeric importer for evidence snapshots.

The collector verifies every ordered snapshot digest, member digest and
optionally re-checks linked immutable registry records over read-only MCP calls.
The numeric importer declines censored, missing, failed, non-detected,
infeasible, simulated or unknown-setting records without mutating stored data.
"""

from __future__ import annotations

from typing import Any

from .bounded_json import preflight_json
from .evidence_client import _call
from .evidence_lineage import (
    EVIDENCE_MEMBER_PROFILE,
    EVIDENCE_MEMBERS_PAGE_PROFILE,
    EVIDENCE_SNAPSHOT_PROFILE,
    MAX_MEMBER_PAGE,
    MAX_RECORD_BYTES,
    MAX_SNAPSHOT_MEMBERS,
    SCHEMA_VERSION,
)
from .storage import sha256

_SNAPSHOT_PAYLOAD_KEYS = (
    "title",
    "external_binding",
    "expected_origin",
    "observation_model_reference",
    "notes",
    "summary",
    "members",
)


class NumericImportDeclinedError(ValueError):
    """Raised when a numeric-only consumer declines an evidence snapshot."""

    def __init__(self, message: str, *, declined_members: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.declined_members = declined_members


def _fail(message: str) -> ValueError:
    return ValueError(f"Evidence snapshot collection failed: {message}")


def _verify_receipt(receipt: Any, snapshot_id: str) -> dict[str, Any]:
    preflight_json(receipt, "evidence snapshot receipt", max_bytes=MAX_RECORD_BYTES, fail=_fail)
    if not isinstance(receipt, dict):
        raise _fail("receipt must be a JSON object")
    if (
        receipt.get("profile") != EVIDENCE_SNAPSHOT_PROFILE
        or receipt.get("schema_version") != SCHEMA_VERSION
        or receipt.get("snapshot_id") != snapshot_id
    ):
        raise _fail("receipt profile or snapshot identity mismatch")
    payload = {key: receipt[key] for key in _SNAPSHOT_PAYLOAD_KEYS if key in receipt}
    if set(payload) != set(_SNAPSHOT_PAYLOAD_KEYS):
        raise _fail("receipt payload is missing required fields")
    if sha256(payload) != receipt.get("snapshot_sha256"):
        raise _fail("snapshot_sha256 does not match canonical snapshot contents")
    return receipt


async def collect_evidence_snapshot(
    client: Any,
    snapshot_id: str,
    *,
    limit: int = 10,
    verify_registry_links: bool = True,
) -> dict[str, Any]:
    """Collect and cryptographically verify an ordered immutable evidence snapshot over MCP."""
    if type(limit) is not int or not 1 <= limit <= MAX_MEMBER_PAGE:
        raise _fail(f"limit must be an integer between 1 and {MAX_MEMBER_PAGE}")
    receipt = _verify_receipt(
        await _call(client, "measurement_get_evidence_snapshot", {"snapshot_id": snapshot_id}),
        snapshot_id,
    )
    compact_members = receipt["members"]
    if (
        not isinstance(compact_members, list)
        or not 1 <= len(compact_members) <= MAX_SNAPSHOT_MEMBERS
    ):
        raise _fail("receipt member list is empty or exceeds the maximum bound")
    total = len(compact_members)
    collected: list[dict[str, Any]] = []
    offset = 0
    pages = 0
    while offset < total:
        page = await _call(
            client,
            "measurement_read_evidence_snapshot_members",
            {"snapshot_id": snapshot_id, "offset": offset, "limit": limit},
        )
        preflight_json(
            page, "evidence snapshot members page", max_bytes=MAX_RECORD_BYTES, fail=_fail
        )
        if (
            not isinstance(page, dict)
            or page.get("profile") != EVIDENCE_MEMBERS_PAGE_PROFILE
            or page.get("schema_version") != SCHEMA_VERSION
            or page.get("snapshot_id") != snapshot_id
            or page.get("snapshot_sha256") != receipt["snapshot_sha256"]
            or page.get("offset") != offset
            or page.get("total_count") != total
        ):
            raise _fail("snapshot member page metadata mismatch")
        items = page.get("members")
        if not isinstance(items, list) or not items or len(items) > limit:
            raise _fail("snapshot member page count is invalid")
        for member in items:
            if not isinstance(member, dict):
                raise _fail("snapshot member must be a JSON object")
            if (
                member.get("profile") != EVIDENCE_MEMBER_PROFILE
                or member.get("schema_version") != SCHEMA_VERSION
            ):
                raise _fail("snapshot member profile mismatch")
            idx = len(collected)
            if idx >= total:
                raise _fail("snapshot returned more members than declared in receipt")
            expected = compact_members[idx]
            member_sha256 = member.get("member_sha256")
            member_body = {k: v for k, v in member.items() if k != "member_sha256"}
            if sha256(member_body) != member_sha256 or member_sha256 != expected["member_sha256"]:
                raise _fail(f"member {idx} digest does not match snapshot receipt")
            if (
                member["ordinal"] != idx
                or member["outcome"]["result_id"] != expected["result_id"]
                or member["outcome"]["result_sha256"] != expected["result_sha256"]
                or member["measurement_identity"]["root_result_id"] != expected["root_result_id"]
                or member["measurement_identity"]["logical_measurement_id"]
                != expected["logical_measurement_id"]
                or member["attempt"]["attempt_id"] != expected["attempt_id"]
                or member["attempt"]["attempt_revision"] != expected["attempt_revision"]
                or member["design"]["experiment_id"] != expected["experiment_id"]
            ):
                raise _fail(f"member {idx} identity disagrees with snapshot receipt")
            collected.append(member)
        offset = len(collected)
        expected_next = offset if offset < total else None
        if page.get("next_offset") != expected_next:
            raise _fail("snapshot member page continuation mismatch")
        pages += 1
        if pages > total + 1:
            raise _fail("snapshot member pagination exceeded bounded page count")

    if verify_registry_links:
        for member in collected:
            result = await _call(
                client,
                "measurement_get_result",
                {"result_id": member["outcome"]["result_id"]},
            )
            if (
                result.get("input_sha256") != member["outcome"]["result_sha256"]
                or result.get("attempt_id") != member["attempt"]["attempt_id"]
                or result.get("attempt_revision") != member["attempt"]["attempt_revision"]
            ):
                raise _fail("live result record does not match snapshot digest")
            pred_id = member["measurement_identity"]["predecessor_result_id"]
            if pred_id is not None:
                pred = await _call(client, "measurement_get_result", {"result_id": pred_id})
                if (
                    pred.get("input_sha256")
                    != member["measurement_identity"]["predecessor_result_sha256"]
                ):
                    raise _fail("predecessor result digest does not match snapshot")
            attempt = await _call(
                client,
                "measurement_get_attempt",
                {
                    "attempt_id": member["attempt"]["attempt_id"],
                    "revision": member["attempt"]["attempt_revision"],
                },
            )
            if (
                attempt.get("input_sha256") != member["attempt"]["attempt_input_sha256"]
                or attempt.get("experiment_id") != member["design"]["experiment_id"]
            ):
                raise _fail("attempt revision digest does not match snapshot")
            design = await _call(
                client,
                "measurement_get_experiment",
                {"experiment_id": member["design"]["experiment_id"]},
            )
            if design.get("input_sha256") != member["design"]["experiment_input_sha256"]:
                raise _fail("experiment design digest does not match snapshot")
            if member["specimen"] is not None:
                specimen = await _call(
                    client,
                    "measurement_get_specimen",
                    {"specimen_id": member["specimen"]["specimen_id"]},
                )
                if specimen.get("input_sha256") != member["specimen"]["input_sha256"]:
                    raise _fail("specimen digest does not match snapshot")

    return {
        "receipt": receipt,
        "members": collected,
    }


def extract_numeric_table(
    collected: dict[str, Any],
    *,
    allow_origins: tuple[str, ...] = ("manual", "instrument"),
) -> list[dict[str, Any]]:
    """Extract numeric rows for a downstream numeric-only importer, declining unsupported states.

    Preserves stated origin, original units, uncertainty, logical measurement ID,
    predecessor links and verified actual conditions (never intended fallbacks).
    Raises :class:`NumericImportDeclinedError` without mutating stored records if
    any member is censored, below-limit, missing, non-detected, failed,
    infeasible, outside ``allow_origins``, or has unavailable executed settings.
    """
    receipt = collected["receipt"]
    members = collected["members"]
    declined: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []

    for member in members:
        outcome = member["outcome"]
        attempt = member["attempt"]
        audit = member["setting_audit"]
        identity = member["measurement_identity"]
        reasons: list[dict[str, Any]] = []

        if outcome["status"] != "observed":
            reasons.append(
                {
                    "code": "non_observed_outcome",
                    "status": outcome["status"],
                    "lower_bound": outcome["lower_bound"],
                    "upper_bound": outcome["upper_bound"],
                    "unit": outcome["unit"],
                    "explanation": outcome["explanation"],
                }
            )
        if attempt["origin"] not in allow_origins:
            reasons.append(
                {
                    "code": "disallowed_origin",
                    "origin": attempt["origin"],
                    "allowed_origins": list(allow_origins),
                }
            )
        if not audit["training_settings_eligible"] or audit["training_conditions"] is None:
            reasons.append(
                {
                    "code": "unavailable_executed_setting",
                    "unavailable_settings": audit["unavailable_settings"],
                    "exclusion_reasons": audit["exclusion_reasons"],
                }
            )

        if reasons:
            declined.append(
                {
                    "ordinal": member["ordinal"],
                    "result_id": outcome["result_id"],
                    "logical_measurement_id": identity["logical_measurement_id"],
                    "origin": attempt["origin"],
                    "metric": outcome["metric"],
                    "status": outcome["status"],
                    "unit": outcome["unit"],
                    "lower_bound": outcome["lower_bound"],
                    "upper_bound": outcome["upper_bound"],
                    "reasons": reasons,
                }
            )
            continue

        specimen = member["specimen"]
        rows.append(
            {
                "snapshot_id": receipt["snapshot_id"],
                "snapshot_sha256": receipt["snapshot_sha256"],
                "member_sha256": member["member_sha256"],
                "logical_measurement_id": identity["logical_measurement_id"],
                "root_result_id": identity["root_result_id"],
                "result_id": outcome["result_id"],
                "result_sha256": outcome["result_sha256"],
                "processing_revision": identity["processing_revision"],
                "predecessor_result_id": identity["predecessor_result_id"],
                "predecessor_result_sha256": identity["predecessor_result_sha256"],
                "refit_decision_required": member["refit_decision_required"],
                "experiment_id": member["design"]["experiment_id"],
                "attempt_id": attempt["attempt_id"],
                "attempt_revision": attempt["attempt_revision"],
                "specimen_id": specimen["specimen_id"] if specimen else None,
                "specimen_code": specimen["specimen_code"] if specimen else None,
                "preparation_id": (
                    specimen["preparation_id"] if specimen else attempt["replicate_group"]
                ),
                "aliquot_code": specimen["aliquot_code"] if specimen else None,
                "acquisition_reference": attempt["acquisition_reference"],
                "reading_index": attempt["reading_index"],
                "origin": attempt["origin"],
                "metric": outcome["metric"],
                "analyte_reference": outcome["analyte_reference"],
                "status": outcome["status"],
                "value": outcome["value"],
                "unit": outcome["unit"],
                "uncertainty": outcome["uncertainty"],
                "actual_conditions": audit["training_conditions"],
                "has_deviations": audit["has_deviations"],
                "observed_at": attempt["ended_at"],
            }
        )

    if declined:
        raise NumericImportDeclinedError(
            f"Declined numeric import for {len(declined)} of {len(members)} snapshot members; "
            "source snapshot and registry records remain unchanged",
            declined_members=declined,
        )
    return rows


__all__ = [
    "NumericImportDeclinedError",
    "collect_evidence_snapshot",
    "extract_numeric_table",
]
