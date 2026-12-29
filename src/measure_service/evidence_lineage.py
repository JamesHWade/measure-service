"""Owned specimens, executed-setting audits and immutable measurement evidence snapshots.

This module extends the experiment registry without creating optimizer state or
executing instruments. Every external reference is retained as caller-declared
context and carries no authorization.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import AwareDatetime, Field, StrictStr, field_validator, model_validator

from . import experiments
from .evidence_lineage_schema import (
    ensure_evidence_lineage_schema,
    validate_evidence_lineage_schema,
)
from .storage import canonical, now, registry_connection, registry_mutation, sha256

SCHEMA_VERSION = "1.0"
SPECIMEN_PROFILE = "measure-specimen/1"
EVIDENCE_SNAPSHOT_PROFILE = "measure-evidence-snapshot/1"
EVIDENCE_MEMBER_PROFILE = "measure-evidence-member/1"
EVIDENCE_MEMBERS_PAGE_PROFILE = "measure-evidence-snapshot-members/1"
MAX_RECORD_BYTES = 64_000
MAX_SNAPSHOT_MEMBERS = 50
MAX_PAGE = 50
MAX_MEMBER_PAGE = 20
_MAX_SUPERSESSION_DEPTH = 100
_PHYSICAL_ORIGINS = frozenset({"manual", "instrument"})


class SpecimenSpec(experiments.RecordModel):
    """Immutable owner-scoped specimen or aliquot linked to an independent preparation."""

    specimen_code: StrictStr = Field(min_length=1, max_length=100)
    preparation_id: StrictStr = Field(
        min_length=1,
        max_length=100,
        description="Identifier for the independent physical preparation; repeated reads or aliquots share this value.",
    )
    aliquot_code: StrictStr | None = Field(default=None, min_length=1, max_length=100)
    parent_specimen_id: StrictStr | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Optional owned parent specimen ID for an aliquot derived from the same preparation.",
    )
    material_label: StrictStr = Field(min_length=1, max_length=200)
    source: StrictStr = Field(min_length=1, max_length=200)
    prepared_at: AwareDatetime | None = None
    external_reference: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    notes: StrictStr = Field(default="", max_length=2000)

    @field_validator("prepared_at")
    @classmethod
    def utc_prepared_at(cls, value: datetime | None) -> datetime | None:
        return None if value is None else value.astimezone(timezone.utc)


class EvidenceSnapshotSpec(experiments.RecordModel):
    """Explicit ordered selection of owned results for an immutable evidence snapshot."""

    title: StrictStr = Field(min_length=1, max_length=200)
    result_ids: list[StrictStr] = Field(min_length=1, max_length=MAX_SNAPSHOT_MEMBERS)
    external_binding: experiments.ExternalCampaignBinding | None = Field(
        default=None,
        description="Optional caller-declared external campaign, intent revision and action; carries no authority.",
    )
    expected_origin: Literal["manual", "instrument", "simulator", "replay"] | None = Field(
        default=None,
        description="Optional required evaluator_kind across all selected attempts.",
    )
    expected_specimen_ids: list[StrictStr] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_SNAPSHOT_MEMBERS,
        description="Optional owned specimen IDs that every selected attempt must match.",
    )
    observation_model_reference: StrictStr | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description="Optional caller-declared observation model profile; carries no service qualification.",
    )
    notes: StrictStr = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def validate_selection(self) -> EvidenceSnapshotSpec:
        if any(not value.strip() or len(value) > 100 for value in self.result_ids):
            raise ValueError("Snapshot result IDs must contain 1 to 100 nonblank characters")
        if len(set(self.result_ids)) != len(self.result_ids):
            raise ValueError("Snapshot result IDs must be unique; order is preserved")
        if self.expected_specimen_ids is not None:
            if any(not value.strip() or len(value) > 100 for value in self.expected_specimen_ids):
                raise ValueError("Expected specimen IDs must contain 1 to 100 nonblank characters")
            if len(set(self.expected_specimen_ids)) != len(self.expected_specimen_ids):
                raise ValueError("Expected specimen IDs must be unique")
        return self


def _bounded(value: Any, label: str = "Evidence lineage record") -> Any:
    if len(canonical(value).encode("utf-8")) > MAX_RECORD_BYTES:
        raise ValueError(f"{label} exceeds the {MAX_RECORD_BYTES}-byte limit")
    return value


def _check_page(offset: int, limit: int, maximum: int) -> None:
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= maximum:
        raise ValueError(
            f"Offset must be nonnegative and limit must be an integer from 1 to {maximum}"
        )


def _specimen_row(con: sqlite3.Connection, owner: str, specimen_id: str) -> sqlite3.Row:
    if not validate_evidence_lineage_schema(con):
        raise ValueError("Specimen record was not found or is not accessible")
    row = con.execute(
        "SELECT * FROM evidence_lineage_specimens WHERE id=? AND owner=?",
        (specimen_id, owner),
    ).fetchone()
    if row is None:
        raise ValueError("Specimen record was not found or is not accessible")
    payload = json.loads(row["payload"])
    if sha256(payload) != row["digest"]:
        raise ValueError("Stored specimen digest does not match its contents")
    return row


def _specimen_response(row: sqlite3.Row) -> dict[str, Any]:
    payload = json.loads(row["payload"])
    parent_link = payload.pop("parent_specimen", None)
    return _bounded(
        {
            "profile": SPECIMEN_PROFILE,
            "schema_version": SCHEMA_VERSION,
            "specimen_id": row["id"],
            "spec": payload,
            "parent_specimen": parent_link,
            "input_sha256": row["digest"],
            "created_at": row["created_at"],
        },
        "Specimen record",
    )


def specimen_link(con: sqlite3.Connection, owner: str, specimen_id: str) -> dict[str, Any]:
    """Resolve and verify an owned immutable specimen inside the caller transaction."""
    row = _specimen_row(con, owner, specimen_id)
    payload = json.loads(row["payload"])
    return {
        "specimen_id": row["id"],
        "specimen_code": row["specimen_code"],
        "preparation_id": row["preparation_id"],
        "aliquot_code": row["aliquot_code"],
        "parent_specimen_id": row["parent_specimen_id"],
        "material_label": payload["material_label"],
        "input_sha256": row["digest"],
    }


def register_specimen(owner: str, spec: SpecimenSpec | dict[str, Any], key: str) -> dict[str, Any]:
    """Register an immutable owner-scoped specimen or aliquot record."""
    if not isinstance(spec, SpecimenSpec):
        spec = SpecimenSpec.model_validate(spec)
    requested = _bounded(spec.model_dump(mode="json"), "Specimen specification")

    def write(con: sqlite3.Connection) -> dict[str, Any]:
        retained = dict(requested)
        if spec.parent_specimen_id is not None:
            parent = specimen_link(con, owner, spec.parent_specimen_id)
            if parent["preparation_id"] != spec.preparation_id:
                raise ValueError(
                    "An aliquot derived from a parent specimen must share its preparation_id"
                )
            retained["parent_specimen"] = {
                "specimen_id": parent["specimen_id"],
                "specimen_code": parent["specimen_code"],
                "preparation_id": parent["preparation_id"],
                "input_sha256": parent["input_sha256"],
            }
        _bounded(retained, "Specimen record")
        ensure_evidence_lineage_schema(con)
        specimen_id, created = str(uuid.uuid4()), now()
        con.execute(
            "INSERT INTO evidence_lineage_specimens VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                specimen_id,
                owner,
                spec.specimen_code,
                spec.preparation_id,
                spec.aliquot_code,
                spec.parent_specimen_id,
                canonical(retained),
                sha256(retained),
                created,
            ),
        )
        return _specimen_response(_specimen_row(con, owner, specimen_id))

    return registry_mutation(
        owner,
        key,
        {"operation": "register_specimen", "spec": requested},
        write,
    )


def get_specimen(owner: str, specimen_id: str) -> dict[str, Any]:
    with registry_connection() as con:
        return _specimen_response(_specimen_row(con, owner, specimen_id))


def list_specimens(owner: str, offset: int = 0, limit: int = 20) -> dict[str, Any]:
    _check_page(offset, limit, MAX_PAGE)
    with registry_connection() as con:
        if not validate_evidence_lineage_schema(con):
            return {"items": [], "count": 0, "offset": offset, "next_offset": None}
        count = con.execute(
            "SELECT COUNT(*) FROM evidence_lineage_specimens WHERE owner=?", (owner,)
        ).fetchone()[0]
        rows = con.execute(
            "SELECT id, specimen_code, preparation_id, aliquot_code, parent_specimen_id, "
            "digest, created_at FROM evidence_lineage_specimens WHERE owner=? "
            "ORDER BY created_at, id LIMIT ? OFFSET ?",
            (owner, limit, offset),
        ).fetchall()
        items = [
            {
                "specimen_id": r["id"],
                "specimen_code": r["specimen_code"],
                "preparation_id": r["preparation_id"],
                "aliquot_code": r["aliquot_code"],
                "parent_specimen_id": r["parent_specimen_id"],
                "input_sha256": r["digest"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]
        return {
            "items": items,
            "count": count,
            "offset": offset,
            "next_offset": offset + limit if offset + limit < count else None,
        }


def training_snapshot_link(con: sqlite3.Connection, owner: str, snapshot_id: str) -> dict[str, Any]:
    """Resolve an owned observation or evidence snapshot for model-training lineage."""
    obs_row = con.execute(
        "SELECT * FROM observation_snapshots WHERE id=? AND owner=?",
        (snapshot_id, owner),
    ).fetchone()
    if obs_row is not None:
        payload = json.loads(obs_row["payload"])
        if sha256(payload) != obs_row["digest"]:
            raise ValueError("Stored observation snapshot digest does not match its contents")
        members = [
            {
                "observation_id": m["observation_id"],
                "attempt_id": m["attempt_id"],
                "attempt_revision": m["attempt_revision"],
                "input_sha256": m["observation_input_digest"],
                "evidence_sha256": m["evidence_digest"],
                "assessment_sha256": m["assessment_digest"],
            }
            for m in con.execute(
                "SELECT * FROM observation_snapshot_members WHERE snapshot_id=? AND owner=? ORDER BY ordinal",
                (snapshot_id, owner),
            )
        ]
        if members != payload.get("members"):
            raise ValueError("Stored observation snapshot membership does not match its contents")
        return {
            "snapshot_kind": "observation_snapshot",
            "snapshot_id": obs_row["id"],
            "snapshot_sha256": obs_row["digest"],
            "contract_id": obs_row["contract_id"],
            "member_count": len(members),
            "member_ids": [m["observation_id"] for m in members],
            "member_digests": [m["assessment_sha256"] for m in members],
        }

    if validate_evidence_lineage_schema(con):
        ev_row = con.execute(
            "SELECT * FROM evidence_lineage_snapshots WHERE id=? AND owner=?",
            (snapshot_id, owner),
        ).fetchone()
        if ev_row is not None:
            payload = json.loads(ev_row["payload"])
            if sha256(payload) != ev_row["digest"]:
                raise ValueError("Stored evidence snapshot digest does not match its contents")
            summary = payload.get("summary", {})
            if not summary.get("all_training_settings_eligible", False):
                raise ValueError(
                    "Evidence snapshot contains unavailable or unrecorded executed settings "
                    "and cannot be used as a training snapshot"
                )
            rows = con.execute(
                "SELECT ordinal, result_id, member_digest FROM evidence_lineage_snapshot_members "
                "WHERE snapshot_id=? AND owner=? ORDER BY ordinal",
                (snapshot_id, owner),
            ).fetchall()
            expected_members = payload.get("members", [])
            if len(rows) != len(expected_members) or any(
                r["ordinal"] != idx
                or r["result_id"] != m["result_id"]
                or r["member_digest"] != m["member_sha256"]
                for idx, (r, m) in enumerate(zip(rows, expected_members))
            ):
                raise ValueError("Stored evidence snapshot membership does not match its contents")
            return {
                "snapshot_kind": "evidence_snapshot",
                "snapshot_id": ev_row["id"],
                "snapshot_sha256": ev_row["digest"],
                "member_count": len(rows),
                "member_ids": [r["result_id"] for r in rows],
                "member_digests": [r["member_digest"] for r in rows],
            }

    raise ValueError("Training snapshot was not found or is not accessible")


def audit_attempt_settings(
    intended_conditions: list[dict[str, Any]],
    actual_conditions: list[dict[str, Any]],
    condition_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compare intended and executed conditions without ever backfilling unknown settings."""
    records = condition_records or []
    actual_by_name = {item["name"]: item for item in actual_conditions}
    record_by_name = {item["name"]: item for item in records}
    intended_names = {item["name"] for item in intended_conditions}
    entries: list[dict[str, Any]] = []

    for intended in intended_conditions:
        name = intended["name"]
        intended_value = {"value": intended["value"], "unit": intended.get("unit")}
        if name in record_by_name:
            rec = record_by_name[name]
            status = rec["status"]
            if status == "unavailable":
                entries.append(
                    {
                        "name": name,
                        "state": "unavailable",
                        "intended": intended_value,
                        "executed": None,
                        "evidence_source": rec.get("evidence_source", "unknown"),
                        "reason": rec["reason"],
                        "training_eligible": False,
                        "exclusion_reason": rec["reason"],
                    }
                )
            else:
                entries.append(
                    {
                        "name": name,
                        "state": status,
                        "intended": intended_value,
                        "executed": {"value": rec["value"], "unit": rec.get("unit")},
                        "evidence_source": rec.get("evidence_source", "operator_verified"),
                        "reason": rec.get("reason", ""),
                        "training_eligible": True,
                        "exclusion_reason": None,
                    }
                )
        elif name in actual_by_name:
            act = actual_by_name[name]
            matches = experiments._condition_matches_intended(act, intended)
            entries.append(
                {
                    "name": name,
                    "state": "reported_match" if matches else "deviated",
                    "intended": intended_value,
                    "executed": {"value": act["value"], "unit": act.get("unit")},
                    "evidence_source": "caller_reported",
                    "reason": ""
                    if matches
                    else "Reported actual condition differs from intended condition",
                    "training_eligible": True,
                    "exclusion_reason": None,
                }
            )
        else:
            reason = (
                "Executed setting was not recorded on this attempt; "
                "intended value is never backfilled for training"
            )
            entries.append(
                {
                    "name": name,
                    "state": "unrecorded",
                    "intended": intended_value,
                    "executed": None,
                    "evidence_source": "unknown",
                    "reason": reason,
                    "training_eligible": False,
                    "exclusion_reason": reason,
                }
            )

    for rec in records:
        if rec["name"] in intended_names:
            continue
        if rec["status"] == "unavailable":
            entries.append(
                {
                    "name": rec["name"],
                    "state": "unavailable",
                    "intended": None,
                    "executed": None,
                    "evidence_source": rec.get("evidence_source", "unknown"),
                    "reason": rec["reason"],
                    "training_eligible": False,
                    "exclusion_reason": rec["reason"],
                }
            )

    for act in actual_conditions:
        if act["name"] in intended_names:
            continue
        entries.append(
            {
                "name": act["name"],
                "state": "unplanned_actual",
                "intended": None,
                "executed": {"value": act["value"], "unit": act.get("unit")},
                "evidence_source": "caller_reported",
                "reason": "",
                "training_eligible": True,
                "exclusion_reason": None,
            }
        )

    confirmed = [e["name"] for e in entries if e["state"] == "confirmed"]
    deviated = [e["name"] for e in entries if e["state"] == "deviated"]
    unavailable = [e["name"] for e in entries if e["state"] in ("unavailable", "unrecorded")]
    exclusions = [
        {"name": e["name"], "state": e["state"], "reason": e["exclusion_reason"]}
        for e in entries
        if not e["training_eligible"]
    ]
    eligible = len(exclusions) == 0
    training_conditions = (
        [
            {
                "name": e["name"],
                "value": e["executed"]["value"],
                "unit": e["executed"]["unit"],
            }
            for e in entries
            if e["executed"] is not None
        ]
        if eligible
        else None
    )
    return {
        "conditions": entries,
        "confirmed_settings": confirmed,
        "deviated_settings": deviated,
        "unavailable_settings": unavailable,
        "all_intended_settings_known": eligible,
        "has_deviations": len(deviated) > 0,
        "training_settings_eligible": eligible,
        "training_conditions": training_conditions,
        "exclusion_reasons": exclusions,
    }


