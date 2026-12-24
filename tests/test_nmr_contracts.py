"""RDKit-free contracts for measure_methods.nmr core, sidecar failure handling, SQLite isolation, and offline reports."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from measure_methods.nmr.isolation import (
    audit_no_network_or_db_imports,
    blind_file_isolation,
)
from measure_methods.nmr.scoring import compute_open_world_confidence
from measure_methods.nmr.solvents import list_solvents, resolve_solvent
from measure_methods.nmr.stoichiometry import compute_ihd, parse_formula, summarize_stoichiometry
from measure_service import nmr_backend, nmr_report, nmr_sessions
from measure_service.storage import connect


def test_v01_ast_audit_and_blind_file_isolation_guard(tmp_path):
    assert audit_no_network_or_db_imports() == []
    assert audit_no_network_or_db_imports(nmr_backend._NMR_WORKER_PATH) == []

    secret_dir = tmp_path / "si_data"
    secret_dir.mkdir()
    secret_file = secret_dir / "benchmark.json"
    secret_file.write_text("{}", encoding="utf-8")

    # Outside isolation, file is readable
    assert secret_file.read_text(encoding="utf-8") == "{}"

    # Inside blind isolation, open() and os.listdir() on the blocked dir raise PermissionError
    with blind_file_isolation((secret_dir,)):
        with pytest.raises(PermissionError, match="Blind NMR verification"):
            open(secret_file, encoding="utf-8")
        with pytest.raises(PermissionError, match="Blind NMR verification"):
            os.listdir(secret_dir)


def test_v02_gated_salt_separation_and_boron_aware_ihd():
    # Default allow_implicit_salt_split=False never strips neutral covalent organoboron
    neutral_bf = summarize_stoichiometry("C6H3BF4O2", allow_implicit_salt_split=False)
    assert neutral_bf.normalized_formula == "C6H3BF4O2"
    assert neutral_bf.counterions_removed == ()

    b_c6f5_3 = summarize_stoichiometry("C18BF15", allow_implicit_salt_split=False)
    assert b_c6f5_3.normalized_formula == "C18BF15"
    assert b_c6f5_3.ihd == 12.0
    assert b_c6f5_3.counterions_removed == ()

    # Opt-in allow_implicit_salt_split=True splits BF4- from xanthylium C30H35BF4O -> [C30H35O]+ (IHD 14)
    xanth = summarize_stoichiometry("C30H35BF4O", allow_implicit_salt_split=True)
    assert xanth.normalized_formula == "[C30H35O]+"
    assert xanth.ihd == 14.0
    assert xanth.counterions_removed == ("BF4-",)

    # Anionic boron [BPh4]- (IHD 16) and [BH4]- (IHD 0)
    c_bph4, q_bph4 = parse_formula("[C24H20B]-")
    assert compute_ihd(c_bph4, q_bph4) == 16.0
    c_bh4, q_bh4 = parse_formula("[BH4]-")
    assert compute_ihd(c_bh4, q_bh4) == 0.0

    # Unbracketed unit charges preserve trailing element counts (e.g. tropylium C7H7+)
    c_trop, q_trop = parse_formula("C7H7+")
    assert c_trop == {"C": 7, "H": 7} and q_trop == 1
    assert compute_ihd(c_trop, q_trop) == 5.0
    c_so4, q_so4 = parse_formula("[SO4]2-")
    assert c_so4 == {"S": 1, "O": 4} and q_so4 == -2


def test_v03_automatic_1h_only_mode_and_heteronuclear_flags():
    s = summarize_stoichiometry("C6H5FO", has_13c_peaks=False)
    assert s.h1_only_mode is True
    assert s.confidence_cap == 85.0
    assert s.has_fluorine is True
    assert s.has_phosphorus is False
    assert any("1H-only" in w for w in s.warnings)
    assert any("19F" in w and "not modeled" in w for w in s.warnings)


def test_v09_17_solvent_table_and_no_silent_coercion():
    solvents = list_solvents()
    assert len(solvents) == 17

    cdcl3, w_cdcl3 = resolve_solvent("CHLOROFORM-D")
    assert cdcl3 is not None and cdcl3.canonical_name == "CDCl3"
    assert cdcl3.in_core_heuristics is True
    assert w_cdcl3 == ()

    pyr, w_pyr = resolve_solvent("C5D5N")
    assert pyr is not None and pyr.canonical_name == "Pyridine-d5"
    assert pyr.in_core_heuristics is False
    assert any("outside the four core" in w for w in w_pyr)

    dmso, _ = resolve_solvent("DMSO-d6")
    assert dmso is not None and dmso.activates_hcoh_coupling is True
    assert dmso.suppresses_non_chelated_labiles is False

    for protic in ("CD3OD", "D2O", "TFA-d"):
        spec, _ = resolve_solvent(protic)
        assert spec is not None and spec.suppresses_non_chelated_labiles is True

    unknown, w_unk = resolve_solvent("Supercritical-CO2")
    assert unknown is None
    assert any("no silent CDCl3 coercion" in w for w in w_unk)


def test_v14_open_world_student_t_confidence_monotonicity_and_normalization():
    prev_p = -1.0
    for step in range(101):
        score = float(step)
        out = compute_open_world_confidence([score, 40.0])
        p_total = sum(out["probabilities"]) + out["reserve_h0_probability"]
        assert abs(p_total - 1.0) < 1e-5
        assert out["probabilities"][0] >= prev_p - 1e-9
        prev_p = out["probabilities"][0]


def test_empty_peak_lists_rejected_by_request_models():
    with pytest.raises(ValidationError, match="At least one experimental 1H or 13C peak"):
        nmr_sessions.NMRVerifyRequest(
            formula="C4H8O2",
            solvent="CDCl3",
            candidates=[nmr_sessions.NMRCandidateInput(structure="CCOC(=O)C")],
        )
    with pytest.raises(ValidationError, match="At least one experimental 1H or 13C peak"):
        nmr_sessions.NMRCompareRequest(
            structure_a="CCOC(=O)C",
            structure_b="CCC(=O)OC",
            formula="C4H8O2",
            solvent="CDCl3",
        )


def test_sidecar_fails_closed_when_runtime_missing(monkeypatch):
    monkeypatch.setenv(nmr_backend.NMR_PYTHON_ENV, "/nonexistent/python/for-nmr-test")
    with pytest.raises(nmr_backend.NMRBackendError) as err:
        nmr_backend.run_nmr_sidecar("capabilities", {})
    assert err.value.diagnostics is not None
    assert err.value.diagnostics["profile"] == nmr_backend.FAILURE_DIAGNOSTICS_PROFILE
    assert err.value.diagnostics["category"] == "runtime_missing"


def test_sqlite_session_persistence_owner_isolation_and_offline_html_report(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    connect().close()

    fake_result = {
        "blind_isolation": True,
        "apply_calibration": False,
        "engine": "physics_fallback",
        "stoichiometry": summarize_stoichiometry("C4H8O2").as_dict(),
        "solvent": resolve_solvent("CDCl3")[0].as_dict(),
        "warnings": [],
        "confidence_tier": "ambiguous",
        "reserve_h0_probability": 0.25,
        "abstain": False,
        "abstention_reasons": [],
        "n_candidates": 1,
        "n_gate_clean": 1,
        "leaderboard": [
            {
                "rank": 1,
                "label": "ethyl_acetate",
                "input_structure": "CCOC(=O)C",
                "level1_smiles": "CCOC(C)=O",
                "level2_smiles": "CCOC(C)=O",
                "inchikey_14": "XEKOWRVHYACXOJ",
                "inchikey_27": "XEKOWRVHYACXOJ-UHFFFAOYSA-N",
                "score": 88.5,
                "posterior_probability": 0.75,
                "passed_constitutional": True,
                "passed_stereochemical": True,
                "passed_all_gates": True,
                "n_gates_passed": 25,
                "n_gates_total": 25,
                "stereo_regime": "ACHIRAL",
                "stereo_disclosure": None,
                "failed_gates": [],
                "mae_1h_ppm": 0.12,
                "mae_13c_ppm": 1.1,
                "alignment_1h": {
                    "matches": [{"obs_ppm": 4.12, "pred_ppm": 4.05, "parent_atom_indices": [1]}]
                },
                "alignment_13c": {
                    "matches": [{"obs_ppm": 171.1, "pred_ppm": 170.0, "atom_indices": [2]}]
                },
            }
        ],
    }
    fake_prov = {
        "request_schema": nmr_backend.REQUEST_SCHEMA,
        "response_schema": nmr_backend.RESPONSE_SCHEMA,
        "operation": "verify_candidates",
        "resolution_mode": "mock",
        "blind_isolation": True,
        "request_sha256": "a" * 64,
        "response_sha256": "b" * 64,
        "source_sha256": {},
        "subprocess_elapsed_seconds": 0.05,
    }
    monkeypatch.setattr(
        nmr_sessions,
        "run_nmr_sidecar",
        lambda op, payload: {"result": fake_result, "provenance": fake_prov},
    )

    # Read-only lookup before any NMR tables exist fails cleanly without DDL
    with pytest.raises(ValueError, match="not found"):
        nmr_sessions.get_nmr_session("alice", "nmr_sess_missing")

    req = nmr_sessions.NMRVerifyRequest(
        title="Contract test session",
        formula="C4H8O2",
        solvent="CDCl3",
        experimental_1h_peaks=[
            nmr_sessions.NMR1HPeak(shift_ppm=4.12, multiplicity="q", integral_h=2.0)
        ],
        experimental_13c_peaks=[171.1, 60.4, 21.0, 14.2],
        candidates=[nmr_sessions.NMRCandidateInput(label="ethyl_acetate", structure="CCOC(=O)C")],
    )
    saved = nmr_sessions.verify_and_record_nmr_session("alice", req)
    assert saved["observed_measurement"] is False
    assert saved["evidence_kind"] == "nmr_simulated_verification"

    fetched = nmr_sessions.get_nmr_session("alice", saved["session_id"])
    assert fetched["session_id"] == saved["session_id"]
    assert len(fetched["evaluations"]) == 1

    # Strict cross-owner isolation
    with pytest.raises(ValueError, match="not found"):
        nmr_sessions.get_nmr_session("bob", saved["session_id"])

    # Standalone zero-dependency HTML report
    report_html = nmr_report.render_nmr_report_html(saved)
    assert "<svg" in report_html
    assert "XEKOWRVHYACXOJ" in report_html
    assert "not an observed physical measurement" in report_html
    assert "http://" not in report_html and "https://" not in report_html
    out_file = nmr_report.write_nmr_report(Path(tmp_path) / "report.html", saved)
    assert out_file.is_file()
