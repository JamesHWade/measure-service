"""Tests for first-principles DFT GIAO shielding calibration and targeted OOD recalibration (#182)."""

from __future__ import annotations

import pytest

from measure_methods.nmr.dft_calibration import (
    CHESHIRE_SCALING_PRESETS,
    HARTREE_TO_KCAL_MOL,
    boltzmann_average_dft_conformers,
    export_dft_giao_inputs,
    parse_gaussian_giao_shieldings,
    parse_orca_giao_shieldings,
    recalibrate_simulation_with_dft_shieldings,
    scale_giao_shielding_to_shift,
)
from measure_methods.nmr.forward import simulate_nmr_1d_2d
from measure_methods.nmr.isolation import audit_no_network_or_db_imports
from measure_methods.nmr.solvents import resolve_solvent


def test_dft_calibration_preserves_blind_ast_isolation():
    assert audit_no_network_or_db_imports() == []


def test_cheshire_linear_scaling_and_tms_referencing():
    preset = CHESHIRE_SCALING_PRESETS["mpw1pw91_6311gdp_smd_cdcl3"]
    # Exact formula: delta = (intercept - sigma) / (-slope)
    sigma_c = 120.0
    expected_c = (preset["intercept_13c"] - sigma_c) / (-preset["slope_13c"])
    assert scale_giao_shielding_to_shift(sigma_c, nucleus="13C") == pytest.approx(
        expected_c, rel=1e-6
    )

    sigma_h = 24.5
    expected_h = (preset["intercept_1h"] - sigma_h) / (-preset["slope_1h"])
    assert scale_giao_shielding_to_shift(sigma_h, nucleus="1H") == pytest.approx(
        expected_h, rel=1e-6
    )

    # Custom linear scaling and direct TMS reference
    assert scale_giao_shielding_to_shift(
        100.0, nucleus="C", preset=None, slope=-1.05, intercept=186.0
    ) == pytest.approx((186.0 - 100.0) / 1.05)
    assert scale_giao_shielding_to_shift(
        125.0, nucleus="13C", tms_shielding_ppm=190.0
    ) == pytest.approx(65.0)

    # Validation guards reject positive slopes, unknown presets, and non-finite inputs
    with pytest.raises(ValueError, match="strictly negative"):
        scale_giao_shielding_to_shift(100.0, nucleus="13C", slope=1.05, intercept=186.0)
    with pytest.raises(ValueError, match="Unknown CHESHIRE scaling preset"):
        scale_giao_shielding_to_shift(100.0, nucleus="13C", preset="nonexistent")
    with pytest.raises(ValueError, match="Non-finite"):
        scale_giao_shielding_to_shift(float("nan"), nucleus="13C")


def test_boltzmann_average_dft_conformers_and_log_parsers():
    # Exact kcal/mol vs Hartree unit equivalence
    confs_kcal = [
        {"energy": 0.0, "shieldings": {0: 120.0, 1: 165.0}},
        {"energy": 0.59248, "shieldings": {0: 130.0, 1: 165.0}},
    ]
    confs_ha = [
        {"energy": -155.0, "shieldings": {0: 120.0, 1: 165.0}},
        {"energy": -155.0 + 0.59248 / HARTREE_TO_KCAL_MOL, "shieldings": {0: 130.0, 1: 165.0}},
    ]
    avg_k, w_k = boltzmann_average_dft_conformers(confs_kcal, energy_unit="kcal_mol")
    avg_h, w_h = boltzmann_average_dft_conformers(confs_ha, energy_unit="hartree")
    assert w_k == pytest.approx(w_h, abs=1e-6)
    assert avg_k[0] == pytest.approx(avg_h[0], abs=1e-6)
    assert avg_k[1] == pytest.approx(165.0, abs=1e-6)
    # Lower-energy conformer dominates (~73% vs ~27% at ΔE = RT)
    assert w_k[0] > 0.70 and w_k[1] < 0.30

    # Partial or empty conformer shielding maps fail closed instead of silently renormalizing
    with pytest.raises(ValueError, match="Inconsistent DFT atom coverage"):
        boltzmann_average_dft_conformers(
            [
                {"energy": 0.0, "shieldings": {0: 120.0, 1: 165.0}},
                {"energy": 0.5, "shieldings": {0: 130.0}},
            ]
        )
    with pytest.raises(ValueError, match="empty shielding map"):
        boltzmann_average_dft_conformers([{"energy": 0.0, "shieldings": {}}])

    gaussian_log = """
 SCF GIAO Magnetic shielding tensor (ppm):
     1  C    Isotropic =   125.4321   Anisotropy =    42.1000
     2  C    Isotropic =   167.8900   Anisotropy =    15.2000
     3  O    Isotropic =   310.1000   Anisotropy =    60.0000
     4  H    Isotropic =    28.1200   Anisotropy =     7.5000
    """
    g_map = parse_gaussian_giao_shieldings(gaussian_log)
    assert g_map == {0: 125.4321, 1: 167.89, 2: 310.1, 3: 28.12}

    orca_log = """
 --------------
 CHEMICAL SHIELDING SUMMARY (ppm)
 --------------

  Nucleus  Element    Isotropic     Anisotropy
  -------  -------  ------------   ------------
       0     C          125.432         42.100
       1     C          167.890         15.200
       3     H           28.120          7.500

    """
    o_map = parse_orca_giao_shieldings(orca_log)
    assert o_map == {0: 125.432, 1: 167.89, 3: 28.12}


