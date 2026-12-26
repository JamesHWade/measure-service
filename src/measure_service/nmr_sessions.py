"""Owner-scoped SQLite persistence and strict Pydantic models for NMR verification."""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from measure_methods.nmr.solvents import resolve_solvent
from measure_methods.nmr.spectra_1d import extract_initial_1d_peaks, slice_1d_ppm_window

from .nmr_backend import run_nmr_sidecar
from .nmr_report import render_nmr_report_html
from .nmr_schema import ensure_nmr_schema
from .storage import canonical, now, registry_connection, sha256

MAX_CANDIDATES = 64
MAX_1H_PEAKS = 256
MAX_13C_PEAKS = 256
MAX_1D_SPECTRUM_POINTS = 32_768
MAX_WINDOW_POINTS = 4_000


def _finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite JSON number")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{name} must be finite")
    return num


class NMR1HPeak(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shift_ppm: float = Field(ge=-10.0, le=30.0)
    multiplicity: str | None = Field(default=None, max_length=32)
    integral_h: float | None = Field(default=None, ge=0.0, le=500.0)
    j_hz: list[float] = Field(default_factory=list, max_length=8)

    @field_validator("shift_ppm", mode="before")
    @classmethod
    def _check_shift(cls, v: Any) -> float:
        return _finite_number(v, "shift_ppm")

    @field_validator("integral_h", mode="before")
    @classmethod
    def _check_integral(cls, v: Any) -> float | None:
        if v is None:
            return None
        return _finite_number(v, "integral_h")

    @field_validator("j_hz", mode="before")
    @classmethod
    def _check_j_hz(cls, v: Any) -> list[float]:
        if v is None:
            return []
        if not isinstance(v, list):
            raise ValueError("j_hz must be a list of finite numbers")
        out = []
        for x in v:
            num = _finite_number(x, "j_hz")
            if num < 0.0 or num > 500.0:
                raise ValueError("j_hz entries must lie in [0, 500] Hz")
            out.append(num)
        return out


class NMRCandidateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    structure: str = Field(min_length=1, max_length=4096)
    label: str | None = Field(default=None, max_length=128)
    input_format: Literal["auto", "smiles", "inchi", "molblock"] = "auto"


class NMRExcludedInterval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lo_ppm: float = Field(ge=-50.0, le=300.0)
    hi_ppm: float = Field(ge=-50.0, le=300.0)
    label: str = Field(default="excluded_solvent", min_length=1, max_length=64)

    @field_validator("lo_ppm", "hi_ppm", mode="before")
    @classmethod
    def _check_bounds(cls, v: Any) -> float:
        return _finite_number(v, "excluded_interval")

    @model_validator(mode="after")
    def _order_bounds(self) -> NMRExcludedInterval:
        if self.lo_ppm > self.hi_ppm:
            self.lo_ppm, self.hi_ppm = self.hi_ppm, self.lo_ppm
        return self


class NMRRegister1DSpectrumRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    nucleus: Literal["1H", "13C"] = "1H"
    solvent: str = Field(min_length=1, max_length=64)
    frequency_mhz: float = Field(gt=1.0, le=2000.0)
    ppm: list[float] = Field(min_length=5, max_length=MAX_1D_SPECTRUM_POINTS)
    intensity: list[float] = Field(min_length=5, max_length=MAX_1D_SPECTRUM_POINTS)
    specimen_id: str | None = Field(default=None, min_length=1, max_length=128)
    source_sha256: str | None = Field(default=None, min_length=64, max_length=64)
    parser_declaration: dict[str, Any] | None = None
    processing_settings: dict[str, Any] = Field(default_factory=dict)
    excluded_intervals: list[NMRExcludedInterval] = Field(default_factory=list, max_length=32)
    initial_1h_peaks: list[NMR1HPeak] | None = Field(default=None, max_length=MAX_1H_PEAKS)
    initial_13c_peaks: list[float] | None = Field(default=None, max_length=MAX_13C_PEAKS)

    @field_validator("frequency_mhz", mode="before")
    @classmethod
    def _check_freq(cls, v: Any) -> float:
        return _finite_number(v, "frequency_mhz")

    @field_validator("ppm", "intensity", mode="before")
    @classmethod
    def _check_arrays(cls, v: Any) -> list[float]:
        if not isinstance(v, list):
            raise ValueError("ppm and intensity must be JSON arrays of finite numbers")
        return [_finite_number(x, "spectrum_array") for x in v]

    @field_validator("initial_13c_peaks", mode="before")
    @classmethod
    def _check_init_13c(cls, v: Any) -> list[float] | None:
        if v is None:
            return None
        if not isinstance(v, list):
            raise ValueError("initial_13c_peaks must be a list of finite numbers")
        return [_finite_number(x, "initial_13c_peaks") for x in v]

    @model_validator(mode="after")
    def _check_curve_shape(self) -> NMRRegister1DSpectrumRequest:
        if len(self.ppm) != len(self.intensity):
            raise ValueError("ppm and intensity arrays must have identical length")
        diffs = [self.ppm[i + 1] - self.ppm[i] for i in range(len(self.ppm) - 1)]
        if not (all(d > 0.0 for d in diffs) or all(d < 0.0 for d in diffs)):
            raise ValueError("ppm axis must be strictly monotonic (ascending or descending)")
        return self


class NMRInspectWindowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spectrum_id: str = Field(min_length=1, max_length=64)
    ppm_lo: float = Field(ge=-50.0, le=300.0)
    ppm_hi: float = Field(ge=-50.0, le=300.0)
    deconvolve: bool = True
    peak_centers: list[float] | None = Field(default=None, max_length=12)
    max_components: int = Field(default=6, ge=1, le=12)
    integrate: bool = True
    max_points: int = Field(default=MAX_WINDOW_POINTS, ge=10, le=MAX_WINDOW_POINTS)
    saturation_threshold: float | None = Field(default=None, gt=0.0)

    @field_validator("ppm_lo", "ppm_hi", mode="before")
    @classmethod
    def _check_win_bounds(cls, v: Any) -> float:
        return _finite_number(v, "ppm_window_bound")

    @field_validator("peak_centers", mode="before")
    @classmethod
    def _check_centers(cls, v: Any) -> list[float] | None:
        if v is None:
            return None
        if not isinstance(v, list):
            raise ValueError("peak_centers must be a list of finite numbers")
        return [_finite_number(x, "peak_centers") for x in v]

    @model_validator(mode="after")
    def _check_non_degenerate_window(self) -> NMRInspectWindowRequest:
        if self.ppm_lo > self.ppm_hi:
            self.ppm_lo, self.ppm_hi = self.ppm_hi, self.ppm_lo
        if self.ppm_hi - self.ppm_lo <= 0.0:
            raise ValueError("ppm window must have positive width (ppm_lo < ppm_hi)")
        return self


class NMRRevisePeaksRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spectrum_id: str = Field(min_length=1, max_length=64)
    parent_revision_id: str = Field(min_length=1, max_length=64)
    inspection_id: str | None = Field(default=None, min_length=1, max_length=64)
    rationale: str = Field(min_length=3, max_length=1000)
    revised_1h_peaks: list[NMR1HPeak] | None = Field(default=None, max_length=MAX_1H_PEAKS)
    revised_13c_peaks: list[float] | None = Field(default=None, max_length=MAX_13C_PEAKS)

    @field_validator("revised_13c_peaks", mode="before")
    @classmethod
    def _check_rev_13c(cls, v: Any) -> list[float] | None:
        if v is None:
            return None
        if not isinstance(v, list):
            raise ValueError("revised_13c_peaks must be a list of finite numbers")
        return [_finite_number(x, "revised_13c_peaks") for x in v]

    @model_validator(mode="after")
    def _require_one_nucleus_list(self) -> NMRRevisePeaksRequest:
        if self.revised_1h_peaks is None and self.revised_13c_peaks is None:
            raise ValueError("Supply either revised_1h_peaks or revised_13c_peaks")
        if self.revised_1h_peaks is not None and self.revised_13c_peaks is not None:
            raise ValueError("Supply only one of revised_1h_peaks or revised_13c_peaks")
        return self


class NMRVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="NMR verification session", min_length=1, max_length=200)
    formula: str = Field(min_length=1, max_length=128)
    solvent: str = Field(min_length=1, max_length=64)
    experimental_1h_peaks: list[NMR1HPeak] = Field(default_factory=list, max_length=MAX_1H_PEAKS)
    experimental_13c_peaks: list[float] = Field(default_factory=list, max_length=MAX_13C_PEAKS)
    spectrum_1h_id: str | None = Field(default=None, max_length=64)
    peak_revision_1h_id: str | None = Field(default=None, max_length=64)
    spectrum_13c_id: str | None = Field(default=None, max_length=64)
    peak_revision_13c_id: str | None = Field(default=None, max_length=64)
    candidates: list[NMRCandidateInput] = Field(min_length=1, max_length=MAX_CANDIDATES)
    engine: Literal["physics_fallback", "sota_5fold", "sota_10fold"] = "physics_fallback"
    require_complete_stereo: bool = False
    allow_implicit_salt_split: bool = False
    session_id: str | None = Field(default=None, max_length=64)

    @field_validator("experimental_13c_peaks", mode="before")
    @classmethod
    def _check_13c(cls, v: Any) -> list[float]:
        if v is None:
            return []
        if not isinstance(v, list):
            raise ValueError("experimental_13c_peaks must be a list of finite numbers")
        out = []
        for x in v:
            num = _finite_number(x, "experimental_13c_peaks")
            if num < -50.0 or num > 300.0:
                raise ValueError("13C shifts must lie in [-50, 300] ppm")
            out.append(num)
        return out

    @model_validator(mode="after")
    def _require_non_empty_peaks(self) -> NMRVerifyRequest:
        has_inline = bool(self.experimental_1h_peaks) or bool(self.experimental_13c_peaks)
        has_linked = bool(self.spectrum_1h_id) or bool(self.spectrum_13c_id)
        if not has_inline and not has_linked:
            raise ValueError(
                "At least one experimental 1H or 13C peak (inline or via owned spectrum_1h_id/spectrum_13c_id) "
                "is required for verification"
            )
        if self.peak_revision_1h_id and not self.spectrum_1h_id:
            raise ValueError("peak_revision_1h_id requires spectrum_1h_id")
        if self.peak_revision_13c_id and not self.spectrum_13c_id:
            raise ValueError("peak_revision_13c_id requires spectrum_13c_id")
        if self.spectrum_1h_id and self.experimental_1h_peaks:
            raise ValueError(
                "Supply either experimental_1h_peaks or spectrum_1h_id (not both); "
                "use measurement_nmr_revise_peaks to record peak edits on a linked spectrum"
            )
        if self.spectrum_13c_id and self.experimental_13c_peaks:
            raise ValueError(
                "Supply either experimental_13c_peaks or spectrum_13c_id (not both); "
                "use measurement_nmr_revise_peaks to record peak edits on a linked spectrum"
            )
        return self


class NMRValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    formula: str | None = Field(default=None, max_length=128)
    solvent: str = Field(default="CDCl3", min_length=1, max_length=64)
    experimental_1h_peaks: list[NMR1HPeak] = Field(default_factory=list, max_length=MAX_1H_PEAKS)
    experimental_13c_peaks: list[float] = Field(default_factory=list, max_length=MAX_13C_PEAKS)
    candidates: list[NMRCandidateInput] = Field(min_length=1, max_length=MAX_CANDIDATES)
    require_complete_stereo: bool = False
    allow_implicit_salt_split: bool = False

    @field_validator("experimental_13c_peaks", mode="before")
    @classmethod
    def _check_13c(cls, v: Any) -> list[float]:
        if v is None:
            return []
        if not isinstance(v, list):
            raise ValueError("experimental_13c_peaks must be a list of finite numbers")
        return [_finite_number(x, "experimental_13c_peaks") for x in v]


class NMRCompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    structure_a: str = Field(min_length=1, max_length=4096)
    structure_b: str = Field(min_length=1, max_length=4096)
    formula: str = Field(min_length=1, max_length=128)
    solvent: str = Field(min_length=1, max_length=64)
    experimental_1h_peaks: list[NMR1HPeak] = Field(default_factory=list, max_length=MAX_1H_PEAKS)
    experimental_13c_peaks: list[float] = Field(default_factory=list, max_length=MAX_13C_PEAKS)
    engine: Literal["physics_fallback", "sota_5fold", "sota_10fold"] = "physics_fallback"
    allow_implicit_salt_split: bool = False
    session_id: str | None = Field(default=None, max_length=64)

    @field_validator("experimental_13c_peaks", mode="before")
    @classmethod
    def _check_13c(cls, v: Any) -> list[float]:
        if v is None:
            return []
        if not isinstance(v, list):
            raise ValueError("experimental_13c_peaks must be a list of finite numbers")
        return [_finite_number(x, "experimental_13c_peaks") for x in v]

    @model_validator(mode="after")
    def _require_non_empty_peaks(self) -> NMRCompareRequest:
        if not self.experimental_1h_peaks and not self.experimental_13c_peaks:
            raise ValueError(
                "At least one experimental 1H or 13C peak is required for isomer comparison"
            )
        return self


