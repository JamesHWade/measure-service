"""Owner-scoped SQLite persistence and strict Pydantic models for NMR verification."""

from __future__ import annotations

import json
import math
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .nmr_backend import run_nmr_sidecar
from .nmr_schema import ensure_nmr_schema
from .storage import canonical, now, registry_connection, sha256

MAX_CANDIDATES = 64
MAX_1H_PEAKS = 256
MAX_13C_PEAKS = 256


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


class NMRVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="NMR verification session", min_length=1, max_length=200)
    formula: str = Field(min_length=1, max_length=128)
    solvent: str = Field(min_length=1, max_length=64)
    experimental_1h_peaks: list[NMR1HPeak] = Field(default_factory=list, max_length=MAX_1H_PEAKS)
    experimental_13c_peaks: list[float] = Field(default_factory=list, max_length=MAX_13C_PEAKS)
    candidates: list[NMRCandidateInput] = Field(min_length=1, max_length=MAX_CANDIDATES)
    engine: Literal["physics_fallback", "sota_5fold"] = "physics_fallback"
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
        if not self.experimental_1h_peaks and not self.experimental_13c_peaks:
            raise ValueError(
                "At least one experimental 1H or 13C peak is required for verification"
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
    engine: Literal["physics_fallback", "sota_5fold"] = "physics_fallback"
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
    engine: Literal["physics_fallback", "sota_5fold"] = "physics_fallback"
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


def verify_and_record_nmr_session(owner: str, request: NMRVerifyRequest) -> dict[str, Any]:
    """Run forward NMR verification via sidecar and persist immutable results in SQLite."""
    payload = request.model_dump(mode="json")
    spec_for_session = {
        "title": payload["title"],
        "formula": payload["formula"],
        "solvent": payload["solvent"],
        "experimental_1h_peaks": payload["experimental_1h_peaks"],
        "experimental_13c_peaks": payload["experimental_13c_peaks"],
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
