"""Stored batch quantitation results, kept as revisions.

A batch has one line of revisions per analyte. A correction names the current
revision it replaces and says why. Earlier revisions stay readable and are never
changed. The service calculates every stored result itself from the batch's
frozen inputs, so a caller cannot store numbers of its own.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Callable, Sequence
from typing import Any

from .batch_quantitation import BatchQuantitationMethod, quantify_batch
from .batches import _batch_row, _identifier, _key, _owner
from .import_origins import get_quantitation_origin
from .storage import canonical, now, registry_connection, registry_mutation, sha256

PROFILE = "measure-stored-batch-quantitation/1"
TABLE = "batch_quantitations"
MAX_REVISIONS = 64
MAX_REASON = 2_000
MAX_RESULT_BYTES = 1_000_000
MAX_PAGE = 50
_CURRENT = f"NOT EXISTS(SELECT 1 FROM {TABLE} next WHERE next.supersedes_id=q.id)"


def _available(con: sqlite3.Connection) -> bool:
    # A read does not migrate, so a store from an older version has no table yet.
    return (
        con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)
        ).fetchone()
        is not None
    )


def _row(con: sqlite3.Connection, owner: str, quantitation_id: str) -> sqlite3.Row:
    row = (
        con.execute(
            f"SELECT * FROM {TABLE} WHERE id=? AND owner=?", (quantitation_id, owner)
        ).fetchone()
        if _available(con)
        else None
    )
    if row is None:
        raise ValueError("Stored quantitation was not found")
    return row


def _next_revision(
    con: sqlite3.Connection, owner: str, batch_id: str, analyte: str, supersedes: str | None
) -> int:
    """Return the number of the next revision, or refuse a conflicting one."""
    _batch_row(con, owner, batch_id)
    if not _available(con):
        if supersedes is not None:
            raise ValueError("Stored quantitation was not found")
        return 1
    stored = con.execute(
        f"SELECT COUNT(*) FROM {TABLE} WHERE owner=? AND batch_id=?", (owner, batch_id)
    ).fetchone()[0]
    if stored >= MAX_REVISIONS:
        raise ValueError(f"A batch can store at most {MAX_REVISIONS} quantitation revisions")
    current = con.execute(
        f"SELECT id, revision FROM {TABLE} q WHERE owner=? AND batch_id=? AND analyte=? AND {_CURRENT}",
        (owner, batch_id, analyte),
    ).fetchone()
    if supersedes is None:
        if current is not None:
            raise ValueError(
                f"This batch already has a stored result for {analyte!r}. To replace it, give "
                f"supersedes_quantitation_id {current['id']!r} and a reason"
            )
        return 1
    previous = _row(con, owner, supersedes)
    if previous["batch_id"] != batch_id or previous["analyte"] != analyte:
        raise ValueError("A revision must keep the batch and analyte of the result it replaces")
    if current is None or current["id"] != previous["id"]:
        raise ValueError("That result was already replaced; read the current revision first")
    return previous["revision"] + 1


def _record(con: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    if len(row["result"].encode("utf-8")) > MAX_RESULT_BYTES:
        raise ValueError("Stored quantitation exceeds its byte limit")
    result = json.loads(row["result"])
    # An imported result keeps the batch ID it was calculated from.
    origin = get_quantitation_origin(con, row["owner"], row["batch_id"], row["id"])
    body = {name: value for name, value in result.items() if name != "result_sha256"}
    if (
        sha256(body) != row["result_sha256"]
        or result["result_sha256"] != row["result_sha256"]
        or (origin is None and result["batch_id"] != row["batch_id"])
        or result["method"]["analyte"] != row["analyte"]
    ):
        raise ValueError("Stored quantitation does not match its digest")
    successor = con.execute(
        f"SELECT id FROM {TABLE} WHERE supersedes_id=? AND owner=?", (row["id"], row["owner"])
    ).fetchone()
    return {
        "profile": PROFILE,
        "quantitation_id": row["id"],
        "batch_id": row["batch_id"],
        "analyte": row["analyte"],
        "revision": row["revision"],
        "supersedes_quantitation_id": row["supersedes_id"],
        "superseded_by_quantitation_id": None if successor is None else successor["id"],
        "reason": row["reason"],
        "created_at": row["created_at"],
        "import_origin": origin,
        "result": result,
    }


def _insert(con: sqlite3.Connection, owner: str, batch_id: str, record: dict[str, Any]) -> None:
    result = record["result"]
    con.execute(
        f"INSERT INTO {TABLE} VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            record["quantitation_id"],
            owner,
            batch_id,
            result["method"]["analyte"],
            record["revision"],
            record["supersedes_quantitation_id"],
            record["reason"],
            canonical(result),
            result["result_sha256"],
            record["created_at"],
        ),
    )


def _replayed(owner: str, key: str, request: dict[str, Any]) -> str | None:
    """Return the ID an earlier identical request stored, without starting R."""
    with registry_connection() as con:
        receipt = con.execute(
            "SELECT digest, response FROM registry_receipts WHERE owner=? AND request_key=?",
            (owner, key),
        ).fetchone()
    if receipt is None:
        return None
    if receipt["digest"] != sha256(request):
        raise ValueError("Idempotency key was already used for a different registry request")
    return json.loads(receipt["response"])["quantitation_id"]


def save_quantitation(
    owner: str,
    batch_id: str,
    method: BatchQuantitationMethod,
    key: str,
    supersedes_quantitation_id: str | None = None,
    reason: str | None = None,
    *,
    worker: Callable[[dict], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Quantify a batch and store the result as the analyte's next revision."""
    owner, batch_id, key = _owner(owner), _identifier(batch_id, "batch_id"), _key(key)
    if supersedes_quantitation_id is None:
        if reason is not None:
            raise ValueError("A reason applies only to a result that replaces another")
    else:
        _identifier(supersedes_quantitation_id, "supersedes_quantitation_id")
        if reason is None or not reason.strip() or len(reason) > MAX_REASON:
            raise ValueError(f"Say why the result is replaced, in 1 to {MAX_REASON} characters")
    request = {
        "operation": "save_batch_quantitation",
        "batch_id": batch_id,
        "method": method.model_dump(mode="json"),
        "supersedes_quantitation_id": supersedes_quantitation_id,
        "reason": reason,
    }
    if (stored := _replayed(owner, key, request)) is not None:
        return get_quantitation(owner, stored)
    lineage = (owner, batch_id, method.analyte, supersedes_quantitation_id)
    # Refuse a conflict before R runs. The write below checks again.
    with registry_connection() as con:
        _next_revision(con, *lineage)
    result = quantify_batch(owner, batch_id, method, retained=True, worker=worker)
    if len(canonical(result).encode("utf-8")) > MAX_RESULT_BYTES:
        raise ValueError("The quantitation result is too large to store")

    def write(con: sqlite3.Connection) -> dict[str, Any]:
        revision = _next_revision(con, *lineage)
        quantitation_id = str(uuid.uuid4())
        record = {
            "quantitation_id": quantitation_id,
            "revision": revision,
            "supersedes_quantitation_id": supersedes_quantitation_id,
            "reason": reason,
            "created_at": now(),
            "result": result,
        }
        _insert(con, owner, batch_id, record)
        return {"quantitation_id": quantitation_id}

    return get_quantitation(owner, registry_mutation(owner, key, request, write)["quantitation_id"])