class NMRPredict2DRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    structure_a: str = Field(min_length=1, max_length=4096)
    structure_b: str = Field(min_length=1, max_length=4096)
    solvent: str = Field(min_length=1, max_length=64)
    engine: Literal["physics_fallback", "sota_5fold", "sota_10fold"] = "physics_fallback"
    tol_1h_ppm: float = Field(default=0.20, gt=0.0, le=5.0)
    tol_13c_ppm: float = Field(default=2.5, gt=0.0, le=30.0)
    include_4j_w: bool = False

    @field_validator("tol_1h_ppm", "tol_13c_ppm", mode="before")
    @classmethod
    def _check_tol(cls, v: Any) -> float:
        return _finite_number(v, "tolerance")


def nmr_capabilities() -> dict[str, Any]:
    """Probe the optional NMR verification sidecar without requiring R."""
    sidecar = run_nmr_sidecar("capabilities", {})
    return {
        "evidence_kind": "nmr_capabilities",
        "capabilities": sidecar["result"],
        "provenance": sidecar["provenance"],
    }


def validate_nmr_candidates(request: NMRValidateRequest) -> dict[str, Any]:
    """Run deterministic 25-gate RDKit validation and topicity checks via the sidecar."""
    payload = request.model_dump(mode="json")
    sidecar = run_nmr_sidecar("validate_candidates", payload)
    return {
        "evidence_kind": "nmr_candidate_validation",
        "observed_measurement": False,
        "result": sidecar["result"],
        "provenance": sidecar["provenance"],
    }


def _load_owned_spectrum_revision(
    con: Any,
    owner: str,
    spectrum_id: str,
    revision_id: str | None,
    expected_nucleus: str,
) -> dict[str, Any]:
    spec_row = con.execute(
        """
        SELECT id, nucleus, solvent, frequency_mhz, source_sha256, curve_sha256,
               excluded_intervals, specimen_id
        FROM nmr_1d_spectra
        WHERE id = ? AND owner = ?
        """,
        (spectrum_id, owner),
    ).fetchone()
    if spec_row is None:
        raise ValueError("Owned 1D NMR spectrum was not found")
    if str(spec_row[1]).upper() != expected_nucleus.upper():
        raise ValueError(
            f"Spectrum {spectrum_id} has nucleus {spec_row[1]!r}, expected {expected_nucleus!r}"
        )
    if revision_id is not None:
        rev_row = con.execute(
            """
            SELECT id, revision_number, source_kind, peaks_payload, peaks_sha256, inspection_id
            FROM nmr_peak_revisions
            WHERE id = ? AND spectrum_id = ? AND owner = ?
            """,
            (revision_id, spectrum_id, owner),
        ).fetchone()
    else:
        rev_row = con.execute(
            """
            SELECT id, revision_number, source_kind, peaks_payload, peaks_sha256, inspection_id
            FROM nmr_peak_revisions
            WHERE spectrum_id = ? AND owner = ?
            ORDER BY revision_number DESC, id DESC
            LIMIT 1
            """,
            (spectrum_id, owner),
        ).fetchone()
    if rev_row is None:
        raise ValueError("Owned 1D NMR peak revision was not found")
    loaded_peaks = json.loads(rev_row[3])
    max_peaks = MAX_1H_PEAKS if expected_nucleus.upper() == "1H" else MAX_13C_PEAKS
    if len(loaded_peaks) > max_peaks:
        raise ValueError(
            f"Linked 1D {expected_nucleus} peak revision {rev_row[0]} contains {len(loaded_peaks)} "
            f"peaks, exceeding the {max_peaks}-peak verification limit; revise peaks to select "
            "diagnostic resonances before verification"
        )
    return {
        "spectrum_id": str(spec_row[0]),
        "nucleus": str(spec_row[1]),
        "solvent": str(spec_row[2]),
        "frequency_mhz": float(spec_row[3]),
        "source_sha256": str(spec_row[4]),
        "curve_sha256": str(spec_row[5]),
        "excluded_intervals": json.loads(spec_row[6]),
        "specimen_id": spec_row[7],
        "revision_id": str(rev_row[0]),
        "revision_number": int(rev_row[1]),
        "source_kind": str(rev_row[2]),
        "peaks": json.loads(rev_row[3]),
        "peaks_sha256": str(rev_row[4]),
        "inspection_id": rev_row[5],
    }


def _prepare_1d_spectrum_record(
    request: NMRRegister1DSpectrumRequest, timestamp: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate, extract initial peaks, and build DB + response payloads for a 1D NMR spectrum."""
    excluded = [iv.model_dump(mode="json") for iv in request.excluded_intervals]
    curve_obj = {"ppm": request.ppm, "intensity": request.intensity}
    curve_digest = sha256(curve_obj)
    source_digest = request.source_sha256 or curve_digest

    extracted = extract_initial_1d_peaks(
        request.ppm,
        request.intensity,
        nucleus=request.nucleus,
        excluded_intervals=excluded,
        frequency_mhz=float(request.frequency_mhz),
    )
    if request.nucleus == "1H":
        if request.initial_1h_peaks is not None:
            peaks_data = [p.model_dump(mode="json") for p in request.initial_1h_peaks]
            source_kind = "caller_supplied_initial"
        else:
            peaks_data = [
                {
                    "shift_ppm": p["shift_ppm"],
                    "multiplicity": p.get("multiplicity"),
                    "integral_h": p.get("integral_h"),
                    "j_hz": list(p.get("j_hz", [])),
                }
                for p in extracted["peaks"]
            ]
            if len(peaks_data) > MAX_1H_PEAKS:
                raise ValueError(
                    f"Automatic peak extraction detected {len(peaks_data)} 1H peaks, exceeding "
                    f"the {MAX_1H_PEAKS}-peak limit; supply explicit initial_1h_peaks or clean/mask "
                    "the trace before registration"
                )
            source_kind = "auto_extracted"
    else:
        if request.initial_13c_peaks is not None:
            peaks_data = [float(v) for v in request.initial_13c_peaks]
            source_kind = "caller_supplied_initial"
        else:
            peaks_data = [float(p["shift_ppm"]) for p in extracted["peaks"]]
            if len(peaks_data) > MAX_13C_PEAKS:
                raise ValueError(
                    f"Automatic peak extraction detected {len(peaks_data)} 13C peaks, exceeding "
                    f"the {MAX_13C_PEAKS}-peak limit; supply explicit initial_13c_peaks or clean/mask "
                    "the trace before registration"
                )
            source_kind = "auto_extracted"

    peaks_digest = sha256(peaks_data)
    spectrum_id = f"nmr_spec_{uuid.uuid4().hex[:12]}"
    revision_id = f"nmr_prev_{uuid.uuid4().hex[:12]}"
    db_row = {
        "spectrum_id": spectrum_id,
        "revision_id": revision_id,
        "request": request,
        "source_digest": source_digest,
        "curve_digest": curve_digest,
        "excluded": excluded,
        "source_kind": source_kind,
        "peaks_data": peaks_data,
        "peaks_digest": peaks_digest,
        "timestamp": timestamp,
    }
    response = {
        "evidence_kind": "nmr_1d_spectrum",
        "observed_measurement": True,
        "spectrum_id": spectrum_id,
        "specimen_id": request.specimen_id,
        "title": request.title,
        "nucleus": request.nucleus,
        "solvent": request.solvent,
        "frequency_mhz": float(request.frequency_mhz),
        "n_points": len(request.ppm),
        "ppm_range": [min(request.ppm), max(request.ppm)],
        "excluded_intervals": excluded,
        "source_sha256": source_digest,
        "curve_sha256": curve_digest,
        "initial_revision": {
            "revision_id": revision_id,
            "revision_number": 1,
            "source_kind": source_kind,
            "peaks_sha256": peaks_digest,
            "n_peaks": len(peaks_data),
            "peaks": peaks_data,
        },
        "extraction_summary": {
            "noise_sigma": extracted["noise_sigma"],
            "n_masked_points": extracted["n_masked_points"],
            "saturation_detected": extracted["saturation_detected"],
            "saturated_point_count": extracted["saturated_point_count"],
        },
        "created_at": timestamp,
    }
    return db_row, response


def _insert_1d_spectrum_record(con: Any, owner: str, db_row: dict[str, Any]) -> None:
    req: NMRRegister1DSpectrumRequest = db_row["request"]
    con.execute(
        """
        INSERT INTO nmr_1d_spectra (
          id, owner, specimen_id, title, nucleus, solvent, frequency_mhz,
          source_sha256, curve_sha256, parser_declaration, processing_settings,
          excluded_intervals, ppm_axis, intensity, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            db_row["spectrum_id"],
            owner,
            req.specimen_id,
            req.title,
            req.nucleus,
            req.solvent,
            float(req.frequency_mhz),
            db_row["source_digest"],
            db_row["curve_digest"],
            canonical(req.parser_declaration) if req.parser_declaration is not None else None,
            canonical(req.processing_settings),
            canonical(db_row["excluded"]),
            canonical(req.ppm),
            canonical(req.intensity),
            db_row["timestamp"],
        ),
    )
    con.execute(
        """
        INSERT INTO nmr_peak_revisions (
          id, spectrum_id, owner, revision_number, parent_revision_id,
          inspection_id, source_kind, rationale, peaks_payload, peaks_sha256, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            db_row["revision_id"],
            db_row["spectrum_id"],
            owner,
            1,
            None,
            None,
            db_row["source_kind"],
            "Initial peak list recorded upon owned 1D spectrum registration",
            canonical(db_row["peaks_data"]),
            db_row["peaks_digest"],
            db_row["timestamp"],
        ),
    )


def register_1d_nmr_spectrum(owner: str, request: NMRRegister1DSpectrumRequest) -> dict[str, Any]:
    """Persist an owned 1D NMR spectrum and its initial immutable peak-list revision."""
    db_row, response = _prepare_1d_spectrum_record(request, now())
    with registry_connection(write=True) as con:
        ensure_nmr_schema(con)
        _insert_1d_spectrum_record(con, owner, db_row)
    return response


def inspect_1d_nmr_window(owner: str, request: NMRInspectWindowRequest) -> dict[str, Any]:
    """Slice an owned 1D NMR spectrum ppm window, run Lorentzian deconvolution, and log audit."""
    with registry_connection(write=False) as con:
        has_table = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nmr_1d_spectra'"
        ).fetchone()
        if has_table is None:
            raise ValueError("Owned 1D NMR spectrum was not found")
        row = con.execute(
            """
            SELECT id, nucleus, solvent, frequency_mhz, source_sha256, curve_sha256,
                   excluded_intervals, ppm_axis, intensity
            FROM nmr_1d_spectra
            WHERE id = ? AND owner = ?
            """,
            (request.spectrum_id, owner),
        ).fetchone()
        if row is None:
            raise ValueError("Owned 1D NMR spectrum was not found")

    nucleus = str(row[1])
    solvent = str(row[2])
    freq_mhz = float(row[3])
    source_sha = str(row[4])
    curve_sha = str(row[5])
    excluded = json.loads(row[6])
    ppm_axis = json.loads(row[7])
    intensity = json.loads(row[8])

    window_res = slice_1d_ppm_window(
        ppm_axis,
        intensity,
        request.ppm_lo,
        request.ppm_hi,
        excluded_intervals=excluded,
        frequency_mhz=freq_mhz,
        max_points=request.max_points,
        saturation_threshold=request.saturation_threshold,
        deconvolve=request.deconvolve,
        peak_centers=request.peak_centers,
        max_components=request.max_components,
        integrate=request.integrate,
    )

    req_digest = sha256(request.model_dump(mode="json"))
    res_digest = sha256(window_res)
    timestamp = now()
    inspection_id = f"nmr_win_{uuid.uuid4().hex[:12]}"

    with registry_connection(write=True) as con:
        ensure_nmr_schema(con)
        con.execute(
            """
            INSERT INTO nmr_window_inspections (
              id, spectrum_id, owner, ppm_lo, ppm_hi,
              request_sha256, result_sha256, result_payload, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                inspection_id,
                request.spectrum_id,
                owner,
                float(request.ppm_lo),
                float(request.ppm_hi),
                req_digest,
                res_digest,
                canonical(window_res),
                timestamp,
            ),
        )

    return {
        "evidence_kind": "nmr_1d_window_inspection",
        "observed_measurement": True,
        "inspection_id": inspection_id,
        "spectrum_id": request.spectrum_id,
        "nucleus": nucleus,
        "solvent": solvent,
        "frequency_mhz": freq_mhz,
        "source_sha256": source_sha,
        "curve_sha256": curve_sha,
        "request_sha256": req_digest,
        "result_sha256": res_digest,
        "created_at": timestamp,
        "result": window_res,
    }


