"""Tests for measured 2D NMR planes, specimen-linked MS/IR constraints, linkage controls, and frozen benchmark (#145)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from measure_methods.nmr.isolation import audit_no_network_or_db_imports
from measure_methods.nmr.multimodal import (
    exact_monoisotopic_mass,
    expected_isotope_ratios,
    score_hrms_constraints,
    score_measured_2d_planes,
    verify_multimodal_candidate_pool,
    wilson_interval,
)
from measure_service import nmr_report, nmr_sessions
from measure_service.storage import connect


def test_multimodal_module_is_blind_audit_clean_and_exact_mass_wilson_math():
    assert audit_no_network_or_db_imports() == []

    # Ibuprofen C13H18O2 exact neutral monoisotopic mass = 206.13068 Da
    m_ibu = exact_monoisotopic_mass({"C": 13, "H": 18, "O": 2})
    assert abs(m_ibu - 206.13068) < 1e-4
    iso = expected_isotope_ratios({"C": 13, "H": 18, "O": 2})
    assert 0.13 < iso["m_plus_1_ratio"] < 0.16

    # Missing or failed MS stays strictly neutral (never penalized as zero or contradiction)
    for status in ("missing", "failed"):
        neutral = score_hrms_constraints({"C": 13, "H": 18, "O": 2}, {"status": status})
        assert neutral["applied"] is False
        assert neutral["score_delta"] == 0.0
        assert neutral["consistent"] is None

    # Exact-mass match within 10 ppm succeeds; wrong formula fails
    ok = score_hrms_constraints(
        {"C": 13, "H": 18, "O": 2},
        {
            "status": "acquired",
            "observed_mz": 205.1234,
            "adduct": "[M-H]-",
            "mass_tolerance_ppm": 10.0,
        },
    )
    assert ok["mass_match"] is True and ok["score_delta"] > 0.0
    bad = score_hrms_constraints(
        {"C": 12, "H": 16, "O": 1},
        {
            "status": "acquired",
            "observed_mz": 205.1234,
            "adduct": "[M-H]-",
            "mass_tolerance_ppm": 10.0,
        },
    )
    assert bad["mass_match"] is False and bad["score_delta"] < -15.0

    lo, hi = wilson_interval(4, 4)
    assert 0.50 < lo < 0.60 and hi == 1.0


def test_strict_specimen_linkage_rejects_same_material_label_and_cross_owner(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    connect().close()

    # Two distinct specimens carrying the EXACT SAME material_label must NEVER auto-pair
    plane_a = nmr_sessions.register_2d_nmr_plane(
        "alice",
        nmr_sessions.NMRRegister2DPlaneRequest(
            title="HSQC spec A",
            specimen_id="spec-A",
            material_label="Ibuprofen",
            experiment="HSQC",
            sign_convention="edited_ch_neg_ch2_pos",
            solvent="CDCl3",
            cross_peaks=[nmr_sessions.NMR2DCrossPeakInput(f2_ppm=2.466, f1_ppm=45.08, sign=1)],
        ),
    )
    ms_b = nmr_sessions.register_modality_evidence(
        "alice",
        nmr_sessions.NMRRegisterModalityEvidenceRequest(
            specimen_id="spec-B",
            material_label="Ibuprofen",  # Identical material_label, DIFFERENT specimen_id!
            modality="ms_hrms",
            status="acquired",
            observed_mz=205.1234,
            adduct="[M-H]-",
        ),
    )

    with pytest.raises(ValueError, match="Specimen linkage mismatch"):
        nmr_sessions.verify_and_record_nmr_multimodal(
            "alice",
            nmr_sessions.NMRVerifyMultimodalRequest(
                specimen_id="spec-A",
                solvent="CDCl3",
                plane_2d_ids=[plane_a["plane_id"]],
                ms_evidence_id=ms_b["evidence_id"],
                candidates=[nmr_sessions.NMRCandidateInput(structure="CC(C)Cc1ccc(C(C)C(=O)O)cc1")],
            ),
        )

    # Cross-owner plane link must be rejected as not found
    with pytest.raises(ValueError, match="not found"):
        nmr_sessions.verify_and_record_nmr_multimodal(
            "bob",
            nmr_sessions.NMRVerifyMultimodalRequest(
                specimen_id="spec-A",
                solvent="CDCl3",
                plane_2d_ids=[plane_a["plane_id"]],
                candidates=[nmr_sessions.NMRCandidateInput(structure="CC(C)Cc1ccc(C(C)C(=O)O)cc1")],
            ),
        )


@pytest.mark.nmr_backend
def test_multimodal_end_to_end_ibuprofen_missing_failed_neutral_and_frozen_benchmark(
    tmp_path, monkeypatch
):
    try:
        __import__("rdkit")
        __import__("scipy")
    except ImportError:
        pytest.skip("optional measure_methods.nmr dependencies not installed")

    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    connect().close()
    spec_id = "spec-ibu-test"

    plane = nmr_sessions.register_2d_nmr_plane(
        "alice",
        nmr_sessions.NMRRegister2DPlaneRequest(
            title="Synthetic Ibuprofen edited HSQC",
            specimen_id=spec_id,
            aliquot_id="aliquot-1",
            experiment="HSQC",
            sign_convention="edited_ch_neg_ch2_pos",
            solvent="CDCl3",
            cross_peaks=[
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=0.90, f1_ppm=22.4, sign=-1),
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=7.22, f1_ppm=127.3, sign=-1),
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=1.50, f1_ppm=18.2, sign=-1),
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=7.10, f1_ppm=129.4, sign=-1),
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=2.45, f1_ppm=45.0, sign=1),
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=3.71, f1_ppm=45.0, sign=-1),
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=1.85, f1_ppm=30.2, sign=-1),
            ],
        ),
    )
    ms_ok = nmr_sessions.register_modality_evidence(
        "alice",
        nmr_sessions.NMRRegisterModalityEvidenceRequest(
            specimen_id=spec_id,
            aliquot_id="aliquot-2",
            modality="ms_hrms",
            status="acquired",
            observed_mz=205.1234,
            adduct="[M-H]-",
            observed_m_plus_1_ratio=0.143,
        ),
    )
    ir_ok = nmr_sessions.register_modality_evidence(
        "alice",
        nmr_sessions.NMRRegisterModalityEvidenceRequest(
            specimen_id=spec_id,
            aliquot_id="aliquot-3",
            modality="ftir",
            status="acquired",
            bands=[
                nmr_sessions.IRBandInput(wavenumber_cm1=1720.0, intensity="strong"),
                nmr_sessions.IRBandInput(wavenumber_cm1=3180.0, intensity="broad"),
            ],
            confirmed_absent_groups=["ester_co_single", "nitrile_or_alkyne"],
        ),
    )
    ms_failed = nmr_sessions.register_modality_evidence(
        "alice",
        nmr_sessions.NMRRegisterModalityEvidenceRequest(
            specimen_id=spec_id,
            modality="ms_hrms",
            status="failed",
        ),
    )
    ir_missing = nmr_sessions.register_modality_evidence(
        "alice",
        nmr_sessions.NMRRegisterModalityEvidenceRequest(
            specimen_id=spec_id,
            modality="ftir",
            status="missing",
        ),
    )

    h1 = [
        nmr_sessions.NMR1HPeak(shift_ppm=7.22, multiplicity="d", integral_h=2.0),
        nmr_sessions.NMR1HPeak(shift_ppm=7.10, multiplicity="d", integral_h=2.0),
        nmr_sessions.NMR1HPeak(shift_ppm=3.71, multiplicity="q", integral_h=1.0),
        nmr_sessions.NMR1HPeak(shift_ppm=2.45, multiplicity="d", integral_h=2.0),
        nmr_sessions.NMR1HPeak(shift_ppm=1.85, multiplicity="m", integral_h=1.0),
        nmr_sessions.NMR1HPeak(shift_ppm=1.50, multiplicity="d", integral_h=3.0),
        nmr_sessions.NMR1HPeak(shift_ppm=0.90, multiplicity="d", integral_h=6.0),
    ]
    c13 = [180.8, 140.9, 137.0, 129.4, 127.3, 45.0, 30.2, 22.4, 18.2]
    cands = [
        nmr_sessions.NMRCandidateInput(label="ibuprofen", structure="CC(C)Cc1ccc(C(C)C(=O)O)cc1"),
        nmr_sessions.NMRCandidateInput(label="ester_isomer", structure="CCOC(=O)Cc1ccc(C(C)C)cc1"),
        nmr_sessions.NMRCandidateInput(label="wrong_formula", structure="CC(C)Cc1ccc(C(=O)C)cc1"),
    ]

    # Full multimodal run ranks Ibuprofen #1 and penalizes wrong formula (MS) and ester (IR)
    res_full = nmr_sessions.verify_and_record_nmr_multimodal(
        "alice",
        nmr_sessions.NMRVerifyMultimodalRequest(
            specimen_id=spec_id,
            solvent="CDCl3",
            experimental_1h_peaks=h1,
            experimental_13c_peaks=c13,
            plane_2d_ids=[plane["plane_id"]],
            ms_evidence_id=ms_ok["evidence_id"],
            ir_evidence_id=ir_ok["evidence_id"],
            candidates=cands,
        ),
    )
    lb = res_full["result"]["leaderboard"]
    assert lb[0]["label"] == "ibuprofen"
    assert lb[0]["evidence_ms"]["consistent"] is True
    assert lb[0]["evidence_ir"]["consistent"] is True
    assert lb[0]["evidence_2d"]["applied"] is True
    wrong_f = [r for r in lb if r["label"] == "wrong_formula"][0]
    assert wrong_f["evidence_ms"]["mass_match"] is False

    # Failed MS + missing IR must remain strictly neutral (score_delta == 0.0)
    res_neutral = nmr_sessions.verify_and_record_nmr_multimodal(
        "alice",
        nmr_sessions.NMRVerifyMultimodalRequest(
            specimen_id=spec_id,
            solvent="CDCl3",
            experimental_1h_peaks=h1,
            experimental_13c_peaks=c13,
            ms_evidence_id=ms_failed["evidence_id"],
            ir_evidence_id=ir_missing["evidence_id"],
            candidates=cands,
        ),
    )
    for row in res_neutral["result"]["leaderboard"]:
        assert row["evidence_ms"]["score_delta"] == 0.0
        assert row["evidence_ms"]["status"] == "failed"
        assert row["evidence_ir"]["score_delta"] == 0.0
        assert row["evidence_ir"]["status"] == "missing"

    # Offline HTML report renders 2D SVG map and MS/IR evidence table
    html_out = nmr_report.render_nmr_report_html(res_full)
    assert "Multimodal 2D NMR, MS/HRMS, and Vibrational Evidence" in html_out
    assert "Measured 2D HSQC Verification" in html_out
    assert spec_id in html_out
    assert plane["plane_id"] in html_out
    assert plane["source_sha256"][:16] in html_out
    assert ms_ok["evidence_id"] in html_out
    assert ms_ok["source_sha256"][:16] in html_out
    assert ir_ok["evidence_id"] in html_out
    assert ir_ok["source_sha256"][:16] in html_out
    assert "http://" not in html_out and "https://" not in html_out

    # Frozen blind multimodal benchmark reproduces cleanly with zero negative-control false assignments
    import sys
    from pathlib import Path

    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import evaluate_nmr_multimodal

    bench = evaluate_nmr_multimodal.run_frozen_benchmark()
    assert bench["nmr_1d_2d_ms_ir"]["top1_correct"] == bench["nmr_1d_2d_ms_ir"]["n_cases"]
    assert bench["negative_controls"]["false_assignments"] == 0
    assert (
        bench["nmr_1d_2d_ms_ir"]["mean_top1_posterior"]
        >= bench["nmr_1d_only"]["mean_top1_posterior"]
    )


@pytest.mark.nmr_backend
def test_multimodal_abstains_without_usable_nmr_and_bounds_2d_prediction_reuse():
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    # 1. Failed-only 2D plane + no 1D peaks + strong HRMS match MUST abstain with 0.0 scores
    res_no_nmr = verify_multimodal_candidate_pool(
        solvent_name="CDCl3",
        experimental_1h_peaks=[],
        experimental_13c_peaks=[],
        measured_2d_planes=[
            {
                "plane_id": "p_failed",
                "experiment": "HSQC",
                "status": "failed",
                "cross_peaks": [],
            }
        ],
        ms_evidence={
            "status": "acquired",
            "observed_mz": 205.1234,
            "adduct": "[M-H]-",
            "mass_tolerance_ppm": 10.0,
        },
        candidates=[
            {"label": "ibuprofen", "structure": "CC(C)Cc1ccc(C(C)C(=O)O)cc1"},
            {"label": "decoy", "structure": "CCCCc1ccc(C(C)C(=O)O)cc1"},
        ],
    )
    assert res_no_nmr["abstain"] is True
    assert res_no_nmr["confidence_tier"] == "underdetermined"
    assert res_no_nmr["modalities_applied"]["nmr_2d"] is False
    assert all(row["score"] == 0.0 for row in res_no_nmr["leaderboard"])
    assert any("No acquired, usable" in msg for msg in res_no_nmr["abstention_reasons"])

    # Artifact-only 2D plane also yields no usable NMR evidence
    res_artifact_only = verify_multimodal_candidate_pool(
        solvent_name="CDCl3",
        experimental_1h_peaks=[],
        experimental_13c_peaks=[],
        measured_2d_planes=[
            {
                "plane_id": "p_t1",
                "experiment": "HSQC",
                "status": "acquired",
                "cross_peaks": [{"f2_ppm": 2.45, "f1_ppm": 45.0, "flag_t1_noise": True}],
            }
        ],
        candidates=[{"label": "ibuprofen", "structure": "CC(C)Cc1ccc(C(C)C(=O)O)cc1"}],
    )
    assert res_artifact_only["abstain"] is True
    assert res_artifact_only["confidence_tier"] == "underdetermined"
    assert res_artifact_only["leaderboard"][0]["score"] == 0.0

    # 2. Heteronuclear HSQC caps each predicted peak at capacity 1 (no 10x reuse inflation)
    hsqc_pred = {"hsqc": [{"f2_1h_ppm": 2.45, "f1_13c_ppm": 45.0, "phase": -1}]}
    ten_dups = [{"f2_ppm": 2.45 + 0.002 * i, "f1_ppm": 45.0, "sign": -1} for i in range(10)]
    hsqc_scored = score_measured_2d_planes(
        hsqc_pred,
        [
            {
                "plane_id": "p_dup",
                "experiment": "HSQC",
                "sign_convention": "edited_ch_pos_ch2_neg",
                "status": "acquired",
                "cross_peaks": ten_dups,
            }
        ],
    )
    plane_rep = hsqc_scored["planes"][0]
    assert plane_rep["n_matched_obs"] == 1
    assert plane_rep["obs_recall"] == pytest.approx(0.1)

    # 3. Homonuclear COSY accepts symmetric mirror pair (a, b) + (b, a) up to 2 directional slots,
    #    but rejects repeated duplicates on the same side of the diagonal.
    cosy_pred = {"cosy": [{"f2_1h_ppm": 7.20, "f1_1h_ppm": 1.50}]}
    cosy_mirror = score_measured_2d_planes(
        cosy_pred,
        [
            {
                "plane_id": "p_mirror",
                "experiment": "COSY",
                "f2_nucleus": "1H",
                "f1_nucleus": "1H",
                "status": "acquired",
                "cross_peaks": [
                    {"f2_ppm": 7.20, "f1_ppm": 1.50},
                    {"f2_ppm": 1.50, "f1_ppm": 7.20},
                ],
            }
        ],
    )
    assert cosy_mirror["planes"][0]["n_matched_obs"] == 2
    assert cosy_mirror["planes"][0]["obs_recall"] == pytest.approx(1.0)
    assert cosy_mirror["planes"][0]["pred_coverage"] == pytest.approx(1.0)
    # Mirrored COSY match preserves the mirrored orientation in reported pred coordinates
    pm_list = cosy_mirror["planes"][0]["peak_matches"]
    assert pm_list[0]["pred_f2_ppm"] == pytest.approx(7.20)
    assert pm_list[0]["pred_f1_ppm"] == pytest.approx(1.50)
    assert pm_list[1]["pred_f2_ppm"] == pytest.approx(1.50)
    assert pm_list[1]["pred_f1_ppm"] == pytest.approx(7.20)
    assert pm_list[1]["normalized_distance"] == pytest.approx(0.0)

    cosy_same_side = score_measured_2d_planes(
        cosy_pred,
        [
            {
                "plane_id": "p_same",
                "experiment": "COSY",
                "f2_nucleus": "1H",
                "f1_nucleus": "1H",
                "status": "acquired",
                "cross_peaks": [{"f2_ppm": 7.20 + 0.005 * i, "f1_ppm": 1.50} for i in range(5)],
            }
        ],
    )
    assert cosy_same_side["planes"][0]["n_matched_obs"] == 1
    assert cosy_same_side["planes"][0]["obs_recall"] == pytest.approx(0.2)

    # 4. Global bipartite assignment matches overlapping neighborhoods that greedy matching misses
    overlap_pred = {
        "hsqc": [
            {"f2_1h_ppm": 2.1, "f1_13c_ppm": 45.0},
            {"f2_1h_ppm": 1.7, "f1_13c_ppm": 45.0},
        ]
    }
    overlap_scored = score_measured_2d_planes(
        overlap_pred,
        [
            {
                "plane_id": "p_overlap",
                "experiment": "HSQC",
                "sign_convention": "unsigned",
                "status": "acquired",
                "cross_peaks": [
                    {"f2_ppm": 2.0, "f1_ppm": 45.0},
                    {"f2_ppm": 2.3, "f1_ppm": 45.0},
                ],
            }
        ],
    )
    assert overlap_scored["planes"][0]["n_matched_obs"] == 2
    assert overlap_scored["planes"][0]["obs_recall"] == pytest.approx(1.0)
    assert overlap_scored["planes"][0]["pred_coverage"] == pytest.approx(1.0)
    # Continuous 2D coordinate precision term rewards exact alignment over wide-tolerance hits
    assert 12.0 < overlap_scored["score_delta"] < 18.0

    # Duplicate plane_id rejected directly in score_measured_2d_planes
    with pytest.raises(ValueError, match="Duplicate 2D plane_id"):
        score_measured_2d_planes(
            hsqc_pred,
            [
                {
                    "plane_id": "p_same_id",
                    "experiment": "HSQC",
                    "status": "acquired",
                    "cross_peaks": [{"f2_ppm": 2.45, "f1_ppm": 45.0}],
                },
                {
                    "plane_id": "p_same_id",
                    "experiment": "HSQC",
                    "status": "acquired",
                    "cross_peaks": [{"f2_ppm": 2.45, "f1_ppm": 45.0}],
                },
            ],
        )

    # Direct library call also rejects unsupported nucleus combinations
    with pytest.raises(ValueError, match="require f2_nucleus='1H' and f1_nucleus='13C'"):
        score_measured_2d_planes(
            hsqc_pred,
            [
                {
                    "plane_id": "p_15n",
                    "experiment": "HSQC",
                    "f2_nucleus": "1H",
                    "f1_nucleus": "15N",
                    "status": "acquired",
                    "cross_peaks": [{"f2_ppm": 8.1, "f1_ppm": 120.0}],
                }
            ],
        )


def test_2d_axis_validation_and_multimodal_solvent_mismatch(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_REGISTRY_DB", str(tmp_path / "registry.db"))
    connect().close()

    # Unsupported 2D axis combinations rejected at registration time
    for bad_kwargs in (
        {"experiment": "HSQC", "f2_nucleus": "1H", "f1_nucleus": "15N"},
        {"experiment": "HSQC", "f2_nucleus": "1H", "f1_nucleus": "1H"},
        {"experiment": "HMBC", "f2_nucleus": "13C", "f1_nucleus": "1H"},
        {"experiment": "COSY", "f2_nucleus": "1H", "f1_nucleus": "13C"},
        {"experiment": "NOESY", "f2_nucleus": "1H", "f1_nucleus": "13C"},
    ):
        with pytest.raises(ValidationError):
            nmr_sessions.NMRRegister2DPlaneRequest(
                title="bad axes",
                specimen_id="SPEC-AX-1",
                solvent="CDCl3",
                **bad_kwargs,
            )

    # Register valid HSQC in DMSO-d6 and attempt to verify in CDCl3 -> rejected
    p_dmso = nmr_sessions.register_2d_nmr_plane(
        "alice",
        nmr_sessions.NMRRegister2DPlaneRequest(
            title="HSQC DMSO",
            specimen_id="SPEC-SOLV-1",
            experiment="HSQC",
            f2_nucleus="1H",
            f1_nucleus="13C",
            solvent="DMSO-d6",
            cross_peaks=[nmr_sessions.NMR2DCrossPeakInput(f2_ppm=2.45, f1_ppm=45.0)],
        ),
    )
    # Duplicate plane_2d_ids rejected at request validation time
    with pytest.raises(ValidationError, match="duplicate plane IDs"):
        nmr_sessions.NMRVerifyMultimodalRequest(
            specimen_id="SPEC-SOLV-1",
            solvent="DMSO-d6",
            plane_2d_ids=[p_dmso["plane_id"], p_dmso["plane_id"]],
            candidates=[
                nmr_sessions.NMRCandidateInput(
                    label="ibuprofen", structure="CC(C)Cc1ccc(C(C)C(=O)O)cc1"
                )
            ],
        )

    with pytest.raises(ValueError, match="Solvent mismatch"):
        nmr_sessions.verify_and_record_nmr_multimodal(
            "alice",
            nmr_sessions.NMRVerifyMultimodalRequest(
                specimen_id="SPEC-SOLV-1",
                solvent="CDCl3",
                plane_2d_ids=[p_dmso["plane_id"]],
                candidates=[
                    nmr_sessions.NMRCandidateInput(
                        label="ibuprofen", structure="CC(C)Cc1ccc(C(C)C(=O)O)cc1"
                    )
                ],
            ),
        )

    # Register valid 1H 1D spectrum in DMSO-d6 and attempt multimodal verify in CDCl3 -> rejected
    sp_dmso = nmr_sessions.register_1d_nmr_spectrum(
        "alice",
        nmr_sessions.NMRRegister1DSpectrumRequest(
            title="1H DMSO",
            specimen_id="SPEC-SOLV-1",
            nucleus="1H",
            solvent="DMSO-d6",
            frequency_mhz=600.0,
            ppm=[8.0, 7.5, 7.2, 7.0, 6.5, 5.0, 3.0, 2.0, 1.0, 0.5],
            intensity=[0.0, 0.1, 1.0, 0.1, 0.0, 0.0, 0.0, 0.2, 0.8, 0.0],
        ),
    )
    with pytest.raises(ValueError, match="Solvent mismatch"):
        nmr_sessions.verify_and_record_nmr_multimodal(
            "alice",
            nmr_sessions.NMRVerifyMultimodalRequest(
                specimen_id="SPEC-SOLV-1",
                solvent="CDCl3",
                spectrum_1h_id=sp_dmso["spectrum_id"],
                candidates=[
                    nmr_sessions.NMRCandidateInput(
                        label="ibuprofen", structure="CC(C)Cc1ccc(C(C)C(=O)O)cc1"
                    )
                ],
            ),
        )


@pytest.mark.nmr_backend
def test_hrms_supports_selenium_and_explicit_isotope_labels():
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    # 1. Selenium-containing candidate (permitted by constitutional gate G09) must score cleanly
    res_se = verify_multimodal_candidate_pool(
        solvent_name="CDCl3",
        experimental_1h_peaks=[{"shift_ppm": 2.0, "multiplicity": "s", "integral_h": 6.0}],
        experimental_13c_peaks=[5.0],
        ms_evidence={
            "status": "acquired",
            "observed_mz": 110.97075,
            "adduct": "[M+H]+",
            "mass_tolerance_ppm": 10.0,
        },
        candidates=[
            {"label": "dimethyl_selenide", "structure": "C[Se]C"},
            {"label": "dimethyl_sulfide", "structure": "CSC"},
        ],
    )
    by_label = {r["label"]: r for r in res_se["leaderboard"]}
    assert by_label["dimethyl_selenide"]["evidence_ms"]["mass_match"] is True
    assert by_label["dimethyl_selenide"]["evidence_ms"]["score_delta"] > 0.0
    assert by_label["dimethyl_sulfide"]["evidence_ms"]["mass_match"] is False

    # 2. Explicitly isotope-labeled candidate ([13CH3]CO) preserves its +1.00335 Da mass
    res_iso = verify_multimodal_candidate_pool(
        solvent_name="CDCl3",
        experimental_1h_peaks=[
            {"shift_ppm": 3.70, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 1.24, "multiplicity": "t", "integral_h": 3.0},
        ],
        experimental_13c_peaks=[58.3, 18.4],
        ms_evidence={
            "status": "acquired",
            "observed_mz": 48.0525,
            "adduct": "[M+H]+",
            "mass_tolerance_ppm": 10.0,
            "observed_m_plus_1_ratio": 0.02,
        },
        candidates=[
            {"label": "labeled_ethanol", "structure": "[13CH3]CO"},
            {"label": "unlabeled_ethanol", "structure": "CCO"},
        ],
    )
    iso_by_label = {r["label"]: r for r in res_iso["leaderboard"]}
    assert iso_by_label["labeled_ethanol"]["evidence_ms"]["mass_match"] is True
    assert iso_by_label["labeled_ethanol"]["evidence_ms"]["isotope_checks"]["skipped"] is True
    assert iso_by_label["unlabeled_ethanol"]["evidence_ms"]["mass_match"] is False
    assert res_iso["leaderboard"][0]["label"] == "labeled_ethanol"

    # 3. Pre-charged candidate (C[NH3+], q=+1) with [M]+ does NOT double-subtract electron mass
    res_cation = verify_multimodal_candidate_pool(
        solvent_name="D2O",
        experimental_1h_peaks=[{"shift_ppm": 2.60, "multiplicity": "s", "integral_h": 3.0}],
        experimental_13c_peaks=[26.0],
        ms_evidence={
            "status": "acquired",
            "observed_mz": 32.04948,
            "adduct": "[M]+",
            "mass_tolerance_ppm": 10.0,
        },
        candidates=[{"label": "methylammonium", "structure": "C[NH3+]"}],
    )
    ms_cat = res_cation["leaderboard"][0]["evidence_ms"]
    assert ms_cat["mass_match"] is True
    assert abs(ms_cat["mass_error_ppm"]) < 1.0
    assert ms_cat["score_delta"] > 0.0

    # Incompatible formal charge + adduct ([M+H]+ on already +1 ion) stays safely unapplied
    res_incompat = verify_multimodal_candidate_pool(
        solvent_name="D2O",
        experimental_1h_peaks=[{"shift_ppm": 2.60, "multiplicity": "s", "integral_h": 3.0}],
        experimental_13c_peaks=[26.0],
        ms_evidence={
            "status": "acquired",
            "observed_mz": 32.04948,
            "adduct": "[M+H]+",
            "mass_tolerance_ppm": 10.0,
        },
        candidates=[{"label": "methylammonium", "structure": "C[NH3+]"}],
    )
    ms_inc = res_incompat["leaderboard"][0]["evidence_ms"]
    assert ms_inc["status"] == "incompatible_charge_adduct"
    assert ms_inc["applied"] is False
    assert ms_inc["score_delta"] == 0.0


@pytest.mark.nmr_backend
def test_1h_only_cap_preserves_multimodal_discrimination_and_group_integral_reconciliation():
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    from measure_methods.nmr.scoring import align_1h_hungarian

    # 1. Group-level integral reconciliation: a 2H group split across two 1H observations
    #    has 0.0 mean_integral_rel_error (no false 100% penalty).
    aligned = align_1h_hungarian(
        observed_1h=[
            {"shift_ppm": 2.48, "multiplicity": "dd", "integral_h": 1.0},
            {"shift_ppm": 2.42, "multiplicity": "dd", "integral_h": 1.0},
        ],
        predicted_1h=[
            {
                "group_id": "H_CH2",
                "shift_ppm": 2.45,
                "multiplicity": "d",
                "n_protons": 2,
                "exchanged_in_solvent": False,
            }
        ],
    )
    assert aligned["n_matched"] == 2
    assert aligned["mean_integral_rel_error"] == pytest.approx(0.0, abs=1e-6)

    # 2. Without 13C peaks (85-pt cap), positive 2D/IR support MUST still discriminate
    #    candidates whose 1H-only scores would otherwise both hit the 85-pt ceiling.
    res_1h_2d = verify_multimodal_candidate_pool(
        formula="C4H8O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=[
            {"shift_ppm": 4.12, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 2.05, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 1.26, "multiplicity": "t", "integral_h": 3.0},
        ],
        experimental_13c_peaks=[],
        measured_2d_planes=[
            {
                "plane_id": "etac-1h-only-hsqc",
                "experiment": "HSQC",
                "sign_convention": "edited_ch_pos_ch2_neg",
                "status": "acquired",
                "cross_peaks": [
                    {"f2_ppm": 4.12, "f1_ppm": 60.4, "sign": -1},
                    {"f2_ppm": 2.05, "f1_ppm": 21.0, "sign": +1},
                    {"f2_ppm": 1.26, "f1_ppm": 14.2, "sign": +1},
                ],
            }
        ],
        candidates=[
            {"label": "ethyl_acetate", "structure": "CCOC(=O)C"},
            {"label": "methyl_propionate", "structure": "CCC(=O)OC"},
        ],
    )
    scores = [row["score"] for row in res_1h_2d["leaderboard"]]
    assert res_1h_2d["leaderboard"][0]["label"] == "ethyl_acetate"
    assert scores[0] <= 85.0
    assert scores[0] > scores[1]

    # 3. Co-eluting MS impurity >= 15% base peak forces abstain=True consistently
    res_imp = verify_multimodal_candidate_pool(
        formula="C4H8O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=[
            {"shift_ppm": 4.12, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 2.05, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 1.26, "multiplicity": "t", "integral_h": 3.0},
        ],
        experimental_13c_peaks=[171.1, 60.4, 21.0, 14.2],
        ms_evidence={
            "status": "acquired",
            "observed_mz": 89.0597,
            "adduct": "[M+H]+",
            "coeluting_ions": [{"mz": 115.075, "rel_intensity": 0.25, "label": "imp"}],
        },
        candidates=[{"label": "ethyl_acetate", "structure": "CCOC(=O)C"}],
    )
    assert res_imp["abstain"] is True
    assert any("co-eluting impurity" in msg for msg in res_imp["abstention_reasons"])


@pytest.mark.nmr_backend
def test_edited_hsqc_omitted_signs_and_multimodal_nmr_impurity_abstain():
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    # 1. Four perfectly matched CH2 cross-peaks with sign=None on an edited-HSQC plane
    #    must NOT incur multiplicity-count penalties -> exact +18 coordinate-only score.
    ch2_preds = {
        "hsqc": [
            {"f2_1h_ppm": 1.5, "f1_13c_ppm": 25.0, "phase": -1},
            {"f2_1h_ppm": 2.0, "f1_13c_ppm": 30.0, "phase": -1},
            {"f2_1h_ppm": 2.5, "f1_13c_ppm": 35.0, "phase": -1},
            {"f2_1h_ppm": 3.0, "f1_13c_ppm": 40.0, "phase": -1},
        ]
    }
    scored_omitted = score_measured_2d_planes(
        ch2_preds,
        [
            {
                "plane_id": "p_omitted_signs",
                "experiment": "HSQC",
                "sign_convention": "edited_ch_pos_ch2_neg",
                "status": "acquired",
                "cross_peaks": [
                    {"f2_ppm": 1.5, "f1_ppm": 25.0, "sign": None},
                    {"f2_ppm": 2.0, "f1_ppm": 30.0, "sign": None},
                    {"f2_ppm": 2.5, "f1_ppm": 35.0, "sign": None},
                    {"f2_ppm": 3.0, "f1_ppm": 40.0, "sign": None},
                ],
            }
        ],
    )
    assert scored_omitted["score_delta"] == pytest.approx(18.0)

    # 2. Multimodal path preserves the 1D NMR unmatched-resonance mixture abstention check
    #    even when orthogonal HRMS confirms the candidate formula.
    from measure_methods.nmr.forward import simulate_nmr_1d_2d
    from measure_methods.nmr.solvents import resolve_solvent

    solv, _ = resolve_solvent("CDCl3")
    smi = "CC(C)Cc1ccc(C(C)C(=O)O)cc1"
    sim = simulate_nmr_1d_2d(smi, solvent=solv, include_2d=False)
    h1_obs = [
        {
            "shift_ppm": float(g["shift_ppm"]) + 0.002 * k,
            "multiplicity": g["multiplicity"],
            "integral_h": 1.0,
        }
        for g in sim["predicted_1h"]
        for k in range(g["n_protons"])
    ] + [{"shift_ppm": 5.30, "multiplicity": "s", "integral_h": 1.0}]
    c13_obs = [float(g["shift_ppm"]) for g in sim["predicted_13c"]]

    res_mix = verify_multimodal_candidate_pool(
        formula="C13H18O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=h1_obs,
        experimental_13c_peaks=c13_obs,
        ms_evidence={
            "status": "acquired",
            "observed_mz": 205.1234,
            "adduct": "[M-H]-",
        },
        candidates=[
            {"label": "ibuprofen", "structure": smi},
            {"label": "isomer", "structure": "CCOC(=O)Cc1ccc(C(C)C)cc1"},
        ],
    )
    assert res_mix["mixture_or_impurity_warning"] is True
    assert res_mix["abstain"] is True
    assert any("1D NMR resonance" in msg for msg in res_mix["abstention_reasons"])

    # When the extra peak lies inside an excluded solvent interval, it must NOT trigger mixture abstain
    res_excl = verify_multimodal_candidate_pool(
        formula="C13H18O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=h1_obs,
        experimental_13c_peaks=c13_obs,
        excluded_1h_intervals=[{"lo_ppm": 5.20, "hi_ppm": 5.40, "label": "DCM"}],
        ms_evidence={
            "status": "acquired",
            "observed_mz": 205.1234,
            "adduct": "[M-H]-",
        },
        candidates=[
            {"label": "ibuprofen", "structure": smi},
            {"label": "isomer", "structure": "CCOC(=O)Cc1ccc(C(C)C)cc1"},
        ],
    )
    assert res_excl["mixture_or_impurity_warning"] is False
    assert res_excl["abstain"] is False


@pytest.mark.nmr_backend
def test_multimodal_enforces_require_complete_stereo_on_1d_and_2d_only():
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    from measure_methods.nmr.forward import simulate_nmr_1d_2d
    from measure_methods.nmr.solvents import resolve_solvent

    solv, _ = resolve_solvent("CDCl3")
    incomplete_smi = "CC(C)Cc1ccc(C(C)C(=O)O)cc1"  # Ibuprofen with unspecified stereocenter
    complete_smi = "CC(C)Cc1ccc([C@@H](C)C(=O)O)cc1"  # (S)-Ibuprofen with explicit stereo
    sim = simulate_nmr_1d_2d(complete_smi, solvent=solv, include_2d=True)
    h1_obs = [
        {
            "shift_ppm": float(g["shift_ppm"]),
            "multiplicity": g["multiplicity"],
            "integral_h": float(g["n_protons"]),
        }
        for g in sim["predicted_1h"]
        if not g.get("is_labile")
    ]
    c13_obs = [float(g["shift_ppm"]) for g in sim["predicted_13c"]]
    hsqc_peaks = [
        {
            "f2_ppm": float(p["f2_1h_ppm"]),
            "f1_ppm": float(p["f1_13c_ppm"]),
            "sign": int(p.get("phase", 1)),
        }
        for p in (sim["correlations_2d"] or {}).get("hsqc", [])
    ]
    plane = {
        "plane_id": "p_hsqc",
        "experiment": "HSQC",
        "sign_convention": "edited_ch_pos_ch2_neg",
        "status": "acquired",
        "cross_peaks": hsqc_peaks,
    }
    ms_ev = {"status": "acquired", "observed_mz": 205.1234, "adduct": "[M-H]-"}

    # 1. Pool containing ONLY stereochemically incomplete candidates with require_complete_stereo=True
    #    must zero scores and abstain in BOTH 1D+2D+MS and 2D-only modes.
    for h1_in, c13_in in ((h1_obs, c13_obs), ([], [])):
        res_inc = verify_multimodal_candidate_pool(
            formula="C13H18O2",
            solvent_name="CDCl3",
            experimental_1h_peaks=h1_in,
            experimental_13c_peaks=c13_in,
            measured_2d_planes=[plane],
            ms_evidence=ms_ev,
            require_complete_stereo=True,
            candidates=[{"label": "incomplete_ibu", "structure": incomplete_smi}],
        )
        assert res_inc["abstain"] is True
        assert res_inc["confidence_tier"] == "underdetermined"
        assert res_inc["leaderboard"][0]["passed_stereochemical"] is False
        assert res_inc["leaderboard"][0]["score_1d"] == 0.0
        assert res_inc["leaderboard"][0]["score"] == 0.0
        assert any("stereochemical" in r.lower() for r in res_inc["abstention_reasons"])

    # 2. When a complete stereoisomer is present alongside an incomplete one, the incomplete
    #    candidate stays zeroed while the complete stereoisomer wins.
    res_mixed = verify_multimodal_candidate_pool(
        formula="C13H18O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=h1_obs,
        experimental_13c_peaks=c13_obs,
        measured_2d_planes=[plane],
        ms_evidence=ms_ev,
        require_complete_stereo=True,
        candidates=[
            {"label": "incomplete_ibu", "structure": incomplete_smi},
            {"label": "complete_s_ibu", "structure": complete_smi},
        ],
    )
    by_label = {r["label"]: r for r in res_mixed["leaderboard"]}
    assert res_mixed["leaderboard"][0]["label"] == "complete_s_ibu"
    assert by_label["incomplete_ibu"]["score"] == 0.0
    assert by_label["complete_s_ibu"]["score"] > 70.0
    assert res_mixed["abstain"] is False


@pytest.mark.nmr_backend
def test_vibrational_scorer_requires_explicit_absence_for_omitted_bands():
    Chem = pytest.importorskip("rdkit.Chem")
    from measure_methods.nmr.multimodal import score_vibrational_constraints

    mol = Chem.MolFromSmiles("CC(=O)Oc1ccccc1C(=O)O")  # Aspirin (has carbonyl + ester + OH)

    # Empty acquired band list with no confirmed_absent_groups must stay neutral (0.0),
    # never applying an -18 pt missing-carbonyl penalty.
    res_empty = score_vibrational_constraints(
        mol,
        {"status": "acquired", "modality": "ftir", "bands": [], "confirmed_absent_groups": []},
    )
    assert res_empty["score_delta"] == 0.0
    assert res_empty["consistent"] is True

    # Selected diagnostic band (e.g., OH only) without confirmed_absent_groups must NOT
    # penalize omitted carbonyl bands.
    res_partial = score_vibrational_constraints(
        mol,
        {
            "status": "acquired",
            "modality": "ftir",
            "bands": [{"wavenumber_cm1": 3180.0, "intensity": "broad"}],
            "confirmed_absent_groups": [],
        },
    )
    assert res_partial["score_delta"] > 0.0
    assert res_partial["consistent"] is True

    # Explicit confirmed_absent_groups=['carbonyl_co'] DOES trigger contradiction (-18 pts)
    res_explicit = score_vibrational_constraints(
        mol,
        {
            "status": "acquired",
            "modality": "ftir",
            "bands": [],
            "confirmed_absent_groups": ["carbonyl_co"],
        },
    )
    assert res_explicit["score_delta"] <= -18.0
    assert res_explicit["consistent"] is False

    # Validated complete_band_list=True ALSO enforces strong expected carbonyl bands
    res_complete = score_vibrational_constraints(
        mol,
        {
            "status": "acquired",
            "modality": "ftir",
            "bands": [],
            "complete_band_list": True,
        },
    )
    assert res_complete["score_delta"] <= -18.0
    assert res_complete["consistent"] is False

    # Partial scan window (1700-1800 cm^-1 overlaps carbonyl_co 1640-1830 cm^-1):
    # 1. Observed band at 1720 cm^-1 inside the overlap gives +3 support to carbonyl candidate
    #    and -16 contradiction to carbonyl-free candidate (ethanol).
    partial_ir_with_band = {
        "status": "acquired",
        "modality": "ftir",
        "range_min_cm1": 1700.0,
        "range_max_cm1": 1800.0,
        "bands": [{"wavenumber_cm1": 1720.0, "intensity": "strong"}],
    }
    res_partial_pos = score_vibrational_constraints(mol, partial_ir_with_band)
    assert res_partial_pos["score_delta"] == pytest.approx(3.0)
    assert res_partial_pos["consistent"] is True

    mol_no_co = Chem.MolFromSmiles("CCO")
    res_partial_neg = score_vibrational_constraints(mol_no_co, partial_ir_with_band)
    assert res_partial_neg["score_delta"] == pytest.approx(-16.0)
    assert res_partial_neg["consistent"] is False

    # 2. Even with complete_band_list=True, an empty partial scan (1700-1800 cm^-1) must NOT
    #    infer absence of carbonyl_co because 1640-1700 cm^-1 (e.g. amide C=O) was not scanned.
    res_partial_empty = score_vibrational_constraints(
        mol,
        {
            "status": "acquired",
            "modality": "ftir",
            "range_min_cm1": 1700.0,
            "range_max_cm1": 1800.0,
            "bands": [],
            "complete_band_list": True,
        },
    )
    assert res_partial_empty["score_delta"] == pytest.approx(0.0)
    assert res_partial_empty["consistent"] is True


@pytest.mark.nmr_backend
def test_selenium_isotope_ratio_and_skipped_charge_coeluting_impurity_warning():
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    from measure_methods.nmr.multimodal import expected_isotope_ratios, score_hrms_constraints

    # 1. Natural selenium contributes ~0.1760 M+2/M (82Se / 80Se) so C2H6Se with
    #    exact mass match and observed_m_plus_2_ratio=0.176 scores consistent=True (+5 pts).
    ratios = expected_isotope_ratios({"C": 2, "H": 6, "Se": 1})
    assert ratios["m_plus_2_ratio"] == pytest.approx(0.1760, abs=0.002)
    hrms_se = score_hrms_constraints(
        {"C": 2, "H": 6, "Se": 1},
        {
            "status": "acquired",
            "observed_mz": 110.97074,
            "adduct": "[M+H]+",
            "mass_tolerance_ppm": 10.0,
            "observed_m_plus_2_ratio": 0.176,
        },
    )
    assert hrms_se["consistent"] is True
    assert hrms_se["score_delta"] > 0.0

    # 2. Co-eluting MS impurity >= 15% base peak MUST remain preserved and force
    #    abstain=True even when the leading candidate has an incompatible charge/adduct.
    res_charged_imp = verify_multimodal_candidate_pool(
        formula="[CH6N]+",
        solvent_name="D2O",
        experimental_1h_peaks=[{"shift_ppm": 2.60, "multiplicity": "s", "integral_h": 3.0}],
        experimental_13c_peaks=[26.0],
        ms_evidence={
            "status": "acquired",
            "observed_mz": 32.04948,
            "adduct": "[M+H]+",
            "coeluting_ions": [{"mz": 95.0, "rel_intensity": 0.32, "label": "coeluting"}],
        },
        candidates=[{"label": "methylammonium", "structure": "C[NH3+]"}],
    )
    ms_row = res_charged_imp["leaderboard"][0]["evidence_ms"]
    assert ms_row["status"] == "incompatible_charge_adduct"
    assert ms_row["coeluting_impurity_warning"] is True
    assert res_charged_imp["abstain"] is True
    assert any("co-eluting impurity" in msg for msg in res_charged_imp["abstention_reasons"])


@pytest.mark.nmr_backend
def test_smooth_2d_hsqc_kernel_has_no_step_cliff_and_reconciles_diastereotopic_ch2():
    pytest.importorskip("scipy")
    # 1. Continuity across the former d_norm = 1.45 binary cliff:
    #    A 0.03 shift in normalized distance (1.43 vs 1.46) must produce a smooth small delta
    #    (< 2.0 pts on a 1-peak plane, vs the former 50+ pt binary discontinuity), while d=0
    #    gives full credit and d>=2.0 gives zero match weight.
    pred_2d = {
        "hsqc": [
            {
                "f2_1h_ppm": 2.00,
                "f1_13c_ppm": 45.0,
                "phase": -1,
                "dept_type": "CH2",
                "c_group": "C1",
                "h_group": "H1",
            }
        ],
        "cosy": [],
        "hmbc": [],
    }

    def _eval_hsqc_at_df2(df2: float) -> float:
        plane = {
            "plane_id": "p1",
            "experiment": "HSQC",
            "sign_convention": "edited_ch_pos_ch2_neg",
            "status": "acquired",
            "cross_peaks": [{"f2_ppm": 2.00 + df2, "f1_ppm": 45.0, "sign": -1}],
        }
        return float(score_measured_2d_planes(pred_2d, [plane])["score_delta"])

    s_exact = _eval_hsqc_at_df2(0.0)
    s_143 = _eval_hsqc_at_df2(0.45 * 1.43)
    s_146 = _eval_hsqc_at_df2(0.45 * 1.46)
    s_far = _eval_hsqc_at_df2(0.45 * 2.20)
    assert s_exact > s_143 > s_146 > s_far
    assert (s_143 - s_146) < 2.0

    # 2. Diastereotopic CH2 (1 carbon C1 producing 2 HSQC cross-peaks for H1a and H1b):
    #    observing either 1 merged CH2 peak or 2 resolved diastereotopic peaks must both be
    #    treated as consistent without a false CH2 count penalty.
    pred_diast_ch2 = {
        "hsqc": [
            {
                "f2_1h_ppm": 1.60,
                "f1_13c_ppm": 45.0,
                "phase": -1,
                "dept_type": "CH2",
                "c_group": "C1",
                "h_group": "H1a",
            },
            {
                "f2_1h_ppm": 1.95,
                "f1_13c_ppm": 45.0,
                "phase": -1,
                "dept_type": "CH2",
                "c_group": "C1",
                "h_group": "H1b",
            },
        ],
        "cosy": [],
        "hmbc": [],
    }
    res_one = score_measured_2d_planes(
        pred_diast_ch2,
        [
            {
                "plane_id": "p_one",
                "experiment": "HSQC",
                "sign_convention": "edited_ch_pos_ch2_neg",
                "status": "acquired",
                "cross_peaks": [{"f2_ppm": 1.62, "f1_ppm": 45.0, "sign": -1}],
            }
        ],
    )
    res_two = score_measured_2d_planes(
        pred_diast_ch2,
        [
            {
                "plane_id": "p_two",
                "experiment": "HSQC",
                "sign_convention": "edited_ch_pos_ch2_neg",
                "status": "acquired",
                "cross_peaks": [
                    {"f2_ppm": 1.60, "f1_ppm": 45.0, "sign": -1},
                    {"f2_ppm": 1.95, "f1_ppm": 45.0, "sign": -1},
                ],
            }
        ],
    )
    assert res_one["score_delta"] > 0.0
    assert res_two["score_delta"] > res_one["score_delta"]
