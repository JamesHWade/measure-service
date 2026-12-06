"""Owner/store-bound immutable byte captures for bounded snapshot transport."""

from __future__ import annotations

import base64
import threading
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from . import batches
from .capture_cache import (
    CAPTURE_IDLE_SECONDS,
    MAX_CAPTURE_COUNT,
    MAX_CAPTURES_PER_OWNER,
    CaptureCache,
)
from .storage import db_path

MAX_EXPORT_BYTES = 128 * 1024 * 1024
MAX_EXPORTS = MAX_CAPTURES_PER_OWNER
MAX_EXPORTS_TOTAL = MAX_CAPTURE_COUNT
MAX_EXPORT_PAGE = 48_000
_CAPTURE_LOCK = threading.Lock()
_CAPTURE_CACHE = CaptureCache(
    max_per_owner=MAX_EXPORTS,
    max_entries=MAX_EXPORTS_TOTAL,
    max_bytes=MAX_EXPORT_BYTES,
    idle_seconds=CAPTURE_IDLE_SECONDS,
)


@dataclass(frozen=True, slots=True)
class _CachedExport:
    batch_id: str
    data: bytes


def _store_identity() -> tuple:
    path = db_path(create=False).resolve()
    try:
        info = path.stat()
    except OSError as exc:
        raise ValueError("Batch export store is unavailable") from exc
    return str(path), info.st_dev, info.st_ino


def export_batch(owner: str, batch_id: str, expected_revision: int, mode: str) -> dict[str, Any]:
    """Capture without R or durable writes; only one heavy capture runs per process."""
    from .batch_capture import capture_snapshot
    from .batch_snapshot import snapshot_manifest

    owner = batches._owner(owner)
    if not _CAPTURE_LOCK.acquire(blocking=False):
        raise ValueError("A batch export capture is busy; retry after it finishes")
    try:
        identity = _store_identity()
        data = capture_snapshot(owner, batch_id, expected_revision, mode)
        manifest = snapshot_manifest(data)
        if len(data) > MAX_EXPORT_BYTES:
            raise ValueError("Snapshot exceeds the export cache limit")
        if _store_identity() != identity:
            raise ValueError("Store identity changed during capture; request another export")
        owner_bucket = (identity, owner)
        cached = _CachedExport(batch_id=batch_id, data=data)
        if not _CAPTURE_CACHE.put(owner_bucket, manifest["snapshot_sha256"], cached, len(data)):
            raise ValueError(
                "Export snapshot could not be retained under the process-local cache limits; "
                "retry after idle captures expire and request a new export"
            )
        return manifest
    finally:
        _CAPTURE_LOCK.release()


def read_export(owner: str, snapshot_sha256: str, offset: int = 0, limit: int = 48_000) -> dict:
    owner = batches._owner(owner)
    if (
        not isinstance(snapshot_sha256, str)
        or len(snapshot_sha256) != 64
        or any(char not in "0123456789abcdef" for char in snapshot_sha256)
    ):
        raise ValueError("snapshot_sha256 must be a lowercase SHA-256 value")
    if (
        type(offset) is not int
        or offset < 0
        or type(limit) is not int
        or not 1 <= limit <= MAX_EXPORT_PAGE
    ):
        raise ValueError("Use an integer byte offset and a limit from 1 through 48000")
    owner_bucket = (_store_identity(), owner)
    entry = _CAPTURE_CACHE.get(owner_bucket, snapshot_sha256)
    if entry is None:
        raise ValueError("Export snapshot was not found or is no longer cached; capture again")
    data = entry.data if isinstance(entry, _CachedExport) else entry
    if offset > len(data):
        raise ValueError("Export byte offset is beyond the snapshot")
    chunk = data[offset : offset + limit]
    next_offset = offset + len(chunk)
    return {
        "profile": "measure-chromatogram-batch-snapshot/1",
        "snapshot_sha256": snapshot_sha256,
        "offset": offset,
        "count": len(data),
        "next_offset": next_offset if next_offset < len(data) else None,
        "data_base64": base64.b64encode(chunk).decode("ascii"),
    }


def cached_export_count(owner: str, batch_ids: Collection[str]) -> int:
    """Count live captured export snapshots in the current process for ``batch_ids``."""
    if not batch_ids:
        return 0
    owner = batches._owner(owner)
    try:
        identity = _store_identity()
    except ValueError:
        return 0
    targets = set(batch_ids)
    return sum(
        1
        for _, value in _CAPTURE_CACHE.owner_items((identity, owner))
        if isinstance(value, _CachedExport) and value.batch_id in targets
    )