def revise_1d_nmr_peaks(owner: str, request: NMRRevisePeaksRequest) -> dict[str, Any]:
    """Append an immutable peak-list revision linked to an owned spectrum and optional window inspection."""
    with registry_connection(write=True) as con:
        ensure_nmr_schema(con)
        spec_row = con.execute(
            "SELECT id, nucleus, curve_sha256 FROM nmr_1d_spectra WHERE id = ? AND owner = ?",
            (request.spectrum_id, owner),
        ).fetchone()
        if spec_row is None:
            raise ValueError("Owned 1D NMR spectrum was not found")
        nucleus = str(spec_row[1])
        curve_sha = str(spec_row[2])

        if nucleus == "1H" and request.revised_1h_peaks is None:
            raise ValueError("Spectrum nucleus is 1H; supply revised_1h_peaks")
        if nucleus == "13C" and request.revised_13c_peaks is None:
            raise ValueError("Spectrum nucleus is 13C; supply revised_13c_peaks")

        parent_row = con.execute(
            """
            SELECT id, revision_number FROM nmr_peak_revisions
            WHERE id = ? AND spectrum_id = ? AND owner = ?
            """,
            (request.parent_revision_id, request.spectrum_id, owner),
        ).fetchone()
        if parent_row is None:
            raise ValueError("Parent peak revision was not found for this spectrum")

        if request.inspection_id is not None:
            insp_row = con.execute(
                """
                SELECT id FROM nmr_window_inspections
                WHERE id = ? AND spectrum_id = ? AND owner = ?
                """,
                (request.inspection_id, request.spectrum_id, owner),
            ).fetchone()
            if insp_row is None:
                raise ValueError("Referenced window inspection was not found for this spectrum")

        max_rev_row = con.execute(
            "SELECT MAX(revision_number) FROM nmr_peak_revisions WHERE spectrum_id = ? AND owner = ?",
            (request.spectrum_id, owner),
        ).fetchone()
        next_rev = int(max_rev_row[0] or 0) + 1

        peaks_data = (
            [p.model_dump(mode="json") for p in request.revised_1h_peaks]
            if request.revised_1h_peaks is not None
            else [float(v) for v in (request.revised_13c_peaks or [])]
        )
        peaks_digest = sha256(peaks_data)
        timestamp = now()
        revision_id = f"nmr_prev_{uuid.uuid4().hex[:12]}"

        con.execute(
            """
            INSERT INTO nmr_peak_revisions (
              id, spectrum_id, owner, revision_number, parent_revision_id,
              inspection_id, source_kind, rationale, peaks_payload, peaks_sha256, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                revision_id,
                request.spectrum_id,
                owner,
                next_rev,
                request.parent_revision_id,
                request.inspection_id,
                "analyst_revised",
                request.rationale,
                canonical(peaks_data),
                peaks_digest,
                timestamp,
            ),
        )

    return {
        "evidence_kind": "nmr_peak_revision",
        "observed_measurement": False,
        "derived_from_observed_spectrum": True,
        "spectrum_id": request.spectrum_id,
        "curve_sha256": curve_sha,
        "revision_id": revision_id,
        "revision_number": next_rev,
        "parent_revision_id": request.parent_revision_id,
        "inspection_id": request.inspection_id,
        "rationale": request.rationale,
        "peaks_sha256": peaks_digest,
        "n_peaks": len(peaks_data),
        "peaks": peaks_data,
        "created_at": timestamp,
    }


def _canonical_solvent_key(name: str) -> str:
    spec, _ = resolve_solvent(name)
    if spec is not None:
        return spec.canonical_name.lower()
    return name.strip().lower()


def _assert_matching_solvent(
    artifact_kind: str, artifact_id: str, recorded_solvent: str, requested_solvent: str
) -> None:
    if _canonical_solvent_key(recorded_solvent) != _canonical_solvent_key(requested_solvent):
        raise ValueError(
            f"Solvent mismatch for {artifact_kind} {artifact_id!r}: "
            f"recorded in {recorded_solvent!r}, cannot verify as {requested_solvent!r}"
        )


def verify_and_record_nmr_session(owner: str, request: NMRVerifyRequest) -> dict[str, Any]:
    """Run forward NMR verification via sidecar and persist immutable results in SQLite."""
    payload = request.model_dump(mode="json")
    linked_spectra: dict[str, Any] = {}
    excluded_1h: list[dict[str, Any]] = []
    excluded_13c: list[dict[str, Any]] = []

    if request.spectrum_1h_id is not None or request.spectrum_13c_id is not None:
        with registry_connection(write=False) as con:
            has_table = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nmr_1d_spectra'"
            ).fetchone()
            if has_table is None:
                raise ValueError("Owned 1D NMR spectrum was not found")
            if request.spectrum_1h_id is not None:
                ref_1h = _load_owned_spectrum_revision(
                    con, owner, request.spectrum_1h_id, request.peak_revision_1h_id, "1H"
                )
                _assert_matching_solvent(
                    "1H spectrum", ref_1h["spectrum_id"], ref_1h["solvent"], request.solvent
                )
                payload["experimental_1h_peaks"] = ref_1h["peaks"]
                excluded_1h = ref_1h["excluded_intervals"]
                linked_spectra["1H"] = {
                    "spectrum_id": ref_1h["spectrum_id"],
                    "specimen_id": ref_1h["specimen_id"],
                    "source_sha256": ref_1h["source_sha256"],
                    "curve_sha256": ref_1h["curve_sha256"],
                    "revision_id": ref_1h["revision_id"],
                    "revision_number": ref_1h["revision_number"],
                    "peaks_sha256": ref_1h["peaks_sha256"],
                    "inspection_id": ref_1h["inspection_id"],
                }
            if request.spectrum_13c_id is not None:
                ref_13c = _load_owned_spectrum_revision(
                    con, owner, request.spectrum_13c_id, request.peak_revision_13c_id, "13C"
                )
                _assert_matching_solvent(
                    "13C spectrum", ref_13c["spectrum_id"], ref_13c["solvent"], request.solvent
                )
                payload["experimental_13c_peaks"] = ref_13c["peaks"]
                excluded_13c = ref_13c["excluded_intervals"]
                linked_spectra["13C"] = {
                    "spectrum_id": ref_13c["spectrum_id"],
                    "specimen_id": ref_13c["specimen_id"],
                    "source_sha256": ref_13c["source_sha256"],
                    "curve_sha256": ref_13c["curve_sha256"],
                    "revision_id": ref_13c["revision_id"],
                    "revision_number": ref_13c["revision_number"],
                    "peaks_sha256": ref_13c["peaks_sha256"],
                    "inspection_id": ref_13c["inspection_id"],
                }

    if not payload["experimental_1h_peaks"] and not payload["experimental_13c_peaks"]:
        raise ValueError("Resolved 1H and 13C peak lists are both empty")

    payload["excluded_1h_intervals"] = excluded_1h
    payload["excluded_13c_intervals"] = excluded_13c

    spec_for_session = {
        "title": payload["title"],
        "formula": payload["formula"],
        "solvent": payload["solvent"],
        "experimental_1h_peaks": payload["experimental_1h_peaks"],
        "experimental_13c_peaks": payload["experimental_13c_peaks"],
        "linked_spectra": linked_spectra,
        "engine": payload["engine"],
        "require_complete_stereo": payload["require_complete_stereo"],
        "allow_implicit_salt_split": payload["allow_implicit_salt_split"],
    }
    spec_sha = sha256(spec_for_session)

    # Validate existing session ownership and sample identity (formula/solvent) before
    # running the sidecar so incompatible requests fail closed immediately.
    if request.session_id is not None:
        with registry_connection(write=False) as con:
            has_table = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nmr_sessions'"
            ).fetchone()
            if has_table is None:
                raise ValueError("NMR verification session was not found")
            existing = con.execute(
                "SELECT id, formula, solvent FROM nmr_sessions WHERE id = ? AND owner = ?",
                (request.session_id, owner),
            ).fetchone()
            if existing is None:
                raise ValueError("NMR verification session was not found")
            stored_formula = str(existing[1]).strip().replace(" ", "")
            req_formula = str(request.formula).strip().replace(" ", "")
            stored_solvent = str(existing[2]).strip().lower()
            req_solvent = str(request.solvent).strip().lower()
            if stored_formula != req_formula or stored_solvent != req_solvent:
                raise ValueError(
                    f"Session {request.session_id} expects formula={existing[1]!r} and "
                    f"solvent={existing[2]!r}, got formula={request.formula!r} and "
                    f"solvent={request.solvent!r}; start a new session for a different sample"
                )

    sidecar = run_nmr_sidecar("verify_candidates", payload)
    result = sidecar["result"]
    provenance = dict(sidecar["provenance"])
    if linked_spectra:
        provenance["linked_spectra"] = linked_spectra
    # Persist each evaluation's own immutable spectral specification so revised peak
    # lists or engine re-runs within a session never misrepresent the scored evidence.
    provenance["evaluation_spec"] = spec_for_session
    provenance["evaluation_spec_sha256"] = spec_sha
    timestamp = now()
    eval_id = f"nmr_eval_{uuid.uuid4().hex[:12]}"

    with registry_connection(write=True) as con:
        ensure_nmr_schema(con)
        if request.session_id is not None:
            row = con.execute(
                "SELECT id, formula, solvent FROM nmr_sessions WHERE id = ? AND owner = ?",
                (request.session_id, owner),
            ).fetchone()
            if row is None:
                raise ValueError("NMR verification session was not found")
            session_id = str(row[0])
            con.execute(
                "UPDATE nmr_sessions SET updated_at = ? WHERE id = ? AND owner = ?",
                (timestamp, session_id, owner),
            )
        else:
            session_id = f"nmr_sess_{uuid.uuid4().hex[:12]}"
            con.execute(
                """
                INSERT INTO nmr_sessions (
                  id, owner, title, formula, solvent, request_sha256, engine,
                  blind_isolation, spec_payload, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    owner,
                    request.title,
                    request.formula,
                    request.solvent,
                    spec_sha,
                    request.engine,
                    1 if result.get("blind_isolation", True) else 0,
                    canonical(spec_for_session),
                    timestamp,
                    timestamp,
                ),
            )

        con.execute(
            """
            INSERT INTO nmr_evaluations (
              id, session_id, owner, request_sha256, response_sha256, engine,
              confidence_tier, abstain, result_payload, provenance_payload, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                eval_id,
                session_id,
                owner,
                provenance["request_sha256"],
                provenance["response_sha256"],
                request.engine,
                str(result["confidence_tier"]),
                1 if result.get("abstain") else 0,
                canonical(result),
                canonical(provenance),
                timestamp,
            ),
        )

    return {
        "evidence_kind": "nmr_simulated_verification",
        "observed_measurement": False,
        "session_id": session_id,
        "evaluation_id": eval_id,
        "spec_sha256": spec_sha,
        "spec": spec_for_session,
        "created_at": timestamp,
        "result": result,
        "provenance": provenance,
    }


def get_nmr_session(owner: str, session_id: str) -> dict[str, Any]:
    """Retrieve an owner-scoped NMR verification session, evaluations, and comparisons."""
    with registry_connection(write=False) as con:
        has_table = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nmr_sessions'"
        ).fetchone()
        if has_table is None:
            raise ValueError("NMR verification session was not found")
        row = con.execute(
            """
            SELECT id, title, formula, solvent, request_sha256, engine,
                   blind_isolation, spec_payload, created_at, updated_at
            FROM nmr_sessions
            WHERE id = ? AND owner = ?
            """,
            (session_id, owner),
        ).fetchone()
        if row is None:
            raise ValueError("NMR verification session was not found")

        eval_rows = con.execute(
            """
            SELECT id, request_sha256, response_sha256, engine, confidence_tier,
                   abstain, result_payload, provenance_payload, created_at
            FROM nmr_evaluations
            WHERE session_id = ? AND owner = ?
            ORDER BY created_at ASC, id ASC
            """,
            (session_id, owner),
        ).fetchall()

        cmp_rows = con.execute(
            """
            SELECT id, request_sha256, response_sha256, result_payload,
                   provenance_payload, created_at
            FROM nmr_comparisons
            WHERE session_id = ? AND owner = ?
            ORDER BY created_at ASC, id ASC
            """,
            (session_id, owner),
        ).fetchall()

    session_spec = json.loads(row[7])
    eval_entries = []
    for er in eval_rows:
        ev_prov = json.loads(er[7])
        eval_entries.append(
            {
                "evaluation_id": er[0],
                "request_sha256": er[1],
                "response_sha256": er[2],
                "engine": er[3],
                "confidence_tier": er[4],
                "abstain": bool(er[5]),
                "spec": ev_prov.get("evaluation_spec", session_spec),
                "spec_sha256": ev_prov.get("evaluation_spec_sha256", row[4]),
                "result": json.loads(er[6]),
                "provenance": ev_prov,
                "created_at": er[8],
            }
        )

    return {
        "evidence_kind": "nmr_verification_session",
        "observed_measurement": False,
        "session_id": row[0],
        "title": row[1],
        "formula": row[2],
        "solvent": row[3],
        "spec_sha256": row[4],
        "engine": row[5],
        "blind_isolation": bool(row[6]),
        "spec": session_spec,
        "created_at": row[8],
        "updated_at": row[9],
        "evaluations": eval_entries,
        "comparisons": [
            {
                "comparison_id": cr[0],
                "request_sha256": cr[1],
                "response_sha256": cr[2],
                "result": json.loads(cr[3]),
                "provenance": json.loads(cr[4]),
                "created_at": cr[5],
            }
            for cr in cmp_rows
        ],
    }


def compare_and_record_nmr_isomers(owner: str, request: NMRCompareRequest) -> dict[str, Any]:
    """Run pairwise rdFMCS localized divergence parity analysis and persist in SQLite."""
    payload = request.model_dump(mode="json")
    sidecar = run_nmr_sidecar("compare_isomers", payload)
    result = sidecar["result"]
    provenance = sidecar["provenance"]
    timestamp = now()
    cmp_id = f"nmr_cmp_{uuid.uuid4().hex[:12]}"

    with registry_connection(write=True) as con:
        ensure_nmr_schema(con)
        session_id = request.session_id
        if session_id is not None:
            row = con.execute(
                "SELECT id FROM nmr_sessions WHERE id = ? AND owner = ?",
                (session_id, owner),
            ).fetchone()
            if row is None:
                raise ValueError("NMR verification session was not found")
        con.execute(
            """
            INSERT INTO nmr_comparisons (
              id, session_id, owner, request_sha256, response_sha256,
              result_payload, provenance_payload, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cmp_id,
                session_id,
                owner,
                provenance["request_sha256"],
                provenance["response_sha256"],
                canonical(result),
                canonical(provenance),
                timestamp,
            ),
        )

    return {
        "evidence_kind": "nmr_isomer_comparison",
        "observed_measurement": False,
        "comparison_id": cmp_id,
        "session_id": request.session_id,
        "created_at": timestamp,
        "result": result,
        "provenance": provenance,
    }


