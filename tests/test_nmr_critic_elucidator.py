"""Tests for atom-localized NMR residual critic, refinement operators, and MCP tools (#151)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from measure_methods.nmr.elucidator import (
    diagnose_candidate_residuals,
    elucidate_closed_loop,
    propose_structural_refinements,
)
from measure_methods.nmr.isolation import audit_no_network_or_db_imports
from measure_methods.nmr.scoring import _candidate_score, align_1h_hungarian
from measure_service import nmr_sessions, server
from measure_service.storage import connect


def test_elucidator_preserves_blind_ast_isolation():
    assert audit_no_network_or_db_imports() == []


@pytest.mark.nmr_backend
def test_heteroscedastic_epistemic_weighted_1h_mae_downweights_uncertain_atoms():
    pytest.importorskip("scipy")
    obs = [
        {"shift_ppm": 9.15, "multiplicity": "br s", "integral_h": 1.0},
        {"shift_ppm": 7.35, "multiplicity": "d", "integral_h": 2.0},
        {"shift_ppm": 2.00, "multiplicity": "s", "integral_h": 3.0},
    ]
    preds = [
        {
            "group_id": "H_OH",
            "shift_ppm": 3.50,
            "n_protons": 1,
            "multiplicity": "br s",
            "is_labile": True,
            "epistemic_std_ppm": 2.50,
            "parent_atom_indices": [8],
        },
        {
            "group_id": "H_Ar",
            "shift_ppm": 7.36,
            "n_protons": 2,
            "multiplicity": "d",
            "is_labile": False,
            "epistemic_std_ppm": 0.04,
            "parent_atom_indices": [5, 10],
        },
        {
            "group_id": "H_Me",
            "shift_ppm": 2.02,
            "n_protons": 3,
            "multiplicity": "s",
            "is_labile": False,
            "epistemic_std_ppm": 0.03,
            "parent_atom_indices": [0],
        },
    ]
    aligned = align_1h_hungarian(obs, preds)
    assert aligned["mae_ppm"] > 1.5
    # Uncertain labile OH is heavily downweighted relative to crisp 0.03-0.04 ppm C-H predictions
    assert aligned["weighted_mae_ppm"] is not None
    assert aligned["weighted_mae_ppm"] < 0.25

    gates_ok = {"passed_constitutional": True, "passed_stereochemical": True}
    score = _candidate_score(gates_ok, aligned, {"mae_ppm": 0.20, "max_abs_error_ppm": 0.4})
    assert score > 90.0


@pytest.mark.nmr_backend
def test_propose_structural_refinements_covers_ring_ester_branching_and_heterocycle_operators():
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    from rdkit import Chem

    # 1. Aromatic ring positional swap: para-acetoxybenzoic acid -> aspirin (ortho)
    props_asp = propose_structural_refinements("CC(=O)Oc1ccc(C(=O)O)cc1", formula="C9H8O4")
    asp_iks = {p["inchikey_27"] for p in props_asp}
    assert Chem.MolToInchiKey(Chem.MolFromSmiles("CC(=O)Oc1ccccc1C(=O)O")) in asp_iks
    assert all(p["formula"] == "C9H8O4" for p in props_asp)

    # 2. Ester orientation flip: methyl propionate -> ethyl acetate
    props_ea = propose_structural_refinements("CCC(=O)OC", formula="C4H8O2")
    ea_iks = {p["inchikey_27"] for p in props_ea}
    assert Chem.MolToInchiKey(Chem.MolFromSmiles("CCOC(=O)C")) in ea_iks

    # 3. Alkyl branching rearrangement: n-butyl ibuprofen isomer -> ibuprofen (isobutyl)
    props_ibu = propose_structural_refinements("CCCCc1ccc(C(C)C(=O)O)cc1", formula="C13H18O2")
    ibu_iks = {p["inchikey_27"] for p in props_ibu}
    assert Chem.MolToInchiKey(Chem.MolFromSmiles("CC(C)Cc1ccc(C(C)C(=O)O)cc1")) in ibu_iks

    # 4. Heterocyclic N-alkyl shift: isocaffeine (1,3,9) -> caffeine (1,3,7)
    props_caf = propose_structural_refinements("Cn1cnc2c1n(C)c(=O)n(C)c2=O", formula="C8H10N4O2")
    caf_iks = {p["inchikey_27"] for p in props_caf}
    assert Chem.MolToInchiKey(Chem.MolFromSmiles("Cn1cnc2c1c(=O)n(C)c(=O)n2C")) in caf_iks

    # 5. Heterocyclic ring carbonyl/O rearrangement: chromone -> coumarin
    props_cou = propose_structural_refinements("O=c1ccoc2ccccc12", formula="C9H6O2")
    cou_iks = {p["inchikey_27"] for p in props_cou}
    assert Chem.MolToInchiKey(Chem.MolFromSmiles("O=c1ccc2ccccc2o1")) in cou_iks


@pytest.mark.nmr_backend
def test_diagnose_and_closed_loop_critic_recovers_ethyl_acetate_from_wrong_seed():
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    from rdkit import Chem

    peaks_1h = [
        {"shift_ppm": 4.12, "multiplicity": "q", "integral_h": 2.0},
        {"shift_ppm": 2.05, "multiplicity": "s", "integral_h": 3.0},
        {"shift_ppm": 1.26, "multiplicity": "t", "integral_h": 3.0},
    ]
    peaks_13c = [171.1, 60.4, 21.0, 14.2]
    hsqc_plane = [
        {
            "plane_id": "ea_hsqc",
            "experiment": "HSQC",
            "sign_convention": "edited_ch_pos_ch2_neg",
            "status": "acquired",
            "cross_peaks": [
                {"f2_ppm": 4.12, "f1_ppm": 60.4, "sign": -1},
                {"f2_ppm": 2.05, "f1_ppm": 21.0, "sign": +1},
                {"f2_ppm": 1.26, "f1_ppm": 14.2, "sign": +1},
            ],
        }
    ]

    diag = diagnose_candidate_residuals(
        "CCC(=O)OC",
        solvent_name="CDCl3",
        formula="C4H8O2",
        experimental_1h_peaks=peaks_1h,
        experimental_13c_peaks=peaks_13c,
        measured_2d_planes=hsqc_plane,
        ir_evidence={
            "status": "acquired",
            "modality": "ftir",
            "bands": [{"wavenumber_cm1": 1742.0, "intensity": "strong"}],
            "confirmed_absent_groups": ["ester_co_single"],
        },
        engine="physics_fallback",
    )
    assert diag["passed_constitutional"] is True
    ops = [h["operator"] for h in diag["actionable_hypotheses"]]
    assert "ester_orientation_flip" in ops
    assert len(diag["worst_13c_outliers"]) >= 1
    assert diag["worst_13c_outliers"][0]["dept_type"] is not None
    assert len(diag["worst_13c_outliers"][0]["atom_indices"]) >= 1
    assert len(diag["ir_conflicts"]) >= 1
    assert diag["ir_conflicts"][0]["verdict"] in {
        "contradicted_missing_band",
        "contradicted_unexpected_band",
    }

    # Closed-loop critic starts ONLY from wrong isomer methyl propionate (CCC(=O)OC)
    # and recovers ethyl acetate (CCOC(=O)C) autonomously.
    loop = elucidate_closed_loop(
        seed_structures=[{"label": "wrong_ester", "structure": "CCC(=O)OC"}],
        formula="C4H8O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=peaks_1h,
        experimental_13c_peaks=peaks_13c,
        measured_2d_planes=hsqc_plane,
        engine="physics_fallback",
        max_rounds=2,
        beam_width=2,
    )
    assert loop["blind_isolation"] is True
    assert loop["score_gain"] > 15.0
    assert Chem.MolToInchiKey(Chem.MolFromSmiles(loop["final_top1_smiles"])) == Chem.MolToInchiKey(
        Chem.MolFromSmiles("CCOC(=O)C")
    )
    assert loop["verdict"]["leaderboard"][0]["refinement_lineage"]["round"] >= 1


@pytest.mark.nmr_backend
def test_mcp_critic_tools_end_to_end_and_strict_specimen_validation(tmp_path, monkeypatch):
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")

    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "data"))
    connect().close()
    owner = "local"

    # Register specimen-linked edited-HSQC plane for ethyl acetate
    pl = nmr_sessions.register_2d_nmr_plane(
        owner,
        nmr_sessions.NMRRegister2DPlaneRequest(
            title="Synthetic ethyl acetate edited HSQC",
            specimen_id="spec-ea-critic",
            experiment="HSQC",
            f2_nucleus="1H",
            f1_nucleus="13C",
            sign_convention="edited_ch_pos_ch2_neg",
            solvent="CDCl3",
            cross_peaks=[
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=4.12, f1_ppm=60.4, sign=-1),
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=2.05, f1_ppm=21.0, sign=+1),
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=1.26, f1_ppm=14.2, sign=+1),
            ],
        ),
    )
    plane_id = pl["plane_id"]

    ctx = SimpleNamespace(request_context=SimpleNamespace(request=None))
    # 1. Diagnose residuals via MCP tool handler linked to owned 2D plane
    diag_resp = asyncio.run(
        server.measurement_nmr_diagnose_residuals(
            nmr_sessions.NMRDiagnoseResidualsRequest(
                structure="CCC(=O)OC",
                formula="C4H8O2",
                solvent="CDCl3",
                specimen_id="spec-ea-critic",
                experimental_1h_peaks=[
                    nmr_sessions.NMR1HPeak(shift_ppm=4.12, multiplicity="q", integral_h=2.0),
                    nmr_sessions.NMR1HPeak(shift_ppm=2.05, multiplicity="s", integral_h=3.0),
                    nmr_sessions.NMR1HPeak(shift_ppm=1.26, multiplicity="t", integral_h=3.0),
                ],
                experimental_13c_peaks=[171.1, 60.4, 21.0, 14.2],
                plane_2d_ids=[plane_id],
                engine="physics_fallback",
            ),
            ctx,
        )
    )
    assert diag_resp["evidence_kind"] == "nmr_residual_diagnosis"
    assert diag_resp["observed_measurement"] is False
    assert diag_resp["provenance"]["linked_evidence"]["specimen_id"] == "spec-ea-critic"
    assert diag_resp["result"]["passed_constitutional"] is True

    # 2. Closed-loop candidate refinement via MCP tool handler recovers ethyl acetate
    ref_resp = asyncio.run(
        server.measurement_nmr_refine_candidates(
            nmr_sessions.NMRRefineCandidatesRequest(
                seed_structures=[
                    nmr_sessions.NMRCandidateInput(label="wrong_ester", structure="CCC(=O)OC")
                ],
                formula="C4H8O2",
                solvent="CDCl3",
                specimen_id="spec-ea-critic",
                experimental_1h_peaks=[
                    nmr_sessions.NMR1HPeak(shift_ppm=4.12, multiplicity="q", integral_h=2.0),
                    nmr_sessions.NMR1HPeak(shift_ppm=2.05, multiplicity="s", integral_h=3.0),
                    nmr_sessions.NMR1HPeak(shift_ppm=1.26, multiplicity="t", integral_h=3.0),
                ],
                experimental_13c_peaks=[171.1, 60.4, 21.0, 14.2],
                plane_2d_ids=[plane_id],
                engine="physics_fallback",
                max_rounds=2,
                beam_width=2,
            ),
            ctx,
        )
    )
    assert ref_resp["evidence_kind"] == "nmr_closed_loop_refinement"
    assert ref_resp["observed_measurement"] is False
    assert ref_resp["result"]["score_gain"] > 15.0
    assert json.dumps(ref_resp)

    # 3. Duplicate plane IDs and specimen mismatches are rejected cleanly
    with pytest.raises(ValidationError, match="duplicate"):
        nmr_sessions.NMRDiagnoseResidualsRequest(
            structure="CCOC(=O)C",
            solvent="CDCl3",
            specimen_id="spec-ea-critic",
            plane_2d_ids=[plane_id, plane_id],
        )
    with pytest.raises(ValueError, match="Specimen linkage mismatch"):
        nmr_sessions.refine_nmr_candidates(
            owner,
            nmr_sessions.NMRRefineCandidatesRequest(
                seed_structures=[nmr_sessions.NMRCandidateInput(label="ea", structure="CCOC(=O)C")],
                solvent="CDCl3",
                specimen_id="spec-wrong",
                plane_2d_ids=[plane_id],
            ),
        )


@pytest.mark.nmr_backend
def test_elucidate_closed_loop_preserves_unnamed_molblock_header_lines():
    Chem = pytest.importorskip("rdkit.Chem")
    pytest.importorskip("scipy")

    # Chem.MolToMolBlock() emits a leading blank title line ("\n     RDKit...") which
    # is part of the positional V2000 header and must not be stripped away.
    wrong_seed_mol = Chem.MolFromSmiles("CCC(=O)OC")  # methyl propanoate
    molblock = Chem.MolToMolBlock(wrong_seed_mol)
    assert molblock.startswith("\n")

    for fmt in ("molblock", "auto"):
        res = elucidate_closed_loop(
            seed_structures=[{"label": "seed_mb", "structure": molblock, "input_format": fmt}],
            solvent_name="CDCl3",
            formula="C4H8O2",
            experimental_1h_peaks=[
                {"shift_ppm": 4.12, "multiplicity": "q", "integral_h": 2.0},
                {"shift_ppm": 2.04, "multiplicity": "s", "integral_h": 3.0},
                {"shift_ppm": 1.26, "multiplicity": "t", "integral_h": 3.0},
            ],
            experimental_13c_peaks=[171.1, 60.4, 21.0, 14.2],
            engine="physics_fallback",
            max_rounds=2,
            beam_width=2,
        )
        assert res["initial_top1_smiles"] == "CCC(=O)OC"
        assert res["final_top1_smiles"] == "CCOC(C)=O"
        assert res["score_gain"] > 10.0
        seed_rows = [r for r in res["verdict"]["leaderboard"] if "seed_mb" in r["aliases"]]
        assert len(seed_rows) == 1
        assert seed_rows[0]["refinement_lineage"]["mutation_operator"] == "seed"


@pytest.mark.nmr_backend
def test_charged_seed_refinement_normalizes_formulas_consistently():
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")

    # Protonated n-butylammonium C4H12N+ vs isobutylammonium / sec-butylammonium isomers
    seed = "CCCC[NH3+]"
    for form_in in ("[C4H12N]+", "C4H12N+", None):
        props = propose_structural_refinements(seed, formula=form_in, max_proposals=16)
        assert len(props) >= 1
        assert all(p["formula"] == "[C4H12N]+" for p in props)

    # Closed-loop refinement with a charged seed and omitted formula must explore neighbors
    # rather than rejecting all proposals on C4H12N+ vs [C4H12N]+ mismatch.
    res = elucidate_closed_loop(
        seed_structures=[{"label": "n_butylammonium", "structure": seed}],
        solvent_name="D2O",
        formula=None,
        experimental_1h_peaks=[
            {"shift_ppm": 2.95, "multiplicity": "t", "integral_h": 2.0},
            {"shift_ppm": 1.60, "multiplicity": "m", "integral_h": 2.0},
            {"shift_ppm": 1.35, "multiplicity": "m", "integral_h": 2.0},
            {"shift_ppm": 0.90, "multiplicity": "t", "integral_h": 3.0},
        ],
        experimental_13c_peaks=[39.5, 29.2, 19.4, 13.1],
        engine="physics_fallback",
        max_rounds=1,
        beam_width=1,
    )
    assert res["n_total_candidates"] >= 2

    # Doubly charged RDKit formula string ("C4H14N2+2") normalizes cleanly in both
    # proposal generation and closed-loop diagnosis when formula is omitted.
    props_2plus = propose_structural_refinements(
        "[NH3+]CCCC[NH3+]", formula="C4H14N2+2", max_proposals=16
    )
    assert len(props_2plus) >= 1
    assert all(p["formula"] == "[C4H14N2]2+" for p in props_2plus)

    res_2plus = elucidate_closed_loop(
        seed_structures=[{"label": "diaminobutane_2plus", "structure": "[NH3+]CCCC[NH3+]"}],
        solvent_name="D2O",
        formula=None,
        experimental_1h_peaks=[
            {"shift_ppm": 3.05, "multiplicity": "t", "integral_h": 4.0},
            {"shift_ppm": 1.75, "multiplicity": "m", "integral_h": 4.0},
        ],
        experimental_13c_peaks=[39.5, 24.5],
        engine="physics_fallback",
        max_rounds=1,
        beam_width=1,
    )
    assert res_2plus["n_total_candidates"] >= 2
    assert res_2plus["final_diagnosis"] is not None


@pytest.mark.nmr_backend
def test_elucidate_closed_loop_clears_convergence_when_later_round_improves(monkeypatch):
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    from measure_methods.nmr import elucidator as el_mod

    # Simulate round 0 (score 50), round 1 (no gain, still score 50, leaves unexpanded
    # beam candidate), and round 2 (improves to score 90 right at max_rounds=2).
    # converged MUST be False because the loop terminated on max_rounds after an improvement.
    call_idx = {"n": 0}

    def _fake_verify(**kwargs):
        call_idx["n"] += 1
        cands = kwargs["candidates"]
        if call_idx["n"] == 1:
            rows = [
                {
                    "label": "s1",
                    "aliases": ["s1"],
                    "input_structure": cands[0]["structure"],
                    "level2_smiles": "CCCCO",
                    "inchikey_27": "IK-1",
                    "formula": "C4H10O",
                    "score": 50.0,
                    "passed_constitutional": True,
                }
            ]
        elif call_idx["n"] == 2:
            rows = [
                {
                    "label": "s1",
                    "aliases": ["s1"],
                    "input_structure": "CCCCO",
                    "level2_smiles": "CCCCO",
                    "inchikey_27": "IK-1",
                    "formula": "C4H10O",
                    "score": 50.0,
                    "passed_constitutional": True,
                },
                {
                    "label": "r1_prop",
                    "aliases": ["r1_prop"],
                    "input_structure": "CC(C)CO",
                    "level2_smiles": "CC(C)CO",
                    "inchikey_27": "IK-2",
                    "formula": "C4H10O",
                    "score": 49.0,
                    "passed_constitutional": True,
                },
            ]
        else:
            rows = [
                {
                    "label": "r2_best",
                    "aliases": ["r2_best"],
                    "input_structure": "CCC(C)O",
                    "level2_smiles": "CCC(C)O",
                    "inchikey_27": "IK-3",
                    "formula": "C4H10O",
                    "score": 90.0,
                    "passed_constitutional": True,
                }
            ]
        return {
            "n_candidates": len(rows),
            "confidence_tier": "high_confidence" if rows[0]["score"] >= 80 else "ambiguous",
            "abstain": False,
            "leaderboard": rows,
        }

    def _fake_propose(smi, **kwargs):
        if smi == "CCCCO":
            return [
                {
                    "structure": "CC(C)CO",
                    "inchikey_27": "IK-2",
                    "mutation_operator": "alkyl_branch",
                    "parent_smiles": smi,
                }
            ]
        return [
            {
                "structure": "CCC(C)O",
                "inchikey_27": "IK-3",
                "mutation_operator": "alkyl_branch",
                "parent_smiles": smi,
            }
        ]

    monkeypatch.setattr(el_mod, "verify_candidate_pool", _fake_verify)
    monkeypatch.setattr(el_mod, "propose_structural_refinements", _fake_propose)
    monkeypatch.setattr(el_mod, "diagnose_candidate_residuals", lambda *a, **kw: {"ok": True})

    out = el_mod.elucidate_closed_loop(
        seed_structures=[{"label": "s1", "structure": "CCCCO"}],
        solvent_name="CDCl3",
        formula="C4H10O",
        experimental_1h_peaks=[],
        experimental_13c_peaks=[60.0],
        max_rounds=2,
        beam_width=2,
    )
    assert out["n_rounds"] == 2
    assert out["final_top1_smiles"] == "CCC(C)O"
    assert out["score_gain"] == pytest.approx(40.0)
    assert out["converged"] is False


@pytest.mark.nmr_backend
def test_elucidate_closed_loop_defers_budget_blocked_beam_candidate_to_next_round(monkeypatch):
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    from measure_methods.nmr import elucidator as el_mod

    # With beam_width=2 and max_proposals_per_round=1, seed_a consumes the round-1
    # budget with a non-improving neighbor; seed_b must stay unexpanded so round 2
    # explores seed_b and recovers the winning isomer instead of stopping prematurely.
    scores_by_smi = {
        "CCCCO": 60.0,  # seed_a (rank 1 initially)
        "CCCOC": 55.0,  # seed_b (rank 2 initially, blocked in round 1)
        "CC(C)CO": 50.0,  # poor neighbor 1 of seed_a
        "CC(C)OC": 48.0,  # poor neighbor 2 of seed_a (causes budget truncation)
        "CCC(C)O": 95.0,  # winning neighbor of seed_b
    }
    iks_by_smi = {
        "CCCCO": "IK-SEED-A",
        "CCCOC": "IK-SEED-B",
        "CC(C)CO": "IK-BAD-A1",
        "CC(C)OC": "IK-BAD-A2",
        "CCC(C)O": "IK-WIN-B1",
    }

    def _fake_verify(**kwargs):
        rows = []
        for item in kwargs["candidates"]:
            smi = item["structure"]
            rows.append(
                {
                    "label": item["label"],
                    "aliases": [item["label"]],
                    "input_structure": smi,
                    "level2_smiles": smi,
                    "inchikey_27": iks_by_smi[smi],
                    "formula": "C4H10O",
                    "score": scores_by_smi[smi],
                    "passed_constitutional": True,
                }
            )
        rows.sort(key=lambda r: -r["score"])
        return {
            "n_candidates": len(rows),
            "confidence_tier": "high_confidence" if rows[0]["score"] >= 80 else "ambiguous",
            "abstain": False,
            "leaderboard": rows,
        }

    def _fake_propose(smi, **kwargs):
        if smi == "CCCCO":
            return [
                {
                    "structure": "CC(C)CO",
                    "inchikey_27": "IK-BAD-A1",
                    "mutation_operator": "alkyl_branch",
                    "parent_smiles": smi,
                },
                {
                    "structure": "CC(C)OC",  # second distinct neighbor triggers budget truncation
                    "inchikey_27": "IK-BAD-A2",
                    "mutation_operator": "alkyl_branch",
                    "parent_smiles": smi,
                },
            ]
        if smi == "CCCOC":
            return [
                {
                    "structure": "CCC(C)O",
                    "inchikey_27": "IK-WIN-B1",
                    "mutation_operator": "alkyl_branch",
                    "parent_smiles": smi,
                }
            ]
        return []

    monkeypatch.setattr(el_mod, "verify_candidate_pool", _fake_verify)
    monkeypatch.setattr(el_mod, "propose_structural_refinements", _fake_propose)
    monkeypatch.setattr(el_mod, "diagnose_candidate_residuals", lambda *a, **kw: {"ok": True})

    out = el_mod.elucidate_closed_loop(
        seed_structures=[
            {"label": "seed_a", "structure": "CCCCO"},
            {"label": "seed_b", "structure": "CCCOC"},
        ],
        solvent_name="CDCl3",
        formula="C4H10O",
        experimental_1h_peaks=[],
        experimental_13c_peaks=[60.0],
        max_rounds=2,
        beam_width=2,
        max_proposals_per_round=1,
    )
    assert out["n_rounds"] == 2
    assert out["final_top1_smiles"] == "CCC(C)O"
    assert out["score_gain"] == pytest.approx(35.0)
    assert out["converged"] is False


@pytest.mark.nmr_backend
def test_propose_filters_visited_before_truncation_so_later_neighbors_are_reached():
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")

    # Seed with >4 deterministic formula-preserving neighbors: excluding the first two
    # batches must reveal the 5th+ neighbor rather than re-returning the same top 4.
    seed_smi = "CCCCCCO"
    seed_formula = "C6H14O"
    all_props = propose_structural_refinements(seed_smi, formula=seed_formula, max_proposals=24)
    assert len(all_props) >= 5
    first_two = all_props[:2]
    next_two = propose_structural_refinements(
        seed_smi,
        formula=seed_formula,
        max_proposals=2,
        exclude_inchikeys={p["inchikey_27"] for p in first_two},
        exclude_smiles={p["structure"] for p in first_two},
    )
    assert len(next_two) == 2
    assert {p["inchikey_27"] for p in next_two}.isdisjoint({p["inchikey_27"] for p in first_two})
    fifth_batch = propose_structural_refinements(
        seed_smi,
        formula=seed_formula,
        max_proposals=2,
        exclude_inchikeys={p["inchikey_27"] for p in all_props[:4]},
        exclude_smiles={p["structure"] for p in all_props[:4]},
    )
    assert len(fifth_batch) >= 1
    assert fifth_batch[0]["inchikey_27"] == all_props[4]["inchikey_27"]

    # Closed-loop refinement with beam_width=1, max_proposals_per_round=2 over 3 rounds
    # must reach at least 6 total unique neighbors instead of stopping at 4.
    res = elucidate_closed_loop(
        seed_structures=[{"label": "hexanol", "structure": seed_smi}],
        solvent_name="CDCl3",
        formula=seed_formula,
        experimental_1h_peaks=[{"shift_ppm": 3.50, "multiplicity": "m"}],
        experimental_13c_peaks=[70.0, 30.0, 20.0],
        engine="physics_fallback",
        max_rounds=3,
        beam_width=1,
        max_proposals_per_round=2,
    )
    assert res["n_total_candidates"] >= 6


@pytest.mark.nmr_backend
def test_combining_1h_and_13c_spectra_rejects_unlinked_or_mismatched_specimens(
    tmp_path, monkeypatch
):
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")

    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "data"))
    connect().close()
    owner = "local"

    def _reg_1d(nucleus: str, specimen_id: str | None, peak_ppm: float) -> str:
        ppm = [peak_ppm + 0.5 - 0.01 * i for i in range(101)]
        intensity = [1.0 / (1.0 + ((x - peak_ppm) / 0.02) ** 2) for x in ppm]
        resp = nmr_sessions.register_1d_nmr_spectrum(
            owner,
            nmr_sessions.NMRRegister1DSpectrumRequest(
                title=f"Synthetic {nucleus} ({specimen_id})",
                nucleus=nucleus,
                frequency_mhz=500.0 if nucleus == "1H" else 125.7,
                solvent="CDCl3",
                specimen_id=specimen_id,
                ppm=ppm,
                intensity=intensity,
            ),
        )
        return resp["spectrum_id"]

    s1h_a = _reg_1d("1H", "spec-A", 2.05)
    s1h_none = _reg_1d("1H", None, 2.05)
    s13c_a = _reg_1d("13C", "spec-A", 21.0)
    s13c_b = _reg_1d("13C", "spec-B", 21.0)
    s13c_none = _reg_1d("13C", None, 21.0)

    # Matching non-empty specimen_id succeeds even when request.specimen_id is omitted
    diag_ok = nmr_sessions.diagnose_nmr_residuals(
        owner,
        nmr_sessions.NMRDiagnoseResidualsRequest(
            structure="CCOC(=O)C",
            formula="C4H8O2",
            solvent="CDCl3",
            spectrum_1h_id=s1h_a,
            spectrum_13c_id=s13c_a,
            engine="physics_fallback",
        ),
    )
    assert diag_ok["provenance"]["linked_evidence"]["specimen_id"] == "spec-A"

    common = dict(
        formula="C4H8O2", solvent="CDCl3", candidates=[{"label": "ea", "structure": "CCOC(=O)C"}]
    )
    verified = nmr_sessions.verify_and_record_nmr_session(
        owner, nmr_sessions.NMRVerifyRequest(**common, spectrum_1h_id=s1h_a, spectrum_13c_id=s13c_a)
    )
    spectra = verified["provenance"]["linked_spectra"]
    assert spectra["1H"]["specimen_id"] == spectra["13C"]["specimen_id"] == "spec-A"
    assert spectra["13C"]["source_sha256"]
    assert "inspection_id" in spectra["1H"]

    def evaluation_counts():
        with nmr_sessions.registry_connection(write=False) as con:
            return tuple(
                con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("nmr_sessions", "nmr_evaluations", "nmr_multimodal_evaluations")
            )

    counts = evaluation_counts()
    monkeypatch.setattr(
        nmr_sessions, "run_nmr_sidecar", lambda *_: pytest.fail("invalid pair reached sidecar")
    )
    # Partially unlinked (A + None, None + A), doubly unlinked (None + None), and
    # mismatched (A + B) must all fail closed for both diagnose and refine.
    for h_id, c_id in [
        (s1h_a, s13c_none),
        (s1h_none, s13c_a),
        (s1h_none, s13c_none),
        (s1h_a, s13c_b),
    ]:
        pair = dict(**common, spectrum_1h_id=h_id, spectrum_13c_id=c_id)
        if (h_id, c_id) != (s1h_none, s13c_none):
            with pytest.raises(ValueError, match="Specimen linkage mismatch"):
                nmr_sessions.verify_and_record_nmr_session(
                    owner, nmr_sessions.NMRVerifyRequest(**pair)
                )
        with pytest.raises(ValueError, match="Specimen linkage mismatch"):
            nmr_sessions.verify_and_record_nmr_multimodal(
                owner, nmr_sessions.NMRVerifyMultimodalRequest(**pair, specimen_id="spec-A")
            )
        with pytest.raises(ValueError, match="Specimen linkage mismatch"):
            nmr_sessions.consensus_rank_nmr_candidates(
                owner, nmr_sessions.NMRConsensusRankRequest(**pair)
            )
        assert evaluation_counts() == counts
        with pytest.raises(ValueError, match="Specimen linkage mismatch"):
            nmr_sessions.diagnose_nmr_residuals(
                owner,
                nmr_sessions.NMRDiagnoseResidualsRequest(
                    structure="CCOC(=O)C",
                    formula="C4H8O2",
                    solvent="CDCl3",
                    spectrum_1h_id=h_id,
                    spectrum_13c_id=c_id,
                    engine="physics_fallback",
                ),
            )
        with pytest.raises(ValueError, match="Specimen linkage mismatch"):
            nmr_sessions.refine_nmr_candidates(
                owner,
                nmr_sessions.NMRRefineCandidatesRequest(
                    seed_structures=[
                        nmr_sessions.NMRCandidateInput(label="ea", structure="CCOC(=O)C")
                    ],
                    formula="C4H8O2",
                    solvent="CDCl3",
                    spectrum_1h_id=h_id,
                    spectrum_13c_id=c_id,
                    engine="physics_fallback",
                    max_rounds=0,
                ),
            )


@pytest.mark.nmr_backend
def test_multi_ring_scaffold_refinement_operators_and_2d_guided_closed_loop():
    Chem = pytest.importorskip("rdkit.Chem")
    pytest.importorskip("scipy")

    # 1. Cross-ring substituent migration (diaryl ketone: 4-Cl-Ph-CO-2-Py -> Ph-CO-5-Cl-2-Py)
    props_cr = propose_structural_refinements(
        "O=C(c1ccc(Cl)cc1)c1ccccn1", max_proposals=40, include_stereoisomers=False
    )
    assert Chem.MolToInchiKey(Chem.MolFromSmiles("O=C(c1ccccc1)c1ccc(Cl)cn1")) in {
        p["inchikey_27"] for p in props_cr
    }

    # 2. 5-membered azole/benzazole heteroatom walks
    for seed, target in (
        ("c1ccc2[nH]cnc2c1", "c1ccc2[nH]ncc2c1"),  # benzimidazole -> indazole
        ("c1cocn1", "c1conc1"),  # oxazole -> isoxazole
        ("c1cscn1", "c1csnc1"),  # thiazole -> isothiazole
    ):
        props_az = propose_structural_refinements(
            seed, max_proposals=20, include_stereoisomers=False
        )
        assert Chem.MolToInchiKey(Chem.MolFromSmiles(target)) in {
            p["inchikey_27"] for p in props_az
        }

    # 3. Multi-ring unsymmetrical linker flips (sulfonamide, sulfonate, carbamate, benzyl ether, chalcone)
    for seed, target in (
        ("O=S(=O)(Nc1cccnc1)c1ccccc1", "O=S(=O)(Nc1ccccc1)c1cccnc1"),
        ("O=S(=O)(Oc1cccnc1)c1ccccc1", "O=S(=O)(Oc1ccccc1)c1cccnc1"),
        ("O=C(Nc1ccccc1)Oc1cccnc1", "O=C(Nc1cccnc1)Oc1ccccc1"),
        ("c1ccc(COc2cccnc2)cc1", "c1ccc(OCc2cccnc2)cc1"),
        ("O=C(/C=C/c1cccnc1)c1ccccc1", "O=C(/C=C/c1ccccc1)c1cccnc1"),
    ):
        props_lk = propose_structural_refinements(
            seed, max_proposals=40, include_stereoisomers=False
        )
        assert Chem.MolToInchiKey(Chem.MolFromSmiles(target)) in {
            p["inchikey_27"] for p in props_lk
        }

    # 4. Partially saturated fused bicycle walk (2-methylchromane -> 3-methylchromane)
    props_ch = propose_structural_refinements(
        "CC1CCc2ccccc2O1", max_proposals=30, include_stereoisomers=False
    )
    assert Chem.MolToInchiKey(Chem.MolFromSmiles("CC1COc2ccccc2C1")) in {
        p["inchikey_27"] for p in props_ch
    }

    # 5. Linear <-> angular polycyclic annulation shift (anthracene -> phenanthrene)
    props_an = propose_structural_refinements(
        "c1ccc2cc3ccccc3cc2c1", max_proposals=20, include_stereoisomers=False
    )
    assert Chem.MolToInchiKey(Chem.MolFromSmiles("c1ccc2c(c1)ccc1ccccc12")) in {
        p["inchikey_27"] for p in props_an
    }

    # 6. 2D HMBC-guided closed-loop search recovers target multi-ring benzyl ether orientation
    from measure_methods.nmr.forward import simulate_nmr_1d_2d
    from measure_methods.nmr.solvents import resolve_solvent

    cdcl3, _ = resolve_solvent("CDCl3")
    true_smi = "c1ccc(COc2cccnc2)cc1"  # 3-(benzyloxy)pyridine
    wrong_smi = "c1ccc(OCc2cccnc2)cc1"  # 3-(phenoxymethyl)pyridine
    sim_true = simulate_nmr_1d_2d(
        true_smi, solvent=cdcl3, engine="physics_fallback", include_2d=True
    )
    obs_1h = [
        {
            "shift_ppm": g["shift_ppm"],
            "multiplicity": g["multiplicity"],
            "integral_h": float(g["n_protons"]),
        }
        for g in sim_true["predicted_1h"]
    ]
    obs_13c = [float(g["shift_ppm"]) for g in sim_true["predicted_13c"]]
    hmbc_peaks = [
        {"f2_ppm": pk["f2_1h_ppm"], "f1_ppm": pk["f1_13c_ppm"]}
        for pk in sim_true["correlations_2d"]["hmbc"]
    ]
    diag = diagnose_candidate_residuals(
        wrong_smi,
        solvent_name="CDCl3",
        formula="C12H11NO",
        experimental_1h_peaks=obs_1h,
        experimental_13c_peaks=obs_13c,
        measured_2d_planes=[
            {"plane_id": "hmbc-1", "experiment": "HMBC", "cross_peaks": hmbc_peaks}
        ],
        engine="physics_fallback",
    )
    assert "multi_ring_linker_flip" in [h["operator"] for h in diag["actionable_hypotheses"]]

    loop = elucidate_closed_loop(
        seed_structures=[{"label": "wrong_linker", "structure": wrong_smi}],
        solvent_name="CDCl3",
        formula="C12H11NO",
        experimental_1h_peaks=obs_1h,
        experimental_13c_peaks=obs_13c,
        measured_2d_planes=[
            {"plane_id": "hmbc-1", "experiment": "HMBC", "cross_peaks": hmbc_peaks}
        ],
        engine="physics_fallback",
        max_rounds=2,
        beam_width=2,
        include_stereoisomers=False,
    )
    assert Chem.MolToInchiKey(Chem.MolFromSmiles(loop["final_top1_smiles"])) == Chem.MolToInchiKey(
        Chem.MolFromSmiles(true_smi)
    )
    assert loop["score_gain"] > 5.0
