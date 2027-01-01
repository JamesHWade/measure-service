"""Versioned MCP tool groups and bounded schema-profile helpers.

The catalog is deliberately independent of MCP server internals. A server can
use :func:`enabled` before identity resolution, and can use
:func:`decorate_tool` when returning registered tools to add the stable group
hint to ``Tool._meta``.
"""

from __future__ import annotations

import copy
import json
import math
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal, TypeVar

TOOL_CATALOG_VERSION = "1.0"
TOOL_GROUPS = (
    "discovery",
    "traces",
    "ms",
    "dad",
    "sec",
    "nmr",
    "batches",
    "evidence",
    "experiments",
    "methods",
    "observations",
    "retention",
    "campaigns",
)
# Named selections accepted in place of a JSON array. ``core`` covers importing,
# processing and analyzing traces, including SEC.
TOOL_SETS = MappingProxyType(
    {
        "core": ("discovery", "traces", "sec", "evidence"),
        "all": TOOL_GROUPS,
    }
)
TOOL_GROUP_META_KEY = "measure_service/tool_group"
TOOL_GROUPS_ENV = "MEASURE_MCP_TOOL_GROUPS"
TOOL_SCHEMA_PROFILE_ENV = "MEASURE_MCP_TOOL_SCHEMA_PROFILE"
CANONICAL_SCHEMA_PROFILE = "canonical"
FUNCTION_HOST_SCHEMA_PROFILE = "function-host/1"
_MAX_GROUP_SELECTION_BYTES = 1_024

_CATALOG_ROWS = (
    ("measurement_registry_capabilities", "discovery"),
    ("measurement_method_capabilities", "discovery"),
    ("measurement_capabilities", "discovery"),
    ("measurement_annotate_record", "discovery"),
    ("measurement_get_record_annotations", "discovery"),
    ("measurement_lookup_by_term", "discovery"),
    ("measurement_applicable_tools", "discovery"),
    ("measurement_validate_method", "methods"),
    ("measurement_register_method", "methods"),
    ("measurement_get_method", "methods"),
    ("measurement_list_methods", "methods"),
    ("measurement_create_experiment", "experiments"),
    ("measurement_get_experiment", "experiments"),
    ("measurement_supersede_experiment", "experiments"),
    ("measurement_get_experiment_design_lineage", "experiments"),
    ("measurement_list_experiments", "experiments"),
    ("measurement_record_attempt", "experiments"),
    ("measurement_revise_attempt", "experiments"),
    ("measurement_get_attempt", "experiments"),
    ("measurement_list_attempts", "experiments"),
    ("measurement_record_results", "experiments"),
    ("measurement_get_result", "experiments"),
    ("measurement_list_results", "experiments"),
    ("measurement_preview_result_table", "experiments"),
    ("measurement_import_result_table", "experiments"),
    ("measurement_get_result_table_import", "experiments"),
    ("measurement_read_result_table_rows", "evidence"),
    ("measurement_read_result_table_source", "evidence"),
    ("measurement_register_specimen", "experiments"),
    ("measurement_get_specimen", "experiments"),
    ("measurement_list_specimens", "experiments"),
    ("measurement_create_evidence_snapshot", "experiments"),
    ("measurement_get_evidence_snapshot", "experiments"),
    ("measurement_read_evidence_snapshot_members", "experiments"),
    ("measurement_list_evidence_snapshots", "experiments"),
    ("measurement_register_observation_contract", "observations"),
    ("measurement_get_observation_contract", "observations"),
    ("measurement_evaluate_observation", "observations"),
    ("measurement_get_observation", "observations"),
    ("measurement_create_observation_snapshot", "observations"),
    ("measurement_get_observation_snapshot", "observations"),
    ("measurement_register_retention_model", "retention"),
    ("measurement_get_retention_model", "retention"),
    ("measurement_predict_retention", "retention"),
    ("measurement_get_retention_prediction", "retention"),
    ("measurement_register_gaussian_producer", "observations"),
    ("measurement_get_gaussian_producer", "observations"),
    ("measurement_record_gaussian_observation", "observations"),
    ("measurement_get_gaussian_observation", "observations"),
    ("measurement_register_campaign_protocol", "campaigns"),
    ("measurement_get_campaign_protocol", "campaigns"),
    ("measurement_create_campaign", "campaigns"),
    ("measurement_get_campaign", "campaigns"),
    ("measurement_get_campaign_suggestion_attempt", "campaigns"),
    ("measurement_list_campaign_suggestion_attempts", "campaigns"),
    ("measurement_abandon_campaign_suggestion_attempt", "campaigns"),
    ("measurement_suggest_campaign", "campaigns"),
    ("measurement_get_campaign_proposal", "campaigns"),
    ("measurement_consume_campaign_snapshot", "campaigns"),
    ("measurement_get_campaign_consumption", "campaigns"),
    ("measurement_read_dad_plane", "dad"),
    ("measurement_analyze_dad", "dad"),
    ("measurement_register_acquisition", "ms"),
    ("measurement_get_acquisition", "ms"),
    ("measurement_extract_ms_trace", "ms"),
    ("measurement_get_ms_trace", "ms"),
    ("measurement_read_ms_trace", "ms"),
    ("measurement_register_dataset", "traces"),
    ("measurement_register_csv", "traces"),
    ("measurement_register_wide_csv", "traces"),
    ("measurement_register_long_csv", "traces"),
    ("measurement_list_local_files", "traces"),
    ("measurement_register_local_files", "traces"),
    ("measurement_process_dataset", "traces"),
    ("measurement_inspect_dataset", "traces"),
    ("measurement_read_source", "evidence"),
    ("measurement_create_chromatogram_batch", "batches"),
    ("measurement_get_chromatogram_batch", "batches"),
    ("measurement_export_chromatogram_batch", "batches"),
    ("measurement_read_chromatogram_batch_export", "batches"),
    ("measurement_get_analytical_import", "batches"),
    ("measurement_read_chromatogram_batch_items", "batches"),
    ("measurement_read_chromatogram_batch_attempts", "batches"),
    ("measurement_read_chromatogram_batch_control_events", "batches"),
    ("measurement_run_chromatogram_batch", "batches"),
    ("measurement_get_chromatogram_batch_run", "batches"),
    ("measurement_cancel_chromatogram_batch", "batches"),
    ("measurement_recover_chromatogram_batch", "batches"),
    ("measurement_retry_chromatogram_batch_items", "batches"),
    ("measurement_quantify_chromatogram_batch", "batches"),
    ("measurement_save_batch_quantitation", "batches"),
    ("measurement_get_batch_quantitation", "batches"),
    ("measurement_list_batch_quantitations", "batches"),
    ("measurement_correspond_peaks", "batches"),
    ("measurement_save_batch_correspondence", "batches"),
    ("measurement_get_batch_correspondence", "batches"),
    ("measurement_list_batch_correspondences", "batches"),
    ("measurement_analyze_chromatogram", "traces"),
    ("measurement_analyze_sec", "sec"),
    ("measurement_analyze_sec_mals", "sec"),
    ("measurement_quantify_peak", "traces"),
    ("measurement_get_chromatogram_evidence", "evidence"),
    ("measurement_read_chromatogram_evidence", "evidence"),
    ("measurement_get_analysis", "traces"),
    ("measurement_compare_sec", "sec"),
    ("measurement_read_analysis_data", "evidence"),
    ("measurement_nmr_capabilities", "nmr"),
    ("measurement_nmr_validate_candidates", "nmr"),
    ("measurement_nmr_verify_candidates", "nmr"),
    ("measurement_nmr_get_session", "nmr"),
    ("measurement_nmr_compare_isomers", "nmr"),
    ("measurement_nmr_predict_2d_discriminators", "nmr"),
    ("measurement_nmr_register_1d_spectrum", "nmr"),
    ("measurement_nmr_inspect_window", "nmr"),
    ("measurement_nmr_revise_peaks", "nmr"),
    ("measurement_nmr_register_2d_plane", "nmr"),
    ("measurement_nmr_register_modality_evidence", "nmr"),
    ("measurement_nmr_verify_multimodal", "nmr"),
    ("measurement_nmr_diagnose_residuals", "nmr"),
    ("measurement_nmr_refine_candidates", "nmr"),
    ("measurement_nmr_consensus_rank", "nmr"),
    ("measurement_nmr_import_evidence_bundle", "nmr"),
    ("measurement_nmr_export_report", "nmr"),
)