def predict_nmr_2d_discriminators(request: NMRPredict2DRequest) -> dict[str, Any]:
    """Predict coordinate-locked 2D correlations and discriminating cross-peaks."""
    payload = request.model_dump(mode="json")
    sidecar = run_nmr_sidecar("predict_2d_discriminators", payload)
    return {
        "evidence_kind": "nmr_prospective_2d_prediction",
        "observed_measurement": False,
        "result": sidecar["result"],
        "provenance": sidecar["provenance"],
    }


# --- Measured 2D NMR planes & specimen-linked MS/IR multimodal constraints (#145) ---


class NMR2DCrossPeakInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    f2_ppm: float = Field(ge=-50.0, le=300.0)
    f1_ppm: float = Field(ge=-50.0, le=300.0)
    intensity: float | None = None
    sign: Literal[-1, 1] | None = None
    flag_t1_noise: bool = False
    flag_edge_aliased: bool = False
    flag_competing_assignment: bool = False

    @field_validator("f2_ppm", "f1_ppm", mode="before")
    @classmethod
    def _check_coords(cls, v: Any) -> float:
        return _finite_number(v, "2d_coord")

    @field_validator("intensity", mode="before")
    @classmethod
    def _check_intensity(cls, v: Any) -> float | None:
        if v is None:
            return None
        return _finite_number(v, "intensity")


class NMRRegister2DPlaneRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    specimen_id: str = Field(min_length=1, max_length=128)
    aliquot_id: str | None = Field(default=None, min_length=1, max_length=128)
    material_label: str | None = Field(default=None, min_length=1, max_length=128)
    experiment: Literal["COSY", "HSQC", "HMBC", "NOESY"] = "HSQC"
    f2_nucleus: Literal["1H"] = "1H"
    f1_nucleus: Literal["1H", "13C"] = "13C"
    sign_convention: Literal[
        "unsigned",
        "phase_sensitive",
        "edited_ch_pos_ch2_neg",
        "edited_ch_neg_ch2_pos",
    ] = "unsigned"
    solvent: str = Field(min_length=1, max_length=64)
    f2_freq_mhz: float = Field(default=600.0, gt=1.0, le=2000.0)
    f1_freq_mhz: float = Field(default=150.9, gt=1.0, le=2000.0)
    status: Literal["acquired", "failed", "missing"] = "acquired"
    cross_peaks: list[NMR2DCrossPeakInput] = Field(default_factory=list, max_length=512)
    source_sha256: str | None = Field(default=None, min_length=64, max_length=64)
    parser_declaration: dict[str, Any] | None = None

    @field_validator("f2_freq_mhz", "f1_freq_mhz", mode="before")
    @classmethod
    def _check_freqs(cls, v: Any) -> float:
        return _finite_number(v, "frequency_mhz")

    @model_validator(mode="after")
    def _validate_experiment_axes(self) -> NMRRegister2DPlaneRequest:
        expected = ("1H", "1H") if self.experiment in {"COSY", "NOESY"} else ("1H", "13C")
        if (self.f2_nucleus, self.f1_nucleus) != expected:
            raise ValueError(
                f"{self.experiment} planes require f2_nucleus={expected[0]!r} and "
                f"f1_nucleus={expected[1]!r} (got {self.f2_nucleus!r}/{self.f1_nucleus!r})"
            )
        return self


class MSCoelutingIonInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mz: float = Field(gt=0.0, le=10000.0)
    rel_intensity: float = Field(ge=0.0, le=1.0)
    label: str | None = Field(default=None, max_length=64)

    @field_validator("mz", "rel_intensity", mode="before")
    @classmethod
    def _check_ion_nums(cls, v: Any) -> float:
        return _finite_number(v, "coeluting_ion")


class IRBandInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    wavenumber_cm1: float = Field(ge=100.0, le=5000.0)
    intensity: Literal["strong", "medium", "weak", "broad"] = "medium"
    assignment_note: str | None = Field(default=None, max_length=128)

    @field_validator("wavenumber_cm1", mode="before")
    @classmethod
    def _check_wn(cls, v: Any) -> float:
        return _finite_number(v, "wavenumber_cm1")


class NMRRegisterModalityEvidenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    specimen_id: str = Field(min_length=1, max_length=128)
    aliquot_id: str | None = Field(default=None, min_length=1, max_length=128)
    material_label: str | None = Field(default=None, min_length=1, max_length=128)
    modality: Literal["ms_hrms", "ftir", "raman"]
    status: Literal["acquired", "failed", "missing"] = "acquired"
    source_sha256: str | None = Field(default=None, min_length=64, max_length=64)
    # MS/HRMS fields (used when modality == "ms_hrms" and status == "acquired")
    observed_mz: float | None = Field(default=None, gt=0.0, le=10000.0)
    adduct: Literal["[M+H]+", "[M-H]-", "[M+Na]+", "[M+K]+", "[M+NH4]+", "[M]+", "[M]-"] = "[M+H]+"
    mass_tolerance_ppm: float = Field(default=10.0, gt=0.0, le=500.0)
    observed_m_plus_1_ratio: float | None = Field(default=None, ge=0.0, le=5.0)
    observed_m_plus_2_ratio: float | None = Field(default=None, ge=0.0, le=5.0)
    coeluting_ions: list[MSCoelutingIonInput] = Field(default_factory=list, max_length=32)
    # Vibrational FTIR/Raman fields (used when modality in {"ftir", "raman"})
    bands: list[IRBandInput] = Field(default_factory=list, max_length=128)
    confirmed_absent_groups: list[str] = Field(default_factory=list, max_length=16)
    range_min_cm1: float = Field(default=400.0, ge=50.0, le=4000.0)
    range_max_cm1: float = Field(default=4000.0, ge=500.0, le=5000.0)

    @field_validator(
        "observed_mz",
        "mass_tolerance_ppm",
        "observed_m_plus_1_ratio",
        "observed_m_plus_2_ratio",
        "range_min_cm1",
        "range_max_cm1",
        mode="before",
    )
    @classmethod
    def _check_opt_nums(cls, v: Any) -> float | None:
        if v is None:
            return None
        return _finite_number(v, "modality_numeric")

    @model_validator(mode="after")
    def _validate_modality_payload(self) -> NMRRegisterModalityEvidenceRequest:
        if self.status == "acquired" and self.modality == "ms_hrms" and self.observed_mz is None:
            raise ValueError("acquired ms_hrms evidence requires observed_mz")
        return self


class NMRVerifyMultimodalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    specimen_id: str = Field(min_length=1, max_length=128)
    formula: str | None = Field(default=None, min_length=1, max_length=128)
    solvent: str = Field(min_length=1, max_length=64)
    experimental_1h_peaks: list[NMR1HPeak] = Field(default_factory=list, max_length=MAX_1H_PEAKS)
    experimental_13c_peaks: list[float] = Field(default_factory=list, max_length=MAX_13C_PEAKS)
    spectrum_1h_id: str | None = Field(default=None, max_length=64)
    peak_revision_1h_id: str | None = Field(default=None, max_length=64)
    spectrum_13c_id: str | None = Field(default=None, max_length=64)
    peak_revision_13c_id: str | None = Field(default=None, max_length=64)
    plane_2d_ids: list[str] = Field(default_factory=list, max_length=8)
    ms_evidence_id: str | None = Field(default=None, max_length=64)
    ir_evidence_id: str | None = Field(default=None, max_length=64)
    candidates: list[NMRCandidateInput] = Field(min_length=1, max_length=MAX_CANDIDATES)
    engine: Literal["physics_fallback", "sota_5fold", "sota_10fold"] = "physics_fallback"
    require_complete_stereo: bool = False
    allow_implicit_salt_split: bool = False
    tol_2d_1h_ppm: float = Field(default=0.35, gt=0.0, le=3.0)
    tol_2d_13c_ppm: float = Field(default=4.5, gt=0.0, le=25.0)

    @field_validator("experimental_13c_peaks", mode="before")
    @classmethod
    def _check_mm_13c(cls, v: Any) -> list[float]:
        if v is None:
            return []
        if not isinstance(v, list):
            raise ValueError("experimental_13c_peaks must be a list of finite numbers")
        return [_finite_number(x, "experimental_13c_peaks") for x in v]

    @field_validator("tol_2d_1h_ppm", "tol_2d_13c_ppm", mode="before")
    @classmethod
    def _check_mm_tols(cls, v: Any) -> float:
        return _finite_number(v, "tolerance")

    @model_validator(mode="after")
    def _require_nmr_evidence(self) -> NMRVerifyMultimodalRequest:
        has_nmr = bool(
            self.experimental_1h_peaks
            or self.experimental_13c_peaks
            or self.spectrum_1h_id
            or self.spectrum_13c_id
            or self.plane_2d_ids
        )
        if not has_nmr:
            raise ValueError("Multimodal verification requires at least one 1D or 2D NMR dataset")
        if len(set(self.plane_2d_ids)) != len(self.plane_2d_ids):
            raise ValueError("plane_2d_ids must not contain duplicate plane IDs")
        if self.peak_revision_1h_id and not self.spectrum_1h_id:
            raise ValueError("peak_revision_1h_id requires spectrum_1h_id")
        if self.peak_revision_13c_id and not self.spectrum_13c_id:
            raise ValueError("peak_revision_13c_id requires spectrum_13c_id")
        if self.spectrum_1h_id and self.experimental_1h_peaks:
            raise ValueError(
                "Supply either experimental_1h_peaks or spectrum_1h_id (not both); "
                "use measurement_nmr_revise_peaks to record peak edits on a linked spectrum"
            )
        if self.spectrum_13c_id and self.experimental_13c_peaks:
            raise ValueError(
                "Supply either experimental_13c_peaks or spectrum_13c_id (not both); "
                "use measurement_nmr_revise_peaks to record peak edits on a linked spectrum"
            )
        return self


