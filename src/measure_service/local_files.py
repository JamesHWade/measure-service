"""Read instrument files from folders that the operator has approved.

An agent names a file and the service reads it. The numbers therefore come from
the instrument export and not from text the model retyped, and the retained
digest is that of the file. The feature is off until the operator lists folders
in ``MEASURE_MCP_IMPORT_DIRS``, and works only for a local stdio principal.

Files are named by a path that starts with the folder's own name, such as
``runs/2026-12/ps-100k.arw``. Absolute paths, parent references and links that
lead outside a listed folder are refused.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Literal

from pydantic import Field, model_validator

from .analysis_models import MAX_TRACES, Dataset, StrictModel
from .storage import canonical

IMPORT_DIRS_ENV = "MEASURE_MCP_IMPORT_DIRS"
SOURCE_KIND = "local_files"
SOURCE_PROFILE = "measure-local-files/1"
# Spectra are often stored from high to low wavenumber or chemical shift. Traces
# increase, so both columns are reversed together and the source record says so.
REVERSED_AXIS = "reversed"
MAX_IMPORT_DIRS = 10
MAX_LISTED = 200
MAX_SCANNED = 20_000
MAX_FILE_BYTES = 256 * 1024 * 1024
# Vendor software writes one run as a folder.
RUN_FOLDER_SUFFIXES = (".d", ".raw", ".rslt")

Column = str | int


class TextChannel(StrictModel):
    column: Column = Field(description="Name or one-based position of a signal column.")
    channel: str = Field(min_length=1, max_length=60, description="Name for this channel.")
    signal_unit: str | None = Field(default=None, min_length=1, max_length=40)


class TextLayout(StrictModel):
    """How to read a delimited text export. Preambles and unit rows are skipped."""

    axis_column: Column = Field(
        description="Name or one-based position of the elution or spectral axis column."
    )
    signal_columns: list[TextChannel] = Field(min_length=1, max_length=MAX_TRACES)
    decimal: Literal[".", ","] = "."

    @model_validator(mode="after")
    def validate_columns(self) -> TextLayout:
        columns = [self.axis_column, *(item.column for item in self.signal_columns)]
        if len({type(column) for column in columns}) != 1:
            raise ValueError("Give all columns by name or all by position")
        if any(isinstance(column, int) and column < 1 for column in columns):
            raise ValueError("Column positions start at 1")
        if len(set(columns)) != len(columns):
            raise ValueError("Axis and signal columns must be different")
        names = [item.channel for item in self.signal_columns]
        if len(set(names)) != len(names):
            raise ValueError("Channel names must be unique")
        return self


class LocalImport(StrictModel):
    title: str = Field(min_length=1, max_length=200)
    files: list[str] = Field(
        min_length=1,
        max_length=MAX_TRACES,
        description="Paths as given by measurement_list_local_files, one injection each.",
    )
    separation: Literal["SEC", "LC", "GC", "CE", "other"]
    text: TextLayout | None = Field(
        default=None,
        description="Column layout for delimited text exports. Leave null for vendor files.",
    )
    wavelengths_nm: list[float] | None = Field(
        default=None,
        min_length=1,
        max_length=8,
        description="Wavelengths to extract from diode-array files.",
    )
    channels: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_TRACES,
        description="Channels to keep. Null keeps every channel in the files.",
    )
    axis_unit: str | None = Field(
        default=None,
        min_length=1,
        max_length=40,
        description="Axis unit when the files do not state it. A stated unit must agree.",
    )
    signal_unit: str | None = Field(
        default=None,
        min_length=1,
        max_length=40,
        description="Signal unit for channels whose file does not state one.",
    )

    @model_validator(mode="after")
    def validate_files(self) -> LocalImport:
        if len(set(self.files)) != len(self.files):
            raise ValueError("Each file may be listed once")
        return self


def import_roots() -> dict[str, Path]:
    """Return approved folders by name, or an empty mapping when none are set."""
    raw = os.environ.get(IMPORT_DIRS_ENV)
    if raw is None or not raw.strip():
        return {}
    try:
        values = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{IMPORT_DIRS_ENV} must be a JSON array of absolute folders") from exc
    if (
        not isinstance(values, list)
        or len(values) > MAX_IMPORT_DIRS
        or not all(isinstance(value, str) for value in values)
    ):
        raise ValueError(f"{IMPORT_DIRS_ENV} must be a JSON array of absolute folders")
    roots: dict[str, Path] = {}
    for value in values:
        path = Path(value)
        if not path.is_absolute() or not path.is_dir():
            raise ValueError(f"{IMPORT_DIRS_ENV} lists an entry that is not an existing folder")
        resolved = path.resolve(strict=True)
        name = path.name
        if not name:
            raise ValueError(f"{IMPORT_DIRS_ENV} cannot list a whole drive")
        if name in roots:
            raise ValueError(f"{IMPORT_DIRS_ENV} lists two folders with the same name")
        roots[name] = resolved
    return roots


def _require_roots() -> dict[str, Path]:
    roots = import_roots()
    if not roots:
        raise ValueError(
            "No local folders are approved. The operator can list them in "
            f"{IMPORT_DIRS_ENV} and restart the service"
        )
    return roots


def _is_run_folder(path: Path) -> bool:
    return path.suffix.lower() in RUN_FOLDER_SUFFIXES


def resolve(name: str, roots: dict[str, Path]) -> Path:
    """Map a listed name to a real path inside its approved folder."""
    refused = ValueError(f"{name!r} is not a file in an approved folder")
    if "\\" in name or "\x00" in name:
        raise refused
    parts = PurePosixPath(name).parts
    if len(parts) < 2 or parts[0] not in roots or ".." in parts:
        raise refused
    root = roots[parts[0]]
    try:
        path = root.joinpath(*parts[1:]).resolve(strict=True)
    except (OSError, RuntimeError):
        raise refused from None
    if root not in path.parents:
        raise refused
    if path.is_dir() and not _is_run_folder(path):
        raise ValueError(f"{name!r} is a folder; name the runs inside it")
    if not path.is_dir() and not path.is_file():
        raise refused
    return path


def _run_manifest(path: Path, name: str) -> dict[Path, str]:
    """Check the complete input set, including detector files with no returned curve."""
    if path.is_file():
        return {path: _sha256(path)}

    def unreadable(error: OSError) -> None:
        raise ValueError(f"{name!r} contains an unreadable folder") from error

    members = []
    for scanned, (parent, folders, files) in enumerate(os.walk(path, onerror=unreadable)):
        for item in (*folders, *files):
            member = Path(parent, item)
            if member.is_symlink() or not (member.is_dir() or member.is_file()):
                raise ValueError(
                    f"{name!r} contains a link or special file that may point outside the requested run"
                )
        members.extend(Path(parent, file) for file in files)
        if scanned + len(members) > MAX_SCANNED:
            raise ValueError(f"{name!r} has too many files or folders")
    return {member: _sha256(member) for member in members}


def list_files(folder: str | None, pattern: str | None, limit: int) -> dict[str, Any]:
    """List runs under an approved folder, most recent first."""
    roots = _require_roots()
    if folder is None:
        starts = [(name, root) for name, root in roots.items()]
    else:
        parts = PurePosixPath(folder).parts
        if not parts or parts[0] not in roots or ".." in parts or "\\" in folder:
            raise ValueError(f"{folder!r} is not an approved folder")
        root = roots[parts[0]]
        try:
            start = root.joinpath(*parts[1:]).resolve(strict=True)
        except (OSError, RuntimeError):
            raise ValueError(f"{folder!r} was not found") from None
        if start != root and root not in start.parents or not start.is_dir():
            raise ValueError(f"{folder!r} is not an approved folder")
        starts = [("/".join(parts), start)]

    found: list[dict[str, Any]] = []
    scanned = 0
    pending = list(reversed(starts))
    complete = True
    while pending:
        name, directory = pending.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            scanned += 1
            if scanned > MAX_SCANNED:
                complete = False
                pending.clear()
                break
            # A link could lead out of the approved folder.
            if entry.name.startswith(".") or entry.is_symlink():
                continue
            path = Path(entry.path)
            is_folder = entry.is_dir(follow_symlinks=False)
            if is_folder and not _is_run_folder(path):
                pending.append((f"{name}/{entry.name}", path))
                continue
            if pattern is not None and not fnmatch.fnmatch(entry.name.lower(), pattern.lower()):
                continue
            status = entry.stat(follow_symlinks=False)
            found.append(
                {
                    "file": f"{name}/{entry.name}",
                    "kind": "run_folder" if is_folder else "file",
                    "bytes": None if is_folder else status.st_size,
                    "modified": int(status.st_mtime),
                }
            )
    found.sort(key=lambda item: (-item["modified"], item["file"]))
    return {
        "folders": list(roots),
        "count": len(found),
        "complete": complete,
        "files": found[:limit],
    }


def _decreases(axis: list[float]) -> bool:
    return len(axis) > 1 and all(b < a for a, b in zip(axis, axis[1:]))


def _sha256(path: Path) -> str:
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("A local file exceeds the byte limit")
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _unique_stems(names: list[str]) -> list[str]:
    """Use file names as injection IDs, adding the path or extension where names repeat."""
    stems = [PurePosixPath(name).stem for name in names]
    ids = [
        stem
        if stems.count(stem) == 1
        else str(PurePosixPath(name).with_suffix("")).replace("/", ":")
        for stem, name in zip(stems, names, strict=True)
    ]
    if len(set(ids)) == len(ids):
        return ids
    # Only the extension differs, as in run-1.csv and run-1.txt.
    return [name.replace("/", ":") for name in names]


def read_dataset(
    request: LocalImport, worker: Callable[[dict], dict[str, Any]]
) -> tuple[Dataset, dict[str, Any], list[dict[str, Any]]]:
    """Read files through the R readers and return a dataset with its source manifest."""
    roots = _require_roots()
    paths = [resolve(name, roots) for name in request.files]
    manifests = [_run_manifest(path, name) for path, name in zip(paths, request.files, strict=True)]
    result = worker(
        {
            "operation": "read_local_files",
            "files": [str(path) for path in paths],
            "layout": None if request.text is None else request.text.model_dump(mode="json"),
            "wavelengths_nm": request.wavelengths_nm,
        }
    )

    traces: list[dict[str, Any]] = []
    origins: list[dict[str, Any]] = []
    receipts: list[dict[str, Any]] = []
    ids = _unique_stems(request.files)
    kept: set[str] = set()
    for name, path, injection, run, manifest in zip(
        request.files, paths, ids, result["runs"], manifests, strict=True
    ):
        if resolve(name, roots) != path or _run_manifest(path, name) != manifest:
            raise ValueError(f"{name} changed while it was read; nothing was stored")
        for curve in run["curves"]:
            channel = curve["channel"]
            if request.channels is not None and channel not in request.channels:
                continue
            kept.add(channel)
            axis_unit = curve["axis_unit"] or request.axis_unit
            signal_unit = curve["signal_unit"] or request.signal_unit
            if axis_unit is None or signal_unit is None:
                missing = "axis_unit" if axis_unit is None else "signal_unit"
                raise ValueError(f"{name} does not state a unit for {channel!r}; give {missing}")
            if request.axis_unit is not None and axis_unit != request.axis_unit:
                raise ValueError(
                    f"{name} states the axis unit {axis_unit!r}, not {request.axis_unit!r}"
                )
            # The reader and the service must have seen the same bytes.
            source = (path.parent / curve["source_name"]).resolve()
            if source not in manifest:
                raise ValueError("The reader reported a source outside the requested run")
            digest = manifest[source]
            if digest != curve["source_sha256"]:
                raise ValueError(f"{name} changed while it was read; nothing was stored")
            axis, signal = curve["axis"], curve["signal"]
            if any(value is None for value in signal):
                raise ValueError(f"{name} has missing readings in {channel!r}")
            is_reversed = _decreases(axis)
            if is_reversed:
                axis, signal = axis[::-1], signal[::-1]
            trace_id = f"{injection}/{channel}"
            traces.append(
                {
                    "trace_id": trace_id,
                    "sample_id": injection,
                    "injection_id": injection,
                    "channel": channel,
                    "separation": request.separation,
                    "detector": curve["detector"] or channel,
                    "axis_unit": axis_unit,
                    "signal_unit": signal_unit,
                    "axis": axis,
                    "signal": signal,
                }
            )
            file_name = name if source == path else f"{name}/{source.relative_to(path)}"
            origin = {"trace_id": trace_id, "file": file_name, "source_sha256": digest}
            if is_reversed:
                origin["axis_order"] = REVERSED_AXIS
            origins.append(origin)
            receipts.append(
                {
                    "trace_id": trace_id,
                    "file": file_name,
                    "source_sha256": digest,
                    "point_count": len(axis),
                    "axis_range": [axis[0], axis[-1]] if axis else None,
                    "axis_order": REVERSED_AXIS if is_reversed else "as_stored",
                    "signal_range": [min(signal), max(signal)] if signal else None,
                    "axis_unit": axis_unit,
                    "signal_unit": signal_unit,
                }
            )
    if request.channels is not None and (absent := set(request.channels) - kept):
        available = sorted({curve["channel"] for run in result["runs"] for curve in run["curves"]})
        raise ValueError(f"No file has the channels {sorted(absent)}; available: {available}")
    if len(traces) > MAX_TRACES:
        raise ValueError(
            f"The files hold {len(traces)} traces and a dataset takes {MAX_TRACES}; "
            "choose channels or import fewer files at a time"
        )

    dataset = Dataset.model_validate({"title": request.title, "traces": traces})
    content = canonical(
        {
            "profile": SOURCE_PROFILE,
            "reader": {
                "packages": result.get("packages"),
                "installed_r_code_md5": result.get("installed_r_code_md5"),
                "chromconverter": result.get("chromconverter"),
            },
            "layout": None if request.text is None else request.text.model_dump(mode="json"),
            "wavelengths_nm": request.wavelengths_nm,
            "traces": origins,
        }
    )
    source_record = {
        "kind": SOURCE_KIND,
        "source_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "content": content,
        "mapping": {"profile": SOURCE_PROFILE, "traces": origins},
    }
    return dataset, source_record, receipts