def _build_registry(rows: Iterable[tuple[str, str]]) -> Mapping[str, str]:
    registry: dict[str, str] = {}
    for name, group in rows:
        if group not in TOOL_GROUPS:
            raise RuntimeError("Tool catalog contains an unknown group")
        if name in registry:
            raise RuntimeError("Tool catalog contains a duplicate tool name")
        registry[name] = group
    return MappingProxyType(registry)


TOOL_GROUP_BY_NAME = _build_registry(_CATALOG_ROWS)


ApplicabilityScope = Literal["data_record", "workflow_registry", "discovery"]
WorkflowStage = Literal[
    "discover", "register", "inspect", "analyze", "evidence", "compare", "manage"
]


@dataclass(frozen=True)
class ToolApplicability:
    """Declarative structural applicability requirements for one cataloged tool.

    Applicability is strictly structural and workflow-based; it does not assert
    scientific appropriateness for a particular question.
    """

    scope: ApplicabilityScope
    workflow_stage: WorkflowStage
    declaration: str
    accepted_record_kinds: tuple[str, ...] = ()
    dimensionality: tuple[str, ...] = ()
    separations: tuple[str, ...] = ()
    accepted_axis_units: tuple[str, ...] = ()
    required_context: tuple[str, ...] = ()
    requires_r_backend: bool = False
    backend_step: str | None = None
    task_categories: tuple[str, ...] = ()

    def as_declaration_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope,
            "workflow_stage": self.workflow_stage,
            "accepted_record_kinds": list(self.accepted_record_kinds),
            "dimensionality": list(self.dimensionality),
            "separations": list(self.separations),
            "accepted_axis_units": list(self.accepted_axis_units),
            "required_context": list(self.required_context),
            "requires_r_backend": self.requires_r_backend,
            "backend_step": self.backend_step,
            "task_categories": list(self.task_categories),
            "summary": self.declaration,
        }


def _registry_tool(
    group_label: str,
    stage: WorkflowStage = "manage",
    *,
    declaration: str | None = None,
    requires_r_backend: bool = False,
) -> ToolApplicability:
    return ToolApplicability(
        scope="workflow_registry",
        workflow_stage=stage,
        declaration=declaration
        or f"Operates on {group_label} records rather than directly on a registered dataset or acquisition.",
        requires_r_backend=requires_r_backend,
    )


