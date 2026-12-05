"""Published analytical vocabulary annotations and principal-scoped term lookup (#133).

Nothing is inferred from titles, column names, or file names: every stored term
was explicitly declared by a caller or importer with its vocabulary name,
release version, and declarer identity.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr, model_validator

from .storage import now, registry_connection, registry_mutation, sha256

VOCABULARY_PROFILE = "measure-vocabularies/1"
MAX_ANNOTATIONS_PER_BATCH = 64
MAX_ANNOTATIONS_PER_RECORD = 256
MAX_LOOKUP_PAGE = 50
MAX_TERM_TEXT = 200
MAX_NOTE_TEXT = 500

RecordKind = Literal["dataset", "acquisition", "analysis", "result"]
LookupRecordKind = Literal["any", "dataset", "acquisition", "analysis", "result"]

RECORD_KINDS: tuple[str, ...] = ("dataset", "acquisition", "analysis", "result")

TargetType = Literal[
    "record",
    "sample",
    "injection",
    "channel",
    "curve",
    "axis",
    "value",
    "source",
    "stream",
    "scan",
    "array",
    "result",
    "processing",
]

ElementKind = Literal[
    "technique",
    "quantity_kind",
    "unit",
    "sample_role",
    "axis_quantity_kind",
    "axis_unit",
    "value_quantity_kind",
    "value_unit",
    "scan_property",
    "processing_step",
    "source_format",
    "instrument_family",
    "custom",
]

_WHOLE_OBJECT_TARGETS = frozenset({"record", "result", "processing"})

SUPPORTED_VOCABULARIES: Mapping[str, Mapping[str, Any]] = MappingProxyType(
    {
        "chmo": MappingProxyType(
            {
                "vocabulary": "chmo",
                "name": "Chemical Methods Ontology",
                "license": "CC BY 4.0",
                "default_version": "2024-06-01",
                "id_pattern": r"^CHMO:[0-9]{7}$",
                "owner": "core",
                "url": "https://obofoundry.org/ontology/chmo.html",
            }
        ),
        "qudt": MappingProxyType(
            {
                "vocabulary": "qudt",
                "name": "QUDT Quantities, Units, Dimensions and Data Types",
                "license": "CC BY 4.0",
                "default_version": "2.1.40",
                "id_pattern": r"^(quantitykind|unit):[A-Za-z][A-Za-z0-9._-]*$",
                "owner": "core",
                "url": "https://qudt.org/",
            }
        ),
        "ucum": MappingProxyType(
            {
                "vocabulary": "ucum",
                "name": "Unified Code for Units of Measure",
                "license": "UCUM License",
                "default_version": "2.1",
                "id_pattern": r"^[!-~]+$",
                "owner": "core",
                "url": "https://ucum.org/",
            }
        ),
        "afo": MappingProxyType(
            {
                "vocabulary": "afo",
                "name": "Allotrope Foundation Ontology",
                "license": "CC BY 4.0",
                "default_version": "2024-09",
                "id_pattern": r"^AF[EOPQRX]_[0-9]{7}$",
                "owner": "core",
                "url": "https://www.allotrope.org/ontologies",
            }
        ),
        "prov": MappingProxyType(
            {
                "vocabulary": "prov",
                "name": "W3C PROV Ontology",
                "license": "W3C Software and Document License",
                "default_version": "2013-04-30",
                "id_pattern": r"^prov:[A-Za-z][A-Za-z0-9_-]*$",
                "owner": "core",
                "url": "https://www.w3.org/TR/prov-o/",
            }
        ),
        "psi-ms": MappingProxyType(
            {
                "vocabulary": "psi-ms",
                "name": "HUPO PSI-MS Controlled Vocabulary",
                "license": "CC BY 4.0",
                "default_version": "4.1.150",
                "id_pattern": r"^MS:[0-9]{7}$",
                "owner": "pack",
                "url": "https://www.psidev.info/groups/mass-spectrometry",
            }
        ),
        "nmrcv": MappingProxyType(
            {
                "vocabulary": "nmrcv",
                "name": "nmrCV NMR Controlled Vocabulary",
                "license": "CC BY 4.0",
                "default_version": "1.1.0",
                "id_pattern": r"^NMR:[0-9]{7}$",
                "owner": "pack",
                "url": "https://nmrml.org/cv/",
            }
        ),
        "local": MappingProxyType(
            {
                "vocabulary": "local",
                "name": "Explicit local term namespace",
                "license": "Local declaration",
                "default_version": "local",
                "id_pattern": r"^local:[a-z0-9][a-z0-9._-]*$",
                "owner": "core",
                "url": None,
            }
        ),
    }
)

_COMPILED_PATTERNS: Mapping[str, re.Pattern[str]] = MappingProxyType(
    {key: re.compile(spec["id_pattern"]) for key, spec in SUPPORTED_VOCABULARIES.items()}
)


def _balanced_delims(text: str, open_ch: str, close_ch: str) -> bool:
    depth = 0
    for ch in text:
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _nonblank(value: str, field: str) -> str:
    if not value.strip() or "\x00" in value:
        raise ValueError(f"{field} must be non-blank UTF-8 text without NUL bytes")
    return value


def validate_vocabulary_term(vocabulary: str, term_id: str) -> Mapping[str, Any]:
    """Validate vocabulary membership and identifier syntax; return registry entry."""
    spec = SUPPORTED_VOCABULARIES.get(vocabulary)
    if spec is None:
        known = ", ".join(SUPPORTED_VOCABULARIES)
        raise ValueError(f"Unrecognized vocabulary '{vocabulary}'; supported vocabularies: {known}")
    if not _COMPILED_PATTERNS[vocabulary].match(term_id):
        raise ValueError(
            f"Malformed identifier '{term_id}' for vocabulary '{vocabulary}' "
            f"(expected pattern {spec['id_pattern']})"
        )
    if vocabulary == "ucum":
        if (
            any(ch.isspace() for ch in term_id)
            or not _balanced_delims(term_id, "{", "}")
            or not _balanced_delims(term_id, "[", "]")
        ):
            raise ValueError(
                f"Malformed UCUM code '{term_id}': must have no whitespace and balanced braces/brackets"
            )
    return spec


class VocabularyAnnotationSpec(BaseModel):
    """One explicitly declared vocabulary annotation on a stored record."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    target_type: TargetType = "record"
    target_id: StrictStr | None = Field(default=None, min_length=1, max_length=MAX_TERM_TEXT)
    element: ElementKind
    vocabulary: StrictStr = Field(min_length=1, max_length=64)
    term_id: StrictStr = Field(min_length=1, max_length=MAX_TERM_TEXT)
    vocabulary_version: StrictStr | None = Field(default=None, min_length=1, max_length=64)
    label: StrictStr | None = Field(default=None, min_length=1, max_length=MAX_TERM_TEXT)
    declared_by: StrictStr = Field(default="caller", min_length=1, max_length=MAX_TERM_TEXT)
    note: StrictStr | None = Field(default=None, min_length=1, max_length=MAX_NOTE_TEXT)

    @model_validator(mode="after")
    def validate_annotation(self) -> VocabularyAnnotationSpec:
        _nonblank(self.vocabulary, "vocabulary")
        _nonblank(self.term_id, "term_id")
        _nonblank(self.declared_by, "declared_by")
        if self.target_id is not None:
            _nonblank(self.target_id, "target_id")
        if self.target_type not in _WHOLE_OBJECT_TARGETS and self.target_id is None:
            raise ValueError(f"target_id is required when target_type is '{self.target_type}'")
        spec = validate_vocabulary_term(self.vocabulary, self.term_id)
        if self.vocabulary_version is None:
            self.vocabulary_version = str(spec["default_version"])
        else:
            _nonblank(self.vocabulary_version, "vocabulary_version")
        if self.label is not None:
            _nonblank(self.label, "label")
        if self.note is not None:
            _nonblank(self.note, "note")
        return self


