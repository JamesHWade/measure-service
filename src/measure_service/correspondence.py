"""Cross-run chromatographic peak and analyte correspondence via measure."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator

from . import analysis_runtime
from .analysis_models import StrictModel
from .analysis_pages import bound_backend_warnings
from .storage import sha256

PROFILE = "measure-correspondence/1"
MAX_OBSERVATIONS = 500
MAX_STANDARDS = 100
MAX_SPECTRUM_POINTS = 512


class CorrespondenceObservation(StrictModel):
    """One observed peak, deconvolved component, or ion feature in one run."""

    run_id: str = Field(min_length=1, max_length=100)
    feature_id: str = Field(min_length=1, max_length=100)
    location: float = Field(description="Measured retention time or elution coordinate.")
    predicted_location: float | None = Field(
        default=None,
        description="Optional retention coordinate projected onto a common reference method.",
    )
    width: float | None = Field(default=None, gt=0)
    area: float | None = None
    height: float | None = None
    uv_spectrum: (
        Annotated[list[float], Field(min_length=2, max_length=MAX_SPECTRUM_POINTS)] | None
    ) = Field(
        default=None,
        description="Optional aligned UV/DAD spectral intensity vector (same length across runs).",
    )
    polarity: Literal["positive", "negative"] | None = None
    method_id: str | None = Field(default=None, min_length=1, max_length=100)
    record_level: Literal[
        "observed_peak",
        "deconvolved_component",
        "ion_feature",
        "putative_analyte",
        "confirmed_compound",
    ] = "observed_peak"

    @field_validator("run_id", "feature_id")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Identifiers must be nonblank")
        return value


class CorrespondenceReference(StrictModel):
    """Reference standard kept strictly separate from automatic cross-run clustering."""

    analyte_id: str = Field(min_length=1, max_length=100)
    location: float
    analyte_name: str | None = Field(default=None, min_length=1, max_length=200)
    uv_spectrum: (
        Annotated[list[float], Field(min_length=2, max_length=MAX_SPECTRUM_POINTS)] | None
    ) = None
    polarity: Literal["positive", "negative"] | None = None
    method_id: str | None = Field(default=None, min_length=1, max_length=100)
    rt_tolerance: float | None = Field(default=None, gt=0)


class CorrespondenceSpec(StrictModel):
    """Bounded cross-run peak correspondence specification."""

    observations: list[CorrespondenceObservation] = Field(min_length=2, max_length=MAX_OBSERVATIONS)
    reference_standards: list[CorrespondenceReference] | None = Field(
        default=None, max_length=MAX_STANDARDS
    )
    rt_sigma: float = Field(default=0.25, gt=0, le=1e4)
    rt_max_diff: float | None = Field(default=None, gt=0, le=1e6)
    rt_weight: float = Field(default=1.0, ge=0, le=100)
    width_weight: float = Field(default=0.0, ge=0, le=100)
    uv_weight: float | None = Field(default=None, ge=0, le=100)
    min_uv_cosine: float | None = Field(default=None, ge=0, le=1)
    min_similarity: float = Field(default=0.65, gt=0, le=1)
    ambiguity_margin: float = Field(default=0.05, ge=0, le=1)
    cross_method_policy: Literal["require_evidence", "allow", "disallow"] = "require_evidence"
    assignment_revision: str = Field(default="corr-v1", min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_unique_features(self) -> CorrespondenceSpec:
        seen: set[tuple[str, str]] = set()
        for obs in self.observations:
            key = (obs.run_id, obs.feature_id)
            if key in seen:
                raise ValueError(f"Duplicate feature {obs.feature_id!r} within run {obs.run_id!r}")
            seen.add(key)
        uv_lengths = {len(o.uv_spectrum) for o in self.observations if o.uv_spectrum is not None}
        if self.reference_standards:
            uv_lengths |= {
                len(r.uv_spectrum) for r in self.reference_standards if r.uv_spectrum is not None
            }
        if len(uv_lengths) > 1:
            raise ValueError("All supplied uv_spectrum vectors must have identical length")
        return self


def correspond_peaks(
    spec: CorrespondenceSpec,
    *,
    worker: Callable[[dict], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Match chromatographic features across runs using measure::measure_correspondence()."""
    payload = spec.model_dump(mode="json")
    execute = analysis_runtime.run_worker if worker is None else worker
    result = execute({"operation": "correspondence", "spec": payload})
    evidence: dict[str, Any] = {
        "profile": PROFILE,
        "input_sha256": sha256(payload),
        "assignment_revision": spec.assignment_revision,
        "tracks": result["tracks"],
        "assignments": result["assignments"],
        "edges": result["edges"],
        "matrix": result["matrix"],
        "reference_matches": result["reference_matches"],
        "warnings": bound_backend_warnings(result.get("warnings", [])),
        "notes": [
            "Similarity scores are heuristic correspondence evidence, not calibrated probabilities of chemical identity.",
            "Ambiguous candidates, elution-order swaps, and unresolved features are preserved explicitly.",
        ],
        "provenance": {
            "worker_sha256": getattr(result, "worker_sha256", None),
            "packages": result["packages"],
            "installed_r_code_md5": result["installed_r_code_md5"],
            "r_version": result["r_version"],
        },
    }
    evidence["evidence_sha256"] = sha256(evidence)
    return evidence