def _prepare_2d_plane_record(
    request: NMRRegister2DPlaneRequest, timestamp: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build DB + response payloads for a measured 2D NMR correlation plane."""
    plane_payload = {
        "experiment": request.experiment,
        "f2_nucleus": request.f2_nucleus,
        "f1_nucleus": request.f1_nucleus,
        "sign_convention": request.sign_convention,
        "solvent": request.solvent,
        "f2_freq_mhz": float(request.f2_freq_mhz),
        "f1_freq_mhz": float(request.f1_freq_mhz),
        "status": request.status,
        "cross_peaks": [pk.model_dump(mode="json") for pk in request.cross_peaks],
    }
    plane_digest = sha256(plane_payload)
    source_digest = request.source_sha256 or plane_digest
    plane_id = f"nmr_2d_{uuid.uuid4().hex[:12]}"
    db_row = {
        "plane_id": plane_id,
        "request": request,
        "plane_payload": plane_payload,
        "plane_digest": plane_digest,
        "source_digest": source_digest,
        "timestamp": timestamp,
    }
    response = {
        "evidence_kind": "nmr_2d_plane",
        "observed_measurement": True,
        "plane_id": plane_id,
        "specimen_id": request.specimen_id,
        "aliquot_id": request.aliquot_id,
        "material_label": request.material_label,
        "experiment": request.experiment,
        "sign_convention": request.sign_convention,
        "status": request.status,
        "n_cross_peaks": len(request.cross_peaks),
        "source_sha256": source_digest,
        "plane_sha256": plane_digest,
        "created_at": timestamp,
    }
    return db_row, response


def _insert_2d_plane_record(con: Any, owner: str, db_row: dict[str, Any]) -> None:
    req: NMRRegister2DPlaneRequest = db_row["request"]
    con.execute(
        """
        INSERT INTO nmr_2d_planes (
          id, owner, specimen_id, aliquot_id, material_label, title,
          experiment, f2_nucleus, f1_nucleus, sign_convention, solvent,
          status, source_sha256, plane_sha256, parser_declaration, payload, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            db_row["plane_id"],
            owner,
            req.specimen_id,
            req.aliquot_id,
            req.material_label,
            req.title,
            req.experiment,
            req.f2_nucleus,
            req.f1_nucleus,
            req.sign_convention,
            req.solvent,
            req.status,
            db_row["source_digest"],
            db_row["plane_digest"],
            canonical(req.parser_declaration) if req.parser_declaration is not None else None,
            canonical(db_row["plane_payload"]),
            db_row["timestamp"],
        ),
    )


def register_2d_nmr_plane(owner: str, request: NMRRegister2DPlaneRequest) -> dict[str, Any]:
    """Persist an owned measured 2D NMR plane linked to an explicit specimen_id."""
    db_row, response = _prepare_2d_plane_record(request, now())
    with registry_connection(write=True) as con:
        ensure_nmr_schema(con)
        _insert_2d_plane_record(con, owner, db_row)
    return response


def register_modality_evidence(
    owner: str, request: NMRRegisterModalityEvidenceRequest
) -> dict[str, Any]:
    """Persist specimen-linked MS/HRMS or FTIR/Raman evidence for multimodal elucidation."""
    ev_payload = request.model_dump(
        mode="json",
        exclude={"specimen_id", "aliquot_id", "material_label", "source_sha256"},
    )
    ev_digest = sha256(ev_payload)
    source_digest = request.source_sha256 or ev_digest
    ev_id = f"nmr_mod_{uuid.uuid4().hex[:12]}"
    timestamp = now()

    with registry_connection(write=True) as con:
        ensure_nmr_schema(con)
        con.execute(
            """
            INSERT INTO nmr_modality_evidence (
              id, owner, specimen_id, aliquot_id, material_label,
              modality, status, source_sha256, evidence_sha256, payload, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ev_id,
                owner,
                request.specimen_id,
                request.aliquot_id,
                request.material_label,
                request.modality,
                request.status,
                source_digest,
                ev_digest,
                canonical(ev_payload),
                timestamp,
            ),
        )

    return {
        "evidence_kind": f"modality_{request.modality}",
        "observed_measurement": True,
        "evidence_id": ev_id,
        "specimen_id": request.specimen_id,
        "aliquot_id": request.aliquot_id,
        "material_label": request.material_label,
        "modality": request.modality,
        "status": request.status,
        "source_sha256": source_digest,
        "evidence_sha256": ev_digest,
        "created_at": timestamp,
    }


def _assert_same_specimen(
    artifact_kind: str,
    artifact_id: str,
    artifact_specimen_id: str | None,
    requested_specimen_id: str,
) -> None:
    """Enforce strict specimen_id linkage: sharing a material label never pairs two specimens."""
    if not artifact_specimen_id or artifact_specimen_id != requested_specimen_id:
        raise ValueError(
            f"Specimen linkage mismatch for {artifact_kind} {artifact_id!r}: "
            f"belongs to specimen {artifact_specimen_id!r}, not {requested_specimen_id!r} "
            "(sharing a material label does not establish specimen pairing)"
        )


def verify_and_record_nmr_multimodal(
    owner: str, request: NMRVerifyMultimodalRequest
) -> dict[str, Any]:
    """Run blind multimodal NMR + measured 2D + specimen-linked MS/IR verification."""
    payload = request.model_dump(mode="json")
    linked_provenance: dict[str, Any] = {"specimen_id": request.specimen_id}
    measured_2d_planes: list[dict[str, Any]] = []
    excluded_1h: list[dict[str, Any]] = []
    excluded_13c: list[dict[str, Any]] = []
    ms_evidence: dict[str, Any] | None = None
    ir_evidence: dict[str, Any] | None = None

    with registry_connection(write=False) as con:
        has_tables = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nmr_1d_spectra'"
        ).fetchone()

        if request.spectrum_1h_id is not None:
            if has_tables is None:
                raise ValueError("Owned 1D NMR spectrum was not found")
            ref_1h = _load_owned_spectrum_revision(
                con, owner, request.spectrum_1h_id, request.peak_revision_1h_id, "1H"
            )
            _assert_same_specimen(
                "1H spectrum", ref_1h["spectrum_id"], ref_1h["specimen_id"], request.specimen_id
            )
            _assert_matching_solvent(
                "1H spectrum", ref_1h["spectrum_id"], ref_1h["solvent"], request.solvent
            )
            payload["experimental_1h_peaks"] = ref_1h["peaks"]
            excluded_1h = ref_1h["excluded_intervals"]
            linked_provenance["spectrum_1h"] = {
                "spectrum_id": ref_1h["spectrum_id"],
                "source_sha256": ref_1h["source_sha256"],
                "curve_sha256": ref_1h["curve_sha256"],
                "revision_id": ref_1h["revision_id"],
                "revision_number": ref_1h["revision_number"],
                "peaks_sha256": ref_1h["peaks_sha256"],
            }

        if request.spectrum_13c_id is not None:
            if has_tables is None:
                raise ValueError("Owned 1D NMR spectrum was not found")
            ref_13c = _load_owned_spectrum_revision(
                con, owner, request.spectrum_13c_id, request.peak_revision_13c_id, "13C"
            )
            _assert_same_specimen(
                "13C spectrum", ref_13c["spectrum_id"], ref_13c["specimen_id"], request.specimen_id
            )
            _assert_matching_solvent(
                "13C spectrum", ref_13c["spectrum_id"], ref_13c["solvent"], request.solvent
            )
            payload["experimental_13c_peaks"] = ref_13c["peaks"]
            excluded_13c = ref_13c["excluded_intervals"]
            linked_provenance["spectrum_13c"] = {
                "spectrum_id": ref_13c["spectrum_id"],
                "source_sha256": ref_13c["source_sha256"],
                "curve_sha256": ref_13c["curve_sha256"],
                "revision_id": ref_13c["revision_id"],
                "revision_number": ref_13c["revision_number"],
                "peaks_sha256": ref_13c["peaks_sha256"],
            }

        if request.plane_2d_ids:
            has_2d_tbl = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nmr_2d_planes'"
            ).fetchone()
            if has_2d_tbl is None:
                raise ValueError("Owned 2D NMR plane was not found")
            plane_prov_list = []
            for pid in request.plane_2d_ids:
                row = con.execute(
                    """
                    SELECT id, specimen_id, aliquot_id, experiment, sign_convention,
                           solvent, status, source_sha256, plane_sha256, payload
                    FROM nmr_2d_planes
                    WHERE id = ? AND owner = ?
                    """,
                    (pid, owner),
                ).fetchone()
                if row is None:
                    raise ValueError("Owned 2D NMR plane was not found")
                _assert_same_specimen("2D NMR plane", str(row[0]), row[1], request.specimen_id)
                _assert_matching_solvent("2D NMR plane", str(row[0]), str(row[5]), request.solvent)
                p_obj = json.loads(row[9])
                p_obj["plane_id"] = str(row[0])
                p_obj["status"] = str(row[6])
                measured_2d_planes.append(p_obj)
                plane_prov_list.append(
                    {
                        "plane_id": str(row[0]),
                        "aliquot_id": row[2],
                        "experiment": str(row[3]),
                        "sign_convention": str(row[4]),
                        "solvent": str(row[5]),
                        "status": str(row[6]),
                        "source_sha256": str(row[7]),
                        "plane_sha256": str(row[8]),
                    }
                )
            linked_provenance["planes_2d"] = plane_prov_list

        if request.ms_evidence_id is not None or request.ir_evidence_id is not None:
            has_mod_tbl = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nmr_modality_evidence'"
            ).fetchone()
            if has_mod_tbl is None:
                raise ValueError("Owned modality evidence record was not found")

        if request.ms_evidence_id is not None:
            row = con.execute(
                """
                SELECT id, specimen_id, aliquot_id, modality, status,
                       source_sha256, evidence_sha256, payload
                FROM nmr_modality_evidence
                WHERE id = ? AND owner = ?
                """,
                (request.ms_evidence_id, owner),
            ).fetchone()
            if row is None:
                raise ValueError("Owned MS modality evidence record was not found")
            if str(row[3]) != "ms_hrms":
                raise ValueError(f"Evidence {request.ms_evidence_id!r} is not ms_hrms")
            _assert_same_specimen("MS evidence", str(row[0]), row[1], request.specimen_id)
            ms_evidence = json.loads(row[7])
            ms_evidence["status"] = str(row[4])
            linked_provenance["ms_hrms"] = {
                "evidence_id": str(row[0]),
                "aliquot_id": row[2],
                "status": str(row[4]),
                "source_sha256": str(row[5]),
                "evidence_sha256": str(row[6]),
            }

        if request.ir_evidence_id is not None:
            row = con.execute(
                """
                SELECT id, specimen_id, aliquot_id, modality, status,
                       source_sha256, evidence_sha256, payload
                FROM nmr_modality_evidence
                WHERE id = ? AND owner = ?
                """,
                (request.ir_evidence_id, owner),
            ).fetchone()
            if row is None:
                raise ValueError("Owned vibrational modality evidence record was not found")
            if str(row[3]) not in {"ftir", "raman"}:
                raise ValueError(f"Evidence {request.ir_evidence_id!r} is not ftir/raman")
            _assert_same_specimen("IR/Raman evidence", str(row[0]), row[1], request.specimen_id)
            ir_evidence = json.loads(row[7])
            ir_evidence["status"] = str(row[4])
            linked_provenance["vibrational_ir"] = {
                "evidence_id": str(row[0]),
                "aliquot_id": row[2],
                "modality": str(row[3]),
                "status": str(row[4]),
                "source_sha256": str(row[5]),
                "evidence_sha256": str(row[6]),
            }

    sidecar_payload = {
        "formula": request.formula,
        "solvent": request.solvent,
        "experimental_1h_peaks": payload["experimental_1h_peaks"],
        "experimental_13c_peaks": payload["experimental_13c_peaks"],
        "candidates": payload["candidates"],
        "measured_2d_planes": measured_2d_planes,
        "ms_evidence": ms_evidence,
        "ir_evidence": ir_evidence,
        "engine": request.engine,
        "require_complete_stereo": request.require_complete_stereo,
        "allow_implicit_salt_split": request.allow_implicit_salt_split,
        "tol_2d_1h_ppm": float(request.tol_2d_1h_ppm),
        "tol_2d_13c_ppm": float(request.tol_2d_13c_ppm),
        "excluded_1h_intervals": excluded_1h,
        "excluded_13c_intervals": excluded_13c,
    }
    sidecar = run_nmr_sidecar("verify_multimodal", sidecar_payload)
    result = sidecar["result"]
    provenance = dict(sidecar["provenance"])
    provenance["linked_evidence"] = linked_provenance

    mm_id = f"nmr_mm_{uuid.uuid4().hex[:12]}"
    timestamp = now()
    with registry_connection(write=True) as con:
        ensure_nmr_schema(con)
        con.execute(
            """
            INSERT INTO nmr_multimodal_evaluations (
              id, owner, specimen_id, request_sha256, response_sha256,
              confidence_tier, abstain, result_payload, provenance_payload, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mm_id,
                owner,
                request.specimen_id,
                provenance["request_sha256"],
                provenance["response_sha256"],
                str(result["confidence_tier"]),
                1 if result.get("abstain") else 0,
                canonical(result),
                canonical(provenance),
                timestamp,
            ),
        )

    return {
        "evidence_kind": "nmr_multimodal_verification",
        "observed_measurement": False,
        "evaluation_id": mm_id,
        "specimen_id": request.specimen_id,
        "created_at": timestamp,
        "result": result,
        "provenance": provenance,
    }