def catalog_id(record_kind: str, record_id: str) -> str:
    """Return the stable catalog identifier form for a stored record."""
    if record_kind not in RECORD_KINDS:
        raise ValueError(f"Unsupported record_kind '{record_kind}'")
    return f"measure-service:{record_kind}:{record_id}"


def normalize_annotations(
    annotations: Sequence[VocabularyAnnotationSpec],
) -> list[dict[str, Any]]:
    """Validate uniqueness and return canonical annotation dicts."""
    if len(annotations) > MAX_ANNOTATIONS_PER_BATCH:
        raise ValueError(f"At most {MAX_ANNOTATIONS_PER_BATCH} annotations may be supplied at once")
    seen: set[tuple[str, str | None, str, str, str]] = set()
    rows: list[dict[str, Any]] = []
    for item in annotations:
        key = (
            item.target_type,
            item.target_id,
            item.element,
            item.vocabulary,
            item.term_id,
        )
        if key in seen:
            raise ValueError(
                f"Duplicate annotation for {item.target_type}/{item.element}: "
                f"{item.vocabulary} {item.term_id}"
            )
        seen.add(key)
        rows.append(item.model_dump(mode="json"))
    return rows


def vocabulary_capabilities() -> dict[str, Any]:
    """Return the deployment's recognized vocabularies and lookup contract."""
    return {
        "profile": VOCABULARY_PROFILE,
        "matching_mode": "exact",
        "inferred_terms": False,
        "linked_data_export": False,
        "record_kinds": list(RECORD_KINDS),
        "catalog_id_format": "measure-service:<record_kind>:<record_id>",
        "catalog_id_stability": (
            "Stable within a store and across exact SQLite backup/restore; "
            "portable snapshot import into a new store assigns new local IDs."
        ),
        "max_annotations_per_batch": MAX_ANNOTATIONS_PER_BATCH,
        "max_annotations_per_record": MAX_ANNOTATIONS_PER_RECORD,
        "max_lookup_page": MAX_LOOKUP_PAGE,
        "vocabularies": [
            {
                "vocabulary": spec["vocabulary"],
                "name": spec["name"],
                "license": spec["license"],
                "default_version": spec["default_version"],
                "owner": spec["owner"],
            }
            for spec in SUPPORTED_VOCABULARIES.values()
        ],
    }


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _verify_record_owner(
    con: sqlite3.Connection, owner: str, record_kind: str, record_id: str
) -> None:
    table = {
        "dataset": "datasets",
        "acquisition": "acquisitions",
        "analysis": "analyses",
        "result": "experiment_results",
    }.get(record_kind)
    if table is None:
        raise ValueError(f"Unsupported record_kind '{record_kind}'")
    if not _table_exists(con, table):
        raise ValueError(f"{record_kind.capitalize()} was not found or is not accessible")
    row = con.execute(
        f"SELECT 1 FROM {table} WHERE id=? AND owner=?", (record_id, owner)
    ).fetchone()
    if row is None:
        raise ValueError(f"{record_kind.capitalize()} was not found or is not accessible")


