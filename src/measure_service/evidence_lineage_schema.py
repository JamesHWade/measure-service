"""Optional SQLite schema for specimens and immutable measurement evidence snapshots.

The component is additive and fail-closed. Ordinary reads do not create it,
and a database which contains a partial or physically altered evidence-lineage
namespace is rejected before unrelated base-schema DDL can run.
"""

from __future__ import annotations

import sqlite3
from functools import lru_cache

from .batch_schema import (
    _foreign_key_signature,
    _index_signature,
    _master_objects,
    _normalized_sql,
    _quoted_identifier,
    _sqlite_name,
    _table_xinfo,
)

SCHEMA_NAME = "measure-evidence-lineage"
SCHEMA_VERSION = 1

_NAMESPACE_PREFIX = "evidence_lineage"
_TABLES = (
    "evidence_lineage_schema",
    "evidence_lineage_specimens",
    "evidence_lineage_snapshots",
    "evidence_lineage_snapshot_members",
)
_INDEXES = (
    "evidence_lineage_specimens_owner_order",
    "evidence_lineage_specimens_owner_prep",
    "evidence_lineage_snapshots_owner_order",
)

_DDL = (
    """CREATE TABLE evidence_lineage_schema (
      name TEXT PRIMARY KEY,
      version INTEGER NOT NULL
    )""",
    """CREATE TABLE evidence_lineage_specimens (
      id TEXT PRIMARY KEY,
      owner TEXT NOT NULL,
      specimen_code TEXT NOT NULL,
      preparation_id TEXT NOT NULL,
      aliquot_code TEXT,
      parent_specimen_id TEXT,
      payload TEXT NOT NULL,
      digest TEXT NOT NULL,
      created_at TEXT NOT NULL,
      FOREIGN KEY(parent_specimen_id) REFERENCES evidence_lineage_specimens(id)
    )""",
    """CREATE TABLE evidence_lineage_snapshots (
      id TEXT PRIMARY KEY,
      owner TEXT NOT NULL,
      title TEXT NOT NULL,
      payload TEXT NOT NULL,
      digest TEXT NOT NULL,
      created_at TEXT NOT NULL
    )""",
    """CREATE TABLE evidence_lineage_snapshot_members (
      snapshot_id TEXT NOT NULL,
      owner TEXT NOT NULL,
      ordinal INTEGER NOT NULL,
      result_id TEXT NOT NULL,
      root_result_id TEXT NOT NULL,
      logical_measurement_id TEXT NOT NULL,
      attempt_id TEXT NOT NULL,
      attempt_revision INTEGER NOT NULL,
      experiment_id TEXT NOT NULL,
      specimen_id TEXT,
      payload TEXT NOT NULL,
      member_digest TEXT NOT NULL,
      PRIMARY KEY(snapshot_id, ordinal),
      UNIQUE(snapshot_id, result_id),
      UNIQUE(snapshot_id, root_result_id),
      FOREIGN KEY(snapshot_id) REFERENCES evidence_lineage_snapshots(id),
      FOREIGN KEY(result_id) REFERENCES experiment_results(id),
      FOREIGN KEY(root_result_id) REFERENCES experiment_results(id),
      FOREIGN KEY(attempt_id, attempt_revision)
        REFERENCES attempt_revisions(attempt_id, revision),
      FOREIGN KEY(experiment_id) REFERENCES experiments(id),
      FOREIGN KEY(specimen_id) REFERENCES evidence_lineage_specimens(id)
    )""",
    """CREATE INDEX evidence_lineage_specimens_owner_order
      ON evidence_lineage_specimens(owner, created_at, id)""",
    """CREATE INDEX evidence_lineage_specimens_owner_prep
      ON evidence_lineage_specimens(owner, preparation_id, specimen_code, id)""",
    """CREATE INDEX evidence_lineage_snapshots_owner_order
      ON evidence_lineage_snapshots(owner, created_at, id)""",
)


def _component_object(name: str | None) -> bool:
    normalized = _sqlite_name(name)
    return normalized == _NAMESPACE_PREFIX or normalized.startswith(f"{_NAMESPACE_PREFIX}_")


def _create_component_schema(con: sqlite3.Connection) -> None:
    """Create the component with individual statements in the current transaction."""
    con.execute(_DDL[0])
    con.execute(
        "INSERT INTO evidence_lineage_schema(name, version) VALUES (?, ?)",
        (SCHEMA_NAME, SCHEMA_VERSION),
    )
    for statement in _DDL[1:]:
        con.execute(statement)


