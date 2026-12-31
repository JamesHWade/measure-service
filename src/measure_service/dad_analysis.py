"""2D DAD/PDA spectral purity and multi-component deconvolution via measure."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from pydantic import Field, model_validator

from . import acquisition_store, analysis_runtime, dad_plane
from .acquisition_models import validate_parser_declaration
from .analysis_models import StrictModel
from .analysis_pages import bound_backend_warnings
from .storage import canonical, sha256

PROFILE = "measure-dad-analysis/2"
MAX_ANALYSIS_BYTES = 4_000_000


class DADAnalysisMethod(StrictModel):
    """Bounded settings for 2D DAD spectral purity and deconvolution."""

    method: Literal["parametric", "mcr_als"] = Field(
        default="parametric",
        description=(
            "Deconvolution engine: `parametric` runs MOCCA2-style variable-projection "
            "elution modeling with Lawson-Hanson NNLS component spectra; `mcr_als` runs "
            "SIMPLISMA-initialized Alternating Least Squares with non-negativity and "
            "optional PAVA unimodality."
        ),
    )
    shape: Literal["bemg", "emg", "fraser_suzuki", "bigaussian", "gaussian"] = Field(
        default="bemg",
        description="Elution profile model used when `method='parametric'`.",
    )
    n_components: Literal["auto", 1, 2, 3, 4] = Field(
        default="auto",
        description="Component count (1..4) or `auto` to select automatically up to max_components.",
    )
    max_components: int = Field(
        default=4,
        ge=1,
        le=4,
        description="Upper bound on components tested when `n_components='auto'`.",
    )
    baseline: Literal["none", "linear", "arpls", "als"] = Field(
        default="none",
        description="Optional per-wavelength baseline correction applied after cropping.",
    )
    unimodality: bool = Field(
        default=True,
        description="Apply exact PAVA unimodality constraint to profiles in `mcr_als` mode.",
    )
    max_spectral_cosine: float = Field(
        default=0.995,
        gt=0.5,
        le=1.0,
        description=(
            "Maximum pairwise cosine similarity between resolved UV spectra before flagging "
            "`unresolved_collinear`."
        ),
    )

    @model_validator(mode="after")
    def validate_components(self) -> DADAnalysisMethod:
        if isinstance(self.n_components, int) and self.n_components > self.max_components:
            self.max_components = self.n_components
        return self


def analyze_dad_plane(
    owner: str,
    acquisition_id: str,
    array_id: str,
    time_axis: int,
    method: DADAnalysisMethod,
    *,
    time_range: list[float] | None = None,
    wavelength_range: list[float] | None = None,
    worker: Callable[[dict], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run 2D DAD spectral purity, EFA, and multi-component deconvolution on an owned array."""
    if type(time_axis) is not int or time_axis not in (1, 2):
        raise ValueError("Select native axis 1 or 2 as the time axis")
    selection = {
        "time_range": dad_plane.validate_range(time_range),
        "wavelength_range": dad_plane.validate_range(wavelength_range, wavelength=True),
    }
    ranges = {key: bounds for key, bounds in selection.items() if bounds is not None}
    files = acquisition_store.acquisition_files(owner, acquisition_id)
    execute = analysis_runtime.run_worker if worker is None else worker
    result = execute(
        {
            "operation": "analyze_dad",
            "files": files,
            "array_id": array_id,
            "time_axis": time_axis,
            "method": method.model_dump(mode="json"),
            **ranges,
        }
    )
    provenance: dict[str, Any] = {
        "worker_sha256": getattr(result, "worker_sha256", None),
        "packages": result["packages"],
        "installed_r_code_md5": result["installed_r_code_md5"],
        "r_version": result["r_version"],
    }
    if "parser" in result:
        provenance["parser"] = validate_parser_declaration(result["parser"])

    evidence: dict[str, Any] = {
        "profile": PROFILE,
        "acquisition_id": acquisition_id,
        "input_sha256": sha256(files),
        "array_id": array_id,
        "time_axis": time_axis,
        "injection_id": result["injection_id"],
        "time_unit": result["time_unit"],
        "wavelength_unit": result["wavelength_unit"],
        "value_unit": result["value_unit"],
        "selection": selection,
        "method": method.model_dump(mode="json"),
        "status": result["status"],
        "n_components": result["n_components"],
        "r_squared": result["r_squared"],
        "rmse": result["rmse"],
        "purity": result["purity"],
        "components": result["components"],
        "times": result["times"],
        "wavelengths": result["wavelengths"],
        "profiles": result["profiles"],
        "spectra": result["spectra"],
        "spectral_cosine": result["spectral_cosine"],
        "wavelength_fits": result["wavelength_fits"],
        "residual_rms": result["residual_rms"],
        "warnings": bound_backend_warnings(result.get("warnings", [])),
        "caveat": result["caveat"],
        "provenance": provenance,
    }
    evidence["evidence_sha256"] = sha256(evidence)
    if len(canonical(evidence).encode("utf-8")) > MAX_ANALYSIS_BYTES:
        raise ValueError("DAD analysis output exceeds the 4 MB bounded evidence limit")
    return evidence
