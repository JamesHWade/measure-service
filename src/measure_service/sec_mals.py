"""Multi-angle light scattering (SEC-MALS) absolute MW, Rg, conformation and uncertainty via measure.sec."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator

from . import analysis_runtime
from .analysis_models import StrictModel
from .analysis_pages import bound_backend_warnings
from .storage import sha256

PROFILE = "measure-sec-mals/1"
MAX_ANGLES = 32


class SECMALSMethod(StrictModel):
    """Bounded method specification for single- or multi-angle SEC-MALS analysis."""

    concentration_trace_id: str = Field(
        min_length=1,
        max_length=200,
        description="Trace ID in the dataset carrying the baseline-corrected concentration signal.",
    )
    scattering_trace_ids: Annotated[list[str], Field(min_length=1, max_length=MAX_ANGLES)] = Field(
        description="One (single-angle) or more (multi-angle) light-scattering trace IDs matching `angles`.",
    )
    angles: Annotated[list[float], Field(min_length=1, max_length=MAX_ANGLES)] = Field(
        description="Detection angles in degrees in (0, 180), matching `scattering_trace_ids`.",
    )
    dn_dc: float = Field(
        description="Refractive index increment dn/dc in mL/g (finite, nonzero; sign preserved).",
    )
    wavelength_nm: float = Field(
        default=658.0,
        gt=0,
        le=2000.0,
        description="Vacuum laser wavelength in nm (default 658 nm).",
    )
    solvent_ri: float = Field(
        default=1.333,
        gt=1.0,
        le=3.0,
        description="Solvent refractive index n0 at the measurement wavelength (water=1.333, THF=1.407).",
    )
    formalism: Literal["zimm", "debye", "berry"] = Field(
        default="zimm",
        description=(
            "Angular extrapolation formalism: `zimm` (1+ angles), `debye` (2+ angles), or "
            "`berry` (2+ angles; recommended for large coils with Rg > 50 nm)."
        ),
    )
    fit_order: Literal[1, 2] = Field(
        default=1,
        description="Polynomial order in sin^2(theta/2) for multi-angle regression (1 or 2).",
    )
    second_virial: float = Field(
        default=0.0,
        ge=-1.0,
        le=1.0,
        description="Second virial coefficient A2 in mol*mL/g^2 (default 0).",
    )
    calibration_constants: (
        Annotated[list[float], Field(min_length=1, max_length=MAX_ANGLES)] | None
    ) = Field(
        default=None,
        description=(
            "Detector calibration constant(s) converting scattering signal to excess Rayleigh ratio "
            "(cm^-1): either one positive scalar applied to all angles or one positive constant per angle. "
            "Required for absolute molecular-weight averages and their uncertainty."
        ),
    )
    normalization_factors: (
        Annotated[list[float], Field(min_length=1, max_length=MAX_ANGLES)] | None
    ) = Field(
        default=None,
        description="Optional per-angle photodiode normalization factors matching `angles`.",
    )
    concentration_unit: Literal["mg/mL", "g/mL"] | None = Field(
        default=None,
        description=(
            "Defaults to the concentration trace signal_unit (mg/mL or g/mL). "
            "If supplied, it must agree. Convert raw detector response to mass concentration first."
        ),
    )
    integration_range: Annotated[list[float], Field(min_length=2, max_length=2)] | None = Field(
        default=None,
        description="Optional elution integration bounds `[start, end]` in the trace axis unit.",
    )
    min_signal: float = Field(
        default=0.01,
        gt=0.0,
        lt=1.0,
        description="Minimum concentration fraction of peak maximum used for slice MW estimation.",
    )
    reject_outliers: bool = Field(
        default=False,
        description="Reject single-angle dust spikes via externally-studentized LOO residual screening.",
    )
    dn_dc_rel_error: float = Field(
        default=0.0,
        ge=0.0,
        le=0.5,
        description="Relative standard uncertainty of dn/dc (e.g. 0.02 for 2%) for ISO GUM propagation.",
    )
    calibration_constant_rel_error: float = Field(
        default=0.0,
        ge=0.0,
        le=0.5,
        description="Relative standard uncertainty of the light-scattering calibration constant.",
    )
    injection_mass_rel_error: float = Field(
        default=0.0,
        ge=0.0,
        le=0.5,
        description="Relative standard uncertainty of injected mass when concentration is mass-normalized.",
    )
    dn_dc_in_concentration: bool = Field(
        default=False,
        description=(
            "Set true when the concentration curve comes from a calibrated RI detector sharing dn/dc "
            "(at zero virial the sensitivity of Mw to dn/dc is 1 instead of 2)."
        ),
    )
    baseline_corrected: Literal[True] = Field(
        description="Caller attestation that concentration and scattering traces are already baseline-corrected.",
    )

    @field_validator("dn_dc")
    @classmethod
    def nonzero_dn_dc(cls, value: float) -> float:
        if not math.isfinite(value) or value == 0.0:
            raise ValueError("dn_dc must be finite and nonzero")
        return value

    @field_validator("integration_range")
    @classmethod
    def ordered_range(cls, value: list[float] | None) -> list[float] | None:
        if value is not None:
            if not all(math.isfinite(x) for x in value) or value[0] >= value[1]:
                raise ValueError(
                    "integration_range must be two finite increasing numbers [start, end]"
                )
        return value

    @model_validator(mode="after")
    def validate_geometry(self) -> SECMALSMethod:
        n_ang = len(self.angles)
        if len(self.scattering_trace_ids) != n_ang:
            raise ValueError("scattering_trace_ids and angles must have identical lengths")
        if self.concentration_trace_id in self.scattering_trace_ids:
            raise ValueError("The concentration trace cannot also supply scattering")
        if len(set(self.scattering_trace_ids)) != n_ang:
            raise ValueError("scattering_trace_ids must not contain duplicates")
        if any(not math.isfinite(a) or a <= 0.0 or a >= 180.0 for a in self.angles):
            raise ValueError("All detection angles must lie strictly in (0, 180) degrees")
        if n_ang > 1 and len(set(round(a, 6) for a in self.angles)) != n_ang:
            raise ValueError("Multi-angle detection angles must be distinct")
        if self.formalism in ("debye", "berry") and n_ang < 2:
            raise ValueError(f"formalism='{self.formalism}' requires at least 2 detection angles")
        if self.fit_order == 2 and n_ang < 3:
            raise ValueError("fit_order=2 requires at least 3 distinct detection angles")
        if self.calibration_constants is not None:
            if len(self.calibration_constants) not in (1, n_ang):
                raise ValueError(
                    "calibration_constants must have length 1 or match the number of angles"
                )
            if any(not math.isfinite(c) or c <= 0.0 for c in self.calibration_constants):
                raise ValueError("calibration_constants must be finite positive numbers")
        if self.normalization_factors is not None:
            if len(self.normalization_factors) != n_ang:
                raise ValueError("normalization_factors must match the number of angles")
            if any(not math.isfinite(f) or f <= 0.0 for f in self.normalization_factors):
                raise ValueError("normalization_factors must be finite positive numbers")
        return self


def _find_trace(dataset: dict[str, Any], trace_id: str) -> dict[str, Any]:
    for trace in dataset["traces"]:
        if trace["trace_id"] == trace_id:
            return trace
    raise ValueError(f"Trace {trace_id!r} was not found in the dataset")


def analyze_sec_mals(
    dataset_id: str,
    dataset: dict[str, Any],
    dataset_sha256: str,
    method: SECMALSMethod,
    *,
    worker: Callable[[dict], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run single- or multi-angle SEC-MALS analysis on traces in an owned dataset."""
    conc_trace = _find_trace(dataset, method.concentration_trace_id)
    ls_traces = [_find_trace(dataset, tid) for tid in method.scattering_trace_ids]

    for trace in (conc_trace, *ls_traces):
        if trace["separation"] != "SEC" or trace["axis_unit"] not in ("min", "mL"):
            raise ValueError("SEC-MALS requires SEC traces with axis_unit in ('min', 'mL')")

    axis_unit = conc_trace["axis_unit"]
    conc_axis = conc_trace["axis"]
    conc_injection = conc_trace["injection_id"]
    for trace in ls_traces:
        if trace["injection_id"] != conc_injection:
            raise ValueError(
                "All concentration and scattering traces must belong to the same injection_id"
            )
        if trace["axis_unit"] != axis_unit:
            raise ValueError(
                "All concentration and scattering traces must share the same axis_unit"
            )
        if len(trace["axis"]) != len(conc_axis):
            raise ValueError(
                "All concentration and scattering traces must share the same aligned elution grid"
            )
        if any(abs(a - b) > 1e-6 for a, b in zip(trace["axis"], conc_axis)):
            raise ValueError(
                "All concentration and scattering traces must share identical elution coordinates"
            )

    unit = conc_trace.get("signal_unit")
    if unit not in ("mg/mL", "g/mL"):
        raise ValueError("The concentration trace must declare signal_unit mg/mL or g/mL")
    if method.concentration_unit is not None and method.concentration_unit != unit:
        raise ValueError("concentration_unit conflicts with the concentration trace signal_unit")

    if method.calibration_constants is None:
        raise ValueError("Absolute SEC-MALS averages and uncertainty require calibration_constants")

    spec = method.model_dump(mode="json")
    spec["concentration_unit"] = unit
    execute = analysis_runtime.run_worker if worker is None else worker
    result = execute(
        {
            "operation": "sec_mals",
            "concentration_trace": conc_trace,
            "scattering_traces": ls_traces,
            "method": spec,
        }
    )

    evidence: dict[str, Any] = {
        "profile": PROFILE,
        "dataset_id": dataset_id,
        "dataset_sha256": dataset_sha256,
        "method": spec,
        "calibrated": method.calibration_constants is not None,
        "n_angles": len(method.angles),
        "summary": result["summary"],
        "uncertainty": result.get("uncertainty"),
        "uncertainty_budget": result.get("uncertainty_budget"),
        "conformation": result.get("conformation"),
        "diagnostics": result["diagnostics"],
        "warnings": bound_backend_warnings(result.get("warnings", [])),
        "notes": result["notes"],
        "provenance": {
            "worker_sha256": getattr(result, "worker_sha256", None),
            "packages": result["packages"],
            "installed_r_code_md5": result["installed_r_code_md5"],
            "r_version": result["r_version"],
        },
    }
    evidence["evidence_sha256"] = sha256(evidence)
    return evidence
