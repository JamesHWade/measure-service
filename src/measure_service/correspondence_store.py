"""Owner-scoped assignment revisions for caller-supplied peaks in a frozen batch."""

from __future__ import annotations

import uuid
from typing import Any

from . import batches, correspondence, import_origins
from .correspondence import CorrespondenceSpec
from .storage import canonical, now, registry_connection, registry_mutation, sha256

PROFILE = "measure-stored-batch-correspondence/1"
MAX_REVISIONS = 16
MAX_BYTES = 1_000_000
MAX_REASON = 2_000


def binding(batch: dict, runs: set[str]) -> dict:
    """Resolve each run to exactly one injection, never by array position or peak order."""
    selected = []
    for item in batch["manifest"]["inputs"]:
        trace = item["trace"]
        if trace["injection_id"] in runs:
            selected.append(
                {
                    "run_id": trace["injection_id"],
                    "ordinal": item["ordinal"],
                    "dataset_id": item["dataset_id"],
                    "dataset_sha256": item["dataset_sha256"],
                    "source_sha256": item["source_sha256"],
                    "trace_id": item["trace_id"],
                    "sample_id": trace["sample_id"],
                    "channel": trace["channel"],
                    "axis_unit": trace["axis_unit"],
                    "signal_unit": trace["signal_unit"],
                    "role": item["role"],
                }
            )
    if len(runs) < 2 or len(selected) != len(runs) or {s["run_id"] for s in selected} != runs:
        raise ValueError("Use at least two run IDs, each naming exactly one batch injection")
    if len({s["axis_unit"] for s in selected}) != 1:
        raise ValueError("Correspondence runs must use the same axis unit")
    return {
        "batch_id": batch["batch_id"],
        "manifest_sha256": batch["manifest_sha256"],
        "method": batch["method"],
        "runs": selected,
    }


def revision_digest(record: dict) -> str:
    """Bind both content digests to the local IDs, history and frozen batch, even in references."""
    return sha256(
        {k: v for k, v in record.items() if k not in ("spec", "result", "revision_sha256")}
    )


def validate_content(record: dict, batch: dict, *, references: bool = False) -> None:
    """Bind the caller's exact input and the worker's evidence to this manifest."""
    try:
        runs = {row["run_id"] for row in record["runs"]}
        expected = binding(batch, runs)
        if record["profile"] != PROFILE or any(
            canonical(record[key]) != canonical(value) for key, value in expected.items()
        ):
            raise ValueError("Correspondence does not match its batch, runs or method")
        if references:
            if record["spec"] is not None or record["result"] is not None:
                raise ValueError("Reference snapshots must omit peaks and correspondence results")
            return
        spec = CorrespondenceSpec.model_validate(record["spec"])
        if (
            {obs.run_id for obs in spec.observations} != runs
            or spec.assignment_revision != record["assignment_revision"]
            or canonical(spec.model_dump(mode="json")) != canonical(record["spec"])
            or record["input_sha256"] != sha256(record["spec"])
            or record["evidence_sha256"] != record["result"]["evidence_sha256"]
        ):
            raise ValueError("Correspondence inputs or evidence do not match their revision")
        correspondence.validate_evidence(spec, record["result"])
    except (KeyError, TypeError, IndexError, OverflowError) as exc:
        raise ValueError("Malformed correspondence evidence") from exc


def _batch(con, owner, batch_id):
    row = batches._batch_row(con, owner, batch_id)
    method, manifest = batches._stored_batch_spec(row)
    for ordinal in range(row["item_count"]):
        item = batches._item_row(con, owner, batch_id, ordinal)
        batches._validate_item_binding(item, manifest)
    return {
        "batch_id": batch_id,
        "manifest_sha256": row["manifest_digest"],
        "method": method,
        "manifest": manifest,
    }


def _available(con):
    return (
        con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='batch_correspondences'"
        ).fetchone()
        is not None
    )