def _row_to_annotation(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "target_type": row["target_type"],
        "target_id": row["target_id"],
        "element": row["element"],
        "vocabulary": row["vocabulary"],
        "term_id": row["term_id"],
        "vocabulary_version": row["vocabulary_version"],
        "label": row["label"],
        "declared_by": row["declared_by"],
        "note": row["note"],
    }


def read_annotations_for_connection(
    con: sqlite3.Connection, owner: str, record_kind: str, record_id: str
) -> tuple[int, list[dict[str, Any]]]:
    """Read current annotation revision and all declared terms for one owned record."""
    if not _table_exists(con, "record_annotations"):
        return 0, []
    rev_row = con.execute(
        """SELECT COALESCE(MAX(revision), 0) AS rev
           FROM record_annotation_revisions
           WHERE owner=? AND record_kind=? AND record_id=?""",
        (owner, record_kind, record_id),
    ).fetchone()
    latest_rev = int(rev_row["rev"]) if rev_row is not None else 0
    if latest_rev == 0:
        return 0, []
    rows = con.execute(
        """SELECT target_type, target_id, element, vocabulary, term_id,
                  vocabulary_version, label, declared_by, note
           FROM record_annotations
           WHERE owner=? AND record_kind=? AND record_id=?
           ORDER BY revision ASC, ordinal ASC""",
        (owner, record_kind, record_id),
    ).fetchall()
    return latest_rev, [_row_to_annotation(row) for row in rows]