_APPLICABILITY_SPECS: dict[str, ToolApplicability] = {
    # Discovery
    "measurement_registry_capabilities": ToolApplicability(
        scope="discovery",
        workflow_stage="discover",
        declaration="Reports service registry, vocabulary and record-store capabilities without R.",
        task_categories=("inspect",),
    ),
    "measurement_method_capabilities": ToolApplicability(
        scope="discovery",
        workflow_stage="discover",
        declaration="Reports executable chromatography method validation capabilities without R.",
        task_categories=("inspect",),
    ),
    "measurement_capabilities": ToolApplicability(
        scope="discovery",
        workflow_stage="discover",
        declaration="Reports installed R backend, measure/measure.sec versions and capabilities.",
        requires_r_backend=True,
        task_categories=("inspect",),
    ),
    "measurement_annotate_record": ToolApplicability(
        scope="data_record",
        workflow_stage="inspect",
        accepted_record_kinds=("dataset", "acquisition"),
        declaration="Appends validated published-vocabulary terms to an owned dataset or acquisition.",
        task_categories=("inspect",),
    ),
    "measurement_get_record_annotations": ToolApplicability(
        scope="data_record",
        workflow_stage="inspect",
        accepted_record_kinds=("dataset", "acquisition"),
        declaration="Reads declared published-vocabulary annotations and revision history for an owned record.",
        task_categories=("inspect", "evidence"),
    ),
    "measurement_lookup_by_term": ToolApplicability(
        scope="discovery",
        workflow_stage="discover",
        declaration="Finds caller-owned records by exact declared vocabulary term.",
        task_categories=("inspect",),
    ),
    "measurement_applicable_tools": ToolApplicability(
        scope="data_record",
        workflow_stage="discover",
        accepted_record_kinds=("dataset", "acquisition"),
        declaration="Reports structurally applicable tools and workflow next steps for an owned dataset or acquisition.",
        task_categories=("inspect",),
    ),
    # Methods
    "measurement_validate_method": _registry_tool("LC method"),
    "measurement_register_method": _registry_tool("LC method", "register"),
    "measurement_get_method": _registry_tool("LC method", "inspect"),
    "measurement_list_methods": _registry_tool("LC method", "inspect"),
    # Experiments & result tables
    "measurement_create_experiment": _registry_tool("experiment design", "register"),
    "measurement_get_experiment": _registry_tool("experiment design", "inspect"),
    "measurement_supersede_experiment": _registry_tool("experiment design"),
    "measurement_get_experiment_design_lineage": _registry_tool("experiment design", "evidence"),
    "measurement_list_experiments": _registry_tool("experiment design", "inspect"),
    "measurement_record_attempt": _registry_tool("experiment attempt", "register"),
    "measurement_revise_attempt": _registry_tool("experiment attempt"),
    "measurement_get_attempt": _registry_tool("experiment attempt", "inspect"),
    "measurement_list_attempts": _registry_tool("experiment attempt", "inspect"),
    "measurement_record_results": _registry_tool("experiment result", "register"),
    "measurement_get_result": _registry_tool("experiment result", "inspect"),
    "measurement_list_results": _registry_tool("experiment result", "inspect"),
    "measurement_preview_result_table": _registry_tool("mapped result table", "inspect"),
    "measurement_import_result_table": _registry_tool("mapped result table", "register"),
    "measurement_get_result_table_import": _registry_tool("mapped result table", "inspect"),
    "measurement_read_result_table_rows": _registry_tool("mapped result table", "evidence"),
    "measurement_read_result_table_source": _registry_tool("mapped result table", "evidence"),
    "measurement_register_specimen": _registry_tool("specimen or aliquot", "register"),
    "measurement_get_specimen": _registry_tool("specimen or aliquot", "inspect"),
    "measurement_list_specimens": _registry_tool("specimen or aliquot", "inspect"),
    "measurement_create_evidence_snapshot": _registry_tool(
        "immutable evidence snapshot", "register"
    ),
    "measurement_get_evidence_snapshot": _registry_tool("immutable evidence snapshot", "evidence"),
    "measurement_read_evidence_snapshot_members": _registry_tool(
        "immutable evidence snapshot", "evidence"
    ),
    "measurement_list_evidence_snapshots": _registry_tool("immutable evidence snapshot", "inspect"),
    # Observations & Gaussian producers
    "measurement_register_observation_contract": _registry_tool("observation contract", "register"),
    "measurement_get_observation_contract": _registry_tool("observation contract", "inspect"),
    "measurement_evaluate_observation": _registry_tool("analytical observation", "analyze"),
    "measurement_get_observation": _registry_tool("analytical observation", "inspect"),
    "measurement_create_observation_snapshot": _registry_tool("observation snapshot", "register"),
    "measurement_get_observation_snapshot": _registry_tool("observation snapshot", "inspect"),
    "measurement_register_gaussian_producer": _registry_tool("Gaussian producer", "register"),
    "measurement_get_gaussian_producer": _registry_tool("Gaussian producer", "inspect"),
    "measurement_record_gaussian_observation": _registry_tool("Gaussian observation", "register"),
    "measurement_get_gaussian_observation": _registry_tool("Gaussian observation", "inspect"),
    # Retention
    "measurement_register_retention_model": _registry_tool("ideal retention model", "register"),
    "measurement_get_retention_model": _registry_tool("ideal retention model", "inspect"),
    "measurement_predict_retention": _registry_tool("ideal retention model", "analyze"),
    "measurement_get_retention_prediction": _registry_tool("ideal retention prediction", "inspect"),
    # Campaigns
    "measurement_register_campaign_protocol": _registry_tool("synthetic campaign", "register"),
    "measurement_get_campaign_protocol": _registry_tool("synthetic campaign", "inspect"),
    "measurement_create_campaign": _registry_tool("synthetic campaign", "register"),
    "measurement_get_campaign": _registry_tool("synthetic campaign", "inspect"),
    "measurement_get_campaign_suggestion_attempt": _registry_tool("synthetic campaign", "inspect"),
    "measurement_list_campaign_suggestion_attempts": _registry_tool(
        "synthetic campaign", "inspect"
    ),
    "measurement_abandon_campaign_suggestion_attempt": _registry_tool("synthetic campaign"),
    "measurement_suggest_campaign": _registry_tool("synthetic campaign", "analyze"),
    "measurement_get_campaign_proposal": _registry_tool("synthetic campaign", "inspect"),
    "measurement_consume_campaign_snapshot": _registry_tool("synthetic campaign"),
    "measurement_get_campaign_consumption": _registry_tool("synthetic campaign", "inspect"),
    # DAD 2D array acquisition
    "measurement_read_dad_plane": ToolApplicability(
        scope="data_record",
        workflow_stage="analyze",
        accepted_record_kinds=("acquisition",),
        dimensionality=("2d_array",),
        requires_r_backend=True,
        backend_step="read_measure_acquisition",
        task_categories=("dad",),
        declaration="Reads bounded time-wavelength slices and source rows from a native 2D DAD/PDA array acquisition.",
    ),
    "measurement_analyze_dad": ToolApplicability(
        scope="data_record",
        workflow_stage="analyze",
        accepted_record_kinds=("acquisition",),
        dimensionality=("2d_array",),
        requires_r_backend=True,
        backend_step="measure_dad_deconvolve",
        task_categories=("dad",),
        declaration="Runs noise-calibrated DAD spectral purity, EFA rank analysis, and 2D BEMG/MCR-ALS multi-component deconvolution on an owned 2D array.",
    ),
    # Native MS acquisitions
    "measurement_register_acquisition": _registry_tool(
        "unregistered native acquisition bundle",
        "register",
        declaration="Registers a new native CSV/TSV acquisition bundle; not applied to an already-registered record.",
        requires_r_backend=True,
    ),
    "measurement_get_acquisition": ToolApplicability(
        scope="data_record",
        workflow_stage="inspect",
        accepted_record_kinds=("acquisition",),
        task_categories=("inspect", "ms", "dad"),
        declaration="Inspects streams, channels, arrays, scan counts and provenance of a registered native acquisition.",
    ),
    "measurement_extract_ms_trace": ToolApplicability(
        scope="data_record",
        workflow_stage="analyze",
        accepted_record_kinds=("acquisition",),
        dimensionality=("ms_scans",),
        requires_r_backend=True,
        backend_step="read_measure_acquisition",
        task_categories=("ms",),
        declaration="Extracts a bounded centroid extracted-ion chromatogram (XIC) from a native MS scan acquisition.",
    ),
    "measurement_get_ms_trace": ToolApplicability(
        scope="data_record",
        workflow_stage="evidence",
        accepted_record_kinds=("acquisition",),
        dimensionality=("ms_scans",),
        required_context=("prior_ms_trace",),
        task_categories=("ms", "evidence"),
        declaration="Retrieves metadata and provenance for an MS trace extracted from a native MS acquisition.",
    ),
    "measurement_read_ms_trace": ToolApplicability(
        scope="data_record",
        workflow_stage="evidence",
        accepted_record_kinds=("acquisition",),
        dimensionality=("ms_scans",),
        required_context=("prior_ms_trace",),
        task_categories=("ms", "evidence"),
        declaration="Reads bounded trace points and contributing scan/source rows from an extracted MS trace.",
    ),
    # Scalar 1D trace datasets
    "measurement_register_dataset": _registry_tool(
        "unregistered scalar JSON dataset",
        "register",
        declaration="Registers a new scalar 1D trace dataset from JSON; not applied to an already-registered record.",
    ),
    "measurement_register_csv": _registry_tool(
        "unregistered single-channel CSV",
        "register",
        declaration="Registers a new scalar 1D trace dataset from CSV/TSV text; not applied to an already-registered record.",
    ),
    "measurement_register_wide_csv": _registry_tool(
        "unregistered wide CSV",
        "register",
        declaration="Registers a new multi-channel wide CSV/TSV dataset; not applied to an already-registered record.",
    ),
    "measurement_register_long_csv": _registry_tool(
        "unregistered grouped-long CSV",
        "register",
        declaration="Registers a new grouped-long CSV/TSV dataset; not applied to an already-registered record.",
    ),
    "measurement_list_local_files": _registry_tool(
        "operator-approved local folder",
        "discover",
        declaration="Lists instrument files in operator-approved local folders for a stdio client.",
    ),
    "measurement_register_local_files": _registry_tool(
        "operator-approved local folder",
        "register",
        declaration="Registers 1D traces from operator-approved local instrument files with their digests.",
        requires_r_backend=True,
    ),
    "measurement_process_dataset": ToolApplicability(
        scope="data_record",
        workflow_stage="process",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        task_categories=("chromatogram", "sec"),
        requires_r_backend=True,
        declaration="Applies fixed preprocessing steps to the 1D traces of a dataset and registers the result as a new dataset.",
    ),
    "measurement_inspect_dataset": ToolApplicability(
        scope="data_record",
        workflow_stage="inspect",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        task_categories=("inspect", "chromatogram", "sec"),
        declaration="Inspects traces, sample/injection identities, axis/signal units and declared annotations of a 1D dataset.",
    ),
    "measurement_read_source": ToolApplicability(
        scope="data_record",
        workflow_stage="evidence",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("retained_source",),
        task_categories=("evidence", "inspect"),
        declaration="Reads bounded pages of retained delimited source text and column mapping for a CSV/TSV-imported dataset.",
    ),
    # Analytical batches (operating over 1D scalar datasets)
    "measurement_create_chromatogram_batch": ToolApplicability(
        scope="data_record",
        workflow_stage="analyze",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        task_categories=("batch", "chromatogram"),
        declaration="Declares a frozen chromatogram processing batch referencing owned 1D dataset traces.",
    ),
    "measurement_get_chromatogram_batch": ToolApplicability(
        scope="data_record",
        workflow_stage="inspect",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("chromatogram_batch",),
        task_categories=("batch",),
        declaration="Reads status, revision and item summary of an existing chromatogram batch.",
    ),
    "measurement_export_chromatogram_batch": ToolApplicability(
        scope="data_record",
        workflow_stage="evidence",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("chromatogram_batch",),
        task_categories=("batch", "evidence"),
        declaration="Captures a portable snapshot of a quiescent chromatogram batch.",
    ),
    "measurement_read_chromatogram_batch_export": ToolApplicability(
        scope="data_record",
        workflow_stage="evidence",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("chromatogram_batch", "captured_batch_export"),
        task_categories=("batch", "evidence"),
        declaration="Reads bounded bytes of a captured chromatogram batch snapshot.",
    ),
    "measurement_get_analytical_import": _registry_tool("analytical snapshot import", "inspect"),
    "measurement_read_chromatogram_batch_items": ToolApplicability(
        scope="data_record",
        workflow_stage="evidence",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("chromatogram_batch",),
        task_categories=("batch", "evidence"),
        declaration="Reads bounded item states and linked analyses for a chromatogram batch.",
    ),
    "measurement_read_chromatogram_batch_attempts": ToolApplicability(
        scope="data_record",
        workflow_stage="evidence",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("chromatogram_batch",),
        task_categories=("batch", "evidence"),
        declaration="Reads bounded worker execution attempts for a chromatogram batch.",
    ),
    "measurement_read_chromatogram_batch_control_events": ToolApplicability(
        scope="data_record",
        workflow_stage="evidence",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("chromatogram_batch",),
        task_categories=("batch", "evidence"),
        declaration="Reads bounded lifecycle control events for a chromatogram batch.",
    ),
    "measurement_run_chromatogram_batch": ToolApplicability(
        scope="data_record",
        workflow_stage="analyze",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("chromatogram_batch",),
        requires_r_backend=True,
        backend_step="step_measure_peaks_detect",
        task_categories=("batch", "chromatogram"),
        declaration="Executes pending items in a declared chromatogram batch using the R backend.",
    ),
    "measurement_get_chromatogram_batch_run": ToolApplicability(
        scope="data_record",
        workflow_stage="inspect",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("chromatogram_batch", "prior_chromatogram_batch_run"),
        task_categories=("batch",),
        declaration="Reads status and per-item outcomes of a chromatogram batch run.",
    ),
    "measurement_cancel_chromatogram_batch": ToolApplicability(
        scope="data_record",
        workflow_stage="manage",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("chromatogram_batch",),
        task_categories=("batch",),
        declaration="Requests cancellation of pending work in a chromatogram batch.",
    ),
    "measurement_recover_chromatogram_batch": ToolApplicability(
        scope="data_record",
        workflow_stage="manage",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("chromatogram_batch",),
        task_categories=("batch",),
        declaration="Recovers stale claims in a chromatogram batch after worker interruption.",
    ),
    "measurement_retry_chromatogram_batch_items": ToolApplicability(
        scope="data_record",
        workflow_stage="manage",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("chromatogram_batch",),
        task_categories=("batch",),
        declaration="Re-queues eligible failed items in a chromatogram batch.",
    ),
    "measurement_quantify_chromatogram_batch": ToolApplicability(
        scope="data_record",
        workflow_stage="analyze",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        separations=("LC", "GC", "CE", "other"),
        required_context=("chromatogram_batch", "calibration"),
        requires_r_backend=True,
        backend_step="measure_quantify_batch",
        task_categories=("quantitation", "batch", "chromatogram"),
        declaration="Calibrates one analyte from a batch's declared standards and calculates its unknown, blank and QC injections.",
    ),
    "measurement_save_batch_quantitation": _registry_tool(
        "batch quantitation",
        "analyze",
        declaration="Quantifies a chromatogram batch and stores the result as the analyte's next revision.",
        requires_r_backend=True,
    ),
    "measurement_get_batch_quantitation": _registry_tool("batch quantitation", "inspect"),
    "measurement_list_batch_quantitations": _registry_tool("batch quantitation", "inspect"),
    "measurement_correspond_peaks": _registry_tool(
        "cross-run chromatographic peak correspondence",
        "analyze",
        declaration="Links peaks or deconvolved components across multiple runs using RT and spectral evidence, preserving elution-order swaps and ambiguity.",
        requires_r_backend=True,
    ),
    "measurement_save_batch_correspondence": _registry_tool(
        "batch peak correspondence",
        "analyze",
        declaration="Matches caller-supplied peaks across batch injections and stores one assignment revision.",
        requires_r_backend=True,
    ),
    "measurement_get_batch_correspondence": _registry_tool("batch peak correspondence", "inspect"),
    "measurement_list_batch_correspondences": _registry_tool(
        "batch peak correspondence", "inspect"
    ),
    # 1D chromatogram, SEC, quantitation and analysis evidence
    "measurement_analyze_chromatogram": ToolApplicability(
        scope="data_record",
        workflow_stage="analyze",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("axis_unit", "signal_unit"),
        requires_r_backend=True,
        backend_step="step_measure_peaks_detect",
        task_categories=("chromatogram",),
        declaration="Runs baseline correction, smoothing, peak detection and area integration on a 1D trace with declared units.",
    ),
    "measurement_analyze_sec": ToolApplicability(
        scope="data_record",
        workflow_stage="analyze",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        separations=("SEC",),
        accepted_axis_units=("min", "mL"),
        required_context=("calibration", "axis_unit", "signal_unit"),
        requires_r_backend=True,
        backend_step="step_sec_conventional_cal",
        task_categories=("sec",),
        declaration="Computes relative SEC molecular-weight averages and distributions on an SEC trace (axis in min or mL) using supplied calibration standards.",
    ),
    "measurement_analyze_sec_mals": ToolApplicability(
        scope="data_record",
        workflow_stage="analyze",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        separations=("SEC",),
        accepted_axis_units=("min", "mL"),
        required_context=("axis_unit", "signal_unit"),
        requires_r_backend=True,
        backend_step="step_sec_mals",
        task_categories=("sec",),
        declaration="Computes absolute SEC-MALS molecular-weight averages, multi-angle Rg (Zimm/Debye/Berry), conformation scaling, and ISO GUM uncertainty propagation on aligned SEC concentration and scattering traces.",
    ),
    "measurement_quantify_peak": ToolApplicability(
        scope="data_record",
        workflow_stage="analyze",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("prior_chromatogram_analysis", "prior_quantifiable_peak", "calibration"),
        requires_r_backend=True,
        backend_step="measure_calibration_fit",
        task_categories=("quantitation", "chromatogram"),
        declaration="Quantifies an integrated peak from a prior chromatogram analysis using caller-supplied response standards.",
    ),
    "measurement_get_chromatogram_evidence": ToolApplicability(
        scope="data_record",
        workflow_stage="evidence",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("prior_chromatogram_analysis",),
        task_categories=("evidence", "chromatogram"),
        declaration="Captures an immutable manifest linking raw trace, processed trace and peaks for a chromatogram analysis.",
    ),
    "measurement_read_chromatogram_evidence": ToolApplicability(
        scope="data_record",
        workflow_stage="evidence",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("prior_chromatogram_analysis", "captured_chromatogram_evidence"),
        task_categories=("evidence", "chromatogram"),
        declaration="Reads bounded trace or peak pages from a captured chromatogram evidence snapshot.",
    ),
    "measurement_get_analysis": ToolApplicability(
        scope="data_record",
        workflow_stage="evidence",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("prior_analysis",),
        task_categories=("evidence", "chromatogram", "sec"),
        declaration="Retrieves compact summary, diagnostics, method and provenance for a completed analysis on this dataset.",
    ),
    "measurement_compare_sec": ToolApplicability(
        scope="data_record",
        workflow_stage="compare",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        separations=("SEC",),
        required_context=("prior_sec_analyses",),
        task_categories=("sec", "evidence"),
        declaration="Compares molecular-weight averages and comparability flags across two completed SEC analyses.",
    ),
    "measurement_read_analysis_data": ToolApplicability(
        scope="data_record",
        workflow_stage="evidence",
        accepted_record_kinds=("dataset",),
        dimensionality=("1d_trace",),
        required_context=("prior_analysis",),
        task_categories=("evidence", "chromatogram", "sec"),
        declaration="Reads bounded pages of peaks, processed trace points or SEC distributions for a completed analysis.",
    ),
    # NMR structure verification sidecar
    "measurement_nmr_capabilities": ToolApplicability(
        scope="discovery",
        workflow_stage="discover",
        declaration="Reports optional NMR verification sidecar runtime, forward engines, blind isolation audit and 17-solvent registry without R.",
        task_categories=("inspect", "nmr"),
    ),
    "measurement_nmr_validate_candidates": _registry_tool(
        "NMR candidate structure",
        "inspect",
        declaration="Runs deterministic 25-gate RDKit chemistry/stereochemistry checks, topicity perception and structure standardization via the isolated NMR sidecar.",
    ),
    "measurement_nmr_verify_candidates": _registry_tool(
        "NMR verification session",
        "analyze",
        declaration="Runs zero-offset forward NMR simulation, Hungarian peak alignment and open-world Student-t confidence ranking, persisting immutable simulated evidence in SQLite.",
    ),
    "measurement_nmr_get_session": _registry_tool(
        "NMR verification session",
        "evidence",
        declaration="Retrieves an owner-scoped persisted NMR verification session, ranked evaluations, pairwise comparisons and provenance digests.",
    ),
    "measurement_nmr_compare_isomers": _registry_tool(
        "NMR isomer comparison",
        "compare",
        declaration="Runs pairwise rdFMCS localized divergence-locus parity analysis (Guardrails #1-#3) and six-part spectroscopic evidence summary between two isomers.",
    ),
    "measurement_nmr_predict_2d_discriminators": _registry_tool(
        "NMR prospective 2D prediction",
        "compare",
        declaration="Predicts coordinate-locked 2D COSY/HSQC/HMBC/NOESY correlations and discriminating cross-peak windows separating two candidate isomers.",
    ),
    "measurement_nmr_register_1d_spectrum": _registry_tool(
        "owned 1D NMR spectrum",
        "register",
        declaration="Registers an owned 1D NMR spectrum with referencing metadata, excluded solvent intervals, SHA-256 digests and an initial peak-list revision.",
    ),
    "measurement_nmr_inspect_window": _registry_tool(
        "owned 1D NMR ppm window",
        "evidence",
        declaration="Slices a bounded ppm window from an owned 1D NMR spectrum with Lorentzian deconvolution, residuals, saturation checks and masked exclusion guards.",
    ),
    "measurement_nmr_revise_peaks": _registry_tool(
        "1D NMR peak-list revision",
        "register",
        declaration="Appends an immutable analyst peak-list revision linked to an owned 1D NMR spectrum and inspected ppm window without overwriting history.",
    ),
    "measurement_nmr_register_2d_plane": _registry_tool(
        "owned 2D NMR correlation plane",
        "register",
        declaration="Registers an owned measured 2D NMR plane (COSY, edited HSQC, HMBC, NOESY) with explicit specimen linkage, sign convention and SHA-256 digests.",
    ),
    "measurement_nmr_register_modality_evidence": _registry_tool(
        "specimen-linked MS/IR evidence",
        "register",
        declaration="Registers specimen-linked HRMS or FTIR/Raman evidence (retaining explicit missing/failed acquisition states) for multimodal NMR verification.",
    ),
    "measurement_nmr_verify_multimodal": _registry_tool(
        "multimodal NMR verification",
        "analyze",
        declaration="Verifies candidate structures combining 1D NMR, measured 2D correlation planes and specimen-linked MS/IR constraints with strict specimen linkage.",
    ),
    "measurement_nmr_diagnose_residuals": _registry_tool(
        "NMR residual critique",
        "analyze",
        declaration="Diagnoses atom-localized 1H/13C, multiplicity, 2D phase, HRMS and FTIR/Raman mismatches for a candidate structure and returns chemical refinement hypotheses.",
    ),
    "measurement_nmr_refine_candidates": _registry_tool(
        "closed-loop NMR refinement",
        "analyze",
        declaration="Runs multi-round blind verify, residual diagnosis and formula-preserving constitutional/stereochemical mutation refinement over seed candidates.",
    ),
    "measurement_nmr_consensus_rank": _registry_tool(
        "multi-agent NMR consensus ranking",
        "analyze",
        declaration="Ranks multi-agent NMR candidate pools using Layer-2 verification, six-axis E_pat pattern scores, 13C OOD epistemic calibration, SP1/Psi consensus scoring and Deeper Search escalation diagnostics.",
    ),
    "measurement_nmr_import_evidence_bundle": _registry_tool(
        "measure-nmr-evidence/1 bundle",
        "register",
        declaration="Atomically ingests a digest-pinned measure-nmr-evidence/1 JSON bundle from R measure, registering all nested 1D spectra and 2D planes under one specimen_id.",
    ),
    "measurement_nmr_export_report": _registry_tool(
        "offline HTML NMR audit report",
        "evidence",
        declaration="Renders a self-contained zero-dependency offline HTML verification audit report with SVG spectra, measured windows, 2D maps and SHA-256 provenance from an owned evaluation.",
    ),
}


