"""Tests for multi-agent NMR consensus ranking, OOD calibration, rotamer alignment, and mutators (#172)."""

from __future__ import annotations

import asyncio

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

from mcp.shared.memory import create_connected_server_and_client_session  # noqa: E402

from measure_methods.nmr.consensus import (  # noqa: E402
    compute_13c_epistemic_diagnostics,
    compute_spectroscopic_pattern_score,
    count_close_sp2_rotamer_doublets,
    evaluate_escalation_triggers,
    rank_consensus_elucidation_pool,
)
from measure_methods.nmr.elucidator import (  # noqa: E402
    diagnose_candidate_residuals,
    propose_structural_refinements,
)
from measure_methods.nmr.forward import (  # noqa: E402
    generate_boltzmann_conformers,
    simulate_nmr_1d_2d,
    synthesize_2d_from_predicted_1d,
)
from measure_methods.nmr.gates import (  # noqa: E402
    detect_intramolecular_hbond_rings,
    has_rotamer_prone_motif,
    parse_structure_input,
)
from measure_methods.nmr.isolation import audit_no_network_or_db_imports  # noqa: E402
from measure_methods.nmr.multimodal import verify_multimodal_candidate_pool  # noqa: E402
from measure_methods.nmr.scoring import (  # noqa: E402
    align_13c_hungarian,
    summarize_2d_followup_discriminators,
    verify_candidate_pool,
)
from measure_methods.nmr.solvents import resolve_solvent  # noqa: E402
from measure_service import nmr_sessions, server  # noqa: E402
from measure_service.storage import connect  # noqa: E402
from measure_service.tool_catalog import TOOL_GROUPS  # noqa: E402


def test_consensus_module_has_zero_network_or_db_imports():
    assert audit_no_network_or_db_imports() == []


def test_rotamer_doublet_detection_and_non_cascading_13c_alignment():
    # Two close sp2 rotamer doublets (<= 0.30 ppm at >= 105 ppm) plus well-separated peaks
    obs = [165.10, 164.92, 132.45, 132.30, 128.10, 55.20]
    assert count_close_sp2_rotamer_doublets(obs) == 2

    pred = [
        {
            "group_id": "C0",
            "shift_ppm": 165.00,
            "n_carbons": 1,
            "dept_type": "C",
            "atom_indices": [0],
            "epistemic_std_ppm": 0.6,
        },
        {
            "group_id": "C1",
            "shift_ppm": 132.35,
            "n_carbons": 1,
            "dept_type": "CH",
            "atom_indices": [1],
            "epistemic_std_ppm": 0.7,
        },
        {
            "group_id": "C2",
            "shift_ppm": 128.00,
            "n_carbons": 1,
            "dept_type": "CH",
            "atom_indices": [2],
            "epistemic_std_ppm": 0.5,
        },
        {
            "group_id": "C3",
            "shift_ppm": 55.10,
            "n_carbons": 1,
            "dept_type": "CH3",
            "atom_indices": [3],
            "epistemic_std_ppm": 0.4,
        },
    ]
    # By default (allow_rotamer_doublets=False), stoichiometry stays strictly enforced
    aligned_strict = align_13c_hungarian(obs, pred)
    assert aligned_strict["n_unmatched_obs"] == 2

    # When gated on a rotamer-prone motif (allow_rotamer_doublets=True), both close sp2
    # doublets are absorbed cleanly without cascading errors into C2/C3
    aligned = align_13c_hungarian(obs, pred, allow_rotamer_doublets=True)
    assert aligned["n_unmatched_obs"] == 0
    assert aligned["matched_mae_ppm"] < 0.25
    assert aligned["weighted_mae_ppm"] is not None
    assert aligned["weighted_mae_ppm"] < 0.25

    # Non-doublet extra peaks (spaced > 0.30 ppm apart) must NOT trigger rotamer splitting
    obs_non_doublet = [165.10, 150.00, 132.45, 128.10, 55.20]
    assert count_close_sp2_rotamer_doublets(obs_non_doublet) == 0
    aligned_non = align_13c_hungarian(obs_non_doublet, pred, allow_rotamer_doublets=True)
    assert aligned_non["n_unmatched_obs"] == 1