def insert_initial_annotations(
    con: sqlite3.Connection,
    owner: str,
    record_kind: str,
    record_id: str,
    annotations: Sequence[VocabularyAnnotationSpec],
    created_at: str,
) -> tuple[int, list[dict[str, Any]]]:
    """Insert revision 1 annotations inside the record's registration transaction."""
    normalized = normalize_annotations(annotations)
    if not normalized:
        return 0, []
    digest = sha256(normalized)
    declarers = sorted({row["declared_by"] for row in normalized})
    con.execute(
        "INSERT INTO record_annotation_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            owner,
            record_kind,
            record_id,
            1,
            digest,
            declarers[0],
            "initial_registration",
            created_at,
        ),
    )
    con.executemany(
        """INSERT INTO record_annotations VALUES
           (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                owner,
                record_kind,
                record_id,
                1,
                ordinal,
                row["target_type"],
                row["target_id"],
                row["element"],
                row["vocabulary"],
                row["term_id"],
                row["vocabulary_version"],
                row["label"],
                row["declared_by"],
                row["note"],
                created_at,
            )
            for ordinal, row in enumerate(normalized, start=1)
        ],
    )
    return 1, normalized


def annotate_record(
    owner: str,
    record_kind: RecordKind,
    record_id: str,
    annotations: Sequence[VocabularyAnnotationSpec],
    idempotency_key: str,
    reason: str = "caller_annotation",
) -> dict[str, Any]:
    """Append a new immutable annotation revision to an owned stored record."""
    normalized = normalize_annotations(annotations)
    if not normalized:
        raise ValueError("At least one vocabulary annotation is required")
    _nonblank(reason, "reason")
    if len(reason) > MAX_NOTE_TEXT:
        raise ValueError(f"reason must be at most {MAX_NOTE_TEXT} characters")

    request = {
        "op": "annotate_record",
        "record_kind": record_kind,
        "record_id": record_id,
        "annotations": normalized,
        "reason": reason,
    }

    def action(con: sqlite3.Connection) -> dict[str, Any]:
        _verify_record_owner(con, owner, record_kind, record_id)
        latest_rev, existing = read_annotations_for_connection(con, owner, record_kind, record_id)
        if len(existing) + len(normalized) > MAX_ANNOTATIONS_PER_RECORD:
            raise ValueError(
                f"Record would exceed the limit of {MAX_ANNOTATIONS_PER_RECORD} annotations"
            )
        existing_keys = {
            (
                row["target_type"],
                row["target_id"],
                row["element"],
                row["vocabulary"],
                row["term_id"],
            )
            for row in existing
        }
        for row in normalized:
            key = (
                row["target_type"],
                row["target_id"],
                row["element"],
                row["vocabulary"],
                row["term_id"],
            )
            if key in existing_keys:
                raise ValueError(
                    f"Annotation already exists on this record for {row['target_type']}/"
                    f"{row['element']}: {row['vocabulary']} {row['term_id']}"
                )
        next_rev = latest_rev + 1
        created_at = now()
        digest = sha256(normalized)
        declarers = sorted({row["declared_by"] for row in normalized})
        con.execute(
            "INSERT INTO record_annotation_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                owner,
                record_kind,
                record_id,
                next_rev,
                digest,
                declarers[0],
                reason,
                created_at,
            ),
        )
        con.executemany(
            """INSERT INTO record_annotations VALUES
               (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    owner,
                    record_kind,
                    record_id,
                    next_rev,
                    ordinal,
                    row["target_type"],
                    row["target_id"],
                    row["element"],
                    row["vocabulary"],
                    row["term_id"],
                    row["vocabulary_version"],
                    row["label"],
                    row["declared_by"],
                    row["note"],
                    created_at,
                )
                for ordinal, row in enumerate(normalized, start=1)
            ],
        )
        all_annotations = [*existing, *normalized]
        return {
            "catalog_id": catalog_id(record_kind, record_id),
            "record_kind": record_kind,
            "record_id": record_id,
            "annotation_revision": next_rev,
            "added_count": len(normalized),
            "total_annotations": len(all_annotations),
            "annotations": all_annotations,
            "created_at": created_at,
        }

    return registry_mutation(owner, idempotency_key, request, action)


def get_record_annotations(owner: str, record_kind: RecordKind, record_id: str) -> dict[str, Any]:
    """Read declared vocabulary annotations and revision history for an owned record."""
    with registry_connection() as con:
        _verify_record_owner(con, owner, record_kind, record_id)
        latest_rev, annotations = read_annotations_for_connection(
            con, owner, record_kind, record_id
        )
        revisions: list[dict[str, Any]] = []
        if _table_exists(con, "record_annotation_revisions") and latest_rev > 0:
            rev_rows = con.execute(
                """SELECT revision, digest, declared_by, reason, created_at
                   FROM record_annotation_revisions
                   WHERE owner=? AND record_kind=? AND record_id=?
                   ORDER BY revision ASC""",
                (owner, record_kind, record_id),
            ).fetchall()
            revisions = [
                {
                    "revision": int(r["revision"]),
                    "digest": r["digest"],
                    "declared_by": r["declared_by"],
                    "reason": r["reason"],
                    "created_at": r["created_at"],
                }
                for r in rev_rows
            ]
    return {
        "catalog_id": catalog_id(record_kind, record_id),
        "record_kind": record_kind,
        "record_id": record_id,
        "annotation_revision": latest_rev,
        "annotations": annotations,
        "revisions": revisions,
    }