def _build_applicability_registry(
    specs: Mapping[str, ToolApplicability],
    known_tools: Mapping[str, str],
) -> Mapping[str, ToolApplicability]:
    if set(specs) != set(known_tools):
        missing = sorted(set(known_tools) - set(specs))
        extra = sorted(set(specs) - set(known_tools))
        raise RuntimeError(
            f"Tool applicability metadata does not match catalog (missing={missing}, extra={extra})"
        )
    ordered = {name: specs[name] for name in known_tools}
    return MappingProxyType(ordered)


TOOL_APPLICABILITY_BY_NAME = _build_applicability_registry(_APPLICABILITY_SPECS, TOOL_GROUP_BY_NAME)


def tool_applicability(name: str) -> ToolApplicability:
    """Return declarative structural applicability metadata for a cataloged tool."""
    try:
        return TOOL_APPLICABILITY_BY_NAME[name]
    except KeyError:
        raise KeyError("Tool applicability metadata is missing from the catalog") from None


def validate_tool_applicability(tool_names: Iterable[str] | None = None) -> None:
    """Require exact one-to-one applicability metadata coverage for cataloged tools."""
    target = set(TOOL_GROUP_BY_NAME) if tool_names is None else set(tool_names)
    known = set(TOOL_APPLICABILITY_BY_NAME)
    if target != known:
        missing = sorted(target - known)
        extra = sorted(known - target)
        raise ValueError(
            f"Tool applicability metadata does not cover every tool (missing={missing}, extra={extra})"
        )


