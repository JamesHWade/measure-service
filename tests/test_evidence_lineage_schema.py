"""Fail-closed optional schema and store-operations tests for evidence lineage."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from measure_service import (
    evidence_lineage,
    experiments,
    storage,
)
from measure_service import (
    evidence_lineage_schema as schema,
)
from measure_service.store_operations import (
    StoreOperationError,
    backup_store,
    initialize_store,
    inspect_store,
    restore_store,
    verify_backup,
)


def _base_memory_connection() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("CREATE TABLE experiments (id TEXT PRIMARY KEY)")
    con.execute(
        "CREATE TABLE attempt_revisions ("
        "attempt_id TEXT NOT NULL, revision INTEGER NOT NULL, "
        "PRIMARY KEY(attempt_id, revision))"
    )
    con.execute("CREATE TABLE experiment_results (id TEXT PRIMARY KEY)")
    return con


def test_absent_schema_validates_false_without_creating_tables():
    con = _base_memory_connection()
    try:
        assert schema.validate_evidence_lineage_schema(con) is False
        assert (
            con.execute(
                "SELECT name FROM sqlite_master WHERE name LIKE 'evidence_lineage%'"
            ).fetchall()
            == []
        )
        schema.ensure_evidence_lineage_schema(con)
        assert schema.validate_evidence_lineage_schema(con) is True
        # Idempotent re-ensure
        schema.ensure_evidence_lineage_schema(con)
        assert con.execute("SELECT name, version FROM evidence_lineage_schema").fetchall() == [
            (schema.SCHEMA_NAME, schema.SCHEMA_VERSION)
        ]
    finally:
        con.close()


def test_schema_validation_fails_closed_on_tampering():
    # Unmarked table under namespace
    con = _base_memory_connection()
    con.execute("CREATE TABLE evidence_lineage_specimens (id TEXT PRIMARY KEY)")
    with pytest.raises(ValueError, match="Unmarked evidence-lineage"):
        schema.validate_evidence_lineage_schema(con)
    con.close()

    # Wrong marker version
    con = _base_memory_connection()
    schema.ensure_evidence_lineage_schema(con)
    con.execute("UPDATE evidence_lineage_schema SET version=999")
    with pytest.raises(ValueError, match="Unsupported"):
        schema.validate_evidence_lineage_schema(con)
    con.close()

    # Missing table
    con = _base_memory_connection()
    schema.ensure_evidence_lineage_schema(con)
    con.execute("DROP TABLE evidence_lineage_snapshot_members")
    with pytest.raises(ValueError, match="missing table"):
        schema.validate_evidence_lineage_schema(con)
    con.close()

    # Unexpected extra object in namespace
    con = _base_memory_connection()
    schema.ensure_evidence_lineage_schema(con)
    con.execute("CREATE TABLE evidence_lineage_extra (id TEXT PRIMARY KEY)")
    with pytest.raises(ValueError, match="Unsupported evidence-lineage"):
        schema.validate_evidence_lineage_schema(con)
    con.close()

    # Unexpected trigger on a component table
    con = _base_memory_connection()
    schema.ensure_evidence_lineage_schema(con)
    con.execute(
        "CREATE TRIGGER sneaky_trigger AFTER INSERT ON evidence_lineage_specimens "
        "BEGIN SELECT 1; END"
    )
    with pytest.raises(ValueError, match="unexpected trigger"):
        schema.validate_evidence_lineage_schema(con)
    con.close()

    # Missing index
    con = _base_memory_connection()
    schema.ensure_evidence_lineage_schema(con)
    con.execute("DROP INDEX evidence_lineage_snapshots_owner_order")
    with pytest.raises(ValueError, match="incompatible schema"):
        schema.validate_evidence_lineage_schema(con)
    con.close()


def test_store_operations_round_trip_with_populated_evidence_lineage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_dir = tmp_path / "store"
    backup_dir = tmp_path / "backup"
    restored_dir = tmp_path / "restored"
    initialize_store(store_dir)

    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(store_dir))
    specimen = evidence_lineage.register_specimen(
        "owner-a",
        evidence_lineage.SpecimenSpec(
            specimen_code="S01",
            preparation_id="P01",
            material_label="Sample A",
            source="lab",
        ),
        "spec-1",
    )
    exp = experiments.create_experiment(
        "owner-a",
        experiments.ExperimentSpec(
            title="Backup test",
            source="manual",
            intended_conditions=[experiments.Condition(name="temp", value=25, unit="degC")],
        ),
        "exp-1",
    )
    att = experiments.record_attempt(
        "owner-a",
        exp["experiment_id"],
        experiments.AttemptSpec(
            status="completed",
            specimen_id=specimen["specimen_id"],
            condition_records=[
                experiments.ExecutedCondition(
                    name="temp", status="confirmed", value=25, unit="degC"
                )
            ],
        ),
        "att-1",
    )
    res = experiments.record_results(
        "owner-a",
        att["attempt_id"],
        1,
        [experiments.ResultSpec(metric="yield", status="observed", unit="1", value=0.9)],
        "res-1",
    )["results"][0]
    snap = evidence_lineage.create_evidence_snapshot(
        "owner-a",
        evidence_lineage.EvidenceSnapshotSpec(title="Backup snap", result_ids=[res["result_id"]]),
        "snap-1",
    )

    inspected = inspect_store(store_dir)
    assert inspected["status"] == "valid"
    assert inspected["table_counts"]["evidence_lineage_specimens"] == 1
    assert inspected["table_counts"]["evidence_lineage_snapshots"] == 1
    assert inspected["table_counts"]["evidence_lineage_snapshot_members"] == 1

    backup_store(store_dir, backup_dir)
    assert verify_backup(backup_dir)["status"] == "verified"
    restore_store(backup_dir, restored_dir)

    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(restored_dir))
    assert evidence_lineage.get_evidence_snapshot("owner-a", snap["snapshot_id"]) == snap
    assert evidence_lineage.get_specimen("owner-a", specimen["specimen_id"]) == specimen

    # Tampered evidence_lineage schema fails store inspection closed
    con = sqlite3.connect(restored_dir / "measure.sqlite3")
    con.execute("DROP INDEX evidence_lineage_specimens_owner_prep")
    con.commit()
    con.close()
    with pytest.raises(StoreOperationError, match="component schema"):
        inspect_store(restored_dir)
    with pytest.raises(ValueError, match="incompatible schema"):
        storage.connect()
