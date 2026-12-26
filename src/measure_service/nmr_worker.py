"""Bounded stdin/stdout JSON sidecar entrypoint for measure_methods.nmr (blind isolation active)."""

from __future__ import annotations

import importlib.metadata
import json
import platform
import sys
from pathlib import Path
from typing import Any

from measure_methods.nmr.consensus import rank_consensus_elucidation_pool
from measure_methods.nmr.elucidator import (
    diagnose_candidate_residuals,
    elucidate_closed_loop,
)
from measure_methods.nmr.forward import SUPPORTED_FORWARD_ENGINES
from measure_methods.nmr.gates import evaluate_25_gates, standardize_structure
from measure_methods.nmr.isolation import audit_no_network_or_db_imports, blind_file_isolation
from measure_methods.nmr.multimodal import verify_multimodal_candidate_pool
from measure_methods.nmr.nmrnet import (
    inspect_sota_5fold_checkpoints,
    inspect_sota_10fold_checkpoints,
)
from measure_methods.nmr.scoring import (
    compare_isomers_mcs_parity,
    predict_2d_discriminators,
    verify_candidate_pool,
)
from measure_methods.nmr.solvents import list_solvents, resolve_solvent
from measure_methods.nmr.stoichiometry import summarize_stoichiometry

REQUEST_SCHEMA = "measure-service-nmr-request/1"
RESPONSE_SCHEMA = "measure-service-nmr-response/1"


def _package_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _capabilities() -> dict[str, Any]:
    sota_status = inspect_sota_5fold_checkpoints()
    sota10_status = inspect_sota_10fold_checkpoints()
    violations = audit_no_network_or_db_imports() + audit_no_network_or_db_imports(
        Path(__file__).resolve()
    )
    return {
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "packages": {
            "rdkit": _package_version("rdkit"),
            "numpy": _package_version("numpy"),
            "scipy": _package_version("scipy"),
            "nmrsim": _package_version("nmrsim"),
            "torch": _package_version("torch"),
            "ai2-kit": _package_version("ai2-kit"),
        },
        "supported_engines": list(SUPPORTED_FORWARD_ENGINES),
        "sota_5fold_available": sota_status.available,
        "sota_5fold_status": sota_status.reason,
        "sota_5fold_checkpoints": sota_status.as_dict(),
        "sota_10fold_available": sota10_status.available,
        "sota_10fold_status": sota10_status.reason,
        "sota_10fold_checkpoints": sota10_status.as_dict(),
        "n_solvents": len(list_solvents()),
        "solvents": list_solvents(),
        "blind_isolation_audit_clean": len(violations) == 0,
        "blind_isolation_violations": violations,
    }