def tool_group(name: str) -> str:
    """Return the registered group for a tool, rejecting uncataloged names."""
    try:
        return TOOL_GROUP_BY_NAME[name]
    except KeyError:
        raise KeyError("Tool is not present in the versioned tool catalog") from None


def validate_tool_registry(tool_names: Iterable[str]) -> None:
    """Require exact one-to-one coverage of the registered server tool names."""
    names = tuple(tool_names)
    if len(names) != len(set(names)):
        raise ValueError("Registered MCP tool names contain duplicates")
    current = set(names)
    known = set(TOOL_GROUP_BY_NAME)
    if current != known:
        # Keep this message independent of potentially untrusted registration
        # names while making the catalog drift easy to identify in logs.
        raise ValueError("Registered MCP tools do not match tool catalog version 1.0")
    validate_tool_applicability(names)


def parse_selection(raw: str | None) -> frozenset[str]:
    """Parse ``MEASURE_MCP_TOOL_GROUPS`` as a set name or an array of group names.

    Unset means ``core``. An explicit empty array means no groups. Error
    messages never echo configuration values.
    """
    if raw is None:
        return frozenset(TOOL_SETS["core"])
    if not isinstance(raw, str):
        raise ValueError(
            "MEASURE_MCP_TOOL_GROUPS must be core, all or a bounded JSON array of known group names"
        )
    if raw.strip() in TOOL_SETS:
        return frozenset(TOOL_SETS[raw.strip()])
    try:
        size = len(raw.encode("utf-8"))
    except UnicodeEncodeError:
        raise ValueError(
            "MEASURE_MCP_TOOL_GROUPS must be core, all or a bounded JSON array of known group names"
        ) from None
    if size > _MAX_GROUP_SELECTION_BYTES:
        raise ValueError(
            "MEASURE_MCP_TOOL_GROUPS must be core, all or a bounded JSON array of known group names"
        )
    try:
        selected = json.loads(raw)
    except (json.JSONDecodeError, RecursionError):
        raise ValueError(
            "MEASURE_MCP_TOOL_GROUPS must be core, all or a bounded JSON array of known group names"
        ) from None
    if not isinstance(selected, list) or len(selected) > len(TOOL_GROUPS):
        raise ValueError(
            "MEASURE_MCP_TOOL_GROUPS must be core, all or a bounded JSON array of known group names"
        )
    if any(not isinstance(group, str) for group in selected):
        raise ValueError("MEASURE_MCP_TOOL_GROUPS entries must be known group names")
    if len(selected) != len(set(selected)):
        raise ValueError("MEASURE_MCP_TOOL_GROUPS contains duplicate group names")
    if any(group not in TOOL_GROUPS for group in selected):
        raise ValueError("MEASURE_MCP_TOOL_GROUPS entries must be known group names")
    return frozenset(selected)


