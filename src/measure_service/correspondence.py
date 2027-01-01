"""Cross-run chromatographic peak and analyte correspondence via measure."""

from __future__ import annotations

from collections.abc import Callable
from math import isclose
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


def validate_evidence(spec: CorrespondenceSpec, evidence: dict[str, Any]) -> None:
    """Check the retained tables against the request without scoring peaks again."""
    if not isinstance(evidence, dict) or set(evidence) != {
        "profile",
        "input_sha256",
        "assignment_revision",
        "tracks",
        "assignments",
        "edges",
        "matrix",
        "reference_matches",
        "warnings",
        "notes",
        "provenance",
        "evidence_sha256",
    }:
        raise ValueError("Unexpected correspondence evidence fields")
    if (
        evidence["profile"] != PROFILE
        or evidence["assignment_revision"] != spec.assignment_revision
        or evidence["input_sha256"] != sha256(spec.model_dump(mode="json"))
        or evidence["evidence_sha256"]
        != sha256({k: v for k, v in evidence.items() if k != "evidence_sha256"})
    ):
        raise ValueError("Correspondence evidence does not match its input, revision or digest")

    provenance = evidence["provenance"]
    if (
        not isinstance(provenance, dict)
        or set(provenance) != {"worker_sha256", "packages", "installed_r_code_md5", "r_version"}
        or not isinstance(provenance["packages"], dict)
        or not provenance["packages"].get("measure")
        or not isinstance(provenance["installed_r_code_md5"], dict)
        or not isinstance(provenance["r_version"], str)
        or any(
            not isinstance(evidence[k], list) or not all(isinstance(v, str) for v in evidence[k])
            for k in ("warnings", "notes")
        )
    ):
        raise ValueError("Malformed correspondence provenance or notes")

    def rows(table):
        values = evidence[table]
        if not isinstance(values, list) or not all(isinstance(row, dict) for row in values):
            raise ValueError(f"Invalid correspondence {table}")
        if table != "edges" and any(
            row.get("assignment_revision") != spec.assignment_revision for row in values
        ):
            raise ValueError(f"Unexpected assignment revision in {table}")
        return values

    observations = {(o.run_id, o.feature_id): o for o in spec.observations}
    runs = {o.run_id for o in spec.observations}
    assigned = {}
    seen = set()
    for row in rows("assignments"):
        key = row["run_id"], row["feature_id"]
        if key not in observations or key in seen:
            raise ValueError("Unexpected or duplicate peak assignment")
        seen.add(key)
        peak = observations[key]
        for field in ("location", "area", "height", "width", "predicted_location"):
            # R serializes doubles as decimal JSON. Zero and null must still be exact.
            expected = getattr(peak, field)
            value = row[field]
            if expected is None and value is None:
                continue
            if (
                expected is None
                or type(value) not in (int, float)
                or not isclose(value, expected, rel_tol=1e-14)
            ):
                raise ValueError(f"Peak assignment changed the supplied {field}")
        if row["method_id"] != peak.method_id or row["polarity"] != peak.polarity:
            raise ValueError("Peak assignment changed the method or polarity")
        if row["track_id"] is None:
            if row["assignment_status"] != "unresolved_ambiguous":
                raise ValueError("Unassigned peak must retain its ambiguity")
            continue
        if not isinstance(row["track_id"], str) or not row["track_id"].strip():
            raise ValueError("Invalid correspondence track ID")
        cell = row["track_id"], row["run_id"]
        if cell in assigned or row["assignment_status"] not in ("matched", "singleton"):
            raise ValueError("Invalid or duplicate assignment to a track in one run")
        assigned[cell] = row
    if seen != observations.keys():
        raise ValueError("Assignments do not cover the supplied peaks")

    tracks = {track for track, _ in assigned}
    table = rows("tracks")
    if len(table) != len(tracks) or {r["track_id"] for r in table} != tracks:
        raise ValueError("Tracks do not match the peak assignments")
    cells = {(track, run) for track in tracks for run in runs}
    for row in rows("matrix"):
        cell = row["track_id"], row["run_id"]
        if cell not in cells:
            raise ValueError("Unexpected or duplicate correspondence matrix cell")
        cells.remove(cell)
        match = assigned.get(cell)
        if match is None:
            if type(row["n_alternatives"]) is not int or row["n_alternatives"] < 0:
                raise ValueError("Invalid count of alternative assignments")
            status = "unresolved_ambiguous" if row["n_alternatives"] > 0 else "missing"
            if (
                row["assignment_status"] != status
                or row["detection_status"] != status
                or any(row[k] is not None for k in ("feature_id", "location", "area"))
            ):
                raise ValueError("Invalid missing or ambiguous correspondence cell")
        elif (
            row["detection_status"] != "detected"
            or isinstance(row["area"], bool)
            or any(
                row[k] != match[k] for k in ("feature_id", "location", "area", "assignment_status")
            )
        ):
            raise ValueError("Correspondence matrix does not match the assigned peak")
    if cells:
        raise ValueError("Correspondence matrix does not cover every track and run")
    for edge in rows("edges"):
        if edge["run_a"] == edge["run_b"] or any(
            (edge[f"run_{end}"], edge[f"feature_{end}"]) not in observations for end in ("a", "b")
        ):
            raise ValueError("Correspondence edge does not join supplied peaks across runs")
    standards = {s.analyte_id for s in spec.reference_standards or ()}
    for match in rows("reference_matches"):
        if match["track_id"] not in tracks or match["analyte_id"] not in standards:
            raise ValueError("Correspondence names an unknown track or reference standard")