def _history(con, owner, batch_id):
    if not _available(con):
        return []
    rows = con.execute(
        """SELECT id, revision, assignment_revision, supersedes_id
           FROM batch_correspondences WHERE owner=? AND batch_id=? ORDER BY revision LIMIT ?""",
        (owner, batch_id, MAX_REVISIONS + 1),
    ).fetchall()
    previous = None
    for number, row in enumerate(rows, 1):
        if number > MAX_REVISIONS or row["revision"] != number or row["supersedes_id"] != previous:
            raise ValueError("Stored correspondence revision history is inconsistent")
        previous = row["id"]
    return rows


def _next(con, owner, batch_id, replaces, label):
    rows = _history(con, owner, batch_id)
    if len(rows) >= MAX_REVISIONS:
        raise ValueError(f"A batch can store at most {MAX_REVISIONS} correspondence revisions")
    if replaces != (rows[-1]["id"] if rows else None):
        raise ValueError("A correction must name the current correspondence of this batch")
    if any(row["assignment_revision"] == label for row in rows):
        raise ValueError("Use a new assignment_revision for each correction")
    return len(rows) + 1


def _insert(con, owner, record):
    payload = canonical(record)
    if len(payload.encode("utf-8")) > MAX_BYTES:
        raise ValueError("Correspondence exceeds the stored revision byte limit")
    con.execute(
        """INSERT INTO batch_correspondences
           (id, owner, batch_id, revision, assignment_revision, supersedes_id, payload, digest)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            record["correspondence_id"],
            owner,
            record["batch_id"],
            record["revision"],
            record["assignment_revision"],
            record["supersedes_correspondence_id"],
            payload,
            sha256(record),
        ),
    )


def _read(con, owner, batch, row):
    stored = con.execute(
        """SELECT CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload END, digest
           FROM batch_correspondences WHERE owner=? AND batch_id=? AND id=?""",
        (MAX_BYTES, owner, batch["batch_id"], row["id"]),
    ).fetchone()
    record = batches._decode_json(stored[0], "correspondence", MAX_BYTES, object_only=True)
    if (
        sha256(record) != stored[1]
        or record["correspondence_id"] != row["id"]
        or record["assignment_revision"] != row["assignment_revision"]
        or record["revision"] != row["revision"]
        or record["supersedes_correspondence_id"] != row["supersedes_id"]
    ):
        raise ValueError("Stored correspondence does not match its revision or digest")
    validate_content(record, batch)
    origin = import_origins.get_batch_result_origin(
        con, owner, batch["batch_id"], row["id"], "correspondence"
    )
    record["import_origin"] = origin
    record["revision_sha256"] = revision_digest(record)
    return record


def capture_correspondences(con, owner, batch_id):
    """Read all revisions in the export transaction, including superseded evidence."""
    history = _history(con, owner, batch_id)
    if not history:
        return []
    batch = _batch(con, owner, batch_id)
    return [_read(con, owner, batch, row) for row in history]


def get_correspondence(owner: str, correspondence_id: str) -> dict[str, Any]:
    """Retrieve one exact assignment after checking its batch and digest."""
    owner = batches._owner(owner)
    batches._identifier(correspondence_id, "correspondence_id")
    with registry_connection() as con:
        stored = (
            con.execute(
                "SELECT batch_id FROM batch_correspondences WHERE owner=? AND id=?",
                (owner, correspondence_id),
            ).fetchone()
            if _available(con)
            else None
        )
        if stored is None:
            raise ValueError("Stored correspondence was not found")
        batch = _batch(con, owner, stored[0])
        history = _history(con, owner, stored[0])
        row = next(r for r in history if r["id"] == correspondence_id)
        return _read(con, owner, batch, row)


def list_correspondences(owner: str, batch_id: str) -> dict[str, Any]:
    """Return the bounded revision chain, oldest first, without the peak tables."""
    owner, batch_id = batches._owner(owner), batches._identifier(batch_id, "batch_id")
    with registry_connection() as con:
        batch = _batch(con, owner, batch_id)
        items = []
        for row in _history(con, owner, batch_id):
            record = _read(con, owner, batch, row)
            items.append(
                {k: v for k, v in record.items() if k not in ("spec", "result", "runs", "method")}
            )
    return {"batch_id": batch_id, "items": items, "count": len(items)}


def save_correspondence(
    owner: str,
    batch_id: str,
    manifest_sha256: str,
    spec: CorrespondenceSpec,
    key: str,
    supersedes_correspondence_id: str | None = None,
    reason: str | None = None,
    *,
    worker=None,
) -> dict[str, Any]:
    """Run the preview calculation outside the writer lock and append its exact evidence."""
    owner, batch_id, key = (
        batches._owner(owner),
        batches._identifier(batch_id, "batch_id"),
        batches._key(key),
    )
    label = batches._identifier(spec.assignment_revision, "assignment_revision")
    if supersedes_correspondence_id is None:
        if reason is not None:
            raise ValueError("Only a correction can have a reason")
    elif not isinstance(reason, str) or not reason.strip() or len(reason) > MAX_REASON:
        raise ValueError("Give a reason for the correction in 1 to 2000 characters")
    payload = spec.model_dump(mode="json")
    if len(canonical(payload).encode("utf-8")) > MAX_BYTES:
        raise ValueError("Correspondence inputs exceed the stored revision byte limit")
    request = {
        "operation": "save_batch_correspondence",
        "batch_id": batch_id,
        "manifest_sha256": manifest_sha256,
        "input_sha256": sha256(payload),
        "supersedes_correspondence_id": supersedes_correspondence_id,
        "reason": reason,
    }
    lineage = owner, batch_id, supersedes_correspondence_id, label
    runs = {o.run_id for o in spec.observations}

    def check_batch(con):
        batch = _batch(con, owner, batch_id)
        if batch["manifest_sha256"] != manifest_sha256:
            raise ValueError("Correspondence manifest does not match the frozen batch")
        return binding(batch, runs)

    def reopen(response):
        if set(response) != {"correspondence_id"}:
            raise ValueError("Malformed correspondence retry receipt")
        record = get_correspondence(owner, response["correspondence_id"])
        if any(record[k] != v for k, v in request.items() if k != "operation"):
            raise ValueError("Correspondence retry receipt does not match the request")
        return record

    with registry_connection() as con:
        receipt = con.execute(
            """SELECT digest, CASE WHEN length(CAST(response AS BLOB))<=64000 THEN response END AS response
               FROM registry_receipts WHERE owner=? AND request_key=?""",
            (owner, key),
        ).fetchone()
        if receipt is None:
            check_batch(con)
            _next(con, *lineage)
        elif receipt["digest"] != sha256(request):
            raise ValueError("Idempotency key was already used for a different registry request")

    if receipt is not None:
        return reopen(
            batches._decode_json(receipt["response"], "retry receipt", 64_000, object_only=True)
        )

    # Check the live dataset and source digests before paying for R. The write
    # rechecks the immutable manifest and revision under the registry lock.
    batches.read_frozen_inputs(owner, batch_id)
    try:
        result = correspondence.correspond_peaks(spec, worker=worker)
        correspondence.validate_evidence(spec, result)
    except (KeyError, TypeError, IndexError, OverflowError) as exc:
        raise ValueError("Malformed correspondence evidence") from exc

    def write(con):
        record = check_batch(con) | {
            "profile": PROFILE,
            "correspondence_id": str(uuid.uuid4()),
            "revision": _next(con, *lineage),
            "assignment_revision": label,
            "supersedes_correspondence_id": supersedes_correspondence_id,
            "reason": reason,
            "created_at": now(),
            "spec": payload,
            "result": result,
            "input_sha256": result["input_sha256"],
            "evidence_sha256": result["evidence_sha256"],
        }
        _insert(con, owner, record)
        return {"correspondence_id": record["correspondence_id"]}

    return reopen(registry_mutation(owner, key, request, write))


def import_correspondences(con, owner, batch_id, entries, local_ids):
    """Rebind local identifiers while preserving the original spec and R evidence."""
    batch = _batch(con, owner, batch_id)
    for entry in entries:
        runs = {row["run_id"] for row in entry["runs"]}
        previous = entry["supersedes_correspondence_id"]
        record = {k: v for k, v in entry.items() if k not in ("import_origin", "revision_sha256")}
        record.update(binding(batch, runs))
        record["correspondence_id"] = local_ids[entry["correspondence_id"]]
        record["supersedes_correspondence_id"] = local_ids.get(previous)
        _insert(con, owner, record)