def configured_groups() -> frozenset[str]:
    """Read and validate the current group selection from the process environment."""
    return parse_selection(os.environ.get(TOOL_GROUPS_ENV))


def enabled(name: str, selected: Iterable[str] | None = None) -> bool:
    """Whether ``name`` belongs to the selected group set.

    Calling this helper also guarantees the tool name is cataloged, which is
    useful before any identity-dependent dispatch work.
    """
    group = tool_group(name)
    groups = configured_groups() if selected is None else frozenset(selected)
    if not groups.issubset(TOOL_GROUPS):
        raise ValueError("Selected tool groups must be known group names")
    return group in groups


_ToolT = TypeVar("_ToolT")


def decorate_tool(tool: _ToolT) -> _ToolT:
    """Return a copied MCP Tool with its stable group recorded in ``_meta``.

    Accepts either an MCP ``Tool``-like Pydantic model or a serialized mapping.
    This does not import or call MCP internals.
    """
    if isinstance(tool, Mapping):
        result = copy.deepcopy(dict(tool))
        name = result.get("name")
        group = tool_group(name) if isinstance(name, str) else None
        if group is None:
            raise ValueError("Tool mapping must have a registered string name")
        metadata_key = "_meta" if "_meta" in result or "meta" not in result else "meta"
        metadata = result.get(metadata_key)
        if metadata is None:
            metadata = {}
        if not isinstance(metadata, Mapping):
            raise ValueError("Tool metadata must be a mapping")
        metadata = copy.deepcopy(dict(metadata))
        metadata[TOOL_GROUP_META_KEY] = group
        result[metadata_key] = metadata
        return result  # type: ignore[return-value]

    name = getattr(tool, "name", None)
    if not isinstance(name, str):
        raise ValueError("Tool object must have a registered string name")
    group = tool_group(name)
    metadata = getattr(tool, "meta", getattr(tool, "_meta", None))
    if metadata is None:
        metadata = {}
    if not isinstance(metadata, Mapping):
        raise ValueError("Tool metadata must be a mapping")
    new_metadata = copy.deepcopy(dict(metadata))
    new_metadata[TOOL_GROUP_META_KEY] = group
    model_copy = getattr(tool, "model_copy", None)
    if callable(model_copy):
        return model_copy(update={"meta": new_metadata}, deep=True)
    raise TypeError("Tool object must support Pydantic model_copy")


