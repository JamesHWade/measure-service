"""RDKit/SciPy verification matrix (V-04..V-18) and live sidecar integration tests."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.nmr_backend


def _has_nmr_deps() -> bool:
    try:
        __import__("rdkit")
        __import__("numpy")
        __import__("scipy")
        return True
    except ImportError:
        return False


if not _has_nmr_deps():
    pytest.skip(
        "optional measure_methods.nmr dependencies (rdkit, numpy, scipy) are not installed",
        allow_module_level=True,
    )

from measure_methods.nmr.forward import (  # noqa: E402
    _check_sota_5fold_available,
    generate_boltzmann_conformers,
    simulate_nmr_1d_2d,
)
from measure_methods.nmr.gates import (  # noqa: E402
    detect_intramolecular_chelate_hydrogens,
    evaluate_25_gates,
    parse_structure_input,
    perceive_topicity,
    standardize_structure,
)
from measure_methods.nmr.scoring import (  # noqa: E402
    UNMATCHED_1H_PENALTY_PPM,
    UNMATCHED_13C_PENALTY_PPM,
    align_1h_hungarian,
    align_13c_hungarian,
    compare_isomers_mcs_parity,
    predict_2d_discriminators,
    verify_candidate_pool,
)
from measure_methods.nmr.solvents import resolve_solvent  # noqa: E402
from measure_methods.nmr.stoichiometry import summarize_stoichiometry  # noqa: E402
from measure_service import nmr_backend, nmr_sessions  # noqa: E402


def test_v04_guarded_explicit_h_topicity():
    cdcl3, _ = resolve_solvent("CDCl3")
    cd3od, _ = resolve_solvent("CD3OD")

    # Adamantane: 12 equivalent CH2 protons + 4 equivalent CH protons -> 2 groups
    adam = perceive_topicity(parse_structure_input("C1C2CC3CC1CC(C2)C3"), solvent=cdcl3)
    assert sorted(g["n_protons"] for g in adam["h_groups"]) == [4, 12]

    # Parent norbornane: C-7 bridge CH2 is a 2H homotopic pair (not split)
    norb = perceive_topicity(parse_structure_input("C1CC2CCC1C2"), solvent=cdcl3)
    assert any(g["n_protons"] == 2 and not g["diastereotopic"] for g in norb["h_groups"])

    # D-Camphor: diastereotopic CH2 protons split into distinct 1H groups
    camphor = perceive_topicity(
        parse_structure_input("CC1(C)[C@@H]2CC[C@@]1(C)C(=O)C2"), solvent=cdcl3
    )
    assert any(g["diastereotopic"] for g in camphor["h_groups"])

    # Salicylaldehyde: chelated phenolic OH detected and preserved in CDCl3
    sal = perceive_topicity(parse_structure_input("O=Cc1ccccc1O"), solvent=cdcl3)
    assert sal["n_chelated_h"] == 1
    assert sal["n_exchanged_h"] == 0

    # Ethanol in CD3OD: non-chelated OH exchanged
    etoh = perceive_topicity(parse_structure_input("CCO"), solvent=cd3od)
    assert etoh["n_labile_h"] == 1
    assert etoh["n_exchanged_h"] == 1


def test_v05_25_hard_rdkit_gates_bredt_trans_cycloalkene_and_stereo():
    cdcl3, _ = resolve_solvent("CDCl3")

    # Valid Target 1 (verbenone oxime, 3D stereo specified) passes all 25 gates
    t1_st = summarize_stoichiometry("C16H23NO2")
    t1_res = evaluate_25_gates(
        "CC1=C/C(=N/OC(=O)C2CCCC2)[C@H]2C[C@@H]1C2(C)C",
        stoichiometry=t1_st,
        solvent=cdcl3,
        require_complete_stereo=True,
    )
    assert t1_res["passed_all"] is True
    assert t1_res["n_passed"] == 25

    # Unassigned chiral center fails STEREO_GATE_1 when require_complete_stereo=True
    flat_chiral = evaluate_25_gates("CC(O)CC", require_complete_stereo=True)
    failed_ids = {g["gate_id"] for g in flat_chiral["gates"] if not g["passed"]}
    assert "STEREO_GATE_1" in failed_ids

    # Unspecified stereogenic double bond (CC=CC) fails STEREO_GATE_1; specified E-but-2-ene
    # and terminal propene pass STEREO_GATE_1
    flat_alkene = evaluate_25_gates("CC=CC", require_complete_stereo=True)
    assert "STEREO_GATE_1" in {g["gate_id"] for g in flat_alkene["gates"] if not g["passed"]}
    assert evaluate_25_gates("C/C=C/C", require_complete_stereo=True)["passed_all"] is True
    assert evaluate_25_gates("C=CC", require_complete_stereo=True)["passed_all"] is True

    # Aldehydes with implicit H (acetaldehyde CC=O, benzaldehyde) pass RDKIT_GATE_18 >= 195 ppm
    acetald = evaluate_25_gates(
        "CC=O",
        stoichiometry=summarize_stoichiometry("C2H4O"),
        solvent=cdcl3,
        experimental_13c_peaks=[200.5, 31.2],
    )
    assert acetald["passed_constitutional"] is True
    # Formate ester lacks ketone/aldehyde/allene carbonyl and fails RDKIT_GATE_18 >= 195 ppm
    formate = evaluate_25_gates("O=COC", experimental_13c_peaks=[200.5, 51.0])
    assert "RDKIT_GATE_18" in {g["gate_id"] for g in formate["gates"] if not g["passed"]}

    # Bredt bridgehead alkene (bicyclo[2.2.1]hept-1-ene) fails RDKIT_GATE_12 & STEREO_GATE_3
    bredt = evaluate_25_gates("C1=C2CCC(C1)C2")
    bredt_failed = {g["gate_id"] for g in bredt["gates"] if not g["passed"]}
    assert "RDKIT_GATE_12" in bredt_failed
    assert "STEREO_GATE_3" in bredt_failed

    # trans-Cyclohexene fails RDKIT_GATE_13 & STEREO_GATE_2
    trans_cyh = evaluate_25_gates("C1/C=C/CCC1")
    trans_failed = {g["gate_id"] for g in trans_cyh["gates"] if not g["passed"]}
    assert "RDKIT_GATE_13" in trans_failed
    assert "STEREO_GATE_2" in trans_failed

    # Perfluoroalkyl -CF2CF3 passes constitutional gates cleanly
    pf_st = summarize_stoichiometry("C4H5F5O")
    pf = evaluate_25_gates("CCOC(F)(F)C(F)(F)F", stoichiometry=pf_st, solvent=cdcl3)
    assert pf["passed_constitutional"] is True


def test_v06_conformers_90deg_rotor_syn_chelate_and_strained_cages():
    dmso, _ = resolve_solvent("DMSO-d6")
    cdcl3, _ = resolve_solvent("CDCl3")

    # Paracetamol: post-minimization 90 deg reset keeps ortho Ar-H symmetry pooled cleanly
    sim_para = simulate_nmr_1d_2d("CC(=O)Nc1ccc(O)cc1", solvent=dmso, include_2d=False)
    ar_h = [g for g in sim_para["predicted_1h"] if not g["is_labile"] and g["n_protons"] == 2]
    assert len(ar_h) == 2

    # Salicylaldehyde: syn-chelate preserved
    mol_h, _, _ = generate_boltzmann_conformers(
        parse_structure_input("O=Cc1ccccc1O"), n_conformers=2
    )
    chel = detect_intramolecular_chelate_hydrogens(mol_h)
    assert len(chel) == 1

    # Strained cage (quadricyclane) and cyclopentane embed cleanly with embed_path logged
    for smi in ("C1CCCC1", "C1C2C3C1C4C2C34"):
        _, confs, embed_path = generate_boltzmann_conformers(
            parse_structure_input(smi), n_conformers=2
        )
        assert len(confs) >= 1
        assert embed_path


def test_v08_zero_drift_1d_to_2d_correlations_and_solvent_exchange():
    cdcl3, _ = resolve_solvent("CDCl3")
    dmso, _ = resolve_solvent("DMSO-d6")
    cd3od, _ = resolve_solvent("CD3OD")

    # Ethyl acetate in CDCl3: 0.0 ppm 1D-to-2D drift, 0 quaternary carbons in HSQC, 0 1-bond HMBC
    sim = simulate_nmr_1d_2d("CCOC(=O)C", solvent=cdcl3, include_2d=True)
    h_map = {g["group_id"]: g["shift_ppm"] for g in sim["predicted_1h"]}
    c_map = {g["group_id"]: g["shift_ppm"] for g in sim["predicted_13c"]}
    c_dept = {g["group_id"]: g["dept_type"] for g in sim["predicted_13c"]}
    corr = sim["correlations_2d"]
    assert corr is not None

    for pk in corr["hsqc"]:
        assert abs(pk["f2_1h_ppm"] - h_map[pk["h_group"]]) < 1e-6
        assert abs(pk["f1_13c_ppm"] - c_map[pk["c_group"]]) < 1e-6
        assert c_dept[pk["c_group"]] != "C"
        assert pk["phase"] == (-1 if pk["dept_type"] == "CH2" else 1)

    for pk in corr["hmbc"]:
        assert pk["n_bonds"] in {2, 3}
        assert abs(pk["f2_1h_ppm"] - h_map[pk["h_group"]]) < 1e-6
        assert abs(pk["f1_13c_ppm"] - c_map[pk["c_group"]]) < 1e-6

    # Ethanol: DMSO-d6 activates 3J_HCOH COSY cross-peak; CD3OD suppresses exchanged OH
    etoh_dmso = simulate_nmr_1d_2d("CCO", solvent=dmso, include_2d=True)
    etoh_meod = simulate_nmr_1d_2d("CCO", solvent=cd3od, include_2d=True)
    assert len(etoh_dmso["correlations_2d"]["cosy"]) > len(etoh_meod["correlations_2d"]["cosy"])


def test_v10_stoichiometry_bounded_hungarian_alignment_and_penalties():
    # 1-carbon group facing 2 peaks: second peak must remain unmatched with +25.0 ppm penalty
    preds_13c = [
        {
            "group_id": "C1",
            "shift_ppm": 50.0,
            "n_carbons": 1,
            "dept_type": "CH3",
            "atom_indices": [0],
        }
    ]
    aligned = align_13c_hungarian([50.2, 51.0], preds_13c)
    assert aligned["n_matched"] == 1
    assert aligned["n_unmatched_obs"] == 1
    assert any(
        m["unmatched"] and m["abs_error_ppm"] == UNMATCHED_13C_PENALTY_PPM
        for m in aligned["matches"]
    )

    # DEPT mismatch incurs +25.0 ppm
    dept_align = align_13c_hungarian([50.0], preds_13c, observed_dept={50.0: "CH2"})
    assert dept_align["mae_ppm"] >= 25.0

    # 1H unmatched penalty and bare t vs q multiplicity score == 0.0
    preds_1h = [
        {
            "group_id": "H1",
            "shift_ppm": 1.25,
            "n_protons": 1,
            "multiplicity": "t",
            "is_labile": False,
            "exchanged_in_solvent": False,
            "parent_atom_indices": [0],
        }
    ]
    a1h = align_1h_hungarian(
        [{"shift_ppm": 1.25, "multiplicity": "q"}, {"shift_ppm": 4.10, "multiplicity": "s"}],
        preds_1h,
    )
    assert a1h["n_unmatched_obs"] == 1
    matched_m = [m for m in a1h["matches"] if not m["unmatched"]][0]
    unmatched_m = [m for m in a1h["matches"] if m["unmatched"]][0]
    assert matched_m["multiplicity_score"] == 0.0
    assert unmatched_m["abs_error_ppm"] == UNMATCHED_1H_PENALTY_PPM


def test_v11_v12_v14_v17_v18_parity_invariance_enantiomer_and_standardization():
    # V-18: SMILES / InChI / MolBlock standardize to identical inchikey_14
    from rdkit import Chem

    mol = Chem.MolFromSmiles("CCOC(=O)C")
    s1 = standardize_structure("CCOC(=O)C", "smiles")
    s2 = standardize_structure(Chem.MolToInchi(mol), "inchi")
    s3 = standardize_structure(Chem.MolToMolBlock(mol), "molblock")
    assert s1["inchikey_14"] == s2["inchikey_14"] == s3["inchikey_14"] == "XEKOWRVHYACXOJ"

    # V-17: single chiral center in achiral CDCl3 -> ENANTIOMERIC_PAIR disclosure
    en = evaluate_25_gates("C[C@H](O)CC", solvent=resolve_solvent("CDCl3")[0])
    assert en["stereo_regime"] == "ENANTIOMERIC_PAIR"
    assert "0.000 ppm" in (en["stereo_disclosure"] or "")

    # V-11 / V-12: Guardrail #1 (apply_calibration=False) & rdFMCS divergence on C4H8O2 isomers
    h_peaks = [
        {"shift_ppm": 4.12, "multiplicity": "q", "integral_h": 2.0, "j_hz": [7.1]},
        {"shift_ppm": 2.05, "multiplicity": "s", "integral_h": 3.0},
        {"shift_ppm": 1.26, "multiplicity": "t", "integral_h": 3.0, "j_hz": [7.1]},
    ]
    c_peaks = [171.1, 60.4, 21.0, 14.2]
    cmp = compare_isomers_mcs_parity(
        "CCOC(=O)C",
        "CCC(=O)OC",
        formula="C4H8O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=h_peaks,
        experimental_13c_peaks=c_peaks,
    )
    assert cmp["apply_calibration"] is False
    assert cmp["winner"] == "candidate_a"
    assert (
        cmp["candidate_a"]["diagnostic_13c"]["mae_diagnostic_ppm"]
        < cmp["candidate_b"]["diagnostic_13c"]["mae_diagnostic_ppm"]
    )

    # V-14: permutation invariance across shuffled candidate orderings
    cands = [
        {"label": "ethyl_acetate", "structure": "CCOC(=O)C"},
        {"label": "methyl_propionate", "structure": "CCC(=O)OC"},
        {"label": "butyric_acid", "structure": "CCCC(=O)O"},
    ]
    r1 = verify_candidate_pool(
        formula="C4H8O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=h_peaks,
        experimental_13c_peaks=c_peaks,
        candidates=cands,
    )
    r2 = verify_candidate_pool(
        formula="C4H8O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=h_peaks,
        experimental_13c_peaks=c_peaks,
        candidates=list(reversed(cands)),
    )
    assert [x["inchikey_14"] for x in r1["leaderboard"]] == [
        x["inchikey_14"] for x in r2["leaderboard"]
    ]
    for a, b in zip(r1["leaderboard"], r2["leaderboard"]):
        assert abs(a["score"] - b["score"]) < 1e-6

    # Duplicate canonical structures are deduplicated before Student-t confidence so
    # repeated copies never dilute posterior probability
    r_single = verify_candidate_pool(
        formula="C4H8O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=h_peaks,
        experimental_13c_peaks=c_peaks,
        candidates=[{"label": "ea_1", "structure": "CCOC(=O)C"}],
    )
    r_dups = verify_candidate_pool(
        formula="C4H8O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=h_peaks,
        experimental_13c_peaks=c_peaks,
        candidates=[
            {"label": "ea_1", "structure": "CCOC(=O)C"},
            {"label": "ea_2", "structure": "CC(=O)OCC"},
            {"label": "ea_3", "structure": "O=C(C)OCC"},
        ],
    )
    assert r_dups["n_input_candidates"] == 3
    assert r_dups["n_candidates"] == 1
    assert r_dups["leaderboard"][0]["aliases"] == ["ea_1", "ea_2", "ea_3"]
    assert (
        r_dups["leaderboard"][0]["posterior_probability"]
        == r_single["leaderboard"][0]["posterior_probability"]
    )

    # Prospective 2D discriminators separate ethyl acetate vs methyl propionate
    pred_2d = predict_2d_discriminators("CCOC(=O)C", "CCC(=O)OC", solvent_name="CDCl3")
    assert len(pred_2d["discriminators"]["hmbc"]["unique_to_candidate_a"]) >= 1

    # Atom-order-equivalent SMILES must yield zero spurious COSY/NOESY/HSQC/HMBC discriminators
    same_2d = predict_2d_discriminators("CCOC(=O)C", "CC(=O)OCC", solvent_name="CDCl3")
    for kind in ("cosy", "hsqc", "hmbc", "noesy"):
        assert same_2d["discriminators"][kind]["unique_to_candidate_a"] == []
        assert same_2d["discriminators"][kind]["unique_to_candidate_b"] == []
    for kind in ("cosy", "noesy"):
        for pk in same_2d["candidate_a_2d"][kind]:
            assert pk["f2_1h_ppm"] >= pk["f1_1h_ppm"]

    # Direct verify_candidate_pool with empty peak lists must score 0.0 and abstain honestly
    empty_res = verify_candidate_pool(
        formula="C4H8O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=[],
        experimental_13c_peaks=[],
        candidates=[{"label": "ethyl_acetate", "structure": "CCOC(=O)C"}],
    )
    assert empty_res["abstain"] is True
    assert empty_res["confidence_tier"] == "underdetermined"
    assert empty_res["leaderboard"][0]["score"] == 0.0

    # Optimal equivalence-group slot allocation chooses the best group to split (not greedy order)
    from measure_methods.nmr.scoring import align_1h_hungarian, align_13c_hungarian

    opt_13c = align_13c_hungarian(
        [20.0, 21.0, 100.0],
        [
            {"group_id": "C_hi", "shift_ppm": 100.0, "n_carbons": 2, "atom_indices": [0, 1]},
            {"group_id": "C_lo", "shift_ppm": 20.0, "n_carbons": 2, "atom_indices": [2, 3]},
        ],
    )
    assert opt_13c["mae_ppm"] == pytest.approx(1.0 / 3.0, abs=1e-3)
    assert opt_13c["pred_coverage"] == pytest.approx(1.0)

    opt_1h = align_1h_hungarian(
        [
            {"shift_ppm": 2.0, "multiplicity": "s"},
            {"shift_ppm": 2.1, "multiplicity": "s"},
            {"shift_ppm": 7.0, "multiplicity": "s"},
        ],
        [
            {"group_id": "H_hi", "shift_ppm": 7.0, "n_protons": 2, "multiplicity": "s"},
            {"group_id": "H_lo", "shift_ppm": 2.0, "n_protons": 2, "multiplicity": "s"},
        ],
    )
    assert opt_1h["mae_ppm"] == pytest.approx(0.1 / 3.0, abs=1e-3)

    # Supplying only 1 matching 13C peak for a multi-carbon candidate must penalize
    # missing well-separated predicted resonances and abstain rather than high_confidence
    partial_res = verify_candidate_pool(
        formula="C9H8O4",
        solvent_name="CDCl3",
        experimental_1h_peaks=[],
        experimental_13c_peaks=[170.2],
        candidates=[{"label": "aspirin", "structure": "CC(=O)Oc1ccccc1C(=O)O"}],
    )
    assert partial_res["leaderboard"][0]["alignment_13c"]["pred_coverage"] < 0.5
    assert partial_res["leaderboard"][0]["score"] < 70.0
    assert partial_res["confidence_tier"] != "high_confidence"

    # require_complete_stereo=True excludes candidates with unspecified stereocenters
    stereo_req = verify_candidate_pool(
        formula="C13H18O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=[],
        experimental_13c_peaks=[180.8, 140.9, 137.0, 129.4, 127.3, 45.0, 30.2, 22.4, 18.2],
        candidates=[{"label": "rac_ibuprofen", "structure": "CC(C)Cc1ccc(C(C)C(=O)O)cc1"}],
        require_complete_stereo=True,
    )
    assert stereo_req["leaderboard"][0]["passed_stereochemical"] is False
    assert stereo_req["leaderboard"][0]["score"] == 0.0
    assert stereo_req["abstain"] is True
    assert stereo_req["confidence_tier"] == "underdetermined"

    # Per-peak proton-integral mismatch (1H/4H instead of 3H/2H with same total 5H) reduces score
    from measure_methods.nmr.scoring import _candidate_score

    preds_int = [
        {"group_id": "H_ch2", "shift_ppm": 3.70, "n_protons": 2, "multiplicity": "q"},
        {"group_id": "H_ch3", "shift_ppm": 1.24, "n_protons": 3, "multiplicity": "t"},
    ]
    good_int = align_1h_hungarian(
        [
            {"shift_ppm": 3.70, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 1.24, "multiplicity": "t", "integral_h": 3.0},
        ],
        preds_int,
    )
    bad_int = align_1h_hungarian(
        [
            {"shift_ppm": 3.70, "multiplicity": "q", "integral_h": 4.0},
            {"shift_ppm": 1.24, "multiplicity": "t", "integral_h": 1.0},
        ],
        preds_int,
    )
    assert good_int["mean_integral_rel_error"] == pytest.approx(0.0)
    assert bad_int["mean_integral_rel_error"] > 0.5
    g_ok = {"passed_constitutional": True, "passed_stereochemical": True}
    empty_c = {"mae_ppm": None, "max_abs_error_ppm": None, "pred_coverage": 1.0}
    assert _candidate_score(g_ok, bad_int, empty_c, confidence_cap=85.0) < (
        _candidate_score(g_ok, good_int, empty_c, confidence_cap=85.0) - 8.0
    )

    # Overlapping predicted proton groups (two 3H groups at 1.0 and 1.2 ppm) represented
    # by a single 6H multiplet at 1.1 ppm must reconcile to 0.0 integral error (no spurious penalty)
    overlap_int = align_1h_hungarian(
        [{"shift_ppm": 1.1, "multiplicity": "m", "integral_h": 6.0}],
        [
            {"group_id": "H_a", "shift_ppm": 1.0, "n_protons": 3, "multiplicity": "s"},
            {"group_id": "H_b", "shift_ppm": 1.2, "n_protons": 3, "multiplicity": "s"},
        ],
    )
    assert overlap_int["pred_coverage"] == pytest.approx(1.0)
    assert overlap_int["mean_integral_rel_error"] == pytest.approx(0.0)

    # Stereochemical divergences (E/Z alkenes and diastereomers) must populate diagnostic loci
    cmp_ez = compare_isomers_mcs_parity(
        "C/C=C/C(=O)OC",
        "C/C=C\\C(=O)OC",
        formula="C5H8O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=[
            {"shift_ppm": 6.95, "multiplicity": "dq", "integral_h": 1.0},
            {"shift_ppm": 5.84, "multiplicity": "dq", "integral_h": 1.0},
            {"shift_ppm": 3.72, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 1.88, "multiplicity": "dd", "integral_h": 3.0},
        ],
        experimental_13c_peaks=[167.0, 144.8, 122.4, 51.3, 17.9],
    )
    assert len(cmp_ez["candidate_a"]["diagnostic_heavy_atom_indices"]) >= 2
    assert cmp_ez["candidate_a"]["diagnostic_13c"]["n_diagnostic_nuclei"] >= 1
    assert cmp_ez["candidate_a"]["diagnostic_13c"]["mae_diagnostic_ppm"] is not None

    cmp_diast = compare_isomers_mcs_parity(
        "C[C@@H](O)[C@@H](Cl)C",
        "C[C@@H](O)[C@H](Cl)C",
        formula="C4H9ClO",
        solvent_name="CDCl3",
        experimental_1h_peaks=[{"shift_ppm": 3.85, "multiplicity": "m", "integral_h": 2.0}],
        experimental_13c_peaks=[71.5, 62.0, 21.0, 19.5],
    )
    assert len(cmp_diast["candidate_a"]["diagnostic_heavy_atom_indices"]) >= 2
    assert cmp_diast["candidate_a"]["diagnostic_13c"]["n_diagnostic_nuclei"] >= 1

    # Mirror stick spectrum renders unmatched predicted resonances from predicted_groups
    from measure_service.nmr_report import render_nmr_report_html

    eval_rec = {
        "result": partial_res,
        "provenance": {
            "request_sha256": "a" * 64,
            "response_sha256": "b" * 64,
            "sidecar_version": "0.1.0",
        },
    }
    html_unmatched = render_nmr_report_html(eval_rec)
    assert "Pred (unmatched)" in html_unmatched

    # Passing a comparison with DIFFERENT experimental peaks/solvent must NOT replace
    # the primary evaluation's plotted peaks or residuals
    eval_ea = {
        "result": r1,
        "provenance": {
            "request_sha256": "c" * 64,
            "response_sha256": "d" * 64,
            "sidecar_version": "0.1.0",
        },
    }
    cmp_other_peaks = compare_isomers_mcs_parity(
        "CCOC(=O)C",
        "CCC(=O)OC",
        formula="C4H8O2",
        solvent_name="DMSO-d6",
        experimental_1h_peaks=[{"shift_ppm": 9.99, "multiplicity": "s", "integral_h": 1.0}],
        experimental_13c_peaks=[199.9],
    )
    html_preserved = render_nmr_report_html(eval_ea, comparison_record={"result": cmp_other_peaks})
    assert "Exp 171.10 ppm" in html_preserved
    assert "Exp 199.90 ppm" not in html_preserved
    assert "primary evaluation plots above were preserved unchanged" in html_preserved

    # Overlapping proton peaks at identical obs_ppm with mixed None / non-None metadata
    # must sort cleanly without TypeError when rendering a report with a comparison
    overlap_h = [
        {"shift_ppm": 4.12, "multiplicity": "q", "integral_h": 2.0},
        {"shift_ppm": 2.05, "multiplicity": None, "integral_h": None},
        {"shift_ppm": 2.05, "multiplicity": "s", "integral_h": 3.0},
        {"shift_ppm": 1.26, "multiplicity": "t", "integral_h": 3.0},
    ]
    eval_overlap = verify_candidate_pool(
        formula="C4H8O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=overlap_h,
        experimental_13c_peaks=[171.1, 60.4, 21.0, 14.2],
        candidates=[{"label": "ea", "structure": "CCOC(=O)C"}],
    )
    cmp_overlap = compare_isomers_mcs_parity(
        "CCOC(=O)C",
        "CCC(=O)OC",
        formula="C4H8O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=overlap_h,
        experimental_13c_peaks=[171.1, 60.4, 21.0, 14.2],
    )
    html_overlap = render_nmr_report_html(
        {
            "result": eval_overlap,
            "provenance": {
                "request_sha256": "e" * 64,
                "response_sha256": "f" * 64,
                "sidecar_version": "0.1.0",
            },
        },
        comparison_record={"result": cmp_overlap},
    )
    assert "Pairwise rdFMCS Localized Divergence Audit" in html_overlap
    assert "primary evaluation plots above were preserved unchanged" not in html_overlap

    # Gate 17 distinguishes partial proton integrals (enforce upper bound only) from
    # complete integral lists (enforce both lower and upper bounds)
    solv_cdcl3 = resolve_solvent("CDCl3")[0]
    g_partial_ok = evaluate_25_gates(
        "CCOC(=O)C",
        solvent=solv_cdcl3,
        experimental_1h_peaks=[
            {"shift_ppm": 4.12, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 2.05, "multiplicity": "s"},
            {"shift_ppm": 1.26, "multiplicity": "t"},
        ],
    )
    assert g_partial_ok["passed_constitutional"] is True

    g_partial_over = evaluate_25_gates(
        "CCOC(=O)C",
        solvent=solv_cdcl3,
        experimental_1h_peaks=[
            {"shift_ppm": 4.12, "multiplicity": "q", "integral_h": 12.0},
            {"shift_ppm": 2.05, "multiplicity": "s"},
        ],
    )
    assert g_partial_over["passed_constitutional"] is False

    g_complete_under = evaluate_25_gates(
        "CCOC(=O)C",
        solvent=solv_cdcl3,
        experimental_1h_peaks=[
            {"shift_ppm": 4.12, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 2.05, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 1.26, "multiplicity": "t", "integral_h": 1.0},
        ],
    )
    assert g_complete_under["passed_constitutional"] is False

    # Formate esters (COC=O) and formamides (CN(C)C=O) must NOT be misclassified as ~201 ppm aldehydes
    sim_formate = simulate_nmr_1d_2d("COC=O", solvent=solv_cdcl3, include_2d=False)
    formate_co = max(g["shift_ppm"] for g in sim_formate["predicted_13c"])
    assert 155.0 <= formate_co <= 170.0

    sim_dmf = simulate_nmr_1d_2d("CN(C)C=O", solvent=solv_cdcl3, include_2d=False)
    dmf_co = max(g["shift_ppm"] for g in sim_dmf["predicted_13c"])
    assert 155.0 <= dmf_co <= 170.0

    sim_ald = simulate_nmr_1d_2d("CC=O", solvent=solv_cdcl3, include_2d=False)
    ald_co = max(g["shift_ppm"] for g in sim_ald["predicted_13c"])
    assert ald_co >= 195.0

    # Terminal alkene (=CH2) protons on asymmetric alkenes (propene C=CC) are geometrically
    # nonequivalent (cis vs trans) and must receive separate 1H groups + geminal COSY peak;
    # symmetric alkenes (ethylene C=C, isobutylene CC(C)=C) stay pooled.
    sim_propene = simulate_nmr_1d_2d("C=CC", solvent=solv_cdcl3, include_2d=True)
    assert len(sim_propene["predicted_1h"]) == 4  # CH3 (3H), =CH (1H), =CH_a (1H), =CH_b (1H)
    assert any(pk["n_bonds"] == 2 for pk in (sim_propene["correlations_2d"] or {})["cosy"])

    sim_ethylene = simulate_nmr_1d_2d("C=C", solvent=solv_cdcl3, include_2d=False)
    assert len(sim_ethylene["predicted_1h"]) == 1
    assert sim_ethylene["predicted_1h"][0]["n_protons"] == 4

    sim_isobutylene = simulate_nmr_1d_2d("CC(C)=C", solvent=solv_cdcl3, include_2d=False)
    assert len(sim_isobutylene["predicted_1h"]) == 2
    assert sorted(g["n_protons"] for g in sim_isobutylene["predicted_1h"]) == [2, 6]


def test_session_reuse_validates_sample_identity_and_preserves_per_evaluation_spec(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    ev1 = nmr_sessions.verify_and_record_nmr_session(
        "alice",
        nmr_sessions.NMRVerifyRequest(
            formula="C4H8O2",
            solvent="CDCl3",
            experimental_13c_peaks=[171.1, 60.4, 21.0, 14.2],
            candidates=[nmr_sessions.NMRCandidateInput(structure="CCOC(=O)C")],
        ),
    )
    # Reusing session with mismatched formula or solvent must fail closed
    with pytest.raises(ValueError, match="start a new session"):
        nmr_sessions.verify_and_record_nmr_session(
            "alice",
            nmr_sessions.NMRVerifyRequest(
                session_id=ev1["session_id"],
                formula="C4H8O2",
                solvent="DMSO-d6",
                experimental_13c_peaks=[171.1, 60.4, 21.0, 14.2],
                candidates=[nmr_sessions.NMRCandidateInput(structure="CCOC(=O)C")],
            ),
        )
    # Reusing session with same sample/solvent and revised peak list persists each
    # evaluation's own immutable spec distinctly in get_nmr_session()
    ev2 = nmr_sessions.verify_and_record_nmr_session(
        "alice",
        nmr_sessions.NMRVerifyRequest(
            session_id=ev1["session_id"],
            formula="C4H8O2",
            solvent="CDCl3",
            experimental_13c_peaks=[171.2, 60.5, 21.1, 14.3],
            candidates=[nmr_sessions.NMRCandidateInput(structure="CCOC(=O)C")],
        ),
    )
    sess = nmr_sessions.get_nmr_session("alice", ev1["session_id"])
    assert len(sess["evaluations"]) == 2
    assert sess["evaluations"][0]["spec"]["experimental_13c_peaks"] == [171.1, 60.4, 21.0, 14.2]
    assert sess["evaluations"][1]["spec"]["experimental_13c_peaks"] == [171.2, 60.5, 21.1, 14.3]
    assert sess["evaluations"][0]["spec_sha256"] != sess["evaluations"][1]["spec_sha256"]
    assert ev2["spec_sha256"] == sess["evaluations"][1]["spec_sha256"]


def test_live_sidecar_and_sota_5fold_refuses_silent_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MEASURE_NMR_CHECKPOINT_DIR", raising=False)

    caps = nmr_sessions.nmr_capabilities()
    assert caps["capabilities"]["blind_isolation_audit_clean"] is True
    assert caps["capabilities"]["packages"]["rdkit"] is not None
    assert caps["capabilities"]["sota_5fold_available"] is False

    # An empty checkpoint directory without manifest.json must still fail closed
    # and never falsely advertise sota_5fold availability
    monkeypatch.setenv("MEASURE_NMR_CHECKPOINT_DIR", str(tmp_path))
    sota_ok, sota_note = _check_sota_5fold_available()
    assert sota_ok is False
    assert "manifest.json not found" in sota_note

    # Requesting sota_5fold without checkpoints must fail closed (no silent fallback)
    with pytest.raises(nmr_backend.NMRBackendError, match="sota_5fold"):
        nmr_sessions.verify_and_record_nmr_session(
            "local",
            nmr_sessions.NMRVerifyRequest(
                formula="C4H8O2",
                solvent="CDCl3",
                experimental_13c_peaks=[171.1, 60.4, 21.0, 14.2],
                candidates=[nmr_sessions.NMRCandidateInput(structure="CCOC(=O)C")],
                engine="sota_5fold",
            ),
        )


def test_partial_split_proton_group_integral_enforces_upper_bound_only():
    from measure_methods.nmr.scoring import align_1h_hungarian

    preds = [
        {
            "group_id": "H1",
            "shift_ppm": 1.0,
            "n_protons": 2,
            "multiplicity": "m",
            "is_labile": False,
            "parent_atom_indices": [0],
        }
    ]
    # Two split observations mapped to the same 2H group where only one supplies integral_h=1.0
    # must incur zero penalty (partial integral upper bound satisfied: 1.0 <= 2.0).
    aligned_ok = align_1h_hungarian(
        [
            {"shift_ppm": 0.9, "integral_h": 1.0},
            {"shift_ppm": 1.1},
        ],
        preds,
    )
    assert aligned_ok["mean_integral_rel_error"] == pytest.approx(0.0)

    # Exceeding the 2H upper bound (e.g., 4.0 > 2.0) even with partial integrals is penalized.
    aligned_excess = align_1h_hungarian(
        [
            {"shift_ppm": 0.9, "integral_h": 4.0},
            {"shift_ppm": 1.1},
        ],
        preds,
    )
    assert aligned_excess["mean_integral_rel_error"] == pytest.approx(0.5)


def test_exchanged_only_protons_stay_excluded_and_unbound_hydrogens_fail_gate_cleanly():
    # 1. Oxalic acid (C2H2O4) in D2O has only exchange-suppressed -COOH protons:
    #    an observed 11.4 ppm peak must remain unmatched and force abstention.
    verdict_ox = verify_candidate_pool(
        formula="C2H2O4",
        solvent_name="D2O",
        experimental_1h_peaks=[{"shift_ppm": 11.4, "multiplicity": "s", "integral_h": 2.0}],
        experimental_13c_peaks=[],
        candidates=[{"label": "oxalic_acid", "structure": "O=C(O)C(=O)O"}],
    )
    top_ox = verdict_ox["leaderboard"][0]
    assert top_ox["alignment_1h"]["n_matched"] == 0
    assert top_ox["alignment_1h"]["n_unmatched_obs"] == 1
    assert verdict_ox["abstain"] is True
    assert verdict_ox["confidence_tier"] == "underdetermined"

    # 2. Candidates with unbound hydrogens ([H+], CCO.[H+]) or unsupported elements
    #    ([Fe], wildcard CC*) fail gates cleanly without raising IndexError/ValueError
    #    or aborting evaluation of valid siblings in the same pool.
    verdict_pool = verify_candidate_pool(
        formula="C2H6O",
        solvent_name="CDCl3",
        experimental_1h_peaks=[
            {"shift_ppm": 3.70, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 1.24, "multiplicity": "t", "integral_h": 3.0},
        ],
        experimental_13c_peaks=[58.3, 18.4],
        candidates=[
            {"label": "bare_proton", "structure": "[H+]"},
            {"label": "protonated_mixture", "structure": "CCO.[H+]"},
            {"label": "iron_atom", "structure": "[Fe]"},
            {"label": "wildcard_ethyl", "structure": "CC*"},
            {"label": "ethanol", "structure": "CCO"},
        ],
    )
    by_lbl = {r["label"]: r for r in verdict_pool["leaderboard"]}
    assert by_lbl["bare_proton"]["passed_constitutional"] is False
    assert by_lbl["protonated_mixture"]["passed_constitutional"] is False
    assert by_lbl["iron_atom"]["passed_constitutional"] is False
    assert by_lbl["wildcard_ethyl"]["passed_constitutional"] is False
    assert by_lbl["ethanol"]["passed_constitutional"] is True
    assert verdict_pool["leaderboard"][0]["label"] == "ethanol"

    # 3. Carbon-free formulas preserve hydrogen in alphabetical Hill order
    assert summarize_stoichiometry("[BH4]-").normalized_formula == "[BH4]-"
    assert summarize_stoichiometry("[NH4]+").normalized_formula == "[H4N]+"
    assert summarize_stoichiometry("H2O").normalized_formula == "H2O"


def test_non_cascading_hungarian_alignment_and_j_coupling_concordance():
    # 13C: extra downfield impurity peak + missing predicted quaternary carbon must NOT
    # trigger a 30-60 ppm domino cascade across all correctly matched carbons.
    preds_13c = [
        {
            "group_id": "C1",
            "shift_ppm": 170.0,
            "n_carbons": 1,
            "dept_type": "C",
            "atom_indices": [0],
        },
        {
            "group_id": "C2",
            "shift_ppm": 130.0,
            "n_carbons": 1,
            "dept_type": "CH",
            "atom_indices": [1],
        },
        {
            "group_id": "C3",
            "shift_ppm": 60.0,
            "n_carbons": 1,
            "dept_type": "CH2",
            "atom_indices": [2],
        },
        {
            "group_id": "C4",
            "shift_ppm": 20.0,
            "n_carbons": 1,
            "dept_type": "CH3",
            "atom_indices": [3],
        },
    ]
    # Observed misses 170.0 ppm quaternary carbon and includes an unrelated 100.0 ppm peak
    aligned_c = align_13c_hungarian([130.3, 100.0, 60.2, 19.8], preds_13c)
    assert aligned_c["n_matched"] == 3
    assert aligned_c["n_unmatched_obs"] == 1
    assert aligned_c["matched_mae_ppm"] < 0.4
    assert aligned_c["matched_max_abs_error_ppm"] < 0.5

    # 1H: extra far-away impurity peak + missing labile peak must NOT cascade onto matched peaks
    preds_1h = [
        {
            "group_id": "H1",
            "shift_ppm": 7.50,
            "n_protons": 1,
            "multiplicity": "d",
            "j_hz": [8.0],
            "is_labile": False,
            "exchanged_in_solvent": False,
            "parent_atom_indices": [0],
        },
        {
            "group_id": "H2",
            "shift_ppm": 2.30,
            "n_protons": 3,
            "multiplicity": "s",
            "j_hz": [],
            "is_labile": False,
            "exchanged_in_solvent": False,
            "parent_atom_indices": [1],
        },
    ]
    aligned_h = align_1h_hungarian(
        [
            {"shift_ppm": 11.20, "multiplicity": "br s", "integral_h": 1.0},
            {"shift_ppm": 7.52, "multiplicity": "d", "j_hz": [7.9], "integral_h": 1.0},
            {"shift_ppm": 2.28, "multiplicity": "s", "integral_h": 3.0},
        ],
        preds_1h,
    )
    assert aligned_h["n_matched"] == 2
    assert aligned_h["n_unmatched_obs"] == 1
    assert aligned_h["matched_mae_ppm"] < 0.05
    assert aligned_h["mean_j_score"] == pytest.approx(1.0, abs=0.05)

    # Multiplicity compatibility: broad singlet matches singlet cleanly
    from measure_methods.nmr.scoring import _multiplicity_score

    assert _multiplicity_score("br s", "s") == pytest.approx(1.0)
    assert _multiplicity_score("s", "br s") == pytest.approx(1.0)
    assert _multiplicity_score("quint", "m") >= 0.85


def test_chiral_ring_path_and_level1_chiral_topicity_and_heteroaromatic_j():
    cdcl3, _ = resolve_solvent("CDCl3")

    # 1. Verbenone oxime cyclopentyl ester: cyclopentyl C2/C5 and C3/C4 are diastereotopic
    #    relative to the chiral pinene core -> 16 distinct 13C groups (not 14).
    t1_top = perceive_topicity(
        parse_structure_input("CC1=C/C(=N/OC(=O)C2CCCC2)[C@H]2C[C@@H]1C2(C)C"),
        solvent=cdcl3,
    )
    assert len(t1_top["c_groups"]) == 16

    # Achiral 1,4-dimethylcyclohexane remains symmetric (does not over-split)
    achiral_top = perceive_topicity(parse_structure_input("CC1CCC(C)CC1"), solvent=cdcl3)
    assert len(achiral_top["c_groups"]) == 3

    # 2. Flat Level-1 chiral scaffold bearing a prochiral -CH(Ph)2 group still perceives
    #    diastereotopic phenyl rings without requiring explicit @/@@ tags
    flat_chiral = perceive_topicity(
        parse_structure_input("CC1(O)CCC(C(c2ccccc2)c2ccccc2)C1"), solvent=cdcl3
    )
    # 2 distinct phenyl rings (each 4 distinct C groups: ipso, o, m, p = 8 aromatic C groups)
    ar_c = [
        g for g in flat_chiral["c_groups"] if g["n_carbons"] <= 2 and g["dept_type"] in {"C", "CH"}
    ]
    assert len(ar_c) >= 8

    # 3. 2-methylfuran: 5-membered furan ring aromatic 3J is ~3.5 Hz (not benzenoid 7.8 Hz)
    sim_furan = simulate_nmr_1d_2d("Cc1ccco1", solvent=cdcl3, include_2d=False)
    ar_js = [
        j for g in sim_furan["predicted_1h"] if g["shift_ppm"] > 5.5 for j in (g.get("j_hz") or [])
    ]
    assert ar_js
    assert all(j < 5.0 for j in ar_js)


def test_align_1h_rotamer_split_coupled_nh_and_guardrail2_iia_ceiling():
    from measure_methods.nmr.scoring import _apply_pairwise_mcs_refinement

    # 1. Rotamer-split 2H CH2 (two 1H singlets at 3.95 and 3.85) + overlapping aromatic
    #    triplet (n_obs == len(non_labile_active)): the 2H CH2 group must split cleanly
    #    instead of leaving one peak unmatched or stealing the far-downfield 9.35 ppm NH.
    preds_1h = [
        {
            "group_id": "H_nh",
            "shift_ppm": 9.35,
            "n_protons": 1,
            "multiplicity": "br s",
            "is_labile": True,
            "exchanged_in_solvent": False,
            "epistemic_std_ppm": 0.90,
            "parent_atom_indices": [0],
        },
        {
            "group_id": "H_ar1",
            "shift_ppm": 7.50,
            "n_protons": 2,
            "multiplicity": "t",
            "is_labile": False,
            "exchanged_in_solvent": False,
            "parent_atom_indices": [1, 2],
        },
        {
            "group_id": "H_ar2",
            "shift_ppm": 7.45,
            "n_protons": 1,
            "multiplicity": "t",
            "is_labile": False,
            "exchanged_in_solvent": False,
            "parent_atom_indices": [3],
        },
        {
            "group_id": "H_pip",
            "shift_ppm": 3.88,
            "n_protons": 2,
            "multiplicity": "t",
            "is_labile": False,
            "exchanged_in_solvent": False,
            "parent_atom_indices": [4, 5],
        },
    ]
    obs_rot = [
        {"shift_ppm": 7.50, "multiplicity": "m", "integral_h": 3.0},
        {"shift_ppm": 3.95, "multiplicity": "s", "integral_h": 1.0},
        {"shift_ppm": 3.85, "multiplicity": "s", "integral_h": 1.0},
    ]
    al_rot = align_1h_hungarian(obs_rot, preds_1h)
    assert al_rot["n_unmatched_obs"] == 0
    assert all(m["group_id"] != "H_nh" for m in al_rot["matches"])
    assert al_rot["matched_mae_ppm"] < 0.10

    # 2. Coupled amide NH triplet (8.57 t, 2H) near predicted labile NH (8.61 br s, 2H)
    #    must match the labile NH slot rather than double-splitting a 2H aromatic singlet
    #    into 2H + 2H = 4H.
    preds_amide = [
        {
            "group_id": "H_amide_nh",
            "shift_ppm": 8.61,
            "n_protons": 2,
            "multiplicity": "br s",
            "is_labile": True,
            "exchanged_in_solvent": False,
            "parent_atom_indices": [0, 1],
        },
        {
            "group_id": "H_ar",
            "shift_ppm": 8.07,
            "n_protons": 2,
            "multiplicity": "s",
            "is_labile": False,
            "exchanged_in_solvent": False,
            "parent_atom_indices": [2, 3],
        },
    ]
    al_am = align_1h_hungarian(
        [
            {"shift_ppm": 8.57, "multiplicity": "t", "integral_h": 2.0},
            {"shift_ppm": 7.67, "multiplicity": "s", "integral_h": 2.0},
        ],
        preds_amide,
    )
    by_obs = {m["obs_ppm"]: m["group_id"] for m in al_am["matches"]}
    assert by_obs[8.57] == "H_amide_nh"
    assert by_obs[7.67] == "H_ar"

    # 3. Guardrail #2 IIA peer-ceiling: winning a localized MCS comparison against a lower-
    #    scoring sibling must NEVER inflate a scaffold above an uncompared higher-scoring leader.
    c_leader = {
        "label": "unrelated_leader",
        "input_structure": "CCCCCCCC",
        "level2_smiles": "CCCCCCCC",
        "inchikey_27": "TVMXDCGIABBOFY-UHFFFAOYSA-N",
        "passed_constitutional": True,
        "passed_stereochemical": True,
        "score": 88.66,
        "alignment_13c": {"matches": []},
        "alignment_1h": {"matches": []},
    }
    c_sib_hi = {
        "label": "sib_hi",
        "input_structure": "Cc1ccccc1C(=O)O",
        "level2_smiles": "Cc1ccccc1C(=O)O",
        "inchikey_27": "ZWLPBLYKEWSWPD-UHFFFAOYSA-N",
        "passed_constitutional": True,
        "passed_stereochemical": True,
        "score": 88.49,
        "alignment_13c": {
            "matches": [
                {"unmatched": False, "abs_error_ppm": 0.2, "atom_indices": [i]} for i in range(10)
            ]
        },
        "alignment_1h": {"matches": []},
    }
    c_sib_lo = {
        "label": "sib_lo",
        "input_structure": "Cc1cccc(C(=O)O)c1",
        "level2_smiles": "Cc1cccc(C(=O)O)c1",
        "inchikey_27": "GPSAOGFTYSQLBT-UHFFFAOYSA-N",
        "passed_constitutional": True,
        "passed_stereochemical": True,
        "score": 85.84,
        "alignment_13c": {
            "matches": [
                {"unmatched": False, "abs_error_ppm": 4.5, "atom_indices": [i]} for i in range(10)
            ]
        },
        "alignment_1h": {"matches": []},
    }
    rows = [c_leader, c_sib_hi, c_sib_lo]
    _apply_pairwise_mcs_refinement(rows)
    assert c_sib_hi["score"] <= 88.49
    assert c_sib_lo["score"] < 85.84
    assert c_leader["score"] > c_sib_hi["score"]


@pytest.mark.parametrize("mmff", [True, False])
def test_boltzmann_weights_exclude_unusable_conformers(monkeypatch, mmff):
    import math

    from rdkit.Chem import AllChem

    class ForceField:
        def __init__(self, cid):
            self.cid = cid

        def Minimize(self, maxIts):
            return int(self.cid == 1)

        def CalcEnergy(self):
            return {2: math.nan, 3: 10.0, 4: 11.0}[self.cid]

    def force_field(*args, confId):
        if confId == 0:
            raise RuntimeError("synthetic failure")
        return ForceField(confId)

    monkeypatch.setattr(AllChem, "MMFFHasAllMoleculeParams", lambda mol: mmff)
    name = "MMFFGetMoleculeForceField" if mmff else "UFFGetMoleculeForceField"
    monkeypatch.setattr(AllChem, name, force_field)
    mol = parse_structure_input("CCO")
    mh, weights, path = generate_boltzmann_conformers(mol, n_conformers=5)
    assert mh.GetNumConformers() == len(weights) == 2
    assert sum(w for _, w in weights) == pytest.approx(1)
    assert weights[1][1] / weights[0][1] == pytest.approx(math.exp(-1 / 0.59248))
    assert ("MMFF94s" if mmff else "UFF") in path
    for detail in ("retained=2/5", "exceptions=1", "nonconverged=1", "nonfinite=1"):
        assert detail in path
    assert generate_boltzmann_conformers(mol, n_conformers=5)[1:] == (weights, path)
    with pytest.raises(RuntimeError, match="No converged.*nonfinite=1"):
        generate_boltzmann_conformers(mol, n_conformers=3)