# --- Residual-guided critic and iterative closed-loop refinement (#151) ---


class NMRDiagnoseResidualsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    structure: str = Field(min_length=1, max_length=2000)
    input_format: Literal["auto", "smiles", "inchi", "molblock"] = "auto"
    formula: str | None = Field(default=None, min_length=1, max_length=128)
    solvent: str = Field(min_length=1, max_length=64)
    specimen_id: str | None = Field(default=None, min_length=1, max_length=128)
    experimental_1h_peaks: list[NMR1HPeak] = Field(default_factory=list, max_length=MAX_1H_PEAKS)
    experimental_13c_peaks: list[float] = Field(default_factory=list, max_length=MAX_13C_PEAKS)
    spectrum_1h_id: str | None = Field(default=None, max_length=64)
    peak_revision_1h_id: str | None = Field(default=None, max_length=64)
    spectrum_13c_id: str | None = Field(default=None, max_length=64)
    peak_revision_13c_id: str | None = Field(default=None, max_length=64)
    plane_2d_ids: list[str] = Field(default_factory=list, max_length=8)
    ms_evidence_id: str | None = Field(default=None, max_length=64)
    ir_evidence_id: str | None = Field(default=None, max_length=64)
    engine: Literal["physics_fallback", "sota_5fold", "sota_10fold"] = "physics_fallback"
    top_k_outliers: int = Field(default=5, ge=1, le=20)

    @field_validator("experimental_13c_peaks", mode="before")
    @classmethod
    def _check_diag_13c(cls, v: Any) -> list[float]:
        if v is None:
            return []
        if not isinstance(v, list):
            raise ValueError("experimental_13c_peaks must be a list of finite numbers")
        return [_finite_number(x, "experimental_13c_peaks") for x in v]

    @model_validator(mode="after")
    def _validate_diag(self) -> NMRDiagnoseResidualsRequest:
        if len(set(self.plane_2d_ids)) != len(self.plane_2d_ids):
            raise ValueError("plane_2d_ids must not contain duplicate plane IDs")
        if self.peak_revision_1h_id and not self.spectrum_1h_id:
            raise ValueError("peak_revision_1h_id requires spectrum_1h_id")
        if self.peak_revision_13c_id and not self.spectrum_13c_id:
            raise ValueError("peak_revision_13c_id requires spectrum_13c_id")
        if self.spectrum_1h_id and self.experimental_1h_peaks:
            raise ValueError("Supply either experimental_1h_peaks or spectrum_1h_id (not both)")
        if self.spectrum_13c_id and self.experimental_13c_peaks:
            raise ValueError("Supply either experimental_13c_peaks or spectrum_13c_id (not both)")
        if (
            self.plane_2d_ids or self.ms_evidence_id or self.ir_evidence_id
        ) and not self.specimen_id:
            raise ValueError("specimen_id is required when linking 2D, MS, or IR artifacts")
        has_nmr = bool(
            self.experimental_1h_peaks
            or self.experimental_13c_peaks
            or self.spectrum_1h_id
            or self.spectrum_13c_id
            or self.plane_2d_ids
        )
        if not has_nmr:
            raise ValueError("Residual diagnosis requires at least one 1D or 2D NMR dataset")
        return self


class NMRRefineCandidatesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seed_structures: list[NMRCandidateInput] = Field(min_length=1, max_length=16)
    formula: str | None = Field(default=None, min_length=1, max_length=128)
    solvent: str = Field(min_length=1, max_length=64)
    specimen_id: str | None = Field(default=None, min_length=1, max_length=128)
    experimental_1h_peaks: list[NMR1HPeak] = Field(default_factory=list, max_length=MAX_1H_PEAKS)
    experimental_13c_peaks: list[float] = Field(default_factory=list, max_length=MAX_13C_PEAKS)
    spectrum_1h_id: str | None = Field(default=None, max_length=64)
    peak_revision_1h_id: str | None = Field(default=None, max_length=64)
    spectrum_13c_id: str | None = Field(default=None, max_length=64)
    peak_revision_13c_id: str | None = Field(default=None, max_length=64)
    plane_2d_ids: list[str] = Field(default_factory=list, max_length=8)
    ms_evidence_id: str | None = Field(default=None, max_length=64)
    ir_evidence_id: str | None = Field(default=None, max_length=64)
    engine: Literal["physics_fallback", "sota_5fold", "sota_10fold"] = "physics_fallback"
    max_rounds: int = Field(default=2, ge=0, le=4)
    beam_width: int = Field(default=2, ge=1, le=4)
    max_proposals_per_round: int = Field(default=18, ge=1, le=32)
    include_stereoisomers: bool = True

    @field_validator("experimental_13c_peaks", mode="before")
    @classmethod
    def _check_ref_13c(cls, v: Any) -> list[float]:
        if v is None:
            return []
        if not isinstance(v, list):
            raise ValueError("experimental_13c_peaks must be a list of finite numbers")
        return [_finite_number(x, "experimental_13c_peaks") for x in v]

    @model_validator(mode="after")
    def _validate_ref(self) -> NMRRefineCandidatesRequest:
        if len(set(self.plane_2d_ids)) != len(self.plane_2d_ids):
            raise ValueError("plane_2d_ids must not contain duplicate plane IDs")
        if self.peak_revision_1h_id and not self.spectrum_1h_id:
            raise ValueError("peak_revision_1h_id requires spectrum_1h_id")
        if self.peak_revision_13c_id and not self.spectrum_13c_id:
            raise ValueError("peak_revision_13c_id requires spectrum_13c_id")
        if self.spectrum_1h_id and self.experimental_1h_peaks:
            raise ValueError("Supply either experimental_1h_peaks or spectrum_1h_id (not both)")
        if self.spectrum_13c_id and self.experimental_13c_peaks:
            raise ValueError("Supply either experimental_13c_peaks or spectrum_13c_id (not both)")
        if (
            self.plane_2d_ids or self.ms_evidence_id or self.ir_evidence_id
        ) and not self.specimen_id:
            raise ValueError("specimen_id is required when linking 2D, MS, or IR artifacts")
        has_nmr = bool(
            self.experimental_1h_peaks
            or self.experimental_13c_peaks
            or self.spectrum_1h_id
            or self.spectrum_13c_id
            or self.plane_2d_ids
        )
        if not has_nmr:
            raise ValueError("Candidate refinement requires at least one 1D or 2D NMR dataset")
        return self


class NMRConsensusCandidateInput(NMRCandidateInput):
    votes: int = Field(default=0, ge=0, le=100)
    proposers: list[str] = Field(default_factory=list, max_length=32)
    n_pipelines: int = Field(default=1, ge=1, le=3)


class NMRConsensusRankRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[NMRConsensusCandidateInput] = Field(min_length=1, max_length=MAX_CANDIDATES)
    n_agents: int | None = Field(default=None, ge=1, le=100)
    formula: str | None = Field(default=None, min_length=1, max_length=128)
    solvent: str = Field(min_length=1, max_length=64)
    specimen_id: str | None = Field(default=None, min_length=1, max_length=128)
    experimental_1h_peaks: list[NMR1HPeak] = Field(default_factory=list, max_length=MAX_1H_PEAKS)
    experimental_13c_peaks: list[float] = Field(default_factory=list, max_length=MAX_13C_PEAKS)
    spectrum_1h_id: str | None = Field(default=None, max_length=64)
    peak_revision_1h_id: str | None = Field(default=None, max_length=64)
    spectrum_13c_id: str | None = Field(default=None, max_length=64)
    peak_revision_13c_id: str | None = Field(default=None, max_length=64)
    plane_2d_ids: list[str] = Field(default_factory=list, max_length=8)
    ms_evidence_id: str | None = Field(default=None, max_length=64)
    ir_evidence_id: str | None = Field(default=None, max_length=64)
    engine: Literal["physics_fallback", "sota_5fold", "sota_10fold"] = "physics_fallback"
    require_complete_stereo: bool = False

    @field_validator("experimental_13c_peaks", mode="before")
    @classmethod
    def _check_cons_13c(cls, v: Any) -> list[float]:
        if v is None:
            return []
        if not isinstance(v, list):
            raise ValueError("experimental_13c_peaks must be a list of finite numbers")
        return [_finite_number(x, "experimental_13c_peaks") for x in v]

    @model_validator(mode="after")
    def _validate_cons(self) -> NMRConsensusRankRequest:
        if len(set(self.plane_2d_ids)) != len(self.plane_2d_ids):
            raise ValueError("plane_2d_ids must not contain duplicate plane IDs")
        if self.peak_revision_1h_id and not self.spectrum_1h_id:
            raise ValueError("peak_revision_1h_id requires spectrum_1h_id")
        if self.peak_revision_13c_id and not self.spectrum_13c_id:
            raise ValueError("peak_revision_13c_id requires spectrum_13c_id")
        if self.spectrum_1h_id and self.experimental_1h_peaks:
            raise ValueError("Supply either experimental_1h_peaks or spectrum_1h_id (not both)")
        if self.spectrum_13c_id and self.experimental_13c_peaks:
            raise ValueError("Supply either experimental_13c_peaks or spectrum_13c_id (not both)")
        if (
            self.plane_2d_ids or self.ms_evidence_id or self.ir_evidence_id
        ) and not self.specimen_id:
            raise ValueError("specimen_id is required when linking 2D, MS, or IR artifacts")
        has_nmr = bool(
            self.experimental_1h_peaks
            or self.experimental_13c_peaks
            or self.spectrum_1h_id
            or self.spectrum_13c_id
            or self.plane_2d_ids
        )
        if not has_nmr:
            raise ValueError("Consensus ranking requires at least one 1D or 2D NMR dataset")
        return self