def schema_profile() -> str:
    """Read the optional schema projection profile from the environment."""
    value = os.environ.get(TOOL_SCHEMA_PROFILE_ENV, CANONICAL_SCHEMA_PROFILE)
    if value not in (CANONICAL_SCHEMA_PROFILE, FUNCTION_HOST_SCHEMA_PROFILE):
        raise ValueError("MEASURE_MCP_TOOL_SCHEMA_PROFILE must be 'canonical' or 'function-host/1'")
    return value


class UnsupportedSchemaProfileError(ValueError):
    """The opt-in function-host projection encountered an unreviewed construct."""


class SchemaStandardizationError(ValueError):
    """A Pydantic schema contains a numeric-bound alias that cannot be normalized safely."""


_NUMERIC_BOUND_ALIASES = {
    "gt": "exclusiveMinimum",
    "ge": "minimum",
    "lt": "exclusiveMaximum",
    "le": "maximum",
}
_SCHEMA_MAP_KEYS = (
    "$defs",
    "definitions",
    "properties",
    "patternProperties",
    "dependentSchemas",
    "dependencies",
)
_SCHEMA_CHILD_KEYS = (
    "additionalProperties",
    "items",
    "contains",
    "not",
    "if",
    "then",
    "else",
    "propertyNames",
    "unevaluatedProperties",
    "unevaluatedItems",
    "contentSchema",
)
_SCHEMA_ARRAY_KEYS = ("allOf", "anyOf", "oneOf", "prefixItems")


