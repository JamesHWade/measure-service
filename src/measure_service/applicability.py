"""Deterministic structural tool applicability for stored datasets and acquisitions (#135).

Evaluates every tool in the versioned catalog against a stored record's observed
structure, record state, declared vocabulary annotations (#133) and optional
structured caller context. Applicability is strictly structural and workflow-
based; it never ranks tools by scientific suitability and never executes tools.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
import sys
from collections.abc import Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from . import batch_exports, tool_catalog, vocabularies
from .storage import registry_connection

APPLICABILITY_PROFILE = "measure-service.tool-applicability.v1"
SCOPE_NOTICE = (
    "Applicability is strictly structural and derived from stored record structure, "
    "declared context, and versioned tool catalog metadata. It does not assert that "
    "any tool or method is scientifically appropriate for the analytical question."
)
ORDERING_POLICY = "catalog_order_unranked"

ApplicabilityRecordKind = Literal["dataset", "acquisition"]
SampleRole = Literal["unknown", "blank", "standard", "qc", "reference"]
TaskFocus = Literal[
    "any",
    "inspect",
    "chromatogram",
    "sec",
    "quantitation",
    "ms",
    "dad",
    "batch",
    "evidence",
]


class ApplicabilityContext(BaseModel):
    """Structured optional context not carried on the stored record itself.

    Every field is typed and bounded; no free-text matching is performed.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    has_calibration: bool | None = Field(
        default=None,
        description=(
            "Declare whether calibration standards or curves are available for this "
            "workflow (for example SEC polymer standards or peak response standards)."
        ),
    )
    has_blank: bool | None = Field(
        default=None,
        description="Declare whether a matched blank measurement is available.",
    )
    has_axis_unit: bool | None = Field(
        default=None,
        description=(
            "Optional override for axis-unit availability. When omitted, inferred from "
            "declared units on the stored record."
        ),
    )
    has_signal_unit: bool | None = Field(
        default=None,
        description=(
            "Optional override for signal-unit availability. When omitted, inferred from "
            "declared units on the stored record."
        ),
    )
    sample_roles: list[SampleRole] | None = Field(
        default=None,
        max_length=5,
        description="Optional closed-enum sample roles present in the workflow context.",
    )
    task_focus: TaskFocus = Field(
        default="any",
        description=(
            "Optional closed-enum workflow category used to highlight matching tools "
            "and focus next_in_workflow without hiding catalog coverage."
        ),
    )