def test_topological_intramolecular_hbond_rings_and_rotamer_motif_gating():
    # Pure graph-topological S(5)/S(6) intramolecular H-bond perception
    chelated_positive = (
        ("O=Cc1ccccc1O", "S(6)"),  # salicylaldehyde
        ("NC(=O)c1ccccn1", "S(5)"),  # 2-picolinamide
        ("Oc1cccc2cccnc12", "S(5)"),  # 8-hydroxyquinoline
        ("COc1ccccc1C(=O)N", "S(6)"),  # o-methoxybenzamide
        ("COc1ccccc1NC(C)=O", "S(5)"),  # o-methoxyacetanilide
        ("CC(=O)/C=C(O)/C", "S(6)"),  # beta-ketoenol
    )
    for smi, expected_graph_set in chelated_positive:
        rings = detect_intramolecular_hbond_rings(parse_structure_input(smi))
        assert rings, f"Expected topological H-bond ring on {smi}"
        assert expected_graph_set in {r["graph_set"] for r in rings}

    chelated_negative = (
        "O=Cc1ccc(O)cc1",  # 4-hydroxybenzaldehyde (para)
        "NC(=O)c1cccnc1",  # 3-nicotinamide (convex meta ring turn)
        "NC(=O)c1ccncc1",  # 4-isonicotinamide (para)
        "COc1ccc(C(=O)N)cc1",  # p-methoxybenzamide
        "NCCCO",  # flexible aliphatic 3-aminopropanol (no sp2 preorganization)
        "Nc1ccccn1",  # 2-aminopyridine (strained S(4))
    )
    for smi in chelated_negative:
        assert detect_intramolecular_hbond_rings(parse_structure_input(smi)) == []

    # Rotamer-prone motif gating: active for amides/carbamates/ureas/hydrazones, off for rigid aromatics
    for rot_smi in (
        "CC(=O)N(C)C",  # tertiary amide
        "CC(C)(C)OC(=O)Nc1ccccc1",  # Boc carbamate
        "O=C(Nc1ccccc1)Nc1ccccc1",  # urea
        "O=C(N/N=C/c1ccccc1)c1ccco1",  # acylhydrazone
    ):
        assert has_rotamer_prone_motif(parse_structure_input(rot_smi)) is True

    for non_rot_smi in (
        "c1ccc2ccccc2c1",  # naphthalene
        "CC(=O)Oc1ccccc1C(=O)O",  # aspirin (ester + acid, no amide/rotamer C-N)
        "COc1cc(C=O)ccc1O",  # vanillin
    ):
        assert has_rotamer_prone_motif(parse_structure_input(non_rot_smi)) is False


def test_13c_epistemic_ood_diagnostics_downweight_high_variance_atoms():
    aligned = {
        "matches": [
            {"unmatched": False, "abs_error_ppm": 0.5, "epistemic_std_ppm": 0.4},
            {"unmatched": False, "abs_error_ppm": 0.6, "epistemic_std_ppm": 0.5},
            {"unmatched": False, "abs_error_ppm": 6.0, "epistemic_std_ppm": 3.0},
            {"unmatched": False, "abs_error_ppm": 4.5, "epistemic_std_ppm": 2.1},
        ]
    }
    ood = compute_13c_epistemic_diagnostics(aligned)
    assert ood["ood_high_epistemic"] is True
    assert ood["n_ood_13c_atoms"] == 2
    assert ood["max_13c_epistemic_std_ppm"] == pytest.approx(3.0, abs=1e-4)
    # Heteroscedastic weighted MAE must be well below unweighted mean (2.9 ppm)
    assert ood["weighted_13c_mae_ppm"] < 1.8