@lru_cache(maxsize=1)
def _expected_signature() -> dict[str, object]:
    """Build the exact physical signature from the deployed component DDL."""
    reference = sqlite3.connect(":memory:")
    try:
        reference.execute("PRAGMA foreign_keys=ON")
        reference.execute("CREATE TABLE experiments (id TEXT PRIMARY KEY)")
        reference.execute(
            "CREATE TABLE attempt_revisions ("
            "attempt_id TEXT NOT NULL, revision INTEGER NOT NULL, "
            "PRIMARY KEY(attempt_id, revision))"
        )
        reference.execute("CREATE TABLE experiment_results (id TEXT PRIMARY KEY)")
        _create_component_schema(reference)
        objects = _master_objects(reference)
        tables = {
            table: (
                _table_xinfo(reference, objects[("table", _sqlite_name(table))][0]),
                _normalized_sql(objects[("table", _sqlite_name(table))][2]),
                _index_signature(reference, objects[("table", _sqlite_name(table))][0]),
                _foreign_key_signature(reference, objects[("table", _sqlite_name(table))][0]),
            )
            for table in _TABLES
        }
        indexes = {
            name: _normalized_sql(objects[("index", _sqlite_name(name))][2]) for name in _INDEXES
        }
        return {
            "tables": tables,
            "indexes": indexes,
            "table_names": frozenset(_sqlite_name(table) for table in _TABLES),
            "index_names": frozenset(_sqlite_name(index) for index in _INDEXES),
        }
    finally:
        reference.close()


def _incompatible(detail: str) -> ValueError:
    return ValueError(f"{SCHEMA_NAME} has an incompatible schema ({detail})")


def validate_evidence_lineage_schema(con: sqlite3.Connection) -> bool:
    """Validate the optional component without creating or mutating anything."""
    if not isinstance(con, sqlite3.Connection):
        raise TypeError("validate_evidence_lineage_schema requires a sqlite3.Connection")

    expected = _expected_signature()
    objects = _master_objects(con)
    expected_tables = expected["table_names"]
    expected_indexes = expected["index_names"]
    reserved = {*expected_tables, *expected_indexes}

    if any(
        kind == "trigger" and table_name is not None and _sqlite_name(table_name) in expected_tables
        for (kind, _name), (_physical, table_name, _sql) in objects.items()
    ):
        raise _incompatible("unexpected trigger")

    for (kind, name), _object in objects.items():
        if name in reserved:
            expected_kind = "table" if name in expected_tables else "index"
            if kind != expected_kind:
                raise ValueError("A reserved evidence-lineage name is occupied by another object")

    marker_name = _sqlite_name("evidence_lineage_schema")
    table_names = {name for kind, name in objects if kind == "table"}
    namespace_present = any(_component_object(name) for _kind, name in objects)
    if marker_name not in table_names:
        if namespace_present:
            raise ValueError("Unmarked evidence-lineage tables cannot be interpreted")
        return False

    unexpected = {
        name for (_kind, name) in objects if _component_object(name) and name not in reserved
    }
    if unexpected:
        raise ValueError(f"Unsupported evidence-lineage schema objects: {sorted(unexpected)}")

    marker_physical = objects[("table", marker_name)][0]
    expected_marker = expected["tables"]["evidence_lineage_schema"]
    actual_marker = (
        _table_xinfo(con, marker_physical),
        _normalized_sql(objects[("table", marker_name)][2]),
        _index_signature(con, marker_physical),
        _foreign_key_signature(con, marker_physical),
    )
    if actual_marker != expected_marker:
        raise _incompatible("metadata table")
    rows = con.execute(
        f"SELECT name, version FROM {_quoted_identifier(marker_physical)}"
    ).fetchall()
    if [tuple(row) for row in rows] != [(SCHEMA_NAME, SCHEMA_VERSION)]:
        raise ValueError(f"Unsupported {SCHEMA_NAME} schema version or metadata rows")

    for table in _TABLES:
        normalized = _sqlite_name(table)
        if normalized not in table_names:
            raise ValueError(f"Stored evidence-lineage schema is missing table {table}")
        physical = objects[("table", normalized)][0]
        actual = (
            _table_xinfo(con, physical),
            _normalized_sql(objects[("table", normalized)][2]),
            _index_signature(con, physical),
            _foreign_key_signature(con, physical),
        )
        if actual != expected["tables"][table]:
            raise _incompatible(table)

    actual_indexes = {
        name: _normalized_sql(sql)
        for (kind, name), (_physical, table_name, sql) in objects.items()
        if kind == "index"
        and not name.startswith("sqlite_")
        and table_name is not None
        and _sqlite_name(table_name) in expected_tables
    }
    if actual_indexes != expected["indexes"]:
        raise _incompatible("index definitions")
    return True


def ensure_evidence_lineage_schema(con: sqlite3.Connection) -> None:
    """Create or validate the component in the caller's current transaction."""
    if not isinstance(con, sqlite3.Connection):
        raise TypeError("ensure_evidence_lineage_schema requires a sqlite3.Connection")
    if validate_evidence_lineage_schema(con):
        return
    _create_component_schema(con)
    if not validate_evidence_lineage_schema(con):
        raise RuntimeError("Evidence-lineage schema initialization did not complete")


__all__ = [
    "SCHEMA_NAME",
    "SCHEMA_VERSION",
    "ensure_evidence_lineage_schema",
    "validate_evidence_lineage_schema",
]
