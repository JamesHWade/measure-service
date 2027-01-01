"""External calibration of one analyte across a declared chromatogram batch.

The batch already freezes each input's role, data digest and integration
settings. This module adds the concentrations and retention window, checks
that the R calculation can honor the frozen method, and joins its rows back to
the source records. The numerical work belongs to ``measure_quantify_batch()``.
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Callable
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator

from measure_methods.calibration import inverse_regression_concentration_se

from . import analysis_runtime, batches
from .analysis_models import StrictModel
from .analysis_pages import bound_backend_warnings
from .batch_models import MAX_BATCH_ITEMS
from .storage import sha256

PROFILE = "measure-batch-quantitation/1"
# Traces must agree on these before their peak areas can share a calibration.
_SHARED_FIELDS = ("separation", "channel", "detector", "axis_unit", "signal_unit")
_ROLES = ("standard", "blank", "qc", "unknown")
_NOT_STORED = (
    "The service does not store this result. The batch inputs are frozen, so the same call can be "
    "repeated."
)


class InjectionConcentration(StrictModel):
    """Declarations for one batch item, identified by its ordinal."""

    ordinal: int = Field(ge=0, lt=MAX_BATCH_ITEMS, description="Zero-based batch item ordinal.")
    nominal_concentration: float | None = Field(
        default=None,
        ge=0,
        description=(
            "Known concentration in concentration_unit. Required for standard and qc items and "
            "rejected for blank and unknown items. For a diluted qc item, give the concentration "
            "before dilution."
        ),
    )
    dilution_factor: float = Field(
        default=1,
        gt=0,
        le=1e9,
        description=(
            "Factor that converts the injected concentration to the original sample. Accepted for "
            "qc and unknown items. Give standards as injected."
        ),
    )


class BatchQuantitationMethod(StrictModel):
    """Caller declarations for a single-analyte linear external calibration."""

    analyte: str = Field(
        min_length=1,
        max_length=200,
        description="Caller-supplied analyte identity; not verified by the service.",
    )
    concentration_unit: str = Field(min_length=1, max_length=40)
    calibration_revision: str = Field(
        min_length=1, max_length=100, description="Caller label recorded with the result."
    )
    retention_window: Annotated[list[float], Field(min_length=2, max_length=2)] = Field(
        description=(
            "Inclusive [lower, upper] limits for the analyte peak apex, in the traces' axis_unit."
        )
    )
    injections: list[InjectionConcentration] = Field(
        min_length=3,
        max_length=MAX_BATCH_ITEMS,
        description="One entry for every standard and qc item. Others need an entry only for a dilution factor.",
    )
    weighting: Literal["none", "1/x", "1/x2"] = "none"
    lower_limit: float | None = Field(
        default=None,
        gt=0,
        description=(
            "Lower limit for reporting, as an injected concentration within the standards' range. "
            "Defaults to the lowest positive fitted standard."
        ),
    )
    upper_limit: float | None = Field(
        default=None,
        gt=0,
        description=(
            "Upper limit for reporting, as an injected concentration within the standards' range. "
            "Defaults to the highest fitted standard."
        ),
    )
    acceptance_percent: float = Field(
        default=15,
        gt=0,
        le=100,
        description="Largest accepted deviation from nominal for standard and qc items.",
    )
    blank_percent_of_lower_limit: float = Field(
        default=20,
        gt=0,
        le=100,
        description=(
            "Largest accepted blank peak area, as a percentage of the fitted response at the "
            "lower limit."
        ),
    )
    standards_use_same_area_basis: Literal[True] = Field(
        description=(
            "Declare that every injection has comparable acquisition, detector response and "
            "injection volume."
        )
    )
    internal_standard_window: Annotated[list[float], Field(min_length=2, max_length=2)] | None = (
        Field(
            default=None,
            description=(
                "Optional inclusive [lower, upper] retention window for an internal standard "
                "(ISTD) peak. When supplied, calibration fits response ratio (analyte/ISTD area)."
            ),
        )
    )
    internal_standard_name: str = Field(
        default="ISTD",
        min_length=1,
        max_length=100,
        description="Optional label for the internal standard when `internal_standard_window` is set.",
    )
    internal_standard_conc: float | None = Field(
        default=None,
        gt=0,
        description="Optional known internal standard concentration in concentration_unit.",
    )

    @field_validator(
        "analyte", "concentration_unit", "calibration_revision", "internal_standard_name"
    )
    @classmethod
    def text_nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Quantitation labels must be nonblank")
        return value

    @model_validator(mode="after")
    def validate_method(self) -> BatchQuantitationMethod:
        if self.retention_window[0] >= self.retention_window[1]:
            raise ValueError("retention_window must contain increasing limits")
        if self.internal_standard_window is not None:
            if self.internal_standard_window[0] >= self.internal_standard_window[1]:
                raise ValueError("internal_standard_window must contain increasing limits")
            if (
                self.internal_standard_window[0] <= self.retention_window[1]
                and self.retention_window[0] <= self.internal_standard_window[1]
            ):
                raise ValueError("internal_standard_window must not overlap retention_window")
        elif self.internal_standard_conc is not None:
            raise ValueError("internal_standard_conc requires internal_standard_window")
        ordinals = [entry.ordinal for entry in self.injections]
        if len(set(ordinals)) != len(ordinals):
            raise ValueError("Each batch item can be declared only once in injections")
        if (
            self.lower_limit is not None
            and self.upper_limit is not None
            and self.lower_limit >= self.upper_limit
        ):
            raise ValueError("lower_limit must be less than upper_limit")
        return self


def _items(ordinals: list[int]) -> str:
    return ", ".join(str(ordinal) for ordinal in ordinals)


def _check_frozen_method(method: dict[str, Any]) -> None:
    # measure_quantify_batch() integrates the signal it is given. Refuse a
    # preprocessing step instead of returning areas that skipped it.
    if method["baseline"] != "none" or method["smoothing"] != "none":
        raise ValueError(
            "Batch quantitation integrates the stored signal, but this batch's method applies an "
            "ALS baseline or smoothing. Create a batch with baseline='none' and smoothing='none'"
        )
    # The stored method omits the default.
    if method.get("overlap", "valley") != "valley":
        raise ValueError(
            "Batch quantitation integrates the stored signal, but this batch's method fits "
            "overlapping peaks. Create a batch with overlap='valley'"
        )
    if method.get("skim", "none") != "none":
        raise ValueError(
            "Batch quantitation integrates the stored signal, but this batch's method applies "
            "rider-peak skimming. Create a batch with skim='none'"
        )


def _check_traces(
    items: list[dict[str, Any]],
    window: list[float],
    istd_window: list[float] | None = None,
) -> None:
    first = items[0]["trace"]
    for field in _SHARED_FIELDS:
        if any(item["trace"][field] != first[field] for item in items):
            raise ValueError(f"Batch quantitation requires every trace to have the same {field}")
    if first["separation"] == "SEC":
        raise ValueError("Batch quantitation does not support SEC traces")
    # A window outside the recorded axis is unmeasured, not a missing peak.
    uncovered = [
        item["ordinal"]
        for item in items
        if item["trace"]["axis"][0] > window[0] or item["trace"]["axis"][-1] < window[1]
    ]
    if uncovered:
        raise ValueError(
            "retention_window extends beyond the recorded signal for batch items: "
            + _items(uncovered)
        )
    if istd_window is not None:
        uncovered_istd = [
            item["ordinal"]
            for item in items
            if item["trace"]["axis"][0] > istd_window[0]
            or item["trace"]["axis"][-1] < istd_window[1]
        ]
        if uncovered_istd:
            raise ValueError(
                "internal_standard_window extends beyond the recorded signal for batch items: "
                + _items(uncovered_istd)
            )


def _declared_injections(
    items: list[dict[str, Any]], method: BatchQuantitationMethod
) -> list[dict[str, Any]]:
    declared = {entry.ordinal: entry for entry in method.injections}
    unknown = sorted(set(declared) - {item["ordinal"] for item in items})
    if unknown:
        raise ValueError(f"injections names items that are not in this batch: {_items(unknown)}")
    result = []
    for item in items:
        ordinal, role = item["ordinal"], item["role"]
        entry = declared.get(ordinal, InjectionConcentration(ordinal=ordinal))
        nominal, dilution = entry.nominal_concentration, entry.dilution_factor
        if role not in _ROLES:
            raise ValueError(
                f"Batch item {ordinal} has the role {role!r}; quantitation accepts "
                + ", ".join(_ROLES)
            )
        if role in ("standard", "qc") and nominal is None:
            raise ValueError(f"Batch item {ordinal} ({role}) needs a nominal_concentration")
        if role in ("blank", "unknown") and nominal is not None:
            raise ValueError(f"Batch item {ordinal} ({role}) cannot have a nominal_concentration")
        if role == "qc" and nominal == 0:
            raise ValueError(f"Batch item {ordinal} (qc) needs a positive nominal_concentration")
        if role in ("standard", "blank") and dilution != 1:
            raise ValueError(f"Batch item {ordinal} ({role}) cannot have a dilution_factor")
        result.append(
            {
                "ordinal": ordinal,
                "role": role,
                "nominal_concentration": nominal,
                "dilution_factor": dilution,
            }
        )
    levels = [x["nominal_concentration"] for x in result if x["role"] == "standard"]
    if len(set(levels)) < 3:
        raise ValueError("At least three distinct standard concentrations are required")
    if method.weighting != "none" and 0 in levels:
        raise ValueError(
            "Inverse-concentration weighting requires positive standard concentrations"
        )
    _check_limits(method, levels)
    return result


def _check_limits(method: BatchQuantitationMethod, levels: list[float]) -> None:
    # A limit beyond the standards would report extrapolated concentrations as ok.
    lower, upper = method.lower_limit, method.upper_limit
    if lower is not None and not min(levels) <= lower < max(levels):
        raise ValueError(
            "lower_limit must be at least the lowest standard concentration and below the highest"
        )
    if upper is not None and not min(x for x in levels if x > 0) < upper <= max(levels):
        raise ValueError(
            "upper_limit must be above the lowest positive standard concentration and no higher "
            "than the highest"
        )


def quantify_batch(
    owner: str,
    batch_id: str,
    method: BatchQuantitationMethod,
    *,
    retained: bool = False,
    worker: Callable[[dict], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Quantify one owned batch from its frozen inputs.

    This function stores nothing. ``retained`` says whether the caller will.
    """
    batch = batches.read_frozen_inputs(owner, batch_id)
    items, integration = batch["items"], batch["method"]
    _check_frozen_method(integration)
    injections = _declared_injections(items, method)
    _check_traces(items, method.retention_window, method.internal_standard_window)

    spec = method.model_dump(mode="json") | {"injections": injections}
    execute = analysis_runtime.run_worker if worker is None else worker
    output = execute(
        {
            "operation": "batch_quantitation",
            "method": spec,
            "integration": integration,
            "traces": [
                {"axis": item["trace"]["axis"], "signal": item["trace"]["signal"]} for item in items
            ],
        }
    )
    measured = {row["ordinal"]: row for row in output["injections"]}
    if len(measured) != len(output["injections"]) or set(measured) != {x["ordinal"] for x in items}:
        raise ValueError("The R analysis worker returned an unexpected set of injections")

    calibration = output["calibration"]
    cov = calibration.get("covariance") or {}
    rows = []
    for item, declared in zip(items, injections, strict=True):
        trace = item["trace"]
        measured_row = {
            key: value for key, value in measured[item["ordinal"]].items() if key != "ordinal"
        }
        if "concentration_se" not in measured_row and cov:
            measured_row["concentration_se"] = inverse_regression_concentration_se(
                measured_row.get("injected_concentration"),
                slope=calibration["slope"],
                residual_se=calibration.get("residual_standard_error"),
                residual_df=calibration.get("residual_degrees_of_freedom"),
                vcov_intercept=cov.get("intercept"),
                vcov_slope=cov.get("slope"),
                vcov_intercept_slope=cov.get("intercept_slope"),
                weighting=calibration.get("weighting", method.weighting),
                dilution_factor=declared.get("dilution_factor") or 1.0,
            )
        rows.append(
            declared
            | {
                "dataset_id": item["dataset_id"],
                "trace_id": item["trace_id"],
                "sample_id": trace["sample_id"],
                "injection_id": trace["injection_id"],
                "dataset_sha256": item["dataset_sha256"],
                "source_sha256": item["source_sha256"],
                "analysis_id": item["analysis_id"],
            }
            | measured_row
        )

    first = items[0]["trace"]
    warnings = bound_backend_warnings(output.get("warnings", []))
    failed = [row["ordinal"] for row in rows if row["acceptance"] == "fail"]
    if failed:
        warnings.append(
            "Standard, qc or blank items failed their acceptance check: "
            f"{_items(failed)}. Concentrations for unknown items are still calculated."
        )
    # A declared standard can drop out of the fit when its peak is missing or interfered.
    if (
        calibration["lower_limit"] < calibration["lowest_standard"]
        or calibration["upper_limit"] > calibration["highest_standard"]
    ):
        warnings.append(
            "The reporting limits extend beyond the fitted standards "
            f"({calibration['lowest_standard']:g} to {calibration['highest_standard']:g}), so "
            "some reported concentrations may be extrapolated."
        )
    worker_sha256 = getattr(output, "worker_sha256", None)
    result = {
        "profile": PROFILE,
        "kind": "batch_quantitation",
        "qualification": "experimental",
        "retained": retained,
        "batch_id": batch_id,
        "method": spec,
        "integration": integration,
        "units": {
            "axis": first["axis_unit"],
            "signal": first["signal_unit"],
            "area": f"{first['signal_unit']} * {first['axis_unit']}",
            "concentration": method.concentration_unit,
        },
        "outcome_counts": dict(sorted(Counter(row["outcome"] for row in rows).items())),
        "calibration": calibration,
        "injections": rows,
        "warnings": warnings,
        "notes": [*output.get("notes", []), *([] if retained else [_NOT_STORED])],
        "provenance": {
            "batch_manifest_sha256": batch["manifest_sha256"],
            "method_sha256": sha256(spec),
            "worker_sha256": worker_sha256,
            "packages": output.get("packages"),
            "installed_r_code_md5": output.get("installed_r_code_md5"),
            "r_version": output.get("r_version"),
            "measure_revision": os.environ.get("MEASURE_MCP_MEASURE_REVISION"),
        },
    }
    return result | {"result_sha256": sha256(result)}