def test_spectroscopic_pattern_score_chelation_and_labile_discrimination():
    # Salicylaldehyde (intramolecular S(6) H-bond) vs 4-hydroxybenzaldehyde (non-chelated)
    obs_1h = [
        {"shift_ppm": 11.45, "multiplicity": "s", "integral_h": 1.0},
        {"shift_ppm": 9.89, "multiplicity": "s", "integral_h": 1.0},
        {"shift_ppm": 7.55, "multiplicity": "d", "integral_h": 1.0},
        {"shift_ppm": 7.52, "multiplicity": "t", "integral_h": 1.0},
        {"shift_ppm": 7.01, "multiplicity": "t", "integral_h": 1.0},
        {"shift_ppm": 6.98, "multiplicity": "d", "integral_h": 1.0},
    ]
    obs_13c = [196.6, 161.6, 137.0, 133.7, 120.7, 119.8, 117.6]
    res = rank_consensus_elucidation_pool(
        formula="C7H6O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=obs_1h,
        experimental_13c_peaks=obs_13c,
        candidates=[
            {"label": "salicylaldehyde", "structure": "O=Cc1ccccc1O"},
            {"label": "4_hydroxybenzaldehyde", "structure": "O=Cc1ccc(O)cc1"},
        ],
        engine="physics_fallback",
    )
    by_label = {r["label"]: r for r in res["leaderboard"]}
    sal_pat = by_label["salicylaldehyde"]["pattern_score"]
    p_pat = by_label["4_hydroxybenzaldehyde"]["pattern_score"]
    assert sal_pat["s_labile"] > p_pat["s_labile"]
    assert 0.0 <= sal_pat["e_pat"] <= 1.0

    # Direct pattern score call returns all 6 axes
    direct = compute_spectroscopic_pattern_score(
        structure="O=Cc1ccccc1O",
        solvent_name="CDCl3",
        observed_1h_peaks=obs_1h,
        observed_13c_peaks=obs_13c,
        predicted_1h=by_label["salicylaldehyde"]["predicted_1h"],
        predicted_13c=by_label["salicylaldehyde"]["predicted_13c"],
        alignment_1h=by_label["salicylaldehyde"]["alignment_1h"],
        alignment_13c=by_label["salicylaldehyde"]["alignment_13c"],
    )
    assert set(direct) >= {
        "e_pat",
        "s_sym",
        "s_hyb",
        "s_spin_j",
        "s_pol",
        "s_labile",
        "s_2d",
        "n_rotamer_doublets_detected",
    }


def test_consensus_pool_permutation_invariance_vote_aggregation_and_gate_immunity():
    obs_1h = [
        {"shift_ppm": 7.98, "multiplicity": "d", "integral_h": 2.0, "j_hz": [8.4]},
        {"shift_ppm": 7.26, "multiplicity": "d", "integral_h": 2.0, "j_hz": [8.4]},
        {"shift_ppm": 2.58, "multiplicity": "s", "integral_h": 3.0},
        {"shift_ppm": 2.41, "multiplicity": "s", "integral_h": 3.0},
    ]
    obs_13c = [197.9, 143.9, 134.8, 129.2, 128.4, 26.5, 21.6]

    # Duplicate Level-1 candidates with split proposers + a gate-failing wrong-formula structure
    # that even receives 5/5 votes (hard RDKit gates MUST veto consensus!)
    cands_a = [
        {
            "label": "para_a",
            "structure": "CC(=O)c1ccc(C)cc1",
            "proposers": ["agent_1", "agent_2"],
        },
        {
            "label": "para_b_dup",
            "structure": "Cc1ccc(C(C)=O)cc1",
            "proposers": ["agent_3", "agent_4"],
        },
        {
            "label": "ortho",
            "structure": "CC(=O)c1ccccc1C",
            "proposers": ["agent_5"],
        },
        {
            "label": "wrong_formula_5votes",
            "structure": "CC(=O)c1ccccc1",
            "proposers": ["agent_1", "agent_2", "agent_3", "agent_4", "agent_5"],
        },
    ]
    cands_b = list(reversed(cands_a))

    res_a = rank_consensus_elucidation_pool(
        formula="C9H10O",
        solvent_name="CDCl3",
        experimental_1h_peaks=obs_1h,
        experimental_13c_peaks=obs_13c,
        candidates=cands_a,
        n_agents=5,
        engine="physics_fallback",
    )
    res_b = rank_consensus_elucidation_pool(
        formula="C9H10O",
        solvent_name="CDCl3",
        experimental_1h_peaks=obs_1h,
        experimental_13c_peaks=obs_13c,
        candidates=cands_b,
        n_agents=5,
        engine="physics_fallback",
    )

    assert [r["inchikey_14"] for r in res_a["leaderboard"]] == [
        r["inchikey_14"] for r in res_b["leaderboard"]
    ]
    assert [r["consensus_rank_score"] for r in res_a["leaderboard"]] == pytest.approx(
        [r["consensus_rank_score"] for r in res_b["leaderboard"]], abs=0.05
    )

    top1 = res_a["leaderboard"][0]
    assert top1["passed_constitutional"] is True
    assert top1["consensus"]["votes"] == 4
    assert top1["consensus"]["proposers"] == ["agent_1", "agent_2", "agent_3", "agent_4"]
    assert top1["consensus"]["strong_consensus"] is True
    assert res_a["level1_margin"] is not None and res_a["level1_margin"] > 0.0

    # Gate-failing candidate with 5/5 votes is strictly vetoed to the bottom
    bad = next(r for r in res_a["leaderboard"] if not r["passed_constitutional"])
    assert bad["rank"] == len(res_a["leaderboard"])
    assert bad["consensus"]["strong_consensus"] is False
    assert bad["consensus"]["psi"] < 25.0