def _load_optional_linked_evidence(
    owner: str,
    request: (NMRDiagnoseResidualsRequest | NMRRefineCandidatesRequest | NMRConsensusRankRequest),
    payload: dict[str, Any],
) -> tuple[
    list[dict[str, Any]],
    dict[str, Any] | None,
    dict[str, Any] | None,
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, Any],
]:
    """Resolve optional owned 1D/2D/MS/IR records with strict owner, specimen, and solvent checks."""
    measured_2d_planes: list[dict[str, Any]] = []
    ms_evidence: dict[str, Any] | None = None
    ir_evidence: dict[str, Any] | None = None
    excluded_1h: list[dict[str, Any]] = []
    excluded_13c: list[dict[str, Any]] = []
    linked_provenance: dict[str, Any] = {}
    if request.specimen_id:
        linked_provenance["specimen_id"] = request.specimen_id

    needs_db = bool(
        request.spectrum_1h_id
        or request.spectrum_13c_id
        or request.plane_2d_ids
        or request.ms_evidence_id
        or request.ir_evidence_id
    )
    if not needs_db:
        return (
            measured_2d_planes,
            ms_evidence,
            ir_evidence,
            excluded_1h,
            excluded_13c,
            linked_provenance,
        )

    with registry_connection(write=False) as con:
        has_1d = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nmr_1d_spectra'"
        ).fetchone()
        ref_1h: dict[str, Any] | None = None
        ref_13c: dict[str, Any] | None = None
        if request.spectrum_1h_id is not None:
            if has_1d is None:
                raise ValueError("Owned 1D NMR spectrum was not found")
            ref_1h = _load_owned_spectrum_revision(
                con, owner, request.spectrum_1h_id, request.peak_revision_1h_id, "1H"
            )
            if request.specimen_id is not None:
                _assert_same_specimen(
                    "1H spectrum", ref_1h["spectrum_id"], ref_1h["specimen_id"], request.specimen_id
                )
            _assert_matching_solvent(
                "1H spectrum", ref_1h["spectrum_id"], ref_1h["solvent"], request.solvent
            )
            payload["experimental_1h_peaks"] = ref_1h["peaks"]
            excluded_1h = ref_1h["excluded_intervals"]
            linked_provenance["spectrum_1h"] = {
                "spectrum_id": ref_1h["spectrum_id"],
                "specimen_id": ref_1h["specimen_id"],
                "revision_id": ref_1h["revision_id"],
                "revision_number": ref_1h["revision_number"],
                "peaks_sha256": ref_1h["peaks_sha256"],
            }

        if request.spectrum_13c_id is not None:
            if has_1d is None:
                raise ValueError("Owned 1D NMR spectrum was not found")
            ref_13c = _load_owned_spectrum_revision(
                con, owner, request.spectrum_13c_id, request.peak_revision_13c_id, "13C"
            )
            if request.specimen_id is not None:
                _assert_same_specimen(
                    "13C spectrum",
                    ref_13c["spectrum_id"],
                    ref_13c["specimen_id"],
                    request.specimen_id,
                )
            _assert_matching_solvent(
                "13C spectrum", ref_13c["spectrum_id"], ref_13c["solvent"], request.solvent
            )
            payload["experimental_13c_peaks"] = ref_13c["peaks"]
            excluded_13c = ref_13c["excluded_intervals"]
            linked_provenance["spectrum_13c"] = {
                "spectrum_id": ref_13c["spectrum_id"],
                "specimen_id": ref_13c["specimen_id"],
                "revision_id": ref_13c["revision_id"],
                "revision_number": ref_13c["revision_number"],
                "peaks_sha256": ref_13c["peaks_sha256"],
            }

        if ref_1h is not None and ref_13c is not None and request.specimen_id is None:
            spec_1h = ref_1h["specimen_id"]
            spec_13c = ref_13c["specimen_id"]
            if not spec_1h or not spec_13c:
                raise ValueError(
                    "Specimen linkage mismatch: combining owned 1H and 13C spectra requires "
                    "both spectra to carry the same non-empty specimen_id "
                    f"(got 1H={spec_1h!r}, 13C={spec_13c!r})"
                )
            _assert_same_specimen("13C spectrum", ref_13c["spectrum_id"], spec_13c, spec_1h)
            linked_provenance["specimen_id"] = spec_1h
        elif request.specimen_id is None:
            single_spec = (ref_1h["specimen_id"] if ref_1h is not None else None) or (
                ref_13c["specimen_id"] if ref_13c is not None else None
            )
            if single_spec is not None:
                linked_provenance["specimen_id"] = single_spec

        if request.plane_2d_ids:
            has_2d = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nmr_2d_planes'"
            ).fetchone()
            if has_2d is None:
                raise ValueError("Owned 2D NMR plane was not found")
            plane_prov = []
            for pid in request.plane_2d_ids:
                row = con.execute(
                    """
                    SELECT id, specimen_id, experiment, sign_convention,
                           solvent, status, source_sha256, plane_sha256, payload
                    FROM nmr_2d_planes
                    WHERE id = ? AND owner = ?
                    """,
                    (pid, owner),
                ).fetchone()
                if row is None:
                    raise ValueError("Owned 2D NMR plane was not found")
                _assert_same_specimen("2D NMR plane", str(row[0]), row[1], str(request.specimen_id))
                _assert_matching_solvent("2D NMR plane", str(row[0]), str(row[4]), request.solvent)
                p_obj = json.loads(row[8])
                p_obj["plane_id"] = str(row[0])
                p_obj["status"] = str(row[5])
                measured_2d_planes.append(p_obj)
                plane_prov.append(
                    {
                        "plane_id": str(row[0]),
                        "experiment": str(row[2]),
                        "status": str(row[5]),
                        "plane_sha256": str(row[7]),
                    }
                )
            linked_provenance["planes_2d"] = plane_prov

        if request.ms_evidence_id is not None or request.ir_evidence_id is not None:
            has_mod = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nmr_modality_evidence'"
            ).fetchone()
            if has_mod is None:
                raise ValueError("Owned modality evidence record was not found")

        if request.ms_evidence_id is not None:
            row = con.execute(
                """
                SELECT id, specimen_id, modality, status, evidence_sha256, payload
                FROM nmr_modality_evidence
                WHERE id = ? AND owner = ?
                """,
                (request.ms_evidence_id, owner),
            ).fetchone()
            if row is None:
                raise ValueError("Owned MS modality evidence record was not found")
            if str(row[2]) != "ms_hrms":
                raise ValueError(f"Evidence {request.ms_evidence_id!r} is not ms_hrms")
            _assert_same_specimen("MS evidence", str(row[0]), row[1], str(request.specimen_id))
            ms_evidence = json.loads(row[5])
            ms_evidence["status"] = str(row[3])
            linked_provenance["ms_hrms"] = {
                "evidence_id": str(row[0]),
                "status": str(row[3]),
                "evidence_sha256": str(row[4]),
            }

        if request.ir_evidence_id is not None:
            row = con.execute(
                """
                SELECT id, specimen_id, modality, status, evidence_sha256, payload
                FROM nmr_modality_evidence
                WHERE id = ? AND owner = ?
                """,
                (request.ir_evidence_id, owner),
            ).fetchone()
            if row is None:
                raise ValueError("Owned vibrational modality evidence record was not found")
            if str(row[2]) not in {"ftir", "raman"}:
                raise ValueError(f"Evidence {request.ir_evidence_id!r} is not ftir/raman")
            _assert_same_specimen(
                "IR/Raman evidence", str(row[0]), row[1], str(request.specimen_id)
            )
            ir_evidence = json.loads(row[5])
            ir_evidence["status"] = str(row[3])
            linked_provenance["vibrational_ir"] = {
                "evidence_id": str(row[0]),
                "modality": str(row[2]),
                "status": str(row[3]),
                "evidence_sha256": str(row[4]),
            }

    return (
        measured_2d_planes,
        ms_evidence,
        ir_evidence,
        excluded_1h,
        excluded_13c,
        linked_provenance,
    )


def diagnose_nmr_residuals(owner: str, request: NMRDiagnoseResidualsRequest) -> dict[str, Any]:
    """Run blind atom-localized residual diagnosis for a single candidate structure."""
    payload = request.model_dump(mode="json")
    planes_2d, ms_ev, ir_ev, excl_1h, excl_13c, linked_prov = _load_optional_linked_evidence(
        owner, request, payload
    )
    sidecar = run_nmr_sidecar(
        "diagnose_residuals",
        {
            "structure": request.structure,
            "input_format": request.input_format,
            "formula": request.formula,
            "solvent": request.solvent,
            "experimental_1h_peaks": payload["experimental_1h_peaks"],
            "experimental_13c_peaks": payload["experimental_13c_peaks"],
            "measured_2d_planes": planes_2d,
            "ms_evidence": ms_ev,
            "ir_evidence": ir_ev,
            "engine": request.engine,
            "top_k_outliers": int(request.top_k_outliers),
            "excluded_1h_intervals": excl_1h,
            "excluded_13c_intervals": excl_13c,
        },
    )
    provenance = dict(sidecar["provenance"])
    if linked_prov:
        provenance["linked_evidence"] = linked_prov
    return {
        "evidence_kind": "nmr_residual_diagnosis",
        "observed_measurement": False,
        "result": sidecar["result"],
        "provenance": provenance,
    }


def refine_nmr_candidates(owner: str, request: NMRRefineCandidatesRequest) -> dict[str, Any]:
    """Run multi-round blind residual-guided structural refinement over seed candidates."""
    payload = request.model_dump(mode="json")
    planes_2d, ms_ev, ir_ev, excl_1h, excl_13c, linked_prov = _load_optional_linked_evidence(
        owner, request, payload
    )
    sidecar = run_nmr_sidecar(
        "refine_candidates",
        {
            "seed_structures": payload["seed_structures"],
            "formula": request.formula,
            "solvent": request.solvent,
            "experimental_1h_peaks": payload["experimental_1h_peaks"],
            "experimental_13c_peaks": payload["experimental_13c_peaks"],
            "measured_2d_planes": planes_2d,
            "ms_evidence": ms_ev,
            "ir_evidence": ir_ev,
            "engine": request.engine,
            "max_rounds": int(request.max_rounds),
            "beam_width": int(request.beam_width),
            "max_proposals_per_round": int(request.max_proposals_per_round),
            "include_stereoisomers": bool(request.include_stereoisomers),
            "excluded_1h_intervals": excl_1h,
            "excluded_13c_intervals": excl_13c,
        },
    )
    provenance = dict(sidecar["provenance"])
    if linked_prov:
        provenance["linked_evidence"] = linked_prov
    return {
        "evidence_kind": "nmr_closed_loop_refinement",
        "observed_measurement": False,
        "result": sidecar["result"],
        "provenance": provenance,
    }


def consensus_rank_nmr_candidates(owner: str, request: NMRConsensusRankRequest) -> dict[str, Any]:
    """Rank a multi-agent elucidation pool using Layer-2 + six-axis E_pat + Psi + SP1 consensus."""
    payload = request.model_dump(mode="json")
    planes_2d, ms_ev, ir_ev, excl_1h, excl_13c, linked_prov = _load_optional_linked_evidence(
        owner, request, payload
    )
    sidecar = run_nmr_sidecar(
        "consensus_rank",
        {
            "candidates": payload["candidates"],
            "n_agents": request.n_agents,
            "formula": request.formula,
            "solvent": request.solvent,
            "experimental_1h_peaks": payload["experimental_1h_peaks"],
            "experimental_13c_peaks": payload["experimental_13c_peaks"],
            "measured_2d_planes": planes_2d,
            "ms_evidence": ms_ev,
            "ir_evidence": ir_ev,
            "engine": request.engine,
            "require_complete_stereo": bool(request.require_complete_stereo),
            "excluded_1h_intervals": excl_1h,
            "excluded_13c_intervals": excl_13c,
        },
    )
    provenance = dict(sidecar["provenance"])
    if linked_prov:
        provenance["linked_evidence"] = linked_prov
    return {
        "evidence_kind": "nmr_consensus_ranking",
        "observed_measurement": False,
        "result": sidecar["result"],
        "provenance": provenance,
    }


# --- Atomic R measure-nmr-evidence/1 bundle import & offline HTML report export (#154) ---