def _supersession_chain(
    con: sqlite3.Connection, owner: str, result_row: sqlite3.Row
) -> tuple[sqlite3.Row, int, dict[str, str] | None]:
    """Walk the immutable supersession chain to the root measurement and immediate predecessor."""
    current = result_row
    visited = {current["id"]}
    depth = 1
    predecessor: dict[str, str] | None = None
    while current["supersedes_id"] is not None:
        if depth >= _MAX_SUPERSESSION_DEPTH:
            raise ValueError("Result supersession chain exceeds the maximum supported depth")
        pred_id = current["supersedes_id"]
        if pred_id in visited:
            raise ValueError("Result supersession chain contains a cycle")
        pred = experiments._owned(con, "experiment_results", owner, pred_id)
        if pred["attempt_id"] != result_row["attempt_id"]:
            raise ValueError("Supersession predecessor belongs to a different attempt")
        pred_payload = json.loads(pred["payload"])
        if sha256(pred_payload) != pred["digest"]:
            raise ValueError("Predecessor result digest does not match its contents")
        if predecessor is None:
            predecessor = {
                "result_id": pred["id"],
                "result_sha256": pred["digest"],
            }
        visited.add(pred_id)
        current = pred
        depth += 1
    return current, depth, predecessor


def _verified_external_binding(
    snapshot_binding: dict[str, Any] | None,
    experiment_binding: dict[str, Any] | None,
    attempt_binding: dict[str, Any] | None,
) -> dict[str, Any] | None:
    present = [b for b in (snapshot_binding, experiment_binding, attempt_binding) if b is not None]
    if not present:
        return None
    base = present[0]
    for other in present[1:]:
        for field in ("source_system", "campaign_id", "intent_revision"):
            if other.get(field) != base.get(field):
                raise ValueError(
                    "External campaign binding conflicts across snapshot, experiment and attempt"
                )
    effective_record = attempt_binding or experiment_binding
    if snapshot_binding is not None and effective_record is not None:
        if effective_record.get("action_id") != snapshot_binding.get("action_id"):
            raise ValueError("External action_id conflicts with the snapshot binding")
    merged = dict(snapshot_binding or attempt_binding or experiment_binding)
    for field in ("review_id", "decision_id", "decision_revision"):
        values = [b[field] for b in present if b.get(field) is not None]
        if len(set(values)) > 1:
            raise ValueError(f"External {field} conflicts across snapshot, experiment and attempt")
        if values and merged.get(field) is None:
            merged[field] = values[0]
    return {
        **merged,
        "authority": "caller_declared_reference_only",
    }


