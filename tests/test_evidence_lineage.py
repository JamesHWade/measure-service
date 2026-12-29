"""Comprehensive tests for Issue #4 evidence lineage, specimens, setting audits and snapshots."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from measure_service import (
    evidence_lineage,
    experiments,
    observations,
    result_table_models,
    result_tables,
    server,
)
from measure_service.evidence_lineage_client import (
    NumericImportDeclinedError,
    extract_numeric_table,
)
from measure_service.storage import canonical, db_path


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    return tmp_path


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _specimen(
    owner: str = "a",
    code: str = "S01",
    prep: str = "P01",
    key: str = "spec-1",
    **extra,
):
    return evidence_lineage.register_specimen(
        owner,
        evidence_lineage.SpecimenSpec(
            specimen_code=code,
            preparation_id=prep,
            material_label="Coating A",
            source="synthetic:prep",
            **extra,
        ),
        key,
    )


def _design(owner: str = "a", key: str = "design-1", **extra):
    defaults = {
        "title": "Coating curing",
        "source": "manual",
        "intended_conditions": [
            experiments.Condition(name="temperature", value=140, unit="degC"),
            experiments.Condition(name="duration", value=60, unit="min"),
        ],
    }
    defaults.update(extra)
    return experiments.create_experiment(owner, experiments.ExperimentSpec(**defaults), key)


def _collect_local(owner: str, snapshot_id: str) -> dict:
    receipt = evidence_lineage.get_evidence_snapshot(owner, snapshot_id)
    members = []
    offset = 0
    while offset is not None:
        page = evidence_lineage.read_evidence_snapshot_members(
            owner, snapshot_id, offset=offset, limit=5
        )
        members.extend(page["members"])
        offset = page["next_offset"]
    return {"receipt": receipt, "members": members}


def test_specimen_aliquots_ownership_and_preparation_constraints():
    s01 = _specimen("a", "S01", "P01", "s01")
    # Retry returns exact record
    assert _specimen("a", "S01", "P01", "s01") == s01
    # Aliquot derived from S01 must share preparation_id
    aliquot = _specimen(
        "a",
        "S01-A",
        "P01",
        "s01-a",
        aliquot_code="A1",
        parent_specimen_id=s01["specimen_id"],
    )
    assert aliquot["parent_specimen"]["specimen_id"] == s01["specimen_id"]
    assert aliquot["parent_specimen"]["input_sha256"] == s01["input_sha256"]

    with pytest.raises(ValueError, match="share its preparation_id"):
        _specimen(
            "a",
            "S01-BAD",
            "P02",
            "s01-bad",
            aliquot_code="A2",
            parent_specimen_id=s01["specimen_id"],
        )

    # Cross-owner refusal
    with pytest.raises(ValueError, match="not found or is not accessible"):
        evidence_lineage.get_specimen("b", s01["specimen_id"])
    with pytest.raises(ValueError, match="not found or is not accessible"):
        _specimen("b", "S01-FOREIGN", "P01", "s01-f", parent_specimen_id=s01["specimen_id"])

    exp = _design("a", "exp")
    with pytest.raises(ValueError, match="replicate_group does not match"):
        experiments.record_attempt(
            "a",
            exp["experiment_id"],
            experiments.AttemptSpec(
                status="completed",
                specimen_id=s01["specimen_id"],
                replicate_group="P99",
                replicate_kind="independent",
                replicate_index=1,
            ),
            "att-mismatch",
        )

    exp_b = _design("b", "exp-b")
    with pytest.raises(ValueError, match="not found or is not accessible"):
        experiments.record_attempt(
            "b",
            exp_b["experiment_id"],
            experiments.AttemptSpec(status="completed", specimen_id=s01["specimen_id"]),
            "att-cross-owner",
        )

    page = evidence_lineage.list_specimens("a", offset=0, limit=1)
    assert page["count"] == 2 and page["next_offset"] == 1 and len(page["items"]) == 1


@pytest.mark.parametrize(
    "model,payload",
    [
        (
            experiments.ExecutedCondition,
            {
                "name": "temperature",
                "status": "unavailable",
                "value": 140,
                "unit": "degC",
                "reason": "lost",
            },
        ),
        (
            experiments.ExecutedCondition,
            {"name": "temperature", "status": "unavailable", "reason": "  "},
        ),
        (
            experiments.ExecutedCondition,
            {"name": "temperature", "status": "confirmed"},
        ),
        (
            experiments.ExecutedCondition,
            {"name": "temperature", "status": "deviated", "value": 142, "unit": "degC"},
        ),
        (
            experiments.ExecutedCondition,
            {"name": "temperature", "status": "confirmed", "value": 140},
        ),
        (
            experiments.UncertaintySpec,
            {
                "status": "reported",
                "standard_uncertainty": -1,
                "unit": "kPa",
                "method": "sd",
                "assumptions": "const",
            },
        ),
        (
            experiments.UncertaintySpec,
            {"status": "reported", "standard_uncertainty": 10, "unit": "kPa", "method": "sd"},
        ),
        (
            experiments.UncertaintySpec,
            {"status": "unavailable", "standard_uncertainty": 10, "reason": "none"},
        ),
        (
            experiments.UncertaintySpec,
            {"status": "unavailable", "reason": " "},
        ),
        (
            experiments.ExternalCampaignBinding,
            {
                "source_system": "p",
                "campaign_id": "c",
                "intent_revision": 1,
                "action_id": "a",
                "decision_revision": 1,
            },
        ),
        (
            experiments.ValidationErrorRecord,
            {"metric": "rmse", "value": -0.1, "unit": "kPa"},
        ),
        (
            experiments.ResourceCost,
            {"resource": "runtime", "value": -1, "unit": "min"},
        ),
    ],
)
def test_strict_validation_of_new_models(model, payload):
    with pytest.raises(ValidationError):
        model.model_validate(payload)


def test_confirmed_deviated_unavailable_and_unrecorded_settings():
    exp = _design("a", "design-settings")

    # Confirmed mismatching value is rejected
    with pytest.raises(ValueError, match="record it as deviated"):
        experiments.record_attempt(
            "a",
            exp["experiment_id"],
            experiments.AttemptSpec(
                status="completed",
                condition_records=[
                    experiments.ExecutedCondition(
                        name="temperature", status="confirmed", value=145, unit="degC"
                    )
                ],
            ),
            "bad-confirmed",
        )

    # Deviated matching value is rejected
    with pytest.raises(ValueError, match="record it as confirmed"):
        experiments.record_attempt(
            "a",
            exp["experiment_id"],
            experiments.AttemptSpec(
                status="completed",
                condition_records=[
                    experiments.ExecutedCondition(
                        name="temperature",
                        status="deviated",
                        value=140.0,
                        unit="degC",
                        reason="Claimed deviation",
                    )
                ],
            ),
            "bad-deviated",
        )

    # Confirmed + deviated attempt: uses actual deviated value, never intended
    att_dev = experiments.record_attempt(
        "a",
        exp["experiment_id"],
        experiments.AttemptSpec(
            status="completed",
            condition_records=[
                experiments.ExecutedCondition(
                    name="temperature",
                    status="deviated",
                    value=143.5,
                    unit="degC",
                    reason="Oven drifted +3.5 degC",
                    evidence_source="instrument_readback",
                ),
                experiments.ExecutedCondition(
                    name="duration",
                    status="confirmed",
                    value=60,
                    unit="min",
                    evidence_source="instrument_readback",
                ),
            ],
        ),
        "att-dev",
    )
    res_dev = experiments.record_results(
        "a",
        att_dev["attempt_id"],
        1,
        [experiments.ResultSpec(metric="strength", status="observed", unit="kPa", value=49800)],
        "res-dev",
    )["results"][0]
    snap_dev = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Deviated ok", result_ids=[res_dev["result_id"]]
        ),
        "snap-dev",
    )
    col_dev = _collect_local("a", snap_dev["snapshot_id"])
    audit_dev = col_dev["members"][0]["setting_audit"]
    assert audit_dev["confirmed_settings"] == ["duration"]
    assert audit_dev["deviated_settings"] == ["temperature"]
    assert audit_dev["unavailable_settings"] == []
    assert audit_dev["training_settings_eligible"] is True
    assert audit_dev["training_conditions"] == [
        {"name": "temperature", "value": 143.5, "unit": "degC"},
        {"name": "duration", "value": 60, "unit": "min"},
    ]
    rows_dev = extract_numeric_table(col_dev)
    assert rows_dev[0]["actual_conditions"][0]["value"] == 143.5
    assert rows_dev[0]["has_deviations"] is True

    # Explicitly unavailable executed setting: never backfilled from intended 140 degC
    att_unavail = experiments.record_attempt(
        "a",
        exp["experiment_id"],
        experiments.AttemptSpec(
            status="completed",
            condition_records=[
                experiments.ExecutedCondition(
                    name="temperature",
                    status="unavailable",
                    reason="Thermocouple failed before cure",
                    evidence_source="unknown",
                ),
                experiments.ExecutedCondition(
                    name="duration", status="confirmed", value=60, unit="min"
                ),
            ],
        ),
        "att-unavail",
    )
    res_unavail = experiments.record_results(
        "a",
        att_unavail["attempt_id"],
        1,
        [experiments.ResultSpec(metric="strength", status="observed", unit="kPa", value=49100)],
        "res-unavail",
    )["results"][0]
    snap_unavail = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Unavailable temp", result_ids=[res_unavail["result_id"]]
        ),
        "snap-unavail",
    )
    assert snap_unavail["summary"]["all_training_settings_eligible"] is False
    col_unavail = _collect_local("a", snap_unavail["snapshot_id"])
    audit_u = col_unavail["members"][0]["setting_audit"]
    assert audit_u["unavailable_settings"] == ["temperature"]
    assert audit_u["training_conditions"] is None
    assert audit_u["exclusion_reasons"] == [
        {
            "name": "temperature",
            "state": "unavailable",
            "reason": "Thermocouple failed before cure",
        }
    ]
    with pytest.raises(NumericImportDeclinedError) as exc_info:
        extract_numeric_table(col_unavail)
    assert (
        exc_info.value.declined_members[0]["reasons"][0]["code"] == "unavailable_executed_setting"
    )

    # Cannot bind a snapshot with unavailable executed settings as training_snapshot_id
    with pytest.raises(ValueError, match="unavailable or unrecorded executed settings"):
        experiments.record_attempt(
            "a",
            exp["experiment_id"],
            experiments.AttemptSpec(
                status="completed",
                evaluator_kind="simulator",
                training_snapshot_id=snap_unavail["snapshot_id"],
            ),
            "sim-bad-train",
        )

    # Omitting an intended condition from actuals ALSO marks it unrecorded (never backfilled)
    att_omit = experiments.record_attempt(
        "a",
        exp["experiment_id"],
        experiments.AttemptSpec(
            status="completed",
            actual_conditions=[experiments.Condition(name="duration", value=60, unit="min")],
        ),
        "att-omit",
    )
    res_omit = experiments.record_results(
        "a",
        att_omit["attempt_id"],
        1,
        [experiments.ResultSpec(metric="strength", status="observed", unit="kPa", value=48000)],
        "res-omit",
    )["results"][0]
    snap_omit = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Omitted temp", result_ids=[res_omit["result_id"]]
        ),
        "snap-omit",
    )
    col_omit = _collect_local("a", snap_omit["snapshot_id"])
    assert col_omit["members"][0]["setting_audit"]["training_conditions"] is None
    assert col_omit["members"][0]["setting_audit"]["conditions"][0]["state"] == "unrecorded"
    assert col_omit["members"][0]["setting_audit"]["conditions"][1]["state"] == "reported_match"


def test_round_trip_correction_retry_repeat_independent_prep_and_censored_refusal():
    binding = experiments.ExternalCampaignBinding(
        source_system="synthetic:planner",
        campaign_id="camp-42",
        intent_revision=2,
        action_id="act-cool-6",
        review_id="rev-6",
        decision_id="dec-1",
        decision_revision=1,
    )
    s01 = _specimen("a", "S01", "P01", "s01")
    s01_aliquot = _specimen(
        "a", "S01-A", "P01", "s01-a", aliquot_code="A1", parent_specimen_id=s01["specimen_id"]
    )
    s02 = _specimen("a", "S02", "P02", "s02")
    s03 = _specimen("a", "S03", "P03", "s03")
    exp = _design("a", "design-rt", external_binding=binding)
    unc = experiments.UncertaintySpec(
        status="reported",
        standard_uncertainty=200,
        unit="kPa",
        method="Repeatability SD",
        assumptions="Constant spread under synthetic protocol",
    )

    def make_attempt(specimen, reading_index, key, *, evaluator_kind="manual", extra=None):
        payload = {
            "status": "completed",
            "evaluator_kind": evaluator_kind,
            "specimen_id": specimen["specimen_id"],
            "acquisition_reference": f"acq-{specimen['spec']['specimen_code']}-{reading_index}",
            "reading_index": reading_index,
            "operator_reference": "op-1",
            "batch_reference": "batch-1",
            "run_order": reading_index,
            "external_binding": binding,
            "condition_records": [
                experiments.ExecutedCondition(
                    name="temperature", status="confirmed", value=140, unit="degC"
                ),
                experiments.ExecutedCondition(
                    name="duration", status="confirmed", value=60, unit="min"
                ),
            ],
            "raw_artifacts": [
                experiments.ArtifactDigest(
                    artifact_kind="raw_data",
                    label=f"{specimen['spec']['specimen_code']}-r{reading_index}.bin",
                    sha256=_sha256_text(f"{specimen['specimen_id']}:{reading_index}"),
                )
            ],
            "ended_at": f"2026-11-01T10:0{reading_index}:00Z",
        }
        if extra:
            payload.update(extra)
        return experiments.record_attempt(
            "a", exp["experiment_id"], experiments.AttemptSpec(**payload), key
        )

    a1 = make_attempt(s01, 1, "a1")
    r1 = experiments.record_results(
        "a",
        a1["attempt_id"],
        1,
        [
            experiments.ResultSpec(
                metric="strength",
                status="observed",
                unit="kPa",
                value=50000,
                uncertainty=unc,
                processing_reference="proc-v1",
            )
        ],
        "r1",
    )["results"][0]
    # Identical retry
    assert (
        experiments.record_results(
            "a",
            a1["attempt_id"],
            1,
            [
                experiments.ResultSpec(
                    metric="strength",
                    status="observed",
                    unit="kPa",
                    value=50000,
                    uncertainty=unc,
                    processing_reference="proc-v1",
                )
            ],
            "r1",
        )["results"][0]
        == r1
    )

    snap_orig = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Original",
            result_ids=[r1["result_id"]],
            external_binding=binding,
            expected_origin="manual",
            expected_specimen_ids=[s01["specimen_id"]],
        ),
        "snap-orig",
    )
    # New snapshot ID wrapping the SAME result cannot establish a new measurement
    snap_orig_copy = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Re-exported original", result_ids=[r1["result_id"]]
        ),
        "snap-orig-copy",
    )
    assert snap_orig_copy["snapshot_id"] != snap_orig["snapshot_id"]
    assert (
        snap_orig_copy["members"][0]["logical_measurement_id"]
        == snap_orig["members"][0]["logical_measurement_id"]
    )
    assert snap_orig_copy["members"][0]["root_result_id"] == r1["result_id"]

    # Correction supersedes r1 on same attempt
    r1_corr = experiments.record_results(
        "a",
        a1["attempt_id"],
        1,
        [
            experiments.ResultSpec(
                metric="strength",
                status="observed",
                unit="kPa",
                value=49200,
                supersedes_result_id=r1["result_id"],
                explanation="Corrected calibration",
                uncertainty=unc,
                processing_reference="proc-v2",
            )
        ],
        "r1-corr",
    )["results"][0]
    snap_corr = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Corrected",
            result_ids=[r1_corr["result_id"]],
            external_binding=binding,
            expected_origin="manual",
            expected_specimen_ids=[s01["specimen_id"]],
        ),
        "snap-corr",
    )
    # Original snapshot remains unchanged after correction
    assert evidence_lineage.get_evidence_snapshot("a", snap_orig["snapshot_id"]) == snap_orig
    assert (
        snap_corr["members"][0]["logical_measurement_id"]
        == snap_orig["members"][0]["logical_measurement_id"]
    )
    assert snap_corr["members"][0]["processing_revision"] == 2
    assert snap_corr["members"][0]["predecessor_result_id"] == r1["result_id"]
    assert snap_corr["members"][0]["predecessor_result_sha256"] == r1["input_sha256"]
    assert snap_corr["summary"]["refit_decision_required"] is True

    # Cannot mix two processing revisions of the same logical measurement in one snapshot
    with pytest.raises(ValueError, match="multiple processing revisions"):
        evidence_lineage.create_evidence_snapshot(
            "a",
            evidence_lineage.EvidenceSnapshotSpec(
                title="Conflicting revisions",
                result_ids=[r1["result_id"], r1_corr["result_id"]],
            ),
            "snap-conflict",
        )

    # Second reading of same specimen S01 + aliquot reading of S01-A (all P01)
    a2 = make_attempt(s01, 2, "a2")
    r2 = experiments.record_results(
        "a",
        a2["attempt_id"],
        1,
        [
            experiments.ResultSpec(
                metric="strength", status="observed", unit="kPa", value=49300, uncertainty=unc
            )
        ],
        "r2",
    )["results"][0]
    a_aliq = make_attempt(s01_aliquot, 3, "a-aliq")
    r_aliq = experiments.record_results(
        "a",
        a_aliq["attempt_id"],
        1,
        [
            experiments.ResultSpec(
                metric="strength", status="observed", unit="kPa", value=49350, uncertainty=unc
            )
        ],
        "r-aliq",
    )["results"][0]

    snap_same_prep = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Same preparation repeated reads",
            result_ids=[r1_corr["result_id"], r2["result_id"], r_aliq["result_id"]],
        ),
        "snap-same-prep",
    )
    assert snap_same_prep["summary"]["unique_measurement_count"] == 3
    assert snap_same_prep["summary"]["independent_preparation_count"] == 1
    assert snap_same_prep["summary"]["independent_preparation_ids"] == ["P01"]
    assert snap_same_prep["summary"]["repeated_specimen_readings"] == 2

    # New independent preparation S02 (P02) with observed zero
    a3 = make_attempt(s02, 1, "a3")
    r3 = experiments.record_results(
        "a",
        a3["attempt_id"],
        1,
        [
            experiments.ResultSpec(
                metric="strength",
                status="observed",
                unit="kPa",
                value=0,
                uncertainty=experiments.UncertaintySpec(
                    status="unavailable", reason="Zero measured load at delamination"
                ),
            )
        ],
        "r3",
    )["results"][0]
    snap_two_preps = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Two preparations",
            result_ids=[r1_corr["result_id"], r2["result_id"], r3["result_id"]],
        ),
        "snap-two-preps",
    )
    assert snap_two_preps["summary"]["independent_preparation_count"] == 2
    assert snap_two_preps["summary"]["independent_preparation_ids"] == ["P01", "P02"]
    assert snap_two_preps["summary"]["repeated_specimen_readings"] == 1
    assert snap_two_preps["summary"]["all_numeric_import_eligible"] is True

    # Positive numeric import succeeds and preserves valid zero, units, uncertainty and origin
    rows = extract_numeric_table(_collect_local("a", snap_two_preps["snapshot_id"]))
    assert [row["value"] for row in rows] == [49200, 49300, 0]
    assert [row["unit"] for row in rows] == ["kPa", "kPa", "kPa"]
    assert [row["origin"] for row in rows] == ["manual", "manual", "manual"]
    assert rows[0]["uncertainty"]["status"] == "reported"
    assert rows[2]["uncertainty"]["status"] == "unavailable"
    assert rows[0]["predecessor_result_id"] == r1["result_id"]

    # Order-sensitive snapshot digest: [r3, r4] != [r4, r3]
    a4 = make_attempt(s03, 1, "a4")
    r4 = experiments.record_results(
        "a",
        a4["attempt_id"],
        1,
        [
            experiments.ResultSpec(
                metric="strength",
                status="below_limit",
                unit="kPa",
                upper_bound=5000,
                explanation="Below 5000 kPa reporting limit",
            )
        ],
        "r4",
    )["results"][0]
    snap_mixed_ab = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Mixed measured + below_limit", result_ids=[r3["result_id"], r4["result_id"]]
        ),
        "snap-mixed-ab",
    )
    snap_mixed_ba = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Mixed measured + below_limit", result_ids=[r4["result_id"], r3["result_id"]]
        ),
        "snap-mixed-ba",
    )
    assert snap_mixed_ab["snapshot_sha256"] != snap_mixed_ba["snapshot_sha256"]
    assert snap_mixed_ab["summary"]["all_numeric_import_eligible"] is False

    # Numeric-only importer declines mixed snapshot without altering store bytes
    before = db_path().read_bytes()
    with pytest.raises(NumericImportDeclinedError) as exc_info:
        extract_numeric_table(_collect_local("a", snap_mixed_ab["snapshot_id"]))
    assert db_path().read_bytes() == before
    assert len(exc_info.value.declined_members) == 1
    declined = exc_info.value.declined_members[0]
    assert declined["status"] == "below_limit"
    assert declined["upper_bound"] == 5000
    assert declined["unit"] == "kPa"
    assert (
        evidence_lineage.get_evidence_snapshot("a", snap_mixed_ab["snapshot_id"]) == snap_mixed_ab
    )

    # Separate simulator lineage check: training snapshot validated, simulator excluded from physical preps & measured import
    sim_attempt = make_attempt(
        s02,
        4,
        "sim-a",
        evaluator_kind="simulator",
        extra={
            "training_snapshot_id": snap_two_preps["snapshot_id"],
            "fidelity": 0.6,
            "validation_error": experiments.ValidationErrorRecord(
                metric="rmse", value=120.0, unit="kPa", reference="cv-5"
            ),
            "actual_resource_costs": [
                experiments.ResourceCost(
                    resource="cpu_seconds", value=1.5, unit="s", basis="measured"
                )
            ],
        },
    )
    assert sim_attempt["training_snapshot"]["snapshot_kind"] == "evidence_snapshot"
    assert sim_attempt["training_snapshot"]["snapshot_sha256"] == snap_two_preps["snapshot_sha256"]
    sim_res = experiments.record_results(
        "a",
        sim_attempt["attempt_id"],
        1,
        [experiments.ResultSpec(metric="strength", status="observed", unit="kPa", value=50050)],
        "sim-r",
    )["results"][0]
    snap_sim = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Simulator prediction",
            result_ids=[sim_res["result_id"]],
            expected_origin="simulator",
        ),
        "snap-sim",
    )
    assert snap_sim["summary"]["independent_preparation_count"] == 0
    assert snap_sim["summary"]["non_physical_member_count"] == 1
    assert snap_sim["summary"]["all_numeric_import_eligible"] is False
    with pytest.raises(NumericImportDeclinedError) as sim_exc:
        extract_numeric_table(_collect_local("a", snap_sim["snapshot_id"]))
    assert sim_exc.value.declined_members[0]["reasons"][0]["code"] == "disallowed_origin"


def test_unverified_specimen_cross_owner_and_external_binding_conflicts():
    s01 = _specimen("a", "S01", "P01", "s01")
    s02 = _specimen("a", "S02", "P02", "s02")
    binding = experiments.ExternalCampaignBinding(
        source_system="planner", campaign_id="c1", intent_revision=1, action_id="act-1"
    )
    exp = _design("a", "exp-1", external_binding=binding)
    # Conflicting attempt external_binding rejected
    with pytest.raises(ValueError, match="conflicts with the experiment external binding"):
        experiments.record_attempt(
            "a",
            exp["experiment_id"],
            experiments.AttemptSpec(
                status="completed",
                external_binding=experiments.ExternalCampaignBinding(
                    source_system="planner", campaign_id="c2", intent_revision=1, action_id="act-1"
                ),
            ),
            "att-bad-bind",
        )

    att_unbound = experiments.record_attempt(
        "a", exp["experiment_id"], experiments.AttemptSpec(status="completed"), "att-unbound"
    )
    res_unbound = experiments.record_results(
        "a",
        att_unbound["attempt_id"],
        1,
        [experiments.ResultSpec(metric="strength", status="observed", unit="kPa", value=10)],
        "res-unbound",
    )["results"][0]

    # Refuses unverified specimen when expected_specimen_ids is supplied
    with pytest.raises(ValueError, match="verified owned specimen"):
        evidence_lineage.create_evidence_snapshot(
            "a",
            evidence_lineage.EvidenceSnapshotSpec(
                title="Need specimen",
                result_ids=[res_unbound["result_id"]],
                expected_specimen_ids=[s01["specimen_id"]],
            ),
            "snap-unverified",
        )

    att_s01 = experiments.record_attempt(
        "a",
        exp["experiment_id"],
        experiments.AttemptSpec(status="completed", specimen_id=s01["specimen_id"]),
        "att-s01",
    )
    res_s01 = experiments.record_results(
        "a",
        att_s01["attempt_id"],
        1,
        [experiments.ResultSpec(metric="strength", status="observed", unit="kPa", value=20)],
        "res-s01",
    )["results"][0]

    # Refuses mismatched expected_specimen_ids
    with pytest.raises(ValueError, match="expected specimen set"):
        evidence_lineage.create_evidence_snapshot(
            "a",
            evidence_lineage.EvidenceSnapshotSpec(
                title="Wrong specimen",
                result_ids=[res_s01["result_id"]],
                expected_specimen_ids=[s02["specimen_id"]],
            ),
            "snap-wrong-spec",
        )

    # Refuses conflicting snapshot external action_id
    with pytest.raises(ValueError, match="action_id conflicts"):
        evidence_lineage.create_evidence_snapshot(
            "a",
            evidence_lineage.EvidenceSnapshotSpec(
                title="Wrong action",
                result_ids=[res_s01["result_id"]],
                external_binding=experiments.ExternalCampaignBinding(
                    source_system="planner", campaign_id="c1", intent_revision=1, action_id="act-99"
                ),
            ),
            "snap-wrong-action",
        )

    # Cross-owner snapshot creation & read refused
    with pytest.raises(ValueError, match="not found or is not accessible"):
        evidence_lineage.create_evidence_snapshot(
            "b",
            evidence_lineage.EvidenceSnapshotSpec(
                title="Foreign result", result_ids=[res_s01["result_id"]]
            ),
            "snap-foreign",
        )

    snap_a = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(title="Owned", result_ids=[res_s01["result_id"]]),
        "snap-a",
    )
    with pytest.raises(ValueError, match="not found or is not accessible"):
        evidence_lineage.get_evidence_snapshot("b", snap_a["snapshot_id"])
    with pytest.raises(ValueError, match="not found or is not accessible"):
        evidence_lineage.read_evidence_snapshot_members("b", snap_a["snapshot_id"])
    assert evidence_lineage.list_evidence_snapshots("b")["count"] == 0


def test_concurrency_partial_late_arrivals_multiple_analyses_and_restart():
    # Concurrent duplicate specimen & snapshot callbacks
    with ThreadPoolExecutor(max_workers=6) as pool:
        specs = list(pool.map(lambda _: _specimen("a", "S-RACE", "P-RACE", "race-spec"), range(6)))
    assert len({s["specimen_id"] for s in specs}) == 1
    specimen = specs[0]

    exp = _design("a", "design-lifecycle")
    # Partial / late arrivals lifecycle: planned -> running -> partial -> completed with late metric
    planned = experiments.record_attempt(
        "a",
        exp["experiment_id"],
        experiments.AttemptSpec(status="planned", specimen_id=specimen["specimen_id"]),
        "att-plan",
    )
    running = experiments.revise_attempt(
        "a",
        planned["attempt_id"],
        1,
        experiments.AttemptSpec(
            status="running",
            specimen_id=specimen["specimen_id"],
            started_at="2026-11-01T09:00:00Z",
        ),
        "Run started",
        "att-run",
    )
    # Dataset with raw trace
    ds = server.register_dataset(
        "a",
        server.Dataset(
            title="Raw trace",
            traces=[
                server.Trace(
                    trace_id="uv",
                    sample_id="S-RACE",
                    injection_id="inj-1",
                    channel="uv",
                    separation="LC",
                    detector="UV",
                    axis_unit="min",
                    signal_unit="mAU",
                    axis=[0.0, 1.0, 2.0],
                    signal=[0.0, 10.0, 0.0],
                )
            ],
        ),
    )
    completed = experiments.revise_attempt(
        "a",
        running["attempt_id"],
        2,
        experiments.AttemptSpec(
            status="completed",
            specimen_id=specimen["specimen_id"],
            started_at="2026-11-01T09:00:00Z",
            ended_at="2026-11-01T09:10:00Z",
            measurements=[experiments.MeasurementLink(dataset_id=ds["dataset_id"], trace_id="uv")],
            condition_records=[
                experiments.ExecutedCondition(
                    name="temperature", status="confirmed", value=140, unit="degC"
                ),
                experiments.ExecutedCondition(
                    name="duration", status="confirmed", value=60, unit="min"
                ),
            ],
        ),
        "Run completed and linked to raw trace",
        "att-done",
    )
    # Multiple independent analyses of the SAME raw data
    analysis_v1 = server.save_analysis(
        "a",
        ds["dataset_id"],
        "uv",
        "chromatogram",
        {"baseline": "als", "lambda": 1e5},
        {"summary": {"area": 100.5}, "warnings": ["Baseline edge"]},
        ds["input_sha256"],
    )
    analysis_v2 = server.save_analysis(
        "a",
        ds["dataset_id"],
        "uv",
        "chromatogram",
        {"baseline": "iarpls", "lambda": 1e4},
        {"summary": {"area": 98.2}, "warnings": []},
        ds["input_sha256"],
    )
    # Initial partial arrival: area from analysis_v1, purity missing
    partial_batch = experiments.record_results(
        "a",
        completed["attempt_id"],
        3,
        [
            experiments.ResultSpec(
                metric="peak_area",
                status="observed",
                unit="mAU*min",
                analysis_id=analysis_v1["analysis_id"],
                summary_field="area",
                processing_reference="als-1e5",
            ),
            experiments.ResultSpec(
                metric="purity",
                status="missing",
                unit="1",
                explanation="DAD purity pending offline confirmation",
            ),
        ],
        "res-partial",
    )["results"]
    snap_partial = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Partial arrival",
            result_ids=[partial_batch[0]["result_id"], partial_batch[1]["result_id"]],
        ),
        "snap-partial",
    )
    assert snap_partial["summary"]["status_counts"] == {"observed": 1, "missing": 1}

    # Late arrival: re-analysis of SAME raw trace (analysis_v2) + arrived purity value
    late_batch = experiments.record_results(
        "a",
        completed["attempt_id"],
        3,
        [
            experiments.ResultSpec(
                metric="peak_area",
                status="observed",
                unit="mAU*min",
                analysis_id=analysis_v2["analysis_id"],
                summary_field="area",
                supersedes_result_id=partial_batch[0]["result_id"],
                explanation="Re-integrated same raw trace with iarpls baseline",
                processing_reference="iarpls-1e4",
            ),
            experiments.ResultSpec(
                metric="purity",
                status="observed",
                unit="1",
                value=0.992,
                supersedes_result_id=partial_batch[1]["result_id"],
                explanation="Late arrival of confirmed purity",
            ),
        ],
        "res-late",
    )["results"]

    # Concurrent duplicate snapshot creation
    snap_spec = evidence_lineage.EvidenceSnapshotSpec(
        title="Complete late arrival",
        result_ids=[late_batch[0]["result_id"], late_batch[1]["result_id"]],
    )
    with ThreadPoolExecutor(max_workers=6) as pool:
        snaps = list(
            pool.map(
                lambda _: evidence_lineage.create_evidence_snapshot("a", snap_spec, "snap-late"),
                range(6),
            )
        )
    assert len({s["snapshot_id"] for s in snaps}) == 1
    snap_late = snaps[0]

    # Verify both analyses reference the EXACT same raw dataset digest but distinct analysis IDs
    col_partial = _collect_local("a", snap_partial["snapshot_id"])
    col_late = _collect_local("a", snap_late["snapshot_id"])
    assert (
        col_partial["members"][0]["raw_evidence"]["measurements"][0]["input_sha256"]
        == col_late["members"][0]["raw_evidence"]["measurements"][0]["input_sha256"]
        == ds["input_sha256"]
    )
    assert col_partial["members"][0]["outcome"]["analysis_id"] == analysis_v1["analysis_id"]
    assert col_late["members"][0]["outcome"]["analysis_id"] == analysis_v2["analysis_id"]
    assert col_partial["members"][0]["outcome"]["value"] == 100.5
    assert col_late["members"][0]["outcome"]["value"] == 98.2
    assert (
        col_partial["members"][0]["measurement_identity"]["logical_measurement_id"]
        == col_late["members"][0]["measurement_identity"]["logical_measurement_id"]
    )
    assert (
        col_late["members"][0]["measurement_identity"]["predecessor_result_id"]
        == partial_batch[0]["result_id"]
    )

    # Restart persistence check in a fresh Python process
    script = (
        "import json, sys; from measure_service import evidence_lineage as el; "
        "print(json.dumps(el.get_evidence_snapshot('a', sys.argv[1])))"
    )
    fresh = subprocess.run(
        [sys.executable, "-c", script, snap_late["snapshot_id"]],
        env=dict(os.environ),
        text=True,
        capture_output=True,
        check=True,
    )
    assert json.loads(fresh.stdout) == snap_late


def test_result_table_import_preserves_optional_uncertainty_metadata():
    specimen = _specimen("a", "S-CSV", "P-CSV", "spec-csv")
    exp = _design("a", "design-csv")
    att = experiments.record_attempt(
        "a",
        exp["experiment_id"],
        experiments.AttemptSpec(
            status="completed",
            specimen_id=specimen["specimen_id"],
            reading_index=1,
            condition_records=[
                experiments.ExecutedCondition(
                    name="temperature", status="confirmed", value=140, unit="degC"
                ),
                experiments.ExecutedCondition(
                    name="duration", status="confirmed", value=60, unit="min"
                ),
            ],
        ),
        "att-csv",
    )
    csv_text = (
        "attempt,rev,metric,status,unit,value,u_status,u_val,u_unit,u_method,u_assump,u_reason,proc,expl\r\n"
        f"{att['attempt_id']},1,strength,observed,kPa,50000,reported,200,kPa,SD,Constant,,cal-v1,\r\n"
        f"{att['attempt_id']},1,blank,observed,kPa,0,unavailable,,,,,Zero blank,cal-v1,\r\n"
    )
    spec = result_table_models.ResultTableSpec(
        source_name="with-uncertainty.csv",
        csv_text=csv_text,
        mapping=result_table_models.ResultTableMapping(
            columns={
                "attempt_id": "attempt",
                "expected_attempt_revision": "rev",
                "metric": "metric",
                "status": "status",
                "unit": "unit",
                "value": "value",
                "uncertainty_status": "u_status",
                "uncertainty_value": "u_val",
                "uncertainty_unit": "u_unit",
                "uncertainty_method": "u_method",
                "uncertainty_assumptions": "u_assump",
                "uncertainty_reason": "u_reason",
                "processing_reference": "proc",
                "explanation": "expl",
            }
        ),
    )
    receipt = result_tables.import_result_table("a", spec, "csv-unc-1")
    rows = result_tables.read_result_table_rows("a", receipt["import_id"])["rows"]
    r0 = experiments.get_result("a", rows[0]["result_id"])
    r1 = experiments.get_result("a", rows[1]["result_id"])
    assert r0["outcome"]["uncertainty"]["standard_uncertainty"] == 200
    assert r0["outcome"]["processing_reference"] == "cal-v1"
    assert r0["outcome"]["provenance"]["specimen"]["specimen_id"] == specimen["specimen_id"]
    assert r1["outcome"]["value"] == 0
    assert r1["outcome"]["uncertainty"]["status"] == "unavailable"
    assert r1["outcome"]["uncertainty"]["reason"] == "Zero blank"
    # Verify stored receipt passes full table integrity verification and exports cleanly
    assert result_tables.get_result_table_import("a", receipt["import_id"]) == receipt
    snap = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="CSV imported snapshot",
            result_ids=[rows[0]["result_id"], rows[1]["result_id"]],
            expected_specimen_ids=[specimen["specimen_id"]],
        ),
        "snap-csv",
    )
    numeric = extract_numeric_table(_collect_local("a", snap["snapshot_id"]))
    assert [item["value"] for item in numeric] == [50000, 0]
    assert numeric[0]["uncertainty"]["standard_uncertainty"] == 200


def test_design_lineage_tracks_external_binding_changes():
    from measure_service import design_lineage

    b1 = experiments.ExternalCampaignBinding(
        source_system="planner", campaign_id="c1", intent_revision=1, action_id="act-1"
    )
    b2 = experiments.ExternalCampaignBinding(
        source_system="planner", campaign_id="c1", intent_revision=2, action_id="act-2"
    )
    root = _design("a", "dl-root", external_binding=b1)
    # Identical binding and spec is a no-op
    with pytest.raises(ValueError, match="change the complete experiment specification"):
        design_lineage.supersede_experiment(
            "a",
            root["experiment_id"],
            root["input_sha256"],
            experiments.ExperimentSpec(
                title="Coating curing",
                source="manual",
                external_binding=b1,
                intended_conditions=[
                    experiments.Condition(name="temperature", value=140, unit="degC"),
                    experiments.Condition(name="duration", value=60, unit="min"),
                ],
            ),
            "No actual change",
            "dl-noop",
        )
    # Changing external_binding succeeds as a real design replacement
    replaced = design_lineage.supersede_experiment(
        "a",
        root["experiment_id"],
        root["input_sha256"],
        experiments.ExperimentSpec(
            title="Coating curing",
            source="manual",
            external_binding=b2,
            intended_conditions=[
                experiments.Condition(name="temperature", value=140, unit="degC"),
                experiments.Condition(name="duration", value=60, unit="min"),
            ],
        ),
        "Updated external campaign intent revision",
        "dl-replace",
    )
    assert replaced["entry"]["revision"] == 2
    assert (
        experiments.get_experiment("a", replaced["entry"]["experiment_id"])["spec"][
            "external_binding"
        ]["intent_revision"]
        == 2
    )


def test_validated_observation_snapshot_as_training_snapshot_link():
    from measure_service import method_registry, methods

    contract = observations.register_observation_contract(
        "a",
        "Training contract",
        {
            "required_analytes": ["A"],
            "resolution_definition": "caller/1",
            "resolution_threshold": 1.5,
            "max_acquisition_duration_min": 10,
            "runtime_preference_min": 5,
        },
        "c-1",
    )
    method = method_registry.register_method(
        "a",
        "M1",
        methods.MethodDeclaration.model_validate(
            {
                "time_unit": "min",
                "flow_unit": "mL/min",
                "solvents": ["A"],
                "program": {
                    "kind": "isocratic",
                    "acquisition_duration": 6,
                    "state": {"flow": 0.4, "solvent_fractions": {"A": 1.0}},
                },
            }
        ),
        None,
        "m-1",
    )
    exp = experiments.create_experiment(
        "a",
        experiments.ExperimentSpec(
            title="Obs exp",
            source="manual",
            observation_contract_id=contract["contract_id"],
        ),
        "e-1",
    )
    att = experiments.record_attempt(
        "a",
        exp["experiment_id"],
        experiments.AttemptSpec(
            status="completed",
            evaluator_kind="instrument",
            executable_method_id=method["method_id"],
        ),
        "a-1",
    )
    res = experiments.record_results(
        "a",
        att["attempt_id"],
        1,
        [
            experiments.ResultSpec(
                metric="retention_time",
                analyte_reference="A",
                status="observed",
                unit="min",
                value=3.0,
            )
        ],
        "r-1",
    )["results"][0]
    obs = observations.evaluate_observation(
        "a",
        contract["contract_id"],
        att["attempt_id"],
        1,
        {
            "fidelity_role": "high",
            "observation_origin": "instrument_reported",
            "analytes": [
                {
                    "analyte_id": "A",
                    "assignment": "confirmed",
                    "assignment_evidence": "Standard match",
                    "retention_result_id": res["result_id"],
                }
            ],
        },
        "o-1",
    )
    snap = observations.create_observation_snapshot(
        "a", contract["contract_id"], [obs["observation_id"]], "s-1"
    )
    sim = experiments.record_attempt(
        "a",
        exp["experiment_id"],
        experiments.AttemptSpec(
            status="completed",
            evaluator_kind="simulator",
            training_snapshot_id=snap["snapshot_id"],
            fidelity=0.8,
        ),
        "sim-1",
    )
    assert sim["training_snapshot"]["snapshot_kind"] == "observation_snapshot"
    assert sim["training_snapshot"]["snapshot_sha256"] == snap["sha256"]
    assert sim["training_snapshot"]["member_ids"] == [obs["observation_id"]]

    # Foreign owner cannot reference owner a's observation snapshot
    exp_b = _design("b", "exp-b-train")
    with pytest.raises(ValueError, match="not found or is not accessible"):
        experiments.record_attempt(
            "b",
            exp_b["experiment_id"],
            experiments.AttemptSpec(
                status="completed",
                evaluator_kind="simulator",
                training_snapshot_id=snap["snapshot_id"],
            ),
            "sim-b",
        )


def test_raw_artifact_verified_acquisition_digest_and_tamper_rejection():
    from measure_service.storage import connect, now

    with connect() as con:
        acq_digest = _sha256_text("raw-acq-bundle")
        con.execute(
            "INSERT INTO acquisitions VALUES (?, ?, ?, ?, ?)",
            ("acq-owned", "a", acq_digest, canonical({"ok": True}), now()),
        )
        con.execute(
            "INSERT INTO acquisitions VALUES (?, ?, ?, ?, ?)",
            ("acq-foreign", "b", acq_digest, canonical({"ok": True}), now()),
        )
        con.commit()

    exp = _design("a", "exp-acq")
    att = experiments.record_attempt(
        "a",
        exp["experiment_id"],
        experiments.AttemptSpec(
            status="completed",
            raw_artifacts=[
                experiments.ArtifactDigest(
                    artifact_kind="acquisition",
                    label="bundle",
                    sha256=acq_digest,
                    acquisition_id="acq-owned",
                )
            ],
        ),
        "att-acq-ok",
    )
    res = experiments.record_results(
        "a",
        att["attempt_id"],
        1,
        [experiments.ResultSpec(metric="area", status="observed", unit="mAU*min", value=12.3)],
        "res-acq",
    )["results"][0]
    snap = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(title="Acq snap", result_ids=[res["result_id"]]),
        "snap-acq",
    )
    col = _collect_local("a", snap["snapshot_id"])
    assert (
        col["members"][0]["raw_evidence"]["raw_artifacts"][0]["digest_verification"]
        == "verified_owned_acquisition"
    )

    # Wrong digest rejected
    with pytest.raises(ValueError, match="does not match the stored acquisition digest"):
        experiments.record_attempt(
            "a",
            exp["experiment_id"],
            experiments.AttemptSpec(
                status="completed",
                raw_artifacts=[
                    experiments.ArtifactDigest(
                        artifact_kind="acquisition",
                        label="bundle",
                        sha256="0" * 64,
                        acquisition_id="acq-owned",
                    )
                ],
            ),
            "att-acq-bad-hash",
        )

    # Foreign acquisition rejected
    with pytest.raises(ValueError, match="not found or is not accessible"):
        experiments.record_attempt(
            "a",
            exp["experiment_id"],
            experiments.AttemptSpec(
                status="completed",
                raw_artifacts=[
                    experiments.ArtifactDigest(
                        artifact_kind="acquisition",
                        label="bundle",
                        sha256=acq_digest,
                        acquisition_id="acq-foreign",
                    )
                ],
            ),
            "att-acq-foreign",
        )


def test_logical_identity_preserved_across_attempt_metadata_revisions():
    s01 = _specimen("a", "S-META", "P-META", "spec-meta")
    exp = _design("a", "design-meta")
    # Initial attempt omits specimen, acquisition_reference and reading_index.
    att_v1 = experiments.record_attempt(
        "a",
        exp["experiment_id"],
        experiments.AttemptSpec(
            status="completed",
            condition_records=[
                experiments.ExecutedCondition(
                    name="temperature", status="confirmed", value=140, unit="degC"
                ),
                experiments.ExecutedCondition(
                    name="duration", status="confirmed", value=60, unit="min"
                ),
            ],
        ),
        "att-meta-v1",
    )
    r1 = experiments.record_results(
        "a",
        att_v1["attempt_id"],
        1,
        [experiments.ResultSpec(metric="strength", status="observed", unit="kPa", value=50000)],
        "res-meta-v1",
    )["results"][0]
    snap_v1 = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Before metadata fix", result_ids=[r1["result_id"]]
        ),
        "snap-meta-v1",
    )

    # Revise attempt metadata to bind specimen, acquisition_reference and reading_index.
    experiments.revise_attempt(
        "a",
        att_v1["attempt_id"],
        1,
        experiments.AttemptSpec(
            status="completed",
            specimen_id=s01["specimen_id"],
            acquisition_reference="acq-meta-1",
            reading_index=1,
            condition_records=[
                experiments.ExecutedCondition(
                    name="temperature", status="confirmed", value=140, unit="degC"
                ),
                experiments.ExecutedCondition(
                    name="duration", status="confirmed", value=60, unit="min"
                ),
            ],
        ),
        "Backfill specimen and acquisition metadata",
        "att-meta-v2",
    )
    r2 = experiments.record_results(
        "a",
        att_v1["attempt_id"],
        2,
        [
            experiments.ResultSpec(
                metric="strength",
                status="observed",
                unit="kPa",
                value=49400,
                supersedes_result_id=r1["result_id"],
                explanation="Reprocessed after metadata fix",
            )
        ],
        "res-meta-v2",
    )["results"][0]
    snap_v2 = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="After metadata fix",
            result_ids=[r2["result_id"]],
            expected_specimen_ids=[s01["specimen_id"]],
        ),
        "snap-meta-v2",
    )

    # Logical identity stays invariant across the supersession chain despite attempt revision.
    assert (
        snap_v2["members"][0]["logical_measurement_id"]
        == snap_v1["members"][0]["logical_measurement_id"]
    )
    assert snap_v2["members"][0]["root_result_id"] == r1["result_id"]
    assert snap_v2["members"][0]["processing_revision"] == 2
    assert snap_v2["members"][0]["predecessor_result_id"] == r1["result_id"]
    # Selected attempt revision metadata is still exposed on the member and numeric export.
    rows = extract_numeric_table(_collect_local("a", snap_v2["snapshot_id"]))
    assert rows[0]["logical_measurement_id"] == snap_v1["members"][0]["logical_measurement_id"]
    assert rows[0]["specimen_id"] == s01["specimen_id"]
    assert rows[0]["preparation_id"] == "P-META"
    assert rows[0]["acquisition_reference"] == "acq-meta-1"
    assert rows[0]["reading_index"] == 1
    assert evidence_lineage.get_evidence_snapshot("a", snap_v1["snapshot_id"]) == snap_v1


def test_repeated_readings_deduplicated_across_multiple_metrics_per_attempt():
    s01 = _specimen("a", "S-MULTI", "P-MULTI", "spec-multi")
    exp = _design("a", "design-multi")
    conds = [
        experiments.ExecutedCondition(
            name="temperature", status="confirmed", value=140, unit="degC"
        ),
        experiments.ExecutedCondition(name="duration", status="confirmed", value=60, unit="min"),
    ]
    a1 = experiments.record_attempt(
        "a",
        exp["experiment_id"],
        experiments.AttemptSpec(
            status="completed",
            specimen_id=s01["specimen_id"],
            reading_index=1,
            condition_records=conds,
        ),
        "att-multi-1",
    )
    r_a1 = experiments.record_results(
        "a",
        a1["attempt_id"],
        1,
        [
            experiments.ResultSpec(
                metric="peak_area", status="observed", unit="mAU*min", value=100
            ),
            experiments.ResultSpec(metric="purity", status="observed", unit="1", value=0.99),
            experiments.ResultSpec(
                metric="retention_time", status="observed", unit="min", value=4.2
            ),
        ],
        "res-multi-1",
    )["results"]

    # Three metrics from ONE physical reading => 1 preparation, 0 repeated readings.
    snap_single = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Multi-metric single reading",
            result_ids=[r["result_id"] for r in r_a1],
        ),
        "snap-multi-1",
    )
    assert snap_single["summary"]["unique_measurement_count"] == 3
    assert snap_single["summary"]["independent_preparation_count"] == 1
    assert snap_single["summary"]["repeated_specimen_readings"] == 0

    # Add a second physical reading of the SAME specimen with 2 metrics => 1 repeated reading total.
    a2 = experiments.record_attempt(
        "a",
        exp["experiment_id"],
        experiments.AttemptSpec(
            status="completed",
            specimen_id=s01["specimen_id"],
            reading_index=2,
            condition_records=conds,
        ),
        "att-multi-2",
    )
    r_a2 = experiments.record_results(
        "a",
        a2["attempt_id"],
        1,
        [
            experiments.ResultSpec(
                metric="peak_area", status="observed", unit="mAU*min", value=102
            ),
            experiments.ResultSpec(metric="purity", status="observed", unit="1", value=0.985),
        ],
        "res-multi-2",
    )["results"]
    snap_two = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Multi-metric two readings",
            result_ids=[r["result_id"] for r in (*r_a1, *r_a2)],
        ),
        "snap-multi-2",
    )
    assert snap_two["summary"]["unique_measurement_count"] == 5
    assert snap_two["summary"]["independent_preparation_count"] == 1
    assert snap_two["summary"]["repeated_specimen_readings"] == 1


def test_snapshot_rejects_near_limit_member_exceeding_single_member_page():
    intended = [experiments.Condition(name=f"param_{i}", value=i + 1, unit="1") for i in range(10)]
    exp = _design("a", "design-big", intended_conditions=intended)
    # 10 unavailable settings with 1,430-char reasons repeat across setting_audit
    # and numeric_import_eligibility, putting the raw member just under 64,000 bytes
    # while pushing a single-member page envelope over 64,000 bytes.
    att_too_big = experiments.record_attempt(
        "a",
        exp["experiment_id"],
        experiments.AttemptSpec(
            status="completed",
            condition_records=[
                experiments.ExecutedCondition(
                    name=f"param_{i}",
                    status="unavailable",
                    reason="x" * 1430,
                    evidence_source="unknown",
                )
                for i in range(10)
            ],
        ),
        "att-too-big",
    )
    res_big = experiments.record_results(
        "a",
        att_too_big["attempt_id"],
        1,
        [experiments.ResultSpec(metric="strength", status="observed", unit="kPa", value=100)],
        "res-too-big",
    )["results"][0]
    with pytest.raises(ValueError, match="single-member page exceeds"):
        evidence_lineage.create_evidence_snapshot(
            "a",
            evidence_lineage.EvidenceSnapshotSpec(
                title="Unreadable near-limit member", result_ids=[res_big["result_id"]]
            ),
            "snap-too-big",
        )
    assert evidence_lineage.list_evidence_snapshots("a")["count"] == 0

    # Slightly smaller reasons fit inside the single-member page envelope and read back cleanly.
    att_ok = experiments.record_attempt(
        "a",
        exp["experiment_id"],
        experiments.AttemptSpec(
            status="completed",
            condition_records=[
                experiments.ExecutedCondition(
                    name=f"param_{i}",
                    status="unavailable",
                    reason="y" * 1350,
                    evidence_source="unknown",
                )
                for i in range(10)
            ],
        ),
        "att-just-ok",
    )
    res_ok = experiments.record_results(
        "a",
        att_ok["attempt_id"],
        1,
        [experiments.ResultSpec(metric="strength", status="observed", unit="kPa", value=100)],
        "res-just-ok",
    )["results"][0]
    snap_ok = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Readable large member", result_ids=[res_ok["result_id"]]
        ),
        "snap-just-ok",
    )
    page = evidence_lineage.read_evidence_snapshot_members(
        "a", snap_ok["snapshot_id"], offset=0, limit=20
    )
    assert len(page["members"]) == 1
    assert page["next_offset"] is None


def test_external_binding_rejects_conflicting_decision_and_review_references():
    base_binding = experiments.ExternalCampaignBinding(
        source_system="planner",
        campaign_id="c-dec",
        intent_revision=1,
        action_id="act-1",
        review_id="rev-1",
        decision_id="dec-1",
        decision_revision=1,
    )
    exp = _design("a", "design-dec", external_binding=base_binding)

    # Attempt with conflicting action_id / decision_id / decision_revision / review_id is rejected
    for label, changes in (
        ("action_id", {"action_id": "act-2"}),
        ("decision_id", {"decision_id": "dec-2", "decision_revision": 1}),
        ("decision_revision", {"decision_id": "dec-1", "decision_revision": 2}),
        ("review_id", {"review_id": "rev-2"}),
    ):
        with pytest.raises(ValueError, match=f"external {label} conflicts"):
            experiments.record_attempt(
                "a",
                exp["experiment_id"],
                experiments.AttemptSpec(
                    status="completed",
                    external_binding=base_binding.model_copy(update=changes),
                ),
                f"att-conflict-{label}",
            )

    # Snapshot helper also rejects inconsistent experiment vs attempt action_id directly
    with pytest.raises(ValueError, match="External action_id conflicts"):
        evidence_lineage._verified_external_binding(
            base_binding.model_copy(update={"action_id": "act-2"}).model_dump(mode="json"),
            base_binding.model_dump(mode="json"),
            base_binding.model_copy(update={"action_id": "act-2"}).model_dump(mode="json"),
        )

    att = experiments.record_attempt(
        "a",
        exp["experiment_id"],
        experiments.AttemptSpec(status="completed", external_binding=base_binding),
        "att-dec-ok",
    )
    res = experiments.record_results(
        "a",
        att["attempt_id"],
        1,
        [experiments.ResultSpec(metric="strength", status="observed", unit="kPa", value=42)],
        "res-dec-ok",
    )["results"][0]

    # Snapshot with conflicting decision_id or decision_revision is rejected
    for label, changes in (
        ("decision_id", {"decision_id": "dec-99", "decision_revision": 1}),
        ("decision_revision", {"decision_id": "dec-1", "decision_revision": 2}),
        ("review_id", {"review_id": "rev-99"}),
    ):
        with pytest.raises(ValueError, match=f"External {label} conflicts"):
            evidence_lineage.create_evidence_snapshot(
                "a",
                evidence_lineage.EvidenceSnapshotSpec(
                    title=f"Conflict {label}",
                    result_ids=[res["result_id"]],
                    external_binding=base_binding.model_copy(update=changes),
                ),
                f"snap-conflict-{label}",
            )

    # Compatible snapshot omitting optional decision fields preserves experiment/attempt decision lineage
    snap = evidence_lineage.create_evidence_snapshot(
        "a",
        evidence_lineage.EvidenceSnapshotSpec(
            title="Compatible partial binding",
            result_ids=[res["result_id"]],
            external_binding=experiments.ExternalCampaignBinding(
                source_system="planner",
                campaign_id="c-dec",
                intent_revision=1,
                action_id="act-1",
            ),
        ),
        "snap-dec-merge",
    )
    member = evidence_lineage.read_evidence_snapshot_members("a", snap["snapshot_id"])["members"][0]
    assert member["external_binding"]["decision_id"] == "dec-1"
    assert member["external_binding"]["decision_revision"] == 1
    assert member["external_binding"]["review_id"] == "rev-1"
    assert member["external_binding"]["authority"] == "caller_declared_reference_only"