class NMRImportEvidenceBundleRequest(BaseModel):
    """Direct ingestion schema matching R measure::measure_export_nmr_evidence() output."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    bundle_schema: Literal["measure-nmr-evidence/1"] = Field(
        default="measure-nmr-evidence/1",
        alias="schema",
    )
    observed_measurement: Literal[True] = True
    specimen_id: str = Field(min_length=1, max_length=128)
    material_label: str | None = Field(default=None, min_length=1, max_length=128)
    spectra_1d: dict[Literal["1H", "13C"], NMRRegister1DSpectrumRequest] = Field(
        default_factory=dict
    )
    planes_2d: list[NMRRegister2DPlaneRequest] = Field(default_factory=list, max_length=8)
    bundle_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _validate_bundle(self) -> NMRImportEvidenceBundleRequest:
        if not self.spectra_1d and not self.planes_2d:
            raise ValueError(
                "NMR evidence bundle must contain at least one 1D spectrum or 2D plane"
            )
        for nuc_key, spec_req in self.spectra_1d.items():
            if spec_req.nucleus != nuc_key:
                raise ValueError(
                    f"1D spectrum under key {nuc_key!r} declared mismatched nucleus {spec_req.nucleus!r}"
                )
            if spec_req.specimen_id != self.specimen_id:
                raise ValueError(
                    f"1D {nuc_key} spectrum specimen_id {spec_req.specimen_id!r} does not match "
                    f"bundle specimen_id {self.specimen_id!r}"
                )
        for idx, plane_req in enumerate(self.planes_2d):
            if plane_req.specimen_id != self.specimen_id:
                raise ValueError(
                    f"2D plane #{idx} ({plane_req.experiment}) specimen_id {plane_req.specimen_id!r} "
                    f"does not match bundle specimen_id {self.specimen_id!r}"
                )
        return self


def import_nmr_evidence_bundle(
    owner: str, request: NMRImportEvidenceBundleRequest
) -> dict[str, Any]:
    """Atomically register all 1D spectra and 2D planes from a measure-nmr-evidence/1 bundle."""
    timestamp = now()
    prepared_1d: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for nuc_key in sorted(request.spectra_1d.keys()):
        db_row, resp = _prepare_1d_spectrum_record(request.spectra_1d[nuc_key], timestamp)
        prepared_1d.append((nuc_key, db_row, resp))

    prepared_2d: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for plane_req in request.planes_2d:
        db_row, resp = _prepare_2d_plane_record(plane_req, timestamp)
        prepared_2d.append((db_row, resp))

    with registry_connection(write=True) as con:
        ensure_nmr_schema(con)
        for _, db_row, _ in prepared_1d:
            _insert_1d_spectrum_record(con, owner, db_row)
        for db_row, _ in prepared_2d:
            _insert_2d_plane_record(con, owner, db_row)

    spectra_out = {nuc_key: resp for nuc_key, _, resp in prepared_1d}
    planes_out = [resp for _, resp in prepared_2d]
    import_digest = sha256(
        {
            "schema": request.bundle_schema,
            "specimen_id": request.specimen_id,
            "source_bundle_sha256": request.bundle_sha256,
            "spectra_1d": {
                k: {
                    "spectrum_id": v["spectrum_id"],
                    "source_sha256": v["source_sha256"],
                    "curve_sha256": v["curve_sha256"],
                    "peaks_sha256": v["initial_revision"]["peaks_sha256"],
                }
                for k, v in spectra_out.items()
            },
            "planes_2d": [
                {
                    "plane_id": p["plane_id"],
                    "source_sha256": p["source_sha256"],
                    "plane_sha256": p["plane_sha256"],
                }
                for p in planes_out
            ],
        }
    )

    return {
        "evidence_kind": "nmr_evidence_bundle_import",
        "observed_measurement": True,
        "schema": request.bundle_schema,
        "specimen_id": request.specimen_id,
        "material_label": request.material_label,
        "source_bundle_sha256": request.bundle_sha256,
        "import_bundle_sha256": import_digest,
        "spectra_1d": spectra_out,
        "planes_2d": planes_out,
        "n_spectra_1d": len(spectra_out),
        "n_planes_2d": len(planes_out),
        "created_at": timestamp,
    }


class NMRExportReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evaluation_id: str = Field(min_length=1, max_length=64)
    comparison_id: str | None = Field(default=None, min_length=1, max_length=64)
    window_inspection_ids: list[str] = Field(default_factory=list, max_length=12)
    title: str = Field(default="NMR Structure Verification Report", min_length=1, max_length=200)

    @model_validator(mode="after")
    def _validate_ids(self) -> NMRExportReportRequest:
        if len(set(self.window_inspection_ids)) != len(self.window_inspection_ids):
            raise ValueError("window_inspection_ids must not contain duplicate inspection IDs")
        return self


def _extract_solvent_label(obj: Any) -> str | None:
    if isinstance(obj, dict):
        val = obj.get("canonical_name") or obj.get("raw_name")
        return str(val).strip() if val else None
    if isinstance(obj, str) and obj.strip():
        return obj.strip()
    return None


def _obs_13c_signature(matches: list[dict[str, Any]]) -> list[float]:
    return sorted(round(float(m["obs_ppm"]), 4) for m in matches if m.get("obs_ppm") is not None)


def _obs_1h_signature(
    matches: list[dict[str, Any]],
) -> list[tuple[float, bool, str, bool, float]]:
    return sorted(
        (
            round(float(m["obs_ppm"]), 4),
            m.get("obs_multiplicity") is not None,
            "" if m.get("obs_multiplicity") is None else str(m.get("obs_multiplicity")),
            m.get("obs_integral_h") is not None,
            0.0 if m.get("obs_integral_h") is None else round(float(m.get("obs_integral_h")), 4),
        )
        for m in matches
        if m.get("obs_ppm") is not None
    )


def _assert_multimodal_comparison_compatible(
    comparison_id: str,
    cmp_res: dict[str, Any],
    eval_res: dict[str, Any],
) -> None:
    """Verify a standalone comparison shares engine, solvent, 1D peaks, and candidates with a multimodal evaluation."""
    if cmp_res.get("engine") != eval_res.get("engine"):
        raise ValueError(
            f"Comparison {comparison_id!r} engine {cmp_res.get('engine')!r} does not match "
            f"evaluation engine {eval_res.get('engine')!r}"
        )
    cmp_solv = _extract_solvent_label(cmp_res.get("solvent"))
    eval_solv = _extract_solvent_label(eval_res.get("solvent"))
    if (
        not cmp_solv
        or not eval_solv
        or _canonical_solvent_key(cmp_solv) != _canonical_solvent_key(eval_solv)
    ):
        raise ValueError(
            f"Comparison {comparison_id!r} solvent {cmp_solv!r} does not match "
            f"evaluation solvent {eval_solv!r}"
        )

    leaderboard = eval_res.get("leaderboard") or []
    eval_by_ik = {str(r["inchikey_27"]): r for r in leaderboard if r.get("inchikey_27")}
    eval_by_smi = {str(r["level2_smiles"]): r for r in leaderboard if r.get("level2_smiles")}

    matched_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for cand_key in ("candidate_a", "candidate_b"):
        c_block = cmp_res.get(cand_key) or {}
        c_std = c_block.get("standard") or {}
        c_ik = c_std.get("inchikey_27")
        c_smi = c_std.get("level2_smiles")
        ev_row = (eval_by_ik.get(str(c_ik)) if c_ik else None) or (
            eval_by_smi.get(str(c_smi)) if c_smi else None
        )
        if ev_row is None:
            raise ValueError(
                f"Comparison {comparison_id!r} {cand_key} is not present in the multimodal "
                "evaluation leaderboard"
            )
        matched_pairs.append((c_block, ev_row))

    # Require exact 1D observed peak-list agreement on at least one compared candidate
    # (rejects attaching 1D comparisons to 2D-only evaluations or mismatched peak lists).
    verified_obs = False
    for c_block, ev_row in matched_pairs:
        cmp_m1h = (c_block.get("alignment_1h") or {}).get("matches") or []
        cmp_m13 = (c_block.get("alignment_13c") or {}).get("matches") or []
        ev_m1h = (ev_row.get("alignment_1h") or {}).get("matches") or []
        ev_m13 = (ev_row.get("alignment_13c") or {}).get("matches") or []
        if not (ev_m1h or ev_m13):
            continue
        if _obs_1h_signature(cmp_m1h) != _obs_1h_signature(ev_m1h) or _obs_13c_signature(
            cmp_m13
        ) != _obs_13c_signature(ev_m13):
            raise ValueError(
                f"Comparison {comparison_id!r} experimental 1D peak evidence does not match "
                "the multimodal evaluation"
            )
        verified_obs = True
    if not verified_obs:
        raise ValueError(
            f"Comparison {comparison_id!r} cannot be attached to a multimodal evaluation "
            "without matching 1D experimental peak evidence"
        )


def export_nmr_report(owner: str, request: NMRExportReportRequest) -> dict[str, Any]:
    """Render a self-contained offline HTML verification audit report from owned SQLite records."""
    with registry_connection(write=False) as con:
        existing_tables = {
            str(r[0])
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        evaluation_record: dict[str, Any] | None = None
        evaluation_kind = ""
        eval_specimen_id: str | None = None
        linked_spectrum_ids: set[str] = set()

        if "nmr_evaluations" in existing_tables:
            erow = con.execute(
                """
                SELECT id, session_id, result_payload, provenance_payload, created_at
                FROM nmr_evaluations
                WHERE id = ? AND owner = ?
                """,
                (request.evaluation_id, owner),
            ).fetchone()
            if erow is not None:
                prov = json.loads(erow[3])
                evaluation_kind = "nmr_verification"
                evaluation_record = {
                    "evaluation_id": str(erow[0]),
                    "session_id": str(erow[1]),
                    "result": json.loads(erow[2]),
                    "provenance": prov,
                    "created_at": str(erow[4]),
                }
                for sinfo in (prov.get("linked_spectra") or {}).values():
                    if isinstance(sinfo, dict) and sinfo.get("spectrum_id"):
                        linked_spectrum_ids.add(str(sinfo["spectrum_id"]))

        if evaluation_record is None and "nmr_multimodal_evaluations" in existing_tables:
            mrow = con.execute(
                """
                SELECT id, specimen_id, result_payload, provenance_payload, created_at
                FROM nmr_multimodal_evaluations
                WHERE id = ? AND owner = ?
                """,
                (request.evaluation_id, owner),
            ).fetchone()
            if mrow is not None:
                prov = json.loads(mrow[3])
                evaluation_kind = "nmr_multimodal_verification"
                eval_specimen_id = str(mrow[1]) if mrow[1] is not None else None
                evaluation_record = {
                    "evaluation_id": str(mrow[0]),
                    "session_id": None,
                    "specimen_id": eval_specimen_id,
                    "result": json.loads(mrow[2]),
                    "provenance": prov,
                    "created_at": str(mrow[4]),
                }
                linked_ev = prov.get("linked_evidence") or {}
                for key in ("spectrum_1h", "spectrum_13c"):
                    sinfo = linked_ev.get(key)
                    if isinstance(sinfo, dict) and sinfo.get("spectrum_id"):
                        linked_spectrum_ids.add(str(sinfo["spectrum_id"]))

        if evaluation_record is None:
            raise ValueError("Owned NMR verification evaluation was not found")

        comparison_record: dict[str, Any] | None = None
        if request.comparison_id is not None:
            if "nmr_comparisons" not in existing_tables:
                raise ValueError("Owned NMR isomer comparison was not found")
            crow = con.execute(
                """
                SELECT id, session_id, result_payload, provenance_payload, created_at
                FROM nmr_comparisons
                WHERE id = ? AND owner = ?
                """,
                (request.comparison_id, owner),
            ).fetchone()
            if crow is None:
                raise ValueError("Owned NMR isomer comparison was not found")
            cmp_session_id = str(crow[1]) if crow[1] is not None else None
            cmp_result = json.loads(crow[2])
            eval_session_id = evaluation_record.get("session_id")
            if evaluation_kind == "nmr_verification":
                if cmp_session_id != eval_session_id:
                    raise ValueError(
                        f"Comparison {request.comparison_id!r} belongs to session {cmp_session_id!r}, "
                        f"not evaluation session {eval_session_id!r}"
                    )
            else:
                if cmp_session_id is not None:
                    raise ValueError(
                        f"Comparison {request.comparison_id!r} is bound to 1D session "
                        f"{cmp_session_id!r} and cannot be attached to a multimodal evaluation"
                    )
                _assert_multimodal_comparison_compatible(
                    request.comparison_id, cmp_result, evaluation_record["result"]
                )
            comparison_record = {
                "comparison_id": str(crow[0]),
                "session_id": cmp_session_id,
                "result": cmp_result,
                "provenance": json.loads(crow[3]),
                "created_at": str(crow[4]),
            }

        window_inspections: list[dict[str, Any]] = []
        if request.window_inspection_ids:
            if (
                "nmr_window_inspections" not in existing_tables
                or "nmr_1d_spectra" not in existing_tables
            ):
                raise ValueError("Owned NMR window inspection was not found")
            if not linked_spectrum_ids and not eval_specimen_id:
                raise ValueError(
                    "Cannot attach measured window inspections to an evaluation without linked "
                    "1D spectrum or specimen provenance"
                )
            for wid in request.window_inspection_ids:
                wrow = con.execute(
                    """
                    SELECT w.id, w.spectrum_id, w.ppm_lo, w.ppm_hi,
                           w.result_sha256, w.result_payload,
                           s.nucleus, s.specimen_id
                    FROM nmr_window_inspections w
                    JOIN nmr_1d_spectra s
                      ON s.id = w.spectrum_id AND s.owner = w.owner
                    WHERE w.id = ? AND w.owner = ?
                    """,
                    (wid, owner),
                ).fetchone()
                if wrow is None:
                    raise ValueError("Owned NMR window inspection was not found")
                w_spec_id = str(wrow[1])
                w_specimen_id = wrow[7]
                if linked_spectrum_ids:
                    if w_spec_id not in linked_spectrum_ids:
                        raise ValueError(
                            f"Window inspection {wid!r} belongs to spectrum {w_spec_id!r}, "
                            "which is not linked to this evaluation"
                        )
                elif eval_specimen_id is not None:
                    _assert_same_specimen(
                        "window inspection spectrum", w_spec_id, w_specimen_id, eval_specimen_id
                    )
                window_inspections.append(
                    {
                        "inspection_id": str(wrow[0]),
                        "spectrum_id": w_spec_id,
                        "nucleus": str(wrow[6]),
                        "specimen_id": w_specimen_id,
                        "ppm_lo": float(wrow[2]),
                        "ppm_hi": float(wrow[3]),
                        "result_sha256": str(wrow[4]),
                        "result": json.loads(wrow[5]),
                    }
                )

    html_text = render_nmr_report_html(
        evaluation_record,
        comparison_record=comparison_record,
        window_inspections=window_inspections or None,
        title=request.title,
    )
    html_bytes = html_text.encode("utf-8")
    report_sha256 = hashlib.sha256(html_bytes).hexdigest()

    return {
        "evidence_kind": "nmr_verification_report",
        "observed_measurement": False,
        "evaluation_id": request.evaluation_id,
        "evaluation_kind": evaluation_kind,
        "session_id": evaluation_record.get("session_id"),
        "specimen_id": eval_specimen_id,
        "comparison_id": request.comparison_id,
        "window_inspection_ids": list(request.window_inspection_ids),
        "title": request.title,
        "media_type": "text/html; charset=utf-8",
        "report_sha256": report_sha256,
        "html_bytes": len(html_bytes),
        "html": html_text,
    }