def get_quantitation(owner: str, quantitation_id: str) -> dict[str, Any]:
    """Read one stored revision after rechecking its digest."""
    owner = _owner(owner)
    quantitation_id = _identifier(quantitation_id, "quantitation_id")
    with registry_connection() as con:
        return _record(con, _row(con, owner, quantitation_id))


def list_quantitations(
    owner: str, batch_id: str, include_superseded: bool = False, offset: int = 0, limit: int = 20
) -> dict[str, Any]:
    """List a batch's stored results by analyte and revision, without their rows."""
    owner, batch_id = _owner(owner), _identifier(batch_id, "batch_id")
    if offset < 0 or not 1 <= limit <= MAX_PAGE:
        raise ValueError(f"Use a nonnegative offset and a limit from 1 to {MAX_PAGE}")
    where = f"FROM {TABLE} q WHERE owner=? AND batch_id=?"
    if not include_superseded:
        where += f" AND {_CURRENT}"
    with registry_connection() as con:
        _batch_row(con, owner, batch_id)
        count, rows = 0, []
        if _available(con):
            count = con.execute(f"SELECT COUNT(*) {where}", (owner, batch_id)).fetchone()[0]
            rows = con.execute(
                f"SELECT * {where} ORDER BY analyte, revision LIMIT ? OFFSET ?",
                (owner, batch_id, limit, offset),
            ).fetchall()
        items = []
        for row in rows:
            record = _record(con, row)
            result = record.pop("result")
            items.append(
                record
                | {
                    "calibration_revision": result["method"]["calibration_revision"],
                    "outcome_counts": result["outcome_counts"],
                    "result_sha256": result["result_sha256"],
                }
            )
    return {
        "batch_id": batch_id,
        "items": items,
        "count": count,
        "offset": offset,
        "next_offset": offset + limit if offset + limit < count else None,
    }


def capture_quantitations(
    con: sqlite3.Connection, owner: str, batch_id: str
) -> list[dict[str, Any]]:
    """Read every revision of a batch for its archive, in the caller's transaction."""
    if not _available(con):
        return []
    scope = f"FROM {TABLE} WHERE owner=? AND batch_id=?"
    count, largest = con.execute(
        f"SELECT COUNT(*), MAX(length(CAST(result AS BLOB))) {scope}", (owner, batch_id)
    ).fetchone()
    if count > MAX_REVISIONS or (largest or 0) > MAX_RESULT_BYTES:
        raise ValueError("Stored quantitations exceed the portable snapshot limits")
    rows = con.execute(f"SELECT * {scope} ORDER BY analyte, revision", (owner, batch_id)).fetchall()
    return [_record(con, row) for row in rows]


def import_quantitations(
    con: sqlite3.Connection,
    owner: str,
    batch_id: str,
    entries: Sequence[dict[str, Any]],
    local_ids: dict[str, str],
) -> None:
    """Store archived revisions unchanged under new IDs, in the caller's transaction."""
    # A revision refers to the one it replaces, so that one must go in first.
    for entry in sorted(entries, key=lambda x: x["revision"]):
        replaced = entry["supersedes_quantitation_id"]
        local = {
            "quantitation_id": local_ids[entry["quantitation_id"]],
            "supersedes_quantitation_id": None if replaced is None else local_ids[replaced],
        }
        _insert(con, owner, batch_id, entry | local)
