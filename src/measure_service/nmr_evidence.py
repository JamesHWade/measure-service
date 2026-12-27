"""Resolve owner-scoped NMR evidence before any scoring or persistence."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from measure_methods.nmr.solvents import resolve_solvent

from .storage import registry_connection

if TYPE_CHECKING:
    from .nmr_sessions import (
        NMRConsensusRankRequest,
        NMRDiagnoseResidualsRequest,
        NMRRefineCandidatesRequest,
        NMRVerifyMultimodalRequest,
        NMRVerifyRequest,
    )

MAX_1H_PEAKS = 256
MAX_13C_PEAKS = 256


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
        "peaks": loaded_peaks,
        "peaks_sha256": str(rev_row[4]),
        "inspection_id": rev_row[5],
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


def resolve_spectra(
    con: Any,
    owner: str,
    request: NMRVerifyRequest
    | NMRVerifyMultimodalRequest
    | NMRDiagnoseResidualsRequest
    | NMRRefineCandidatesRequest
    | NMRConsensusRankRequest,
    payload: dict[str, Any],
    *,
    specimen_id: str | None = None,
    allow_legacy_pair: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Resolve both nuclei together. Only the original 1D workflow accepts two unknown IDs."""
    if request.spectrum_1h_id is None and request.spectrum_13c_id is None:
        return {}, [], []
    if (
        con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nmr_1d_spectra'"
        ).fetchone()
        is None
    ):
        raise ValueError("Owned 1D NMR spectrum was not found")
    linked = {}
    excluded = {}
    for nucleus, spectrum_id, revision_id in (
        ("1H", request.spectrum_1h_id, request.peak_revision_1h_id),
        ("13C", request.spectrum_13c_id, request.peak_revision_13c_id),
    ):
        if spectrum_id is None:
            continue
        ref = _load_owned_spectrum_revision(con, owner, spectrum_id, revision_id, nucleus)
        if specimen_id is not None:
            _assert_same_specimen(
                f"{nucleus} spectrum", spectrum_id, ref["specimen_id"], specimen_id
            )
        _assert_matching_solvent(
            f"{nucleus} spectrum", spectrum_id, ref["solvent"], request.solvent
        )
        payload[f"experimental_{nucleus.lower()}_peaks"] = ref["peaks"]
        excluded[nucleus] = ref["excluded_intervals"]
        linked[nucleus] = {
            key: ref[key]
            for key in (
                "spectrum_id",
                "specimen_id",
                "source_sha256",
                "curve_sha256",
                "revision_id",
                "revision_number",
                "peaks_sha256",
                "inspection_id",
            )
        }

    if len(linked) == 2:
        h, c = linked["1H"]["specimen_id"], linked["13C"]["specimen_id"]
        if not (allow_legacy_pair and h is None and c is None) and (not h or h != c):
            raise ValueError(
                "Specimen linkage mismatch: combining owned 1H and 13C spectra requires "
                f"both spectra to carry the same non-empty specimen_id (got 1H={h!r}, 13C={c!r})"
            )
    return linked, excluded.get("1H", []), excluded.get("13C", [])


def resolve_linked_evidence(
    owner: str,
    request: (
        NMRVerifyMultimodalRequest
        | NMRDiagnoseResidualsRequest
        | NMRRefineCandidatesRequest
        | NMRConsensusRankRequest
    ),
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
        spectra, excluded_1h, excluded_13c = resolve_spectra(
            con, owner, request, payload, specimen_id=request.specimen_id
        )
        for nucleus, ref in spectra.items():
            linked_provenance[f"spectrum_{nucleus.lower()}"] = ref
            if ref["specimen_id"] is not None:
                linked_provenance["specimen_id"] = ref["specimen_id"]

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

    return (
        measured_2d_planes,
        ms_evidence,
        ir_evidence,
        excluded_1h,
        excluded_13c,
        linked_provenance,
    )