def _table_exists(con: sqlite3.Connection, table: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    return row is not None


def _quantifiable_peak_count(
    con: sqlite3.Connection,
    owner: str,
    dataset_id: str,
) -> int:
    if not _table_exists(con, "analyses"):
        return 0
    rows = con.execute(
        "SELECT result FROM analyses WHERE owner=? AND dataset_id=? AND kind=?",
        (owner, dataset_id, "chromatogram"),
    ).fetchall()
    count = 0
    for (raw_result,) in rows:
        try:
            parsed = json.loads(raw_result)
        except (TypeError, ValueError):
            continue
        if not isinstance(parsed, dict):
            continue
        peaks = parsed.get("peaks", [])
        if not isinstance(peaks, list):
            continue
        for peak in peaks:
            if not isinstance(peak, dict):
                continue
            area = peak.get("area")
            if (
                peak.get("peak_id") is not None
                and isinstance(area, (int, float))
                and not isinstance(area, bool)
                and math.isfinite(area)
            ):
                count += 1
    return count


def _count_where(
    con: sqlite3.Connection,
    table: str,
    clause: str,
    params: tuple[Any, ...],
) -> int:
    if not _table_exists(con, table):
        return 0
    row = con.execute(f'SELECT COUNT(*) FROM "{table}" WHERE {clause}', params).fetchone()
    return int(row[0]) if row is not None else 0


def _distinct_values_where(
    con: sqlite3.Connection,
    table: str,
    column: str,
    clause: str,
    params: tuple[Any, ...],
) -> list[str]:
    if not _table_exists(con, table):
        return []
    rows = con.execute(
        f'SELECT DISTINCT "{column}" FROM "{table}" WHERE {clause}', params
    ).fetchall()
    return [str(row[0]) for row in rows if row[0] is not None]


def _cached_chromatogram_evidence_count(owner: str, analysis_ids: list[str]) -> int:
    if not analysis_ids:
        return 0
    server_mod = sys.modules.get("measure_service.server")
    if server_mod is None:
        return 0
    return int(server_mod.cached_evidence_count(owner, analysis_ids))


def _dataset_structure(
    con: sqlite3.Connection,
    owner: str,
    dataset_id: str,
) -> tuple[str, dict[str, Any]]:
    row = con.execute(
        "SELECT payload, digest FROM datasets WHERE id=? AND owner=?",
        (dataset_id, owner),
    ).fetchone()
    if row is None:
        raise ValueError("Dataset was not found or is not accessible")
    payload = json.loads(row[0])
    digest = str(row[1])
    traces = payload.get("traces", [])

    separations = sorted({str(t["separation"]) for t in traces if t.get("separation")})
    detectors = sorted({str(t["detector"]) for t in traces if t.get("detector")})
    channels = sorted({str(t["channel"]) for t in traces if t.get("channel")})
    sample_roles = sorted({str(t.get("sample_type", "unknown")) for t in traces})
    axes_and_units = [
        {
            "trace_id": t["trace_id"],
            "separation": t.get("separation"),
            "axis_unit": t.get("axis_unit"),
            "signal_unit": t.get("signal_unit"),
            "point_count": len(t.get("axis", [])),
            "axis_range": [t["axis"][0], t["axis"][-1]] if t.get("axis") else None,
        }
        for t in traces
    ]
    has_axis_unit = bool(traces) and all(
        isinstance(t.get("axis_unit"), str) and bool(t["axis_unit"].strip()) for t in traces
    )
    has_signal_unit = bool(traces) and all(
        isinstance(t.get("signal_unit"), str) and bool(t["signal_unit"].strip()) for t in traces
    )

    has_retained_source = _count_where(con, "dataset_sources", "dataset_id=?", (dataset_id,)) > 0
    analysis_count = _count_where(con, "analyses", "owner=? AND dataset_id=?", (owner, dataset_id))
    chromatogram_analysis_ids = _distinct_values_where(
        con,
        "analyses",
        "id",
        "owner=? AND dataset_id=? AND kind=?",
        (owner, dataset_id, "chromatogram"),
    )
    chromatogram_analysis_count = len(chromatogram_analysis_ids)
    quantifiable_peak_count = _quantifiable_peak_count(con, owner, dataset_id)
    sec_analysis_count = _count_where(
        con,
        "analyses",
        "owner=? AND dataset_id=? AND kind=?",
        (owner, dataset_id, "sec"),
    )
    owner_sec_analysis_count = _count_where(
        con,
        "analyses",
        "owner=? AND kind=?",
        (owner, "sec"),
    )
    chromatogram_batch_ids = _distinct_values_where(
        con,
        "analysis_batch_items",
        "batch_id",
        "owner=? AND dataset_id=?",
        (owner, dataset_id),
    )
    chromatogram_batch_count = _count_where(
        con,
        "analysis_batch_items",
        "owner=? AND dataset_id=?",
        (owner, dataset_id),
    )
    if chromatogram_batch_ids and _table_exists(con, "analysis_batch_runs"):
        placeholders = ", ".join("?" for _ in chromatogram_batch_ids)
        run_row = con.execute(
            f"SELECT COUNT(*) FROM analysis_batch_runs WHERE owner=? AND batch_id IN ({placeholders})",
            (owner, *chromatogram_batch_ids),
        ).fetchone()
        chromatogram_batch_run_count = int(run_row[0]) if run_row is not None else 0
    else:
        chromatogram_batch_run_count = 0
    captured_batch_export_count = batch_exports.cached_export_count(owner, chromatogram_batch_ids)
    captured_chromatogram_evidence_count = _cached_chromatogram_evidence_count(
        owner, chromatogram_analysis_ids
    )
    annotation_revision, annotations = vocabularies.read_annotations_for_connection(
        con, owner, "dataset", dataset_id
    )

    return digest, {
        "record_kind": "dataset",
        "title": payload.get("title"),
        "dimensionality": ["1d_trace"],
        "separations": separations,
        "detectors": detectors,
        "channels": channels,
        "axes_and_units": axes_and_units,
        "has_observed_axis_unit": has_axis_unit,
        "has_observed_signal_unit": has_signal_unit,
        "sample_roles": sample_roles,
        "annotation_revision": annotation_revision,
        "vocabulary_terms": annotations,
        "record_state": {
            "trace_count": len(traces),
            "has_retained_source": has_retained_source,
            "analysis_count": analysis_count,
            "chromatogram_analysis_count": chromatogram_analysis_count,
            "quantifiable_peak_count": quantifiable_peak_count,
            "sec_analysis_count": sec_analysis_count,
            "owner_sec_analysis_count": owner_sec_analysis_count,
            "chromatogram_batch_count": chromatogram_batch_count,
            "chromatogram_batch_run_count": chromatogram_batch_run_count,
            "captured_batch_export_count": captured_batch_export_count,
            "captured_chromatogram_evidence_count": captured_chromatogram_evidence_count,
            "ms_trace_count": 0,
            "array_count": 0,
            "scan_count": 0,
        },
    }


def _acquisition_structure(
    con: sqlite3.Connection,
    owner: str,
    acquisition_id: str,
) -> tuple[str, dict[str, Any]]:
    if not _table_exists(con, "acquisitions"):
        raise ValueError("Acquisition was not found or is not accessible")
    row = con.execute(
        "SELECT digest, summary FROM acquisitions WHERE id=? AND owner=?",
        (acquisition_id, owner),
    ).fetchone()
    if row is None:
        raise ValueError("Acquisition was not found or is not accessible")
    digest = str(row[0])
    inspection = json.loads(row[1])
    summary = inspection.get("summary", {}) if isinstance(inspection, dict) else {}
    counts = summary.get("counts", {}) if isinstance(summary, dict) else {}
    streams = summary.get("streams", []) if isinstance(summary, dict) else []
    arrays = summary.get("arrays", []) if isinstance(summary, dict) else []
    channels_raw = summary.get("channels", []) if isinstance(summary, dict) else []

    array_count = int(counts.get("arrays") or len(arrays) or 0)
    scan_count = int(counts.get("scans") or 0)
    curve_count = int(counts.get("curves") or 0)

    dimensionality: list[str] = []
    has_dad_stream = any(
        str(stream.get("kind", "")).lower() in {"dad", "pda", "array", "2d_array", "uv_array"}
        for stream in streams
        if isinstance(stream, dict)
    )
    has_ms_stream = any(
        "ms" in str(stream.get("kind", "")).lower() or bool(stream.get("mz_unit"))
        for stream in streams
        if isinstance(stream, dict)
    )
    if array_count > 0 or has_dad_stream:
        dimensionality.append("2d_array")
    if scan_count > 0 or has_ms_stream:
        dimensionality.append("ms_scans")
    if curve_count > 0 and not dimensionality:
        dimensionality.append("1d_curve")

    detectors = sorted(
        {
            str(stream.get("kind"))
            for stream in streams
            if isinstance(stream, dict) and stream.get("kind")
        }
    )
    channels = sorted(
        {
            str(ch.get("channel_name") or ch.get("channel_id"))
            for ch in channels_raw
            if isinstance(ch, dict) and (ch.get("channel_name") or ch.get("channel_id"))
        }
    )
    axes_and_units = [
        {
            "stream_id": stream.get("stream_id"),
            "kind": stream.get("kind"),
            "time_unit": stream.get("time_unit"),
            "mz_unit": stream.get("mz_unit"),
            "value_name": stream.get("value_name"),
            "value_unit": stream.get("value_unit"),
        }
        for stream in streams
        if isinstance(stream, dict)
    ]
    has_axis_unit = any(
        bool(s.get("time_unit")) or bool(s.get("mz_unit")) for s in streams if isinstance(s, dict)
    )
    has_signal_unit = any(bool(s.get("value_unit")) for s in streams if isinstance(s, dict))

    ms_trace_count = _count_where(
        con, "ms_traces", "owner=? AND acquisition_id=?", (owner, acquisition_id)
    )
    annotation_revision, annotations = vocabularies.read_annotations_for_connection(
        con, owner, "acquisition", acquisition_id
    )

    return digest, {
        "record_kind": "acquisition",
        "title": None,
        "dimensionality": dimensionality,
        "separations": [],
        "detectors": detectors,
        "channels": channels,
        "axes_and_units": axes_and_units,
        "has_observed_axis_unit": has_axis_unit,
        "has_observed_signal_unit": has_signal_unit,
        "sample_roles": [],
        "annotation_revision": annotation_revision,
        "vocabulary_terms": annotations,
        "record_state": {
            "trace_count": 0,
            "has_retained_source": False,
            "analysis_count": 0,
            "chromatogram_analysis_count": 0,
            "quantifiable_peak_count": 0,
            "sec_analysis_count": 0,
            "owner_sec_analysis_count": 0,
            "chromatogram_batch_count": 0,
            "chromatogram_batch_run_count": 0,
            "captured_batch_export_count": 0,
            "captured_chromatogram_evidence_count": 0,
            "ms_trace_count": ms_trace_count,
            "array_count": array_count,
            "scan_count": scan_count,
        },
    }


def _context_requirement_reason(requirement: str) -> str:
    descriptions = {
        "calibration": "Requires declared calibration standards/curve (context.has_calibration=true).",
        "axis_unit": "Requires a declared axis unit on the record or context.",
        "signal_unit": "Requires a declared signal unit on the record or context.",
        "retained_source": "Requires a retained delimited text source (CSV/TSV import).",
        "prior_analysis": "Requires at least one completed analysis on this dataset.",
        "prior_chromatogram_analysis": (
            "Requires a completed chromatogram analysis on this dataset first."
        ),
        "prior_quantifiable_peak": (
            "Requires at least one integrated peak with finite numeric area from a "
            "completed chromatogram analysis on this dataset."
        ),
        "prior_sec_analyses": (
            "Requires a completed SEC analysis on this dataset plus at least one other "
            "owned SEC analysis to compare."
        ),
        "prior_ms_trace": "Requires at least one extracted MS trace from this acquisition.",
        "chromatogram_batch": "Requires a declared chromatogram batch referencing this dataset.",
        "prior_chromatogram_batch_run": (
            "Requires at least one execution run for a chromatogram batch referencing this dataset."
        ),
        "captured_batch_export": (
            "Requires a live captured batch export snapshot from "
            "measurement_export_chromatogram_batch in this server process."
        ),
        "captured_chromatogram_evidence": (
            "Requires a live captured chromatogram evidence snapshot from "
            "measurement_get_chromatogram_evidence in this server process."
        ),
    }
    return descriptions.get(requirement, f"Missing required context: {requirement}.")


def _evaluate_tool(
    tool_name: str,
    group: str,
    spec: tool_catalog.ToolApplicability,
    *,
    structure: dict[str, Any],
    context_flags: dict[str, bool],
    enabled_groups: frozenset[str],
    task_focus: TaskFocus,
) -> tuple[Literal["applicable", "could_apply", "not_applicable"], dict[str, Any]]:
    enabled_here = group in enabled_groups
    matches_focus = task_focus == "any" or task_focus in spec.task_categories
    base: dict[str, Any] = {
        "tool": tool_name,
        "tool_group": group,
        "enabled_in_deployment": enabled_here,
        "workflow_stage": spec.workflow_stage,
        "requires_r_backend": spec.requires_r_backend,
        "backend_step": spec.backend_step,
        "matches_task_focus": matches_focus,
    }

    if spec.scope == "discovery":
        return "applicable", {
            **base,
            "matched_declaration": spec.as_declaration_dict(),
        }

    if spec.scope == "workflow_registry":
        return "not_applicable", {
            **base,
            "unmet_requirements": ["record_kind"],
            "reason": spec.declaration,
        }

    unmet: list[str] = []
    reasons: list[str] = []

    record_kind = structure["record_kind"]
    if spec.accepted_record_kinds and record_kind not in spec.accepted_record_kinds:
        unmet.append("record_kind")
        reasons.append(
            f"Requires record_kind in {list(spec.accepted_record_kinds)}; observed '{record_kind}'."
        )

    observed_dims = set(structure["dimensionality"])
    if spec.dimensionality and not (observed_dims & set(spec.dimensionality)):
        unmet.append("dimensionality")
        reasons.append(
            f"Requires dimensionality in {list(spec.dimensionality)}; "
            f"observed {structure['dimensionality']}."
        )

    observed_seps = set(structure["separations"])
    if spec.separations and not (observed_seps & set(spec.separations)):
        unmet.append("separation")
        reasons.append(
            f"Requires separation in {list(spec.separations)}; observed {structure['separations']}."
        )

    if spec.accepted_axis_units and structure["record_kind"] == "dataset":
        matching_units = [
            str(entry["axis_unit"])
            for entry in structure["axes_and_units"]
            if entry.get("axis_unit") is not None
            and (not spec.separations or entry.get("separation") in spec.separations)
        ]
        if matching_units and not any(unit in spec.accepted_axis_units for unit in matching_units):
            unmet.append("axis_unit")
            reasons.append(
                f"Requires an axis_unit in {list(spec.accepted_axis_units)}; "
                f"observed {sorted(set(matching_units))}."
            )

    if unmet:
        return "not_applicable", {
            **base,
            "unmet_requirements": unmet,
            "reason": " ".join(reasons),
        }

    missing = [req for req in spec.required_context if not context_flags.get(req, False)]
    if missing:
        return "could_apply", {
            **base,
            "missing_requirements": missing,
            "reason": " ".join(_context_requirement_reason(req) for req in missing),
        }

    return "applicable", {
        **base,
        "matched_declaration": spec.as_declaration_dict(),
    }


def _build_next_in_workflow(
    structure: dict[str, Any],
    applicable: list[dict[str, Any]],
    could_apply: list[dict[str, Any]],
    task_focus: TaskFocus,
) -> list[dict[str, Any]]:
    """Derive deterministic workflow next steps from record_state and catalog stages."""
    applicable_by_name = {entry["tool"]: entry for entry in applicable}
    could_by_name = {entry["tool"]: entry for entry in could_apply}
    state = structure["record_state"]
    record_kind = structure["record_kind"]
    dims = set(structure["dimensionality"])
    seps = set(structure["separations"])

    candidates: list[tuple[str, str]] = []
    if record_kind == "dataset":
        candidates.append(
            ("measurement_inspect_dataset", "Inspect trace metadata, axes, units and annotations.")
        )
        if state["has_retained_source"]:
            candidates.append(
                ("measurement_read_source", "Inspect retained delimited source text and mapping.")
            )
        if "SEC" in seps and state["sec_analysis_count"] == 0:
            candidates.append(
                (
                    "measurement_analyze_sec",
                    "Compute relative SEC molecular-weight averages and distribution.",
                )
            )
        if state["chromatogram_analysis_count"] == 0:
            candidates.append(
                (
                    "measurement_analyze_chromatogram",
                    "Run baseline/smoothing/peak integration on a 1D trace.",
                )
            )
        else:
            candidates.append(
                (
                    "measurement_get_chromatogram_evidence",
                    "Capture linked raw/processed trace and peak evidence.",
                )
            )
            if state["quantifiable_peak_count"] > 0:
                candidates.append(
                    (
                        "measurement_quantify_peak",
                        "Quantify a detected peak against calibration response standards.",
                    )
                )
        if state["chromatogram_batch_count"] == 0:
            candidates.append(
                (
                    "measurement_create_chromatogram_batch",
                    "Create a frozen chromatogram batch for multi-trace processing.",
                )
            )
        else:
            candidates.append(
                (
                    "measurement_get_chromatogram_batch",
                    "Inspect status, revision and item summary of an existing chromatogram batch.",
                )
            )
            if state["chromatogram_batch_run_count"] == 0:
                candidates.append(
                    (
                        "measurement_run_chromatogram_batch",
                        "Execute pending items in the chromatogram batch.",
                    )
                )
            else:
                candidates.append(
                    (
                        "measurement_get_chromatogram_batch_run",
                        "Inspect status and per-item outcomes of a chromatogram batch run.",
                    )
                )
            candidates.append(
                (
                    "measurement_export_chromatogram_batch",
                    "Capture a portable snapshot of a quiescent chromatogram batch.",
                )
            )
        if state["sec_analysis_count"] >= 1 and state["owner_sec_analysis_count"] >= 2:
            candidates.append(
                (
                    "measurement_compare_sec",
                    "Compare completed SEC analyses and check comparability flags.",
                )
            )
        if state["analysis_count"] > 0:
            candidates.append(
                (
                    "measurement_get_analysis",
                    "Inspect compact summary, diagnostics and provenance of completed analyses.",
                )
            )
            candidates.append(
                (
                    "measurement_read_analysis_data",
                    "Read bounded pages of peaks, processed trace or SEC distribution.",
                )
            )
    elif record_kind == "acquisition":
        candidates.append(
            (
                "measurement_get_acquisition",
                "Inspect streams, channels, arrays, scan counts and provenance.",
            )
        )
        if "2d_array" in dims:
            candidates.append(
                (
                    "measurement_read_dad_plane",
                    "Read bounded time-wavelength slices and source rows from the 2D array.",
                )
            )
        if "ms_scans" in dims:
            if state["ms_trace_count"] == 0:
                candidates.append(
                    (
                        "measurement_extract_ms_trace",
                        "Extract a bounded centroid XIC from the MS scan stream.",
                    )
                )
            else:
                candidates.append(
                    (
                        "measurement_get_ms_trace",
                        "Inspect metadata and provenance of extracted MS traces.",
                    )
                )
                candidates.append(
                    (
                        "measurement_read_ms_trace",
                        "Read bounded XIC points and linked source scan rows.",
                    )
                )

    steps: list[dict[str, Any]] = []
    for tool_name, reason in candidates:
        entry = applicable_by_name.get(tool_name)
        if entry is not None:
            if task_focus != "any" and not entry["matches_task_focus"]:
                continue
            steps.append(
                {
                    "workflow_stage": entry["workflow_stage"],
                    "tool": tool_name,
                    "tool_group": entry["tool_group"],
                    "enabled_in_deployment": entry["enabled_in_deployment"],
                    "status": "ready",
                    "missing_requirements": [],
                    "reason": reason,
                }
            )
            continue
        pending = could_by_name.get(tool_name)
        if pending is not None:
            if task_focus != "any" and not pending["matches_task_focus"]:
                continue
            steps.append(
                {
                    "workflow_stage": pending["workflow_stage"],
                    "tool": tool_name,
                    "tool_group": pending["tool_group"],
                    "enabled_in_deployment": pending["enabled_in_deployment"],
                    "status": "needs_context",
                    "missing_requirements": pending["missing_requirements"],
                    "reason": pending["reason"],
                }
            )
    return steps


def applicable_tools_for_record(
    owner: str,
    record_id: str,
    *,
    record_kind: ApplicabilityRecordKind = "dataset",
    context: ApplicabilityContext | None = None,
    enabled_groups: Iterable[str] | None = None,
    backend_capabilities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate catalog tool applicability for an owned dataset or acquisition."""
    ctx = context or ApplicabilityContext()
    active_groups = (
        tool_catalog.configured_groups() if enabled_groups is None else frozenset(enabled_groups)
    )

    with registry_connection() as con:
        if record_kind == "dataset":
            digest, structure = _dataset_structure(con, owner, record_id)
        elif record_kind == "acquisition":
            digest, structure = _acquisition_structure(con, owner, record_id)
        else:
            raise ValueError("Unsupported record_kind; expected 'dataset' or 'acquisition'")

    observed_roles = set(structure["sample_roles"])
    if ctx.sample_roles:
        observed_roles.update(ctx.sample_roles)
    if ctx.has_blank is True:
        observed_roles.add("blank")
    if ctx.has_calibration is True:
        observed_roles.add("standard")
    structure["sample_roles"] = sorted(observed_roles)

    effective_axis_unit = (
        structure["has_observed_axis_unit"] if ctx.has_axis_unit is None else ctx.has_axis_unit
    )
    effective_signal_unit = (
        structure["has_observed_signal_unit"]
        if ctx.has_signal_unit is None
        else ctx.has_signal_unit
    )
    state = structure["record_state"]
    context_flags = {
        "calibration": ctx.has_calibration is True,
        "blank": ctx.has_blank is True or "blank" in observed_roles,
        "axis_unit": bool(effective_axis_unit),
        "signal_unit": bool(effective_signal_unit),
        "retained_source": bool(state["has_retained_source"]),
        "prior_analysis": state["analysis_count"] >= 1,
        "prior_chromatogram_analysis": state["chromatogram_analysis_count"] >= 1,
        "prior_quantifiable_peak": state["quantifiable_peak_count"] >= 1,
        "prior_sec_analyses": (
            state["sec_analysis_count"] >= 1 and state["owner_sec_analysis_count"] >= 2
        ),
        "prior_ms_trace": state["ms_trace_count"] >= 1,
        "chromatogram_batch": state["chromatogram_batch_count"] >= 1,
        "prior_chromatogram_batch_run": state["chromatogram_batch_run_count"] >= 1,
        "captured_batch_export": state["captured_batch_export_count"] >= 1,
        "captured_chromatogram_evidence": state["captured_chromatogram_evidence_count"] >= 1,
    }

    applicable: list[dict[str, Any]] = []
    could_apply: list[dict[str, Any]] = []
    not_applicable: list[dict[str, Any]] = []

    for tool_name, group in tool_catalog.TOOL_GROUP_BY_NAME.items():
        spec = tool_catalog.tool_applicability(tool_name)
        bucket, item = _evaluate_tool(
            tool_name,
            group,
            spec,
            structure=structure,
            context_flags=context_flags,
            enabled_groups=active_groups,
            task_focus=ctx.task_focus,
        )
        if bucket == "applicable":
            applicable.append(item)
        elif bucket == "could_apply":
            could_apply.append(item)
        else:
            not_applicable.append(item)

    next_in_workflow = _build_next_in_workflow(structure, applicable, could_apply, ctx.task_focus)
    backend_info = (
        dict(backend_capabilities)
        if backend_capabilities is not None
        else {
            "source": "static_deployment_config",
            "r_executable_configured": bool(os.environ.get("MEASURE_MCP_R")),
            "r_backend_required_applicable_tools": [
                entry["tool"] for entry in applicable if entry["requires_r_backend"]
            ],
        }
    )

    return {
        "profile": APPLICABILITY_PROFILE,
        "scope_notice": SCOPE_NOTICE,
        "ordering_policy": ORDERING_POLICY,
        "determinism": {
            "record_kind": record_kind,
            "record_id": record_id,
            "catalog_id": vocabularies.catalog_id(record_kind, record_id),
            "input_sha256": digest,
            "catalog_version": tool_catalog.TOOL_CATALOG_VERSION,
            "enabled_tool_groups": sorted(active_groups),
            "backend_capabilities": backend_info,
        },
        "observed_structure": {
            "record_kind": structure["record_kind"],
            "title": structure["title"],
            "dimensionality": structure["dimensionality"],
            "separations": structure["separations"],
            "detectors": structure["detectors"],
            "channels": structure["channels"],
            "axes_and_units": structure["axes_and_units"],
            "sample_roles": structure["sample_roles"],
            "annotation_revision": structure["annotation_revision"],
            "vocabulary_terms": structure["vocabulary_terms"],
            "record_state": structure["record_state"],
        },
        "declared_context": {
            "has_calibration": ctx.has_calibration,
            "has_blank": ctx.has_blank,
            "has_axis_unit": effective_axis_unit,
            "has_signal_unit": effective_signal_unit,
            "sample_roles": ctx.sample_roles,
            "task_focus": ctx.task_focus,
        },
        "deployment_filter": {
            "enabled_tool_groups": sorted(active_groups),
            "applicable_enabled_count": sum(
                1 for item in applicable if item["enabled_in_deployment"]
            ),
            "applicable_disabled_count": sum(
                1 for item in applicable if not item["enabled_in_deployment"]
            ),
        },
        "applicable": applicable,
        "could_apply": could_apply,
        "not_applicable": not_applicable,
        "next_in_workflow": next_in_workflow,
    }


__all__ = [
    "APPLICABILITY_PROFILE",
    "ORDERING_POLICY",
    "SCOPE_NOTICE",
    "ApplicabilityContext",
    "ApplicabilityRecordKind",
    "SampleRole",
    "TaskFocus",
    "applicable_tools_for_record",
]