def _finite_bound(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _standardize_numeric_bounds(node: Any, path: str = "$") -> None:
    """Normalize custom bounds only in actual numeric schema nodes.

    Traverse only JSON Schema positions. User data under ``default``, ``enum``,
    ``examples`` or discriminator mappings is left as data and is never scanned
    as though it were a schema.
    """
    if not isinstance(node, dict):
        return

    aliases = [
        (alias, standard) for alias, standard in _NUMERIC_BOUND_ALIASES.items() if alias in node
    ]
    if aliases:
        if node.get("type") != "number":
            raise SchemaStandardizationError(
                f"Nonstandard numeric bound outside a number schema at {path}"
            )
        for alias, standard in aliases:
            if not _finite_bound(node[alias]):
                raise SchemaStandardizationError(
                    f"Non-finite or nonnumeric bound at {path}.{alias}"
                )
            if standard in node:
                raise SchemaStandardizationError(
                    f"Conflicting standard and aliased numeric bounds at {path}"
                )
        for alias, standard in aliases:
            node[standard] = node.pop(alias)

    for keyword in _SCHEMA_MAP_KEYS:
        children = node.get(keyword)
        if isinstance(children, Mapping):
            for name, child in children.items():
                _standardize_numeric_bounds(child, f"{path}.{keyword}.{name}")
    for keyword in _SCHEMA_CHILD_KEYS:
        _standardize_numeric_bounds(node.get(keyword), f"{path}.{keyword}")
    for keyword in _SCHEMA_ARRAY_KEYS:
        children = node.get(keyword)
        if isinstance(children, list):
            for index, child in enumerate(children):
                _standardize_numeric_bounds(child, f"{path}.{keyword}[{index}]")


def _resolve_definition(schema: Mapping[str, Any], ref: Any) -> Mapping[str, Any] | None:
    if not isinstance(ref, str) or not ref.startswith("#/$defs/"):
        return None
    path = ref[len("#/$defs/") :]
    if not path or "/" in path:
        return None
    definitions = schema.get("$defs")
    if not isinstance(definitions, Mapping):
        return None
    value = definitions.get(path.replace("~1", "/").replace("~0", "~"))
    return value if isinstance(value, Mapping) else None


def _is_disjoint_required_kind_union(root: Mapping[str, Any], node: Mapping[str, Any]) -> bool:
    variants = node.get("oneOf")
    discriminator = node.get("discriminator")
    if not isinstance(variants, list) or len(variants) < 2:
        return False
    if not isinstance(discriminator, Mapping) or discriminator.get("propertyName") != "kind":
        return False
    tags: set[str] = set()
    references: dict[str, str] = {}
    for variant in variants:
        if not isinstance(variant, Mapping) or set(variant) != {"$ref"}:
            return False
        ref = variant.get("$ref")
        definition = _resolve_definition(root, ref)
        if definition is None:
            return False
        required = definition.get("required")
        properties = definition.get("properties")
        if (
            not isinstance(required, list)
            or "kind" not in required
            or not isinstance(properties, Mapping)
        ):
            return False
        kind_schema = properties.get("kind")
        if not isinstance(kind_schema, Mapping) or kind_schema.get("type") != "string":
            return False
        tag = kind_schema.get("const")
        if tag is None:
            enum = kind_schema.get("enum")
            if not isinstance(enum, list) or len(enum) != 1:
                return False
            tag = enum[0]
        if not isinstance(tag, str) or tag in tags:
            return False
        tags.add(tag)
        references[tag] = ref
    mapping = discriminator.get("mapping")
    if mapping is not None:
        if not isinstance(mapping, Mapping) or dict(mapping) != references:
            return False
    return True


def _is_numeric_schema(value: Any) -> bool:
    return isinstance(value, Mapping) and value.get("type") == "number"


def _walk_and_project(node: Any, root: Mapping[str, Any], path: str = "$") -> None:
    if isinstance(node, dict):
        if "oneOf" in node:
            if "anyOf" in node or not _is_disjoint_required_kind_union(root, node):
                raise UnsupportedSchemaProfileError(
                    f"function-host/1 does not project an unproven oneOf at {path}"
                )
            node["anyOf"] = node.pop("oneOf")
            node.pop("discriminator", None)
        elif "discriminator" in node:
            raise UnsupportedSchemaProfileError(
                f"function-host/1 does not project a discriminator without a proven oneOf at {path}"
            )

        prefix_items = node.get("prefixItems")
        if prefix_items is not None:
            if (
                not isinstance(prefix_items, list)
                or len(prefix_items) != 2
                or not all(_is_numeric_schema(item) for item in prefix_items)
                or prefix_items[0] != prefix_items[1]
                or node.get("type") != "array"
                or node.get("minItems") != 2
                or node.get("maxItems") != 2
            ):
                raise UnsupportedSchemaProfileError(
                    f"function-host/1 does not project this prefixItems tuple at {path}"
                )
            existing_items = node.get("items")
            if existing_items is not None and existing_items != prefix_items[0]:
                raise UnsupportedSchemaProfileError(
                    f"function-host/1 cannot preserve items semantics for tuple at {path}"
                )
            node.pop("prefixItems")
            node["items"] = copy.deepcopy(prefix_items[0])
            node["minItems"] = 2
            node["maxItems"] = 2

        if node.get("type") == "array" and isinstance(node.get("maxItems"), int):
            maximum = node["maxItems"]
            if maximum > 16_000:
                if not _is_numeric_schema(node.get("items")):
                    raise UnsupportedSchemaProfileError(
                        f"function-host/1 does not omit this nonnumeric array limit at {path}"
                    )
                node.pop("maxItems")
                bound_note = f"Runtime still enforces the maximum of {maximum:,} items."
                description = node.get("description")
                if description:
                    node["description"] = f"{description.rstrip()} {bound_note}"
                else:
                    node["description"] = bound_note

        for key, value in tuple(node.items()):
            _walk_and_project(value, root, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _walk_and_project(value, root, f"{path}[{index}]")


def schema_for_profile(schema: Mapping[str, Any], profile: str | None = None) -> dict[str, Any]:
    """Return an independent schema copy in the canonical or opt-in host profile.

    The host projection only changes three reviewed constructs: a disjoint
    required string-``kind`` union, a homogeneous numeric pair, and numeric
    array maxima above 16,000. It fails when it sees unreviewed ``oneOf`` or
    tuple forms rather than implying broad vendor compatibility.
    """
    selected_profile = schema_profile() if profile is None else profile
    if selected_profile not in (CANONICAL_SCHEMA_PROFILE, FUNCTION_HOST_SCHEMA_PROFILE):
        raise ValueError("Unknown MCP tool schema profile")
    result = copy.deepcopy(dict(schema))
    _standardize_numeric_bounds(result)
    if selected_profile == CANONICAL_SCHEMA_PROFILE:
        return result
    _walk_and_project(result, result)
    return result


__all__ = [
    "CANONICAL_SCHEMA_PROFILE",
    "FUNCTION_HOST_SCHEMA_PROFILE",
    "TOOL_APPLICABILITY_BY_NAME",
    "TOOL_CATALOG_VERSION",
    "TOOL_GROUPS",
    "TOOL_GROUPS_ENV",
    "TOOL_SETS",
    "TOOL_GROUP_BY_NAME",
    "TOOL_GROUP_META_KEY",
    "TOOL_SCHEMA_PROFILE_ENV",
    "SchemaStandardizationError",
    "ToolApplicability",
    "UnsupportedSchemaProfileError",
    "configured_groups",
    "decorate_tool",
    "enabled",
    "parse_selection",
    "schema_for_profile",
    "schema_profile",
    "tool_applicability",
    "tool_group",
    "validate_tool_applicability",
    "validate_tool_registry",
]