@pytest.mark.nmr_backend
def test_export_dft_giao_inputs_and_targeted_ood_recalibration():
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")

    # 1. Export ORCA & Gaussian GIAO decks for a cyclic guanidine/imine
    smi = "CN1CCN=C1N"  # cyclic 2-aminoimidazoline / guanidine motif
    orca_decks = export_dft_giao_inputs(smi, solvent_name="CDCl3", program="orca", n_conformers=2)
    assert orca_decks["observed_measurement"] is False
    assert orca_decks["charge"] == 0
    assert orca_decks["multiplicity"] == 1
    assert len(orca_decks["conformer_inputs"]) == 2
    assert "CPCM(Chloroform)" in orca_decks["conformer_inputs"][0]["input_text"]
    assert "%eprnmr" in orca_decks["conformer_inputs"][0]["input_text"]

    gauss_decks = export_dft_giao_inputs(
        smi, solvent_name="DMSO-d6", program="gaussian", n_conformers=1
    )
    assert gauss_decks["observed_measurement"] is False
    assert "scrf=(smd,solvent=dmso)" in gauss_decks["conformer_inputs"][0]["input_text"]

    # Acetone-d6 and Pyridine-d5 aliases resolve to canonical keys in both ORCA and Gaussian tables
    for alias, orca_kw, gauss_kw in (
        ("acetone-d6", "CPCM(Acetone)", "scrf=(smd,solvent=acetone)"),
        ("C5D5N", "CPCM(Pyridine)", "scrf=(smd,solvent=pyridine)"),
    ):
        d_orca = export_dft_giao_inputs(smi, solvent_name=alias, program="orca", n_conformers=1)
        d_gauss = export_dft_giao_inputs(
            smi, solvent_name=alias, program="gaussian", n_conformers=1
        )
        assert orca_kw in d_orca["conformer_inputs"][0]["input_text"]
        assert gauss_kw in d_gauss["conformer_inputs"][0]["input_text"]

    # 2. Targeted OOD recalibration updates ONLY high-epistemic-std groups and locks 2D coords
    cdcl3, _ = resolve_solvent("CDCl3")
    base_sim = simulate_nmr_1d_2d("CCO", solvent=cdcl3, engine="physics_fallback", include_2d=True)
    # Tag one 13C group (CH2, atom 1) as high-epistemic-std OOD and the other (CH3, atom 0) as crisp
    for grp in base_sim["predicted_13c"]:
        grp["epistemic_std_ppm"] = 2.8 if 1 in grp["atom_indices"] else 0.4
    for grp in base_sim["predicted_1h"]:
        grp["epistemic_std_ppm"] = 0.05

    # Supply DFT shieldings for both carbons: atom 1 (~58.3 ppm) and atom 0 (~18.4 ppm)
    recal_ood = recalibrate_simulation_with_dft_shieldings(
        "CCO",
        base_sim,
        [{"energy": 0.0, "shieldings": {0: 167.14, 1: 125.12}}],
        solvent_name="CDCl3",
        mode="ood_only",
        epistemic_std_threshold_13c=1.5,
    )
    assert recal_ood["observed_measurement"] is False
    prov = recal_ood["dft_calibration_provenance"]
    assert prov["n_recalibrated_13c_groups"] == 1
    assert prov["n_recalibrated_1h_groups"] == 0

    by_atom_13c = {g["atom_indices"][0]: g for g in recal_ood["predicted_13c"]}
    assert by_atom_13c[1]["shift_source"] == "dft_giao"
    assert by_atom_13c[1]["shift_ppm"] == pytest.approx((186.5242 - 125.12) / 1.0533, abs=1e-2)
    assert "epistemic_std_ppm" not in by_atom_13c[1]
    assert by_atom_13c[1]["pre_dft_epistemic_std_ppm"] == pytest.approx(2.8)
    # Crisp methyl carbon was NOT overwritten in ood_only mode and retains its neural std
    assert "shift_source" not in by_atom_13c[0]
    assert by_atom_13c[0]["epistemic_std_ppm"] == pytest.approx(0.4)

    # Coordinate-locked 2D HSQC cross-peak updated identically to the recalibrated 13C shift
    hsqc_c_shifts = {round(pk["f1_13c_ppm"], 3) for pk in recal_ood["correlations_2d"]["hsqc"]}
    assert by_atom_13c[1]["shift_ppm"] in hsqc_c_shifts

    # Full mode recalibrates both carbons and emits solvent mismatch warning for DMSO-d6
    recal_full = recalibrate_simulation_with_dft_shieldings(
        "CCO",
        base_sim,
        [{"energy": 0.0, "shieldings": {0: 167.14, 1: 125.12}}],
        solvent_name="DMSO-d6",
        mode="full",
    )
    assert recal_full["dft_calibration_provenance"]["n_recalibrated_13c_groups"] == 2
    assert any(
        "parameterized for" in w for w in recal_full["dft_calibration_provenance"]["warnings"]
    )

    # 3. Recalibration preserves existing 4J W-coupling HMBC topology when include_4j_w=True
    sim_4j = simulate_nmr_1d_2d(
        "Cc1ccccc1", solvent=cdcl3, engine="physics_fallback", include_2d=True, include_4j_w=True
    )
    orig_4j_hmbc = [pk for pk in sim_4j["correlations_2d"]["hmbc"] if pk.get("n_bonds") == 4]
    assert len(orig_4j_hmbc) > 0
    recal_4j = recalibrate_simulation_with_dft_shieldings(
        "Cc1ccccc1",
        sim_4j,
        [{"energy": 0.0, "shieldings": {0: 164.0}}],
        solvent_name="CDCl3",
        mode="full",
    )
    new_4j_hmbc = [pk for pk in recal_4j["correlations_2d"]["hmbc"] if pk.get("n_bonds") == 4]
    assert len(new_4j_hmbc) == len(orig_4j_hmbc)

    # 4. Per-nucleus provenance records mixed preset + custom/TMS calibration accurately
    recal_mixed = recalibrate_simulation_with_dft_shieldings(
        "CCO",
        base_sim,
        [{"energy": 0.0, "shieldings": {0: 167.14, 1: 125.12, 3: 30.6, 4: 30.6, 5: 30.6}}],
        solvent_name="CDCl3",
        mode="full",
        tms_shielding_1h_ppm=31.9,
    )
    m_prov = recal_mixed["dft_calibration_provenance"]
    assert m_prov["preset"] is None
    assert m_prov["calibration"]["13c"]["method"] == "cheshire_preset"
    assert m_prov["calibration"]["13c"]["preset"] == "mpw1pw91_6311gdp_smd_cdcl3"
    assert m_prov["calibration"]["1h"]["method"] == "tms_reference"
    assert m_prov["calibration"]["1h"]["tms_shielding_ppm"] == pytest.approx(31.9)
    recal_h_groups = [g for g in recal_mixed["predicted_1h"] if g.get("shift_source") == "dft_giao"]
    assert len(recal_h_groups) == 1
    assert "epistemic_std_ppm" not in recal_h_groups[0]
    assert recal_h_groups[0]["pre_dft_epistemic_std_ppm"] == pytest.approx(0.05)