def test_escalation_triggers_detect_conflict_and_ood_uncertainty():
    lb = [
        {
            "passed_constitutional": True,
            "score": 84.5,
            "inchikey_14": "AAAAAAAAAAAAAA",
            "alignment_13c": {"n_unmatched_obs": 1, "matched_max_abs_error_ppm": 6.2},
            "ood_diagnostics": {
                "ood_high_epistemic": True,
                "max_13c_epistemic_std_ppm": 2.9,
                "n_ood_13c_atoms": 2,
            },
            "consensus": {"votes": 1},
        },
        {
            "passed_constitutional": True,
            "score": 82.8,
            "inchikey_14": "BBBBBBBBBBBBBB",
            "alignment_13c": {"n_unmatched_obs": 0, "matched_max_abs_error_ppm": 3.1},
            "ood_diagnostics": {"ood_high_epistemic": False},
            "consensus": {"votes": 4},
        },
    ]
    esc = evaluate_escalation_triggers(leaderboard=lb, confidence_tier="ambiguous")
    assert esc["escalation_recommended"] is True
    assert esc["consensus_conflict"] is True
    assert len(esc["escalation_reasons"]) >= 5


def test_new_medicinal_chemistry_mutators_and_residual_hypotheses():
    # 1. heteroaryl_nitrogen_walk: quinoline -> isoquinoline (unreachable by ring_positional_swap)
    py_props = propose_structural_refinements(
        "c1ccc2ncccc2c1", max_proposals=24, include_stereoisomers=False
    )
    py_ops = {p["mutation_operator"] for p in py_props}
    py_smis = {p["structure"] for p in py_props}
    assert "heteroaryl_nitrogen_walk" in py_ops
    assert "c1ccc2cnccc2c1" in py_smis

    # 2. hydrazone_orientation_flip: benzaldehyde acylhydrazone flip
    hz_props = propose_structural_refinements(
        "O=C(N/N=C/c1ccccc1)c1ccco1", max_proposals=32, include_stereoisomers=False
    )
    assert "hydrazone_orientation_flip" in {p["mutation_operator"] for p in hz_props}

    # 3. ring_substituent_exchange: cross-ring pendant swap on a diaryl scaffold
    diaryl_props = propose_structural_refinements(
        "COc1ccc(Cc2ccccc2Cl)cc1", max_proposals=32, include_stereoisomers=False
    )
    assert "ring_substituent_exchange" in {p["mutation_operator"] for p in diaryl_props}
    assert "COc1ccccc1Cc1ccc(Cl)cc1" in {p["structure"] for p in diaryl_props}

    # 4. fused_bicycle_attachment_walk: 5-methoxyindole -> 4/6/7-methoxyindole
    ind_props = propose_structural_refinements(
        "COc1ccc2[nH]ccc2c1", max_proposals=24, include_stereoisomers=False
    )
    assert "fused_bicycle_attachment_walk" in {p["mutation_operator"] for p in ind_props}
    assert "COc1cccc2[nH]ccc12" in {p["structure"] for p in ind_props}

    # 5. Residual diagnosis recommends new hypotheses for aza-heteroarene + hydrazone + fused rings
    diag = diagnose_candidate_residuals(
        "O=C(N/N=C/c1ccc2ccccc2c1)c1cccnc1",
        solvent_name="DMSO-d6",
        experimental_1h_peaks=[
            {"shift_ppm": 12.25, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 8.85, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 7.60, "multiplicity": "m", "integral_h": 10.0},
        ],
        experimental_13c_peaks=[
            160.8,
            149.1,
            148.5,
            146.2,
            137.1,
            134.5,
            133.2,
            131.8,
            129.0,
            128.4,
            127.8,
            127.2,
            126.9,
            126.5,
            124.2,
            123.1,
            122.4,
        ],
        formula="C17H13N3O",
        engine="physics_fallback",
    )
    ops = {h["operator"] for h in diag["actionable_hypotheses"]}
    assert "heteroaryl_nitrogen_walk" in ops
    assert "hydrazone_orientation_flip" in ops
    assert "fused_bicycle_attachment_walk" in ops