def lookup_by_term(
    owner: str,
    vocabulary: str,
    term_id: str,
    *,
    record_kind: LookupRecordKind = "any",
    element: ElementKind | None = None,
    vocabulary_version: str | None = None,
    offset: int = 0,
    limit: int = 20,
) -> dict[str, Any]:
    """Exact-match, bounded, paged, caller-scoped lookup by declared vocabulary term.

    Returns the exact same empty result shape for an unknown term and for a
    term with no visible matches for this caller so cross-principal record
    existence or counts are never disclosed.
    """
    _nonblank(vocabulary, "vocabulary")
    _nonblank(term_id, "term_id")
    if record_kind != "any" and record_kind not in RECORD_KINDS:
        raise ValueError(f"Unsupported record_kind '{record_kind}'")
    if vocabulary_version is not None:
        _nonblank(vocabulary_version, "vocabulary_version")
    if offset < 0:
        raise ValueError("offset must be non-negative")
    if not 1 <= limit <= MAX_LOOKUP_PAGE:
        raise ValueError(f"limit must be between 1 and {MAX_LOOKUP_PAGE}")

    empty_response = {
        "profile": VOCABULARY_PROFILE,
        "matching_mode": "exact",
        "scope": "caller_owned_records",
        "vocabulary": vocabulary,
        "term_id": term_id,
        "record_kind": record_kind,
        "element": element,
        "vocabulary_version": vocabulary_version,
        "offset": offset,
        "limit": limit,
        "returned_count": 0,
        "has_more": False,
        "next_offset": None,
        "matches": [],
    }

    try:
        with registry_connection() as con:
            if not _table_exists(con, "record_annotations"):
                return empty_response

            clauses = ["owner=?", "vocabulary=?", "term_id=?"]
            params: list[Any] = [owner, vocabulary, term_id]
            if record_kind != "any":
                clauses.append("record_kind=?")
                params.append(record_kind)
            if element is not None:
                clauses.append("element=?")
                params.append(element)
            if vocabulary_version is not None:
                clauses.append("vocabulary_version=?")
                params.append(vocabulary_version)

            where_sql = " AND ".join(clauses)
            # Fetch limit + 1 distinct (record_kind, record_id) pairs deterministically
            # without exposing any global or cross-principal totals.
            pair_rows = con.execute(
                f"""SELECT record_kind, record_id, MIN(created_at) AS first_declared_at
                    FROM record_annotations
                    WHERE {where_sql}
                    GROUP BY record_kind, record_id
                    ORDER BY first_declared_at ASC, record_kind ASC, record_id ASC
                    LIMIT ? OFFSET ?""",
                [*params, limit + 1, offset],
            ).fetchall()

            has_more = len(pair_rows) > limit
            page_pairs = pair_rows[:limit]

            matches: list[dict[str, Any]] = []
            for pair in page_pairs:
                rkind = pair["record_kind"]
                rid = pair["record_id"]
                matched_rows = con.execute(
                    f"""SELECT target_type, target_id, element, vocabulary, term_id,
                               vocabulary_version, label, declared_by, note, revision
                        FROM record_annotations
                        WHERE {where_sql} AND record_kind=? AND record_id=?
                        ORDER BY revision ASC, ordinal ASC""",
                    [*params, rkind, rid],
                ).fetchall()
                matches.append(
                    {
                        "catalog_id": catalog_id(rkind, rid),
                        "record_kind": rkind,
                        "record_id": rid,
                        "matched_annotations": [
                            {
                                **_row_to_annotation(row),
                                "revision": int(row["revision"]),
                            }
                            for row in matched_rows
                        ],
                    }
                )
    except ValueError as error:
        if "Store is not initialized" in str(error):
            return empty_response
        raise

    return {
        "profile": VOCABULARY_PROFILE,
        "matching_mode": "exact",
        "scope": "caller_owned_records",
        "vocabulary": vocabulary,
        "term_id": term_id,
        "record_kind": record_kind,
        "element": element,
        "vocabulary_version": vocabulary_version,
        "offset": offset,
        "limit": limit,
        "returned_count": len(matches),
        "has_more": has_more,
        "next_offset": offset + limit if has_more else None,
        "matches": matches,
    }