def _export_uncertainty(outcome: dict[str, Any]) -> dict[str, Any]:
    uncertainty = outcome.get("uncertainty")
    if isinstance(uncertainty, dict):
        return uncertainty
    return {
        "status": "unavailable",
        "standard_uncertainty": None,
        "unit": None,
        "method": None,
        "assumptions": None,
        "coverage_factor": None,
        "reason": "Uncertainty was not reported on this result",
    }


def _raw_artifacts_evidence(
    con: sqlite3.Connection, owner: str, raw_artifacts: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    verified: list[dict[str, Any]] = []
    for artifact in raw_artifacts:
        acq_id = artifact.get("acquisition_id")
        if acq_id is not None:
            row = con.execute(
                "SELECT digest FROM acquisitions WHERE id=? AND owner=?", (acq_id, owner)
            ).fetchone()
            if row is None or row["digest"] != artifact["sha256"]:
                raise ValueError(
                    "Linked acquisition artifact was not found or its digest no longer matches"
                )
            origin = "verified_owned_acquisition"
        else:
            origin = "caller_declared_digest"
        verified.append({**artifact, "digest_verification": origin})
    return verified


def _numeric_import_eligibility(
    outcome: dict[str, Any], evaluator_kind: str, setting_audit: dict[str, Any]
) -> dict[str, Any]:
    reasons: list[dict[str, Any]] = []
    status = outcome["status"]
    if status != "observed":
        reasons.append(
            {
                "code": "non_observed_outcome",
                "status": status,
                "lower_bound": outcome.get("lower_bound"),
                "upper_bound": outcome.get("upper_bound"),
                "unit": outcome["unit"],
                "detail": f"Outcome status {status!r} cannot be coerced into a numeric value",
            }
        )
    if evaluator_kind not in _PHYSICAL_ORIGINS:
        reasons.append(
            {
                "code": "non_measured_origin",
                "evaluator_kind": evaluator_kind,
                "detail": (
                    f"Evaluator origin {evaluator_kind!r} is excluded from measured numeric imports"
                ),
            }
        )
    if not setting_audit["training_settings_eligible"]:
        reasons.append(
            {
                "code": "unavailable_executed_setting",
                "settings": setting_audit["unavailable_settings"],
                "exclusions": setting_audit["exclusion_reasons"],
                "detail": (
                    "Executed settings include unavailable or unrecorded values; "
                    "intended values are never backfilled for training"
                ),
            }
        )
    return {
        "eligible": len(reasons) == 0,
        "decline_reasons": reasons,
    }


def _verified_attempt_revision(
    con: sqlite3.Connection, owner: str, attempt_id: str, revision: int
) -> dict[str, Any]:
    attempt = experiments._attempt(con, owner, attempt_id, revision)
    attempt_rev_row = con.execute(
        "SELECT payload, digest FROM attempt_revisions WHERE attempt_id=? AND revision=?",
        (attempt_id, revision),
    ).fetchone()
    if (
        attempt_rev_row is None
        or sha256(json.loads(attempt_rev_row["payload"])) != attempt_rev_row["digest"]
    ):
        raise ValueError("Stored attempt revision digest does not match its contents")
    return attempt


def _verified_specimen_for_attempt(
    con: sqlite3.Connection, owner: str, attempt: dict[str, Any]
) -> dict[str, Any] | None:
    attempt_spec = attempt["spec"]
    specimen_id = attempt_spec.get("specimen_id")
    if specimen_id is None:
        return None
    verified_specimen = specimen_link(con, owner, specimen_id)
    if attempt.get("specimen") != verified_specimen:
        raise ValueError("Attempt specimen link does not match the immutable specimen record")
    if (
        attempt_spec.get("replicate_group") is not None
        and attempt_spec["replicate_group"] != verified_specimen["preparation_id"]
    ):
        raise ValueError(
            "Attempt replicate_group does not match the linked specimen preparation_id"
        )
    return verified_specimen


def _build_member(
    con: sqlite3.Connection,
    owner: str,
    ordinal: int,
    result_id: str,
    spec: EvidenceSnapshotSpec,
    expected_specimen_set: set[str] | None,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    row = experiments._owned(con, "experiment_results", owner, result_id)
    outcome = json.loads(row["payload"])
    if sha256(outcome) != row["digest"]:
        raise ValueError("Stored result digest does not match its contents")

    root_row, processing_revision, predecessor = _supersession_chain(con, owner, row)
    root_outcome = json.loads(root_row["payload"])

    attempt = _verified_attempt_revision(con, owner, row["attempt_id"], row["attempt_revision"])

    exp_row = experiments._owned(con, "experiments", owner, attempt["experiment_id"])
    exp_payload = json.loads(exp_row["payload"])
    if sha256(exp_payload) != exp_row["digest"]:
        raise ValueError("Stored experiment digest does not match its contents")
    experiment = experiments._experiment(exp_row)

    attempt_spec = attempt["spec"]
    evaluator_kind = attempt_spec["evaluator_kind"]
    if spec.expected_origin is not None and evaluator_kind != spec.expected_origin:
        raise ValueError(
            f"Attempt evaluator_kind {evaluator_kind!r} does not match expected_origin {spec.expected_origin!r}"
        )

    verified_specimen = _verified_specimen_for_attempt(con, owner, attempt)

    if expected_specimen_set is not None:
        if verified_specimen is None:
            raise ValueError("Evidence snapshot requires a verified owned specimen binding")
        if verified_specimen["specimen_id"] not in expected_specimen_set:
            raise ValueError("Attempt specimen does not match the expected specimen set")

    if root_row["attempt_revision"] == row["attempt_revision"]:
        root_attempt = attempt
        root_specimen = verified_specimen
    else:
        root_attempt = _verified_attempt_revision(
            con, owner, root_row["attempt_id"], root_row["attempt_revision"]
        )
        root_specimen = _verified_specimen_for_attempt(con, owner, root_attempt)

    binding = _verified_external_binding(
        spec.external_binding.model_dump(mode="json") if spec.external_binding else None,
        experiment["spec"].get("external_binding"),
        attempt_spec.get("external_binding"),
    )

    setting_audit = audit_attempt_settings(
        experiment["spec"].get("intended_conditions", []),
        attempt_spec.get("actual_conditions", []),
        attempt_spec.get("condition_records"),
    )

    reading_index = (
        attempt_spec.get("reading_index")
        if attempt_spec.get("reading_index") is not None
        else attempt_spec.get("replicate_index")
    )
    preparation_id = (
        verified_specimen["preparation_id"]
        if verified_specimen is not None
        else attempt_spec.get("replicate_group")
    )
    root_attempt_spec = root_attempt["spec"]
    root_reading_index = (
        root_attempt_spec.get("reading_index")
        if root_attempt_spec.get("reading_index") is not None
        else root_attempt_spec.get("replicate_index")
    )
    root_preparation_id = (
        root_specimen["preparation_id"]
        if root_specimen is not None
        else root_attempt_spec.get("replicate_group")
    )
    # Anchor logical measurement identity on the root result's bound attempt
    # revision so metadata revisions between superseding results cannot split it.
    identity_basis = {
        "attempt_id": root_attempt["attempt_id"],
        "specimen_id": root_specimen["specimen_id"] if root_specimen else None,
        "specimen_code": root_specimen["specimen_code"] if root_specimen else None,
        "preparation_id": root_preparation_id,
        "aliquot_code": root_specimen["aliquot_code"] if root_specimen else None,
        "acquisition_reference": root_attempt_spec.get("acquisition_reference"),
        "reading_index": root_reading_index,
        "root_result_id": root_row["id"],
        "root_metric": root_outcome["metric"],
        "root_analyte_reference": root_outcome["analyte_reference"],
    }
    logical_measurement_id = sha256(identity_basis)

    raw_artifacts = _raw_artifacts_evidence(con, owner, attempt_spec.get("raw_artifacts", []))
    eligibility = _numeric_import_eligibility(outcome, evaluator_kind, setting_audit)
    provenance = outcome.get("provenance", {})

    member_body = {
        "profile": EVIDENCE_MEMBER_PROFILE,
        "schema_version": SCHEMA_VERSION,
        "ordinal": ordinal,
        "external_binding": binding,
        "observation_model_reference": (
            outcome.get("qualified_model_reference") or spec.observation_model_reference
        ),
        "design": {
            "experiment_id": experiment["experiment_id"],
            "experiment_input_sha256": experiment["input_sha256"],
            "title": experiment["spec"]["title"],
            "source": experiment["spec"]["source"],
            "proposal_reference": experiment["spec"].get("proposal_reference"),
            "executable_method": experiment["executable_method"],
            "observation_contract": experiment["observation_contract"],
            "intended_conditions": experiment["spec"].get("intended_conditions", []),
        },
        "specimen": verified_specimen,
        "specimen_verified": verified_specimen is not None,
        "attempt": {
            "attempt_id": attempt["attempt_id"],
            "attempt_revision": attempt["revision"],
            "attempt_input_sha256": attempt["input_sha256"],
            "status": attempt_spec["status"],
            "origin": evaluator_kind,
            "evaluator_reference": attempt_spec.get("evaluator_reference"),
            "evaluator_revision": attempt_spec.get("evaluator_revision"),
            "fidelity": attempt_spec.get("fidelity"),
            "training_snapshot_reference": attempt_spec.get("training_snapshot_reference"),
            "training_snapshot": attempt.get("training_snapshot"),
            "validation_error": attempt_spec.get("validation_error"),
            "actual_resource_costs": attempt_spec.get("actual_resource_costs", []),
            "operator_reference": attempt_spec.get("operator_reference"),
            "batch_reference": attempt_spec.get("batch_reference"),
            "run_order": attempt_spec.get("run_order"),
            "instrument_reference": attempt_spec.get("instrument_reference"),
            "method_reference": attempt_spec.get("method_reference"),
            "executable_method": attempt["executable_method"],
            "acquisition_reference": attempt_spec.get("acquisition_reference"),
            "reading_index": reading_index,
            "replicate_group": attempt_spec.get("replicate_group"),
            "replicate_kind": attempt_spec.get("replicate_kind"),
            "replicate_index": attempt_spec.get("replicate_index"),
            "started_at": attempt_spec.get("started_at"),
            "ended_at": attempt_spec.get("ended_at"),
        },
        "raw_evidence": {
            "measurements": attempt_spec.get("measurements", []),
            "raw_artifacts": raw_artifacts,
        },
        "measurement_identity": {
            **identity_basis,
            "logical_measurement_id": logical_measurement_id,
            "processing_revision": processing_revision,
            "predecessor_result_id": predecessor["result_id"] if predecessor else None,
            "predecessor_result_sha256": predecessor["result_sha256"] if predecessor else None,
        },
        "setting_audit": setting_audit,
        "outcome": {
            "result_id": row["id"],
            "result_sha256": row["digest"],
            "created_at": row["created_at"],
            "metric": outcome["metric"],
            "analyte_reference": outcome["analyte_reference"],
            "status": outcome["status"],
            "value": outcome["value"],
            "unit": outcome["unit"],
            "lower_bound": outcome["lower_bound"],
            "upper_bound": outcome["upper_bound"],
            "explanation": outcome["explanation"],
            "uncertainty": _export_uncertainty(outcome),
            "processing_reference": outcome.get("processing_reference"),
            "qualified_model_reference": outcome.get("qualified_model_reference"),
            "value_origin": provenance.get("value_origin"),
            "unit_origin": provenance.get("unit_origin"),
            "analysis_id": provenance.get("analysis_id"),
            "summary_field": provenance.get("summary_field"),
            "analysis_provenance": provenance.get("analysis_provenance"),
            "analysis_warnings": provenance.get("analysis_warnings"),
            "table_source": provenance.get("table_source"),
        },
        "numeric_import_eligibility": eligibility,
        "refit_decision_required": processing_revision > 1,
    }
    member_sha256 = sha256(member_body)
    full_member = _bounded({**member_body, "member_sha256": member_sha256}, "Evidence member")
    # Guarantee that every persisted member fits inside a worst-case single-member page.
    _bounded(
        _member_page_envelope(
            "00000000-0000-0000-0000-000000000000",
            "0" * 64,
            offset=MAX_SNAPSHOT_MEMBERS - 1,
            limit=MAX_MEMBER_PAGE,
            total_count=MAX_SNAPSHOT_MEMBERS,
            next_offset=None,
            members=[full_member],
        ),
        "Evidence snapshot single-member page",
    )

    compact_member = {
        "ordinal": ordinal,
        "result_id": row["id"],
        "result_sha256": row["digest"],
        "root_result_id": root_row["id"],
        "logical_measurement_id": logical_measurement_id,
        "processing_revision": processing_revision,
        "predecessor_result_id": predecessor["result_id"] if predecessor else None,
        "predecessor_result_sha256": predecessor["result_sha256"] if predecessor else None,
        "attempt_id": attempt["attempt_id"],
        "attempt_revision": attempt["revision"],
        "experiment_id": experiment["experiment_id"],
        "specimen_id": verified_specimen["specimen_id"] if verified_specimen else None,
        "preparation_id": preparation_id,
        "aliquot_code": verified_specimen["aliquot_code"] if verified_specimen else None,
        "origin": evaluator_kind,
        "metric": outcome["metric"],
        "analyte_reference": outcome["analyte_reference"],
        "status": outcome["status"],
        "unit": outcome["unit"],
        "training_settings_eligible": setting_audit["training_settings_eligible"],
        "numeric_import_eligible": eligibility["eligible"],
        "member_sha256": member_sha256,
    }
    return full_member, compact_member, member_sha256


def _snapshot_summary(full_members: list[dict[str, Any]]) -> dict[str, Any]:
    unique_measurements = {
        m["measurement_identity"]["logical_measurement_id"] for m in full_members
    }
    unique_specimens = sorted(
        {m["specimen"]["specimen_id"] for m in full_members if m["specimen"] is not None}
    )
    # Deduplicate physical attempts per preparation so multiple metrics/analytes
    # recorded from a single physical reading do not inflate repeated_specimen_readings.
    readings_by_prep: dict[str, set[str]] = {}
    non_physical = 0
    status_counts: dict[str, int] = {}

    for m in full_members:
        status = m["outcome"]["status"]
        status_counts[status] = status_counts.get(status, 0) + 1
        origin = m["attempt"]["origin"]
        if origin not in _PHYSICAL_ORIGINS:
            non_physical += 1
            continue
        prep = (
            m["specimen"]["preparation_id"]
            if m["specimen"] is not None
            else m["attempt"]["replicate_group"]
        )
        if prep is not None:
            readings_by_prep.setdefault(prep, set()).add(m["attempt"]["attempt_id"])

    independent_preparation_ids = sorted(readings_by_prep)
    repeated_readings = sum(len(attempts) - 1 for attempts in readings_by_prep.values())

    return {
        "member_count": len(full_members),
        "unique_measurement_count": len(unique_measurements),
        "unique_specimen_ids": unique_specimens,
        "independent_preparation_ids": independent_preparation_ids,
        "independent_preparation_count": len(independent_preparation_ids),
        "repeated_specimen_readings": repeated_readings,
        "non_physical_member_count": non_physical,
        "status_counts": status_counts,
        "all_training_settings_eligible": all(
            m["setting_audit"]["training_settings_eligible"] for m in full_members
        ),
        "all_numeric_import_eligible": all(
            m["numeric_import_eligibility"]["eligible"] for m in full_members
        ),
        "refit_decision_required": any(m["refit_decision_required"] for m in full_members),
    }


def _verify_stored_snapshot(
    con: sqlite3.Connection, owner: str, snapshot_id: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not validate_evidence_lineage_schema(con):
        raise ValueError("Evidence snapshot was not found or is not accessible")
    row = con.execute(
        "SELECT * FROM evidence_lineage_snapshots WHERE id=? AND owner=?",
        (snapshot_id, owner),
    ).fetchone()
    if row is None:
        raise ValueError("Evidence snapshot was not found or is not accessible")
    payload = json.loads(row["payload"])
    if sha256(payload) != row["digest"]:
        raise ValueError("Stored evidence snapshot digest does not match its contents")
    if payload.get("title") != row["title"]:
        raise ValueError("Stored evidence snapshot title does not match its contents")
    member_rows = con.execute(
        "SELECT * FROM evidence_lineage_snapshot_members WHERE snapshot_id=? AND owner=? "
        "ORDER BY ordinal",
        (snapshot_id, owner),
    ).fetchall()
    compact_members = payload.get("members", [])
    if len(member_rows) != len(compact_members):
        raise ValueError("Stored evidence snapshot membership count does not match its contents")
    full_members: list[dict[str, Any]] = []
    for idx, (m_row, compact) in enumerate(zip(member_rows, compact_members)):
        member_body = json.loads(m_row["payload"])
        if sha256(member_body) != m_row["member_digest"]:
            raise ValueError("Stored evidence snapshot member digest does not match its contents")
        if (
            m_row["ordinal"] != idx
            or m_row["result_id"] != compact["result_id"]
            or m_row["root_result_id"] != compact["root_result_id"]
            or m_row["logical_measurement_id"] != compact["logical_measurement_id"]
            or m_row["attempt_id"] != compact["attempt_id"]
            or m_row["attempt_revision"] != compact["attempt_revision"]
            or m_row["experiment_id"] != compact["experiment_id"]
            or m_row["specimen_id"] != compact["specimen_id"]
            or m_row["member_digest"] != compact["member_sha256"]
        ):
            raise ValueError("Stored evidence snapshot member metadata is inconsistent")
        full_members.append({**member_body, "member_sha256": m_row["member_digest"]})
    receipt = _bounded(
        {
            "profile": EVIDENCE_SNAPSHOT_PROFILE,
            "schema_version": SCHEMA_VERSION,
            "snapshot_id": row["id"],
            **payload,
            "snapshot_sha256": row["digest"],
            "created_at": row["created_at"],
        },
        "Evidence snapshot receipt",
    )
    return receipt, full_members


def create_evidence_snapshot(
    owner: str, spec: EvidenceSnapshotSpec | dict[str, Any], key: str
) -> dict[str, Any]:
    """Freeze an ordered immutable evidence snapshot across owned results."""
    if not isinstance(spec, EvidenceSnapshotSpec):
        spec = EvidenceSnapshotSpec.model_validate(spec)
    requested = _bounded(spec.model_dump(mode="json"), "Evidence snapshot specification")

    def write(con: sqlite3.Connection) -> dict[str, Any]:
        expected_specimen_set: set[str] | None = None
        if spec.expected_specimen_ids is not None:
            for specimen_id in spec.expected_specimen_ids:
                specimen_link(con, owner, specimen_id)
            expected_specimen_set = set(spec.expected_specimen_ids)

        full_members: list[dict[str, Any]] = []
        compact_members: list[dict[str, Any]] = []
        seen_roots: set[str] = set()
        for ordinal, result_id in enumerate(spec.result_ids):
            full_member, compact_member, _digest = _build_member(
                con, owner, ordinal, result_id, spec, expected_specimen_set
            )
            root_id = compact_member["root_result_id"]
            if root_id in seen_roots:
                raise ValueError(
                    "An evidence snapshot cannot include multiple processing revisions of the same measurement"
                )
            seen_roots.add(root_id)
            full_members.append(full_member)
            compact_members.append(compact_member)

        external_binding = (
            {
                **spec.external_binding.model_dump(mode="json"),
                "authority": "caller_declared_reference_only",
            }
            if spec.external_binding is not None
            else None
        )
        snapshot_payload = {
            "title": spec.title,
            "external_binding": external_binding,
            "expected_origin": spec.expected_origin,
            "observation_model_reference": spec.observation_model_reference,
            "notes": spec.notes,
            "summary": _snapshot_summary(full_members),
            "members": compact_members,
        }
        snapshot_sha256 = sha256(snapshot_payload)
        _bounded(
            {
                "profile": EVIDENCE_SNAPSHOT_PROFILE,
                "schema_version": SCHEMA_VERSION,
                "snapshot_id": "00000000-0000-0000-0000-000000000000",
                **snapshot_payload,
                "snapshot_sha256": snapshot_sha256,
                "created_at": now(),
            },
            "Evidence snapshot receipt",
        )
        ensure_evidence_lineage_schema(con)
        snapshot_id, created = str(uuid.uuid4()), now()
        con.execute(
            "INSERT INTO evidence_lineage_snapshots VALUES (?, ?, ?, ?, ?, ?)",
            (
                snapshot_id,
                owner,
                spec.title,
                canonical(snapshot_payload),
                snapshot_sha256,
                created,
            ),
        )
        for full_member, compact in zip(full_members, compact_members):
            member_body = {k: v for k, v in full_member.items() if k != "member_sha256"}
            con.execute(
                "INSERT INTO evidence_lineage_snapshot_members VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    snapshot_id,
                    owner,
                    compact["ordinal"],
                    compact["result_id"],
                    compact["root_result_id"],
                    compact["logical_measurement_id"],
                    compact["attempt_id"],
                    compact["attempt_revision"],
                    compact["experiment_id"],
                    compact["specimen_id"],
                    canonical(member_body),
                    compact["member_sha256"],
                ),
            )
        receipt, _ = _verify_stored_snapshot(con, owner, snapshot_id)
        return receipt

    return registry_mutation(
        owner,
        key,
        {"operation": "create_evidence_snapshot", "spec": requested},
        write,
    )


def get_evidence_snapshot(owner: str, snapshot_id: str) -> dict[str, Any]:
    with registry_connection() as con:
        receipt, _ = _verify_stored_snapshot(con, owner, snapshot_id)
        return receipt


def _member_page_envelope(
    snapshot_id: str,
    snapshot_sha256: str,
    *,
    offset: int,
    limit: int,
    total_count: int,
    next_offset: int | None,
    members: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "profile": EVIDENCE_MEMBERS_PAGE_PROFILE,
        "schema_version": SCHEMA_VERSION,
        "snapshot_id": snapshot_id,
        "snapshot_sha256": snapshot_sha256,
        "offset": offset,
        "limit": limit,
        "total_count": total_count,
        "next_offset": next_offset,
        "members": members,
    }


def read_evidence_snapshot_members(
    owner: str, snapshot_id: str, offset: int = 0, limit: int = 10
) -> dict[str, Any]:
    """Page complete immutable member evidence records within the 64,000-byte limit."""
    _check_page(offset, limit, MAX_MEMBER_PAGE)
    with registry_connection() as con:
        receipt, full_members = _verify_stored_snapshot(con, owner, snapshot_id)
        total = len(full_members)
        if offset > total:
            raise ValueError("Snapshot member offset exceeds its member count")
        selected: list[dict[str, Any]] = []
        for candidate in full_members[offset : offset + limit]:
            trial = _member_page_envelope(
                snapshot_id,
                receipt["snapshot_sha256"],
                offset=offset,
                limit=limit,
                total_count=total,
                next_offset=offset + len(selected) + 1
                if offset + len(selected) + 1 < total
                else None,
                members=[*selected, candidate],
            )
            if len(canonical(trial).encode("utf-8")) > MAX_RECORD_BYTES:
                if not selected:
                    raise ValueError(
                        "Single evidence snapshot member exceeds the 64,000-byte response limit"
                    )
                break
            selected.append(candidate)
        end = offset + len(selected)
        return _bounded(
            _member_page_envelope(
                snapshot_id,
                receipt["snapshot_sha256"],
                offset=offset,
                limit=limit,
                total_count=total,
                next_offset=end if end < total else None,
                members=selected,
            ),
            "Evidence snapshot members page",
        )


def list_evidence_snapshots(owner: str, offset: int = 0, limit: int = 20) -> dict[str, Any]:
    _check_page(offset, limit, MAX_PAGE)
    with registry_connection() as con:
        if not validate_evidence_lineage_schema(con):
            return {"items": [], "count": 0, "offset": offset, "next_offset": None}
        count = con.execute(
            "SELECT COUNT(*) FROM evidence_lineage_snapshots WHERE owner=?", (owner,)
        ).fetchone()[0]
        rows = con.execute(
            "SELECT id, title, payload, digest, created_at FROM evidence_lineage_snapshots "
            "WHERE owner=? ORDER BY created_at, id LIMIT ? OFFSET ?",
            (owner, limit, offset),
        ).fetchall()
        items = []
        for r in rows:
            payload = json.loads(r["payload"])
            items.append(
                {
                    "snapshot_id": r["id"],
                    "title": r["title"],
                    "snapshot_sha256": r["digest"],
                    "member_count": payload["summary"]["member_count"],
                    "independent_preparation_count": payload["summary"][
                        "independent_preparation_count"
                    ],
                    "all_numeric_import_eligible": payload["summary"][
                        "all_numeric_import_eligible"
                    ],
                    "all_training_settings_eligible": payload["summary"][
                        "all_training_settings_eligible"
                    ],
                    "created_at": r["created_at"],
                }
            )
        return {
            "items": items,
            "count": count,
            "offset": offset,
            "next_offset": offset + limit if offset + limit < count else None,
        }


__all__ = [
    "EVIDENCE_MEMBER_PROFILE",
    "EVIDENCE_MEMBERS_PAGE_PROFILE",
    "EVIDENCE_SNAPSHOT_PROFILE",
    "MAX_MEMBER_PAGE",
    "MAX_PAGE",
    "MAX_RECORD_BYTES",
    "MAX_SNAPSHOT_MEMBERS",
    "SCHEMA_VERSION",
    "SPECIMEN_PROFILE",
    "EvidenceSnapshotSpec",
    "SpecimenSpec",
    "audit_attempt_settings",
    "create_evidence_snapshot",
    "get_evidence_snapshot",
    "get_specimen",
    "list_evidence_snapshots",
    "list_specimens",
    "read_evidence_snapshot_members",
    "register_specimen",
    "specimen_link",
    "training_snapshot_link",
]