def test_mcp_measurement_nmr_consensus_rank_with_linked_evidence(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")
    monkeypatch.setattr(server.mcp, "_selected_groups", frozenset(TOOL_GROUPS))
    connect()

    # Register an owned 2D edited-HSQC plane (2D-only mode without 1D peaks must preserve Psi!)
    plane = nmr_sessions.register_2d_nmr_plane(
        "local",
        nmr_sessions.NMRRegister2DPlaneRequest(
            title="Ibuprofen HSQC",
            specimen_id="spec-ibu-01",
            experiment="HSQC",
            solvent="CDCl3",
            sign_convention="edited_ch_pos_ch2_neg",
            cross_peaks=[
                {"f2_ppm": 7.22, "f1_ppm": 127.3, "sign": 1},
                {"f2_ppm": 7.10, "f1_ppm": 129.4, "sign": 1},
                {"f2_ppm": 3.71, "f1_ppm": 45.1, "sign": 1},
                {"f2_ppm": 2.45, "f1_ppm": 45.0, "sign": -1},
                {"f2_ppm": 1.85, "f1_ppm": 30.2, "sign": 1},
                {"f2_ppm": 1.49, "f1_ppm": 18.2, "sign": 1},
                {"f2_ppm": 0.90, "f1_ppm": 22.4, "sign": 1},
            ],
        ),
    )

    async def _run() -> dict:
        async with create_connected_server_and_client_session(server.mcp._mcp_server) as client:
            res = await client.call_tool(
                "measurement_nmr_consensus_rank",
                {
                    "request": {
                        "specimen_id": "spec-ibu-01",
                        "plane_2d_ids": [plane["plane_id"]],
                        "formula": "C13H18O2",
                        "solvent": "CDCl3",
                        "engine": "physics_fallback",
                        "n_agents": 5,
                        "candidates": [
                            {
                                "label": "ibuprofen",
                                "structure": "CC(C)Cc1ccc(C(C)C(=O)O)cc1",
                                "proposers": ["a1", "a2", "a3", "a4"],
                            },
                            {
                                "label": "n_butyl_isomer",
                                "structure": "CCCCc1ccc(C(C)C(=O)O)cc1",
                                "proposers": ["a5"],
                            },
                        ],
                    }
                },
            )
            assert not res.isError, res.content
            return res.structuredContent

    payload = asyncio.run(_run())
    assert payload["evidence_kind"] == "nmr_consensus_ranking"
    assert payload["observed_measurement"] is False
    assert payload["provenance"]["blind_isolation"] is True
    assert payload["provenance"]["linked_evidence"]["specimen_id"] == "spec-ibu-01"
    lb = payload["result"]["leaderboard"]
    assert lb[0]["label"] == "ibuprofen"
    # 2D-only mode preserves positive Psi instead of collapsing to 0
    assert lb[0]["consensus"]["psi"] > 50.0
    assert lb[0]["consensus_rank_score"] > 50.0


def test_conformer_smiles_order_enantiomer_parity_and_prochiral_alignment():
    import numpy as np

    cdcl3, _ = resolve_solvent("CDCl3")
    menthol_a = "C[C@@H]1CC[C@@H](C(C)C)[C@H](O)C1"
    menthol_b = "CC(C)[C@@H]1CC[C@@H](C)C[C@H]1O"  # same molecule, different atom order
    menthol_mirror = "CC(C)[C@H]1CC[C@H](C)C[C@@H]1O"  # exact mirror enantiomer (+)-menthol

    sim_a = simulate_nmr_1d_2d(menthol_a, solvent=cdcl3, include_2d=True)
    sim_b = simulate_nmr_1d_2d(menthol_b, solvent=cdcl3, include_2d=True)
    sim_m = simulate_nmr_1d_2d(menthol_mirror, solvent=cdcl3, include_2d=True)

    # Identical 13C and 1H shift spectra across SMILES orderings AND mirror enantiomers
    assert [g["shift_ppm"] for g in sim_a["predicted_13c"]] == pytest.approx(
        [g["shift_ppm"] for g in sim_b["predicted_13c"]], abs=1e-3
    )
    assert [g["shift_ppm"] for g in sim_a["predicted_13c"]] == pytest.approx(
        [g["shift_ppm"] for g in sim_m["predicted_13c"]], abs=1e-3
    )
    assert [g["shift_ppm"] for g in sim_a["predicted_1h"]] == pytest.approx(
        [g["shift_ppm"] for g in sim_b["predicted_1h"]], abs=1e-3
    )
    assert [g["shift_ppm"] for g in sim_a["predicted_1h"]] == pytest.approx(
        [g["shift_ppm"] for g in sim_m["predicted_1h"]], abs=1e-3
    )

    # Prochiral CH2 and isopropyl gem-CH3 signed volumes remain consistent across conformers
    mh, wconfs, _ = generate_boltzmann_conformers(parse_structure_input(menthol_b), n_conformers=4)
    cids = [cid for cid, _ in wconfs]
    for atom in mh.GetAtoms():
        if atom.GetAtomicNum() != 6 or atom.GetDegree() != 4:
            continue
        hs = [nb.GetIdx() for nb in atom.GetNeighbors() if nb.GetAtomicNum() == 1]
        heavies = [nb.GetIdx() for nb in atom.GetNeighbors() if nb.GetAtomicNum() != 1]
        if len(hs) == 2 and len(heavies) == 2:
            vols = []
            for cid in cids:
                conf = mh.GetConformer(cid)
                pc = np.array(list(conf.GetAtomPosition(atom.GetIdx())))
                v1 = np.array(list(conf.GetAtomPosition(heavies[0]))) - pc
                v2 = np.array(list(conf.GetAtomPosition(heavies[1]))) - pc
                vh = np.array(list(conf.GetAtomPosition(hs[0]))) - pc
                vols.append(float(np.dot(np.cross(v1, v2), vh)))
            assert all(v * vols[0] > 0.0 for v in vols[1:])

    # Zero-re-inference 2D synthesis matches full simulate_nmr_1d_2d(include_2d=True)
    reused_2d = synthesize_2d_from_predicted_1d(
        menthol_b,
        predicted_1h=sim_b["predicted_1h"],
        predicted_13c=sim_b["predicted_13c"],
        solvent=cdcl3,
    )
    assert reused_2d == sim_b["correlations_2d"]

    # Flexible (>8 rotatable bonds) sota_5fold 2D synthesis preserves the 5-conformer ensemble
    from measure_methods.nmr.forward import _resolve_n_conformers

    flex_smi = "CCCCCCCCCC(=O)OCC"
    flex_mol = parse_structure_input(flex_smi)
    assert _resolve_n_conformers(flex_mol, engine="sota_5fold") == 5
    assert _resolve_n_conformers(flex_mol, engine="physics_fallback") == 3
    flex_sim5 = simulate_nmr_1d_2d(
        flex_smi,
        solvent=cdcl3,
        engine="physics_fallback",
        n_conformers=5,
        include_2d=True,
    )
    flex_reused = synthesize_2d_from_predicted_1d(
        flex_smi,
        predicted_1h=flex_sim5["predicted_1h"],
        predicted_13c=flex_sim5["predicted_13c"],
        solvent=cdcl3,
        engine="sota_5fold",
    )
    assert flex_reused == flex_sim5["correlations_2d"]

    # Isotope-labeled inputs preserve bijective, isotope-aware 3D hydrogen coordinates
    for iso_smi in ("C([3H])([2H])O", "C([2H])([3H])O", "C[C@H]([2H])O", "C[C@@H]([2H])O"):
        iso_mh, iso_confs, _ = generate_boltzmann_conformers(
            parse_structure_input(iso_smi), n_conformers=3
        )
        for cid, _ in iso_confs:
            conf = iso_mh.GetConformer(cid)
            for bond in iso_mh.GetBonds():
                d = conf.GetAtomPosition(bond.GetBeginAtomIdx()).Distance(
                    conf.GetAtomPosition(bond.GetEndAtomIdx())
                )
                assert 0.85 <= d <= 1.80
            for i in range(iso_mh.GetNumAtoms()):
                for j in range(i + 1, iso_mh.GetNumAtoms()):
                    d = conf.GetAtomPosition(i).Distance(conf.GetAtomPosition(j))
                    assert d > 0.80


def test_prospective_2d_followup_and_diagnose_ood_diagnostics():
    # 1. Ambiguous regioisomers trigger qualitative 2D followup in verify_candidate_pool & consensus
    obs_1h = [
        {"shift_ppm": 9.83, "multiplicity": "s", "integral_h": 1.0},
        {"shift_ppm": 7.42, "multiplicity": "m", "integral_h": 2.0},
        {"shift_ppm": 7.04, "multiplicity": "d", "integral_h": 1.0},
        {"shift_ppm": 3.96, "multiplicity": "s", "integral_h": 3.0},
    ]
    obs_13c = [191.0, 151.7, 147.2, 129.9, 127.5, 114.4, 108.8, 56.1]
    ver = verify_candidate_pool(
        formula="C8H8O3",
        solvent_name="CDCl3",
        experimental_1h_peaks=obs_1h,
        experimental_13c_peaks=obs_13c,
        candidates=[
            {"label": "vanillin", "structure": "COc1cc(C=O)ccc1O"},
            {"label": "isovanillin", "structure": "COc1ccc(C=O)cc1O"},
        ],
        engine="physics_fallback",
    )
    if ver["confidence_tier"] in {"ambiguous", "underdetermined"}:
        fup = ver["prospective_2d_followup"]
        assert fup is not None
        assert fup["observed_measurement"] is False
        assert fup["qualitative_only"] is True
        assert fup["discrimination_type"] == "constitutional_regioisomer"
        assert fup["tolerances"] == {"1h_ppm": 0.2, "13c_ppm": 2.5}
        assert fup["solvent"] == "CDCl3"
        assert fup["engine"] == "physics_fallback"
        assert isinstance(fup["warnings"], list)
        assert len(fup["recommended_experiments"]) >= 1

    # 2. Multimodal with already-acquired HSQC excludes HSQC and prioritizes NOESY for diastereomers
    menthol_1h = [
        {"shift_ppm": 3.41, "multiplicity": "m", "integral_h": 1.0},
        {"shift_ppm": 2.18, "multiplicity": "m", "integral_h": 1.0},
        {"shift_ppm": 1.97, "multiplicity": "m", "integral_h": 1.0},
        {"shift_ppm": 1.65, "multiplicity": "m", "integral_h": 2.0},
        {"shift_ppm": 1.42, "multiplicity": "m", "integral_h": 1.0},
        {"shift_ppm": 1.11, "multiplicity": "m", "integral_h": 1.0},
        {"shift_ppm": 0.97, "multiplicity": "m", "integral_h": 2.0},
        {"shift_ppm": 0.92, "multiplicity": "d", "integral_h": 3.0},
        {"shift_ppm": 0.90, "multiplicity": "d", "integral_h": 3.0},
        {"shift_ppm": 0.81, "multiplicity": "d", "integral_h": 3.0},
    ]
    mm = verify_multimodal_candidate_pool(
        solvent_name="CDCl3",
        formula="C10H20O",
        experimental_1h_peaks=menthol_1h,
        experimental_13c_peaks=[71.5, 50.1, 45.1, 34.6, 31.6, 25.8, 23.2, 22.2, 21.0, 16.1],
        measured_2d_planes=[
            {
                "plane_id": "hsqc-1",
                "experiment": "HSQC",
                "sign_convention": "edited_ch_pos_ch2_neg",
                "cross_peaks": [{"f2_ppm": 3.41, "f1_ppm": 71.5, "sign": 1}],
            }
        ],
        candidates=[
            {"label": "menthol_L", "structure": "CC(C)[C@@H]1CC[C@@H](C)C[C@H]1O"},
            {"label": "menthol_D", "structure": "CC(C)[C@H]1CC[C@H](C)C[C@@H]1O"},
            {"label": "neomenthol", "structure": "CC(C)[C@@H]1CC[C@@H](C)C[C@@H]1O"},
        ],
        engine="physics_fallback",
    )
    fup_mm = mm["prospective_2d_followup"]
    assert fup_mm is not None
    assert fup_mm["observed_measurement"] is False
    assert fup_mm["qualitative_only"] is True
    # Skips achirally identical mirror enantiomer to compare against diastereomer
    assert fup_mm["discrimination_type"] == "diastereomer_or_ez"
    assert "HSQC" in fup_mm["excluded_already_acquired"]
    assert all(r["experiment"] != "HSQC" for r in fup_mm["recommended_experiments"])

    # 2b. Omitting "experiment" on an acquired plane still defaults to HSQC exclusion,
    # while a t1-noise-only plane is not treated as an acquired experiment.
    mm_default_exp = verify_multimodal_candidate_pool(
        solvent_name="CDCl3",
        formula="C10H20O",
        experimental_1h_peaks=menthol_1h,
        experimental_13c_peaks=[71.5, 50.1, 45.1, 34.6, 31.6, 25.8, 23.2, 22.2, 21.0, 16.1],
        measured_2d_planes=[
            {
                "plane_id": "hsqc-default",
                "sign_convention": "edited_ch_pos_ch2_neg",
                "cross_peaks": [{"f2_ppm": 3.41, "f1_ppm": 71.5, "sign": 1}],
            },
            {
                "plane_id": "noesy-noise-only",
                "experiment": "NOESY",
                "cross_peaks": [{"f2_ppm": 3.41, "f1_ppm": 1.42, "flag_t1_noise": True}],
            },
        ],
        candidates=[
            {"label": "menthol_L", "structure": "CC(C)[C@@H]1CC[C@@H](C)C[C@H]1O"},
            {"label": "neomenthol", "structure": "CC(C)[C@@H]1CC[C@@H](C)C[C@@H]1O"},
        ],
        engine="physics_fallback",
    )
    fup_def = mm_default_exp["prospective_2d_followup"]
    assert fup_def is not None
    assert fup_def["excluded_already_acquired"] == ["HSQC"]

    # 3. Pure enantiomeric pair explicitly discloses achiral 2D cannot distinguish them
    en_ver = verify_candidate_pool(
        formula="C10H20O",
        solvent_name="CDCl3",
        experimental_1h_peaks=menthol_1h,
        experimental_13c_peaks=[71.5, 50.1, 45.1, 34.6, 31.6, 25.8, 23.2, 22.2, 21.0, 16.1],
        candidates=[
            {"label": "menthol_L", "structure": "CC(C)[C@@H]1CC[C@@H](C)C[C@H]1O"},
            {"label": "menthol_D", "structure": "CC(C)[C@H]1CC[C@H](C)C[C@@H]1O"},
        ],
        engine="physics_fallback",
    )
    en_fup = summarize_2d_followup_discriminators(en_ver["leaderboard"], solvent_name="CDCl3")
    assert en_fup is not None
    assert en_fup["observed_measurement"] is False
    assert en_fup["discrimination_type"] == "enantiomeric_pair"
    assert en_fup["recommended_experiments"] == []
    assert "enantiomers" in str(en_fup["note"]).lower()

    # 3b. Control where non-enantiomeric candidates have no distinguishing 2D prediction
    # within tolerance: explain limitation without inventing a preferred experiment
    nodiff_fup = summarize_2d_followup_discriminators(
        ver["leaderboard"],
        solvent_name="CDCl3",
        tol_1h_ppm=20.0,
        tol_13c_ppm=250.0,
    )
    assert nodiff_fup is not None
    assert nodiff_fup["observed_measurement"] is False
    assert nodiff_fup["recommended_experiments"] == []
    assert nodiff_fup["note"] is not None
    assert "no preferred 2d experiment" in nodiff_fup["note"].lower()

    # 4. diagnose_candidate_residuals exposes molecule-level ood_diagnostics
    diag = diagnose_candidate_residuals(
        "COc1cc(C=O)ccc1O",
        solvent_name="CDCl3",
        experimental_1h_peaks=obs_1h,
        experimental_13c_peaks=obs_13c,
        formula="C8H8O3",
        engine="physics_fallback",
    )
    assert isinstance(diag["ood_diagnostics"], dict)
    assert "ood_high_epistemic" in diag["ood_diagnostics"]