def dispatch(request: dict[str, Any]) -> dict[str, Any]:
    if request.get("schema") != REQUEST_SCHEMA:
        raise ValueError(f"Unsupported request schema: {request.get('schema')!r}")
    op = request.get("operation")
    payload = request.get("payload") or {}
    if not isinstance(payload, dict):
        raise ValueError("Request payload must be a JSON object")

    with blind_file_isolation():
        if op == "capabilities":
            result = _capabilities()
        elif op == "validate_candidates":
            solvent, solvent_warnings = resolve_solvent(str(payload.get("solvent", "")))
            formula = payload.get("formula")
            stoich = (
                summarize_stoichiometry(
                    str(formula),
                    has_13c_peaks=bool(payload.get("experimental_13c_peaks")),
                    allow_implicit_salt_split=bool(payload.get("allow_implicit_salt_split", False)),
                )
                if formula
                else None
            )
            results = []
            for idx, item in enumerate(payload.get("candidates", [])):
                res = evaluate_25_gates(
                    str(item["structure"]),
                    stoichiometry=stoich,
                    solvent=solvent,
                    experimental_1h_peaks=payload.get("experimental_1h_peaks"),
                    experimental_13c_peaks=payload.get("experimental_13c_peaks"),
                    require_complete_stereo=bool(payload.get("require_complete_stereo", False)),
                    input_format=str(item.get("input_format", "auto")),
                )
                res["label"] = str(item.get("label") or f"cand-{idx + 1}")
                results.append(res)
            result = {
                "blind_isolation": True,
                "stoichiometry": stoich.as_dict() if stoich else None,
                "solvent": solvent.as_dict()
                if solvent
                else {"canonical_name": None, "raw_name": payload.get("solvent")},
                "warnings": list(solvent_warnings) + (list(stoich.warnings) if stoich else []),
                "candidates": results,
            }
        elif op == "standardize_structure":
            result = standardize_structure(
                str(payload["structure"]),
                input_format=str(payload.get("input_format", "auto")),
            )
        elif op == "verify_candidates":
            result = verify_candidate_pool(
                formula=str(payload["formula"]),
                solvent_name=str(payload["solvent"]),
                experimental_1h_peaks=list(payload.get("experimental_1h_peaks", [])),
                experimental_13c_peaks=list(payload.get("experimental_13c_peaks", [])),
                candidates=list(payload["candidates"]),
                engine=str(payload.get("engine", "physics_fallback")),
                require_complete_stereo=bool(payload.get("require_complete_stereo", False)),
                allow_implicit_salt_split=bool(payload.get("allow_implicit_salt_split", False)),
                excluded_1h_intervals=list(payload.get("excluded_1h_intervals", [])),
                excluded_13c_intervals=list(payload.get("excluded_13c_intervals", [])),
            )
        elif op == "compare_isomers":
            result = compare_isomers_mcs_parity(
                str(payload["structure_a"]),
                str(payload["structure_b"]),
                formula=str(payload["formula"]),
                solvent_name=str(payload["solvent"]),
                experimental_1h_peaks=list(payload.get("experimental_1h_peaks", [])),
                experimental_13c_peaks=list(payload.get("experimental_13c_peaks", [])),
                engine=str(payload.get("engine", "physics_fallback")),
                allow_implicit_salt_split=bool(payload.get("allow_implicit_salt_split", False)),
            )
        elif op == "predict_2d_discriminators":
            result = predict_2d_discriminators(
                str(payload["structure_a"]),
                str(payload["structure_b"]),
                solvent_name=str(payload["solvent"]),
                engine=str(payload.get("engine", "physics_fallback")),
                tol_1h_ppm=float(payload.get("tol_1h_ppm", 0.20)),
                tol_13c_ppm=float(payload.get("tol_13c_ppm", 2.5)),
                include_4j_w=bool(payload.get("include_4j_w", False)),
            )
        elif op == "verify_multimodal":
            result = verify_multimodal_candidate_pool(
                solvent_name=str(payload["solvent"]),
                experimental_1h_peaks=list(payload.get("experimental_1h_peaks", [])),
                experimental_13c_peaks=list(payload.get("experimental_13c_peaks", [])),
                candidates=list(payload["candidates"]),
                formula=payload.get("formula"),
                measured_2d_planes=list(payload.get("measured_2d_planes", [])),
                ms_evidence=payload.get("ms_evidence"),
                ir_evidence=payload.get("ir_evidence"),
                engine=str(payload.get("engine", "physics_fallback")),
                require_complete_stereo=bool(payload.get("require_complete_stereo", False)),
                allow_implicit_salt_split=bool(payload.get("allow_implicit_salt_split", False)),
                tol_2d_1h_ppm=float(payload.get("tol_2d_1h_ppm", 0.35)),
                tol_2d_13c_ppm=float(payload.get("tol_2d_13c_ppm", 4.5)),
                excluded_1h_intervals=list(payload.get("excluded_1h_intervals", [])),
                excluded_13c_intervals=list(payload.get("excluded_13c_intervals", [])),
            )
        elif op == "diagnose_residuals":
            result = diagnose_candidate_residuals(
                str(payload["structure"]),
                solvent_name=str(payload["solvent"]),
                experimental_1h_peaks=list(payload.get("experimental_1h_peaks", [])),
                experimental_13c_peaks=list(payload.get("experimental_13c_peaks", [])),
                formula=payload.get("formula"),
                measured_2d_planes=list(payload.get("measured_2d_planes", [])),
                ms_evidence=payload.get("ms_evidence"),
                ir_evidence=payload.get("ir_evidence"),
                engine=str(payload.get("engine", "physics_fallback")),
                input_format=str(payload.get("input_format", "auto")),
                top_k_outliers=int(payload.get("top_k_outliers", 5)),
                excluded_1h_intervals=list(payload.get("excluded_1h_intervals", [])),
                excluded_13c_intervals=list(payload.get("excluded_13c_intervals", [])),
            )
        elif op == "refine_candidates":
            result = elucidate_closed_loop(
                seed_structures=list(payload["seed_structures"]),
                solvent_name=str(payload["solvent"]),
                experimental_1h_peaks=list(payload.get("experimental_1h_peaks", [])),
                experimental_13c_peaks=list(payload.get("experimental_13c_peaks", [])),
                formula=payload.get("formula"),
                measured_2d_planes=list(payload.get("measured_2d_planes", [])),
                ms_evidence=payload.get("ms_evidence"),
                ir_evidence=payload.get("ir_evidence"),
                engine=str(payload.get("engine", "physics_fallback")),
                max_rounds=int(payload.get("max_rounds", 2)),
                beam_width=int(payload.get("beam_width", 2)),
                max_proposals_per_round=int(payload.get("max_proposals_per_round", 18)),
                include_stereoisomers=bool(payload.get("include_stereoisomers", True)),
                excluded_1h_intervals=list(payload.get("excluded_1h_intervals", [])),
                excluded_13c_intervals=list(payload.get("excluded_13c_intervals", [])),
            )
        elif op == "consensus_rank":
            result = rank_consensus_elucidation_pool(
                formula=payload.get("formula"),
                solvent_name=str(payload["solvent"]),
                experimental_1h_peaks=list(payload.get("experimental_1h_peaks", [])),
                experimental_13c_peaks=list(payload.get("experimental_13c_peaks", [])),
                candidates=list(payload["candidates"]),
                n_agents=payload.get("n_agents"),
                measured_2d_planes=list(payload.get("measured_2d_planes", [])),
                ms_evidence=payload.get("ms_evidence"),
                ir_evidence=payload.get("ir_evidence"),
                engine=str(payload.get("engine", "physics_fallback")),
                require_complete_stereo=bool(payload.get("require_complete_stereo", False)),
                excluded_1h_intervals=list(payload.get("excluded_1h_intervals", [])),
                excluded_13c_intervals=list(payload.get("excluded_13c_intervals", [])),
            )
        else:
            raise ValueError(f"Unknown NMR sidecar operation: {op!r}")

    return {
        "schema": RESPONSE_SCHEMA,
        "operation": op,
        "blind_isolation": True,
        "result": result,
    }


def main() -> int:
    raw = sys.stdin.read()
    try:
        request = json.loads(raw)
        if not isinstance(request, dict):
            raise ValueError("Request body must be a JSON object")
        response = dispatch(request)
    except Exception as exc:
        err = {
            "schema": RESPONSE_SCHEMA,
            "error": {"type": type(exc).__name__, "message": str(exc)},
        }
        sys.stdout.write(json.dumps(err, allow_nan=False))
        return 1
    sys.stdout.write(json.dumps(response, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
