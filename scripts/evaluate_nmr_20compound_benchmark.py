#!/usr/bin/env python3
"""20-compound frozen blind NMR elucidation benchmark comparing physics, 5-fold 3D NMRNet,
closed-loop residual refinement, and multimodal 1D+2D+MS/IR (#151).

Runs entirely offline under ``blind_file_isolation()`` with zero web or database
lookups. Evaluates:
  1. Forward 1H and 13C chemical-shift MAE (physics_fallback vs sota_5fold 5-fold 3D NMRNet)
     plus mean 5-fold epistemic uncertainty.
  2. Inverse 1D-only top-1 / top-3 exact match and Morgan Tanimoto similarity across
     20 chemically diverse organic / pharmaceutical / heterocyclic compounds with
     tight regioisomer, functional-group, and branching decoy pools.
  3. De novo closed-loop residual refinement starting ONLY from a wrong isomer seed
     (true structure omitted from round 0).
  4. Full multimodal elucidation (1D + 2D edited HSQC + HRMS + FTIR) plus 3 hard
     negative controls (omitted true structure, mixture resonance, co-eluting MS impurity).
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from measure_methods.nmr.elucidator import elucidate_closed_loop
from measure_methods.nmr.forward import simulate_nmr_1d_2d
from measure_methods.nmr.isolation import audit_no_network_or_db_imports, blind_file_isolation
from measure_methods.nmr.multimodal import (
    verify_multimodal_candidate_pool,
    wilson_interval,
)
from measure_methods.nmr.nmrnet import inspect_sota_5fold_checkpoints
from measure_methods.nmr.scoring import (
    align_1h_hungarian,
    align_13c_hungarian,
    verify_candidate_pool,
)
from measure_methods.nmr.solvents import resolve_solvent

# 20 frozen synthetic textbook-shift benchmark compounds spanning aromatics,
# heterocycles, esters, acids, amides, ketones, phenols, terpenes, halides,
# and multiple solvents (CDCl3, DMSO-d6, CD3OD, D2O).
FROZEN_20_CASES: tuple[dict[str, Any], ...] = (
    {
        "case_id": "01_aspirin",
        "true_label": "aspirin",
        "true_smiles": "CC(=O)Oc1ccccc1C(=O)O",
        "wrong_seed": "CC(=O)Oc1ccc(C(=O)O)cc1",
        "formula": "C9H8O4",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 8.07, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 7.60, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 7.34, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 7.12, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 2.34, "multiplicity": "s", "integral_h": 3.0},
        ],
        "peaks_13c": [170.2, 169.8, 151.1, 134.8, 132.4, 126.2, 124.0, 122.2, 21.1],
        "ir_bands": [
            {"wavenumber_cm1": 1755.0, "intensity": "strong"},
            {"wavenumber_cm1": 1690.0, "intensity": "strong"},
            {"wavenumber_cm1": 3000.0, "intensity": "broad"},
        ],
        "ir_absent": ["nitrile_or_alkyne"],
        "candidates": [
            {"label": "aspirin", "structure": "CC(=O)Oc1ccccc1C(=O)O"},
            {"label": "meta_aspirin", "structure": "CC(=O)Oc1cccc(C(=O)O)c1"},
            {"label": "para_aspirin", "structure": "CC(=O)Oc1ccc(C(=O)O)cc1"},
            {"label": "methyl_phthalic_ester", "structure": "COC(=O)c1ccccc1C(=O)O"},
        ],
    },
    {
        "case_id": "02_ibuprofen",
        "true_label": "ibuprofen",
        "true_smiles": "CC(C)Cc1ccc(C(C)C(=O)O)cc1",
        "wrong_seed": "CCCCc1ccc(C(C)C(=O)O)cc1",
        "formula": "C13H18O2",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.22, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 7.10, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 3.71, "multiplicity": "q", "integral_h": 1.0},
            {"shift_ppm": 2.45, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 1.85, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 1.50, "multiplicity": "d", "integral_h": 3.0},
            {"shift_ppm": 0.90, "multiplicity": "d", "integral_h": 6.0},
        ],
        "peaks_13c": [180.8, 140.9, 137.0, 129.4, 127.3, 45.0, 30.2, 22.4, 18.2],
        "hsqc": [
            {"f2_ppm": 7.22, "f1_ppm": 127.3, "sign": -1},
            {"f2_ppm": 7.10, "f1_ppm": 129.4, "sign": -1},
            {"f2_ppm": 3.71, "f1_ppm": 45.0, "sign": -1},
            {"f2_ppm": 2.45, "f1_ppm": 45.0, "sign": +1},
            {"f2_ppm": 1.85, "f1_ppm": 30.2, "sign": -1},
            {"f2_ppm": 1.50, "f1_ppm": 18.2, "sign": -1},
            {"f2_ppm": 0.90, "f1_ppm": 22.4, "sign": -1},
        ],
        "hsqc_sign": "edited_ch_neg_ch2_pos",
        "ir_bands": [
            {"wavenumber_cm1": 1720.0, "intensity": "strong"},
            {"wavenumber_cm1": 3180.0, "intensity": "broad"},
        ],
        "ir_absent": ["ester_co_single", "nitrile_or_alkyne"],
        "candidates": [
            {"label": "ibuprofen", "structure": "CC(C)Cc1ccc(C(C)C(=O)O)cc1"},
            {"label": "ortho_ibuprofen", "structure": "CC(C)Cc1ccccc1C(C)C(=O)O"},
            {"label": "nbutyl_ibuprofen", "structure": "CCCCc1ccc(C(C)C(=O)O)cc1"},
            {"label": "ethyl_ester_isomer", "structure": "CCOC(=O)Cc1ccc(C(C)C)cc1"},
        ],
    },
    {
        "case_id": "03_acetaminophen",
        "true_label": "acetaminophen",
        "true_smiles": "CC(=O)Nc1ccc(O)cc1",
        "wrong_seed": "CC(=O)Nc1ccccc1O",
        "formula": "C8H9NO2",
        "solvent": "DMSO-d6",
        "peaks_1h": [
            {"shift_ppm": 9.66, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 9.15, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 7.34, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 6.68, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 1.98, "multiplicity": "s", "integral_h": 3.0},
        ],
        "peaks_13c": [167.8, 153.4, 131.3, 121.0, 115.2, 24.0],
        "ir_bands": [
            {"wavenumber_cm1": 1655.0, "intensity": "strong"},
            {"wavenumber_cm1": 3325.0, "intensity": "broad"},
        ],
        "ir_absent": ["ester_co_single", "nitrile_or_alkyne"],
        "candidates": [
            {"label": "acetaminophen", "structure": "CC(=O)Nc1ccc(O)cc1"},
            {"label": "ortho_acetamidophenol", "structure": "CC(=O)Nc1ccccc1O"},
            {"label": "meta_acetamidophenol", "structure": "CC(=O)Nc1cccc(O)c1"},
            {"label": "n_methyl_salicylamide", "structure": "CNC(=O)c1ccccc1O"},
        ],
    },
    {
        "case_id": "04_caffeine",
        "true_label": "caffeine",
        "true_smiles": "Cn1cnc2c1c(=O)n(C)c(=O)n2C",
        "wrong_seed": "Cn1cnc2c1n(C)c(=O)n(C)c2=O",
        "formula": "C8H10N4O2",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.52, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 4.00, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 3.59, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 3.41, "multiplicity": "s", "integral_h": 3.0},
        ],
        "peaks_13c": [155.4, 151.7, 148.7, 141.4, 107.6, 33.6, 29.8, 27.9],
        "ir_bands": [{"wavenumber_cm1": 1700.0, "intensity": "strong"}],
        "ir_absent": ["hydroxyl_or_nh", "nitrile_or_alkyne"],
        "candidates": [
            {"label": "caffeine", "structure": "Cn1cnc2c1c(=O)n(C)c(=O)n2C"},
            {"label": "isocaffeine", "structure": "Cn1cnc2c1n(C)c(=O)n(C)c2=O"},
            {"label": "c8_methyl_theophylline", "structure": "Cc1nc2c([nH]1)c(=O)n(C)c(=O)n2C"},
            {"label": "c8_methyl_theobromine", "structure": "Cc1nc2c(n1C)c(=O)[nH]c(=O)n2C"},
        ],
    },
    {
        "case_id": "05_ethyl_acetate",
        "true_label": "ethyl_acetate",
        "true_smiles": "CCOC(=O)C",
        "wrong_seed": "CCC(=O)OC",
        "formula": "C4H8O2",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 4.12, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 2.05, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 1.26, "multiplicity": "t", "integral_h": 3.0},
        ],
        "peaks_13c": [171.1, 60.4, 21.0, 14.2],
        "hsqc": [
            {"f2_ppm": 4.12, "f1_ppm": 60.4, "sign": -1},
            {"f2_ppm": 2.05, "f1_ppm": 21.0, "sign": +1},
            {"f2_ppm": 1.26, "f1_ppm": 14.2, "sign": +1},
        ],
        "hsqc_sign": "edited_ch_pos_ch2_neg",
        "ir_bands": [
            {"wavenumber_cm1": 1742.0, "intensity": "strong"},
            {"wavenumber_cm1": 1240.0, "intensity": "strong"},
        ],
        "ir_absent": ["carboxylic_acid_oh", "hydroxyl_or_nh"],
        "candidates": [
            {"label": "ethyl_acetate", "structure": "CCOC(=O)C"},
            {"label": "methyl_propionate", "structure": "CCC(=O)OC"},
            {"label": "propyl_formate", "structure": "CCCOC=O"},
            {"label": "butyric_acid", "structure": "CCCC(=O)O"},
        ],
    },
    {
        "case_id": "06_benzocaine",
        "true_label": "benzocaine",
        "true_smiles": "CCOC(=O)c1ccc(N)cc1",
        "wrong_seed": "CCOC(=O)c1ccccc1N",
        "formula": "C9H11NO2",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.86, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 6.64, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 4.32, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 1.36, "multiplicity": "t", "integral_h": 3.0},
        ],
        "peaks_13c": [166.8, 150.9, 131.6, 120.1, 113.8, 60.3, 14.5],
        "ir_bands": [
            {"wavenumber_cm1": 1685.0, "intensity": "strong"},
            {"wavenumber_cm1": 3420.0, "intensity": "medium"},
            {"wavenumber_cm1": 1275.0, "intensity": "strong"},
        ],
        "ir_absent": ["nitrile_or_alkyne"],
        "candidates": [
            {"label": "benzocaine", "structure": "CCOC(=O)c1ccc(N)cc1"},
            {"label": "ethyl_anthranilate", "structure": "CCOC(=O)c1ccccc1N"},
            {"label": "ethyl_3_aminobenzoate", "structure": "CCOC(=O)c1cccc(N)c1"},
            {"label": "methyl_4_methylaminobenzoate", "structure": "CNc1ccc(C(=O)OC)cc1"},
        ],
    },
    {
        "case_id": "07_vanillin",
        "true_label": "vanillin",
        "true_smiles": "COc1cc(C=O)ccc1O",
        "wrong_seed": "COc1ccc(C=O)cc1O",
        "formula": "C8H8O3",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 9.83, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 7.43, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 7.42, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 7.04, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 3.96, "multiplicity": "s", "integral_h": 3.0},
        ],
        "peaks_13c": [191.0, 151.8, 147.2, 129.9, 127.6, 114.4, 108.8, 56.1],
        "hsqc": [
            {"f2_ppm": 9.83, "f1_ppm": 191.0, "sign": +1},
            {"f2_ppm": 7.43, "f1_ppm": 127.6, "sign": +1},
            {"f2_ppm": 7.42, "f1_ppm": 108.8, "sign": +1},
            {"f2_ppm": 7.04, "f1_ppm": 114.4, "sign": +1},
            {"f2_ppm": 3.96, "f1_ppm": 56.1, "sign": +1},
        ],
        "hsqc_sign": "edited_ch_pos_ch2_neg",
        "hmbc": [
            {"f2_ppm": 3.96, "f1_ppm": 147.2},
            {"f2_ppm": 7.42, "f1_ppm": 191.0},
            {"f2_ppm": 7.42, "f1_ppm": 151.8},
            {"f2_ppm": 7.04, "f1_ppm": 147.2},
            {"f2_ppm": 7.04, "f1_ppm": 129.9},
        ],
        "noesy": [
            {"f2_ppm": 7.42, "f1_ppm": 3.96},
            {"f2_ppm": 9.83, "f1_ppm": 7.42},
            {"f2_ppm": 7.43, "f1_ppm": 7.04},
        ],
        "ir_bands": [
            {"wavenumber_cm1": 1665.0, "intensity": "strong"},
            {"wavenumber_cm1": 3180.0, "intensity": "broad"},
        ],
        "ir_absent": ["ester_co_single", "nitrile_or_alkyne"],
        "candidates": [
            {"label": "vanillin", "structure": "COc1cc(C=O)ccc1O"},
            {"label": "isovanillin", "structure": "COc1ccc(C=O)cc1O"},
            {"label": "o_vanillin", "structure": "COc1cccc(C=O)c1O"},
            {"label": "methyl_4_hydroxybenzoate", "structure": "COC(=O)c1ccc(O)cc1"},
        ],
    },
    {
        "case_id": "08_methyl_salicylate",
        "true_label": "methyl_salicylate",
        "true_smiles": "COC(=O)c1ccccc1O",
        "wrong_seed": "COC(=O)c1ccc(O)cc1",
        "formula": "C8H8O3",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 10.75, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 7.83, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 7.45, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 6.97, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 6.87, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 3.94, "multiplicity": "s", "integral_h": 3.0},
        ],
        "peaks_13c": [170.6, 161.6, 135.7, 129.9, 119.2, 117.6, 112.4, 52.3],
        "ir_bands": [
            {"wavenumber_cm1": 1680.0, "intensity": "strong"},
            {"wavenumber_cm1": 3190.0, "intensity": "broad"},
            {"wavenumber_cm1": 1255.0, "intensity": "strong"},
        ],
        "ir_absent": ["nitrile_or_alkyne"],
        "candidates": [
            {"label": "methyl_salicylate", "structure": "COC(=O)c1ccccc1O"},
            {"label": "methyl_4_hydroxybenzoate", "structure": "COC(=O)c1ccc(O)cc1"},
            {"label": "methyl_3_hydroxybenzoate", "structure": "COC(=O)c1cccc(O)c1"},
            {"label": "2_methoxybenzoic_acid", "structure": "COc1ccccc1C(=O)O"},
        ],
    },
    {
        "case_id": "09_coumarin",
        "true_label": "coumarin",
        "true_smiles": "O=c1ccc2ccccc2o1",
        "wrong_seed": "O=c1ccoc2ccccc12",
        "formula": "C9H6O2",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.72, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 7.53, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 7.49, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 7.33, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 7.28, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 6.42, "multiplicity": "d", "integral_h": 1.0},
        ],
        "peaks_13c": [160.8, 154.0, 143.5, 131.8, 127.9, 124.4, 118.8, 116.8, 116.7],
        "ir_bands": [{"wavenumber_cm1": 1730.0, "intensity": "strong"}],
        "ir_absent": ["hydroxyl_or_nh", "nitrile_or_alkyne"],
        "candidates": [
            {"label": "coumarin", "structure": "O=c1ccc2ccccc2o1"},
            {"label": "chromone", "structure": "O=c1ccoc2ccccc12"},
            {"label": "isocoumarin", "structure": "O=c1occc2ccccc12"},
            {"label": "benzofuran_2_carbaldehyde", "structure": "O=Cc1cc2ccccc2o1"},
        ],
    },
    {
        "case_id": "10_4_methylacetophenone",
        "true_label": "4_methylacetophenone",
        "true_smiles": "Cc1ccc(C(C)=O)cc1",
        "wrong_seed": "Cc1ccccc1C(C)=O",
        "formula": "C9H10O",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.85, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 7.25, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 2.57, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 2.40, "multiplicity": "s", "integral_h": 3.0},
        ],
        "peaks_13c": [197.8, 143.9, 134.7, 129.2, 128.4, 26.5, 21.6],
        "ir_bands": [{"wavenumber_cm1": 1685.0, "intensity": "strong"}],
        "ir_absent": ["hydroxyl_or_nh", "ester_co_single"],
        "candidates": [
            {"label": "4_methylacetophenone", "structure": "Cc1ccc(C(C)=O)cc1"},
            {"label": "2_methylacetophenone", "structure": "Cc1ccccc1C(C)=O"},
            {"label": "3_methylacetophenone", "structure": "Cc1cccc(C(C)=O)c1"},
            {"label": "propiophenone", "structure": "CCC(=O)c1ccccc1"},
            {"label": "phenylacetone", "structure": "CC(=O)Cc1ccccc1"},
        ],
    },
    {
        "case_id": "11_thymol",
        "true_label": "thymol",
        "true_smiles": "Cc1ccc(C(C)C)c(O)c1",
        "wrong_seed": "Cc1ccc(C(C)C)cc1O",
        "formula": "C10H14O",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.09, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 6.73, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 6.58, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 3.17, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 2.27, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 1.24, "multiplicity": "d", "integral_h": 6.0},
        ],
        "peaks_13c": [152.6, 136.6, 131.4, 126.3, 121.7, 116.1, 26.8, 22.7, 20.9],
        "ir_bands": [{"wavenumber_cm1": 3240.0, "intensity": "broad"}],
        "ir_absent": ["carbonyl_co", "nitrile_or_alkyne"],
        "candidates": [
            {"label": "thymol", "structure": "Cc1ccc(C(C)C)c(O)c1"},
            {"label": "carvacrol", "structure": "Cc1ccc(C(C)C)cc1O"},
            {"label": "4_tert_butylphenol", "structure": "CC(C)(C)c1ccc(O)cc1"},
            {"label": "2_propyl_5_methylphenol", "structure": "CCCc1ccc(C)cc1O"},
        ],
    },
    {
        "case_id": "12_phenacetin",
        "true_label": "phenacetin",
        "true_smiles": "CCOc1ccc(NC(C)=O)cc1",
        "wrong_seed": "CCOc1ccccc1NC(C)=O",
        "formula": "C10H13NO2",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.39, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 6.84, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 4.01, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 2.15, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 1.40, "multiplicity": "t", "integral_h": 3.0},
        ],
        "peaks_13c": [168.4, 155.8, 131.0, 121.9, 114.8, 63.7, 24.3, 14.8],
        "ir_bands": [
            {"wavenumber_cm1": 1660.0, "intensity": "strong"},
            {"wavenumber_cm1": 3290.0, "intensity": "medium"},
        ],
        "ir_absent": ["ester_co_single", "nitrile_or_alkyne"],
        "candidates": [
            {"label": "phenacetin", "structure": "CCOc1ccc(NC(C)=O)cc1"},
            {"label": "2_ethoxyacetanilide", "structure": "CCOc1ccccc1NC(C)=O"},
            {"label": "3_ethoxyacetanilide", "structure": "CCOc1cccc(NC(C)=O)c1"},
            {"label": "n_ethyl_4_methoxybenzamide", "structure": "CCNC(=O)c1ccc(OC)cc1"},
        ],
    },
    {
        "case_id": "13_naproxen",
        "true_label": "naproxen",
        "true_smiles": "COc1ccc2cc(C(C)C(=O)O)ccc2c1",
        "wrong_seed": "COc1ccc2ccc(C(C)C(=O)O)cc2c1",
        "formula": "C14H14O3",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.71, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 7.67, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 7.41, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 7.14, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 7.11, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 3.91, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 3.86, "multiplicity": "q", "integral_h": 1.0},
            {"shift_ppm": 1.58, "multiplicity": "d", "integral_h": 3.0},
        ],
        "peaks_13c": [
            180.5,
            157.8,
            135.0,
            133.9,
            129.3,
            128.9,
            127.3,
            126.2,
            126.1,
            119.1,
            105.7,
            55.3,
            45.3,
            18.2,
        ],
        "ir_bands": [
            {"wavenumber_cm1": 1725.0, "intensity": "strong"},
            {"wavenumber_cm1": 3150.0, "intensity": "broad"},
        ],
        "ir_absent": ["ester_co_single", "nitrile_or_alkyne"],
        "candidates": [
            {"label": "naproxen", "structure": "COc1ccc2cc(C(C)C(=O)O)ccc2c1"},
            {"label": "naproxen_1_isomer", "structure": "COc1ccc2c(C(C)C(=O)O)cccc2c1"},
            {"label": "naproxen_methyl_ester_hydroxy", "structure": "COC(=O)C(C)c1ccc2cc(O)ccc2c1"},
            {"label": "7_methoxy_isomer", "structure": "COc1ccc2ccc(C(C)C(=O)O)cc2c1"},
        ],
    },
    {
        "case_id": "14_lidocaine",
        "true_label": "lidocaine",
        "true_smiles": "CCN(CC)CC(=O)Nc1c(C)cccc1C",
        "wrong_seed": "CCN(CC)CC(=O)Nc1cc(C)cc(C)c1",
        "formula": "C14H22N2O",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.08, "multiplicity": "m", "integral_h": 3.0},
            {"shift_ppm": 3.22, "multiplicity": "s", "integral_h": 2.0},
            {"shift_ppm": 2.68, "multiplicity": "q", "integral_h": 4.0},
            {"shift_ppm": 2.23, "multiplicity": "s", "integral_h": 6.0},
            {"shift_ppm": 1.13, "multiplicity": "t", "integral_h": 6.0},
        ],
        "peaks_13c": [170.2, 135.0, 133.9, 128.1, 127.0, 57.5, 48.9, 18.5, 12.6],
        "ir_bands": [
            {"wavenumber_cm1": 1665.0, "intensity": "strong"},
            {"wavenumber_cm1": 3260.0, "intensity": "medium"},
        ],
        "ir_absent": ["ester_co_single", "nitrile_or_alkyne"],
        "candidates": [
            {"label": "lidocaine", "structure": "CCN(CC)CC(=O)Nc1c(C)cccc1C"},
            {"label": "3_5_dimethyl_isomer", "structure": "CCN(CC)CC(=O)Nc1cc(C)cc(C)c1"},
            {"label": "2_4_dimethyl_isomer", "structure": "CCN(CC)CC(=O)Nc1ccc(C)cc1C"},
            {"label": "butyl_amino_isomer", "structure": "CCCCNCC(=O)Nc1c(C)cccc1C"},
        ],
    },
    {
        "case_id": "15_nicotinamide",
        "true_label": "nicotinamide",
        "true_smiles": "NC(=O)c1cccnc1",
        "wrong_seed": "NC(=O)c1ccncc1",
        "formula": "C6H6N2O",
        "solvent": "DMSO-d6",
        "peaks_1h": [
            {"shift_ppm": 9.03, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 8.70, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 8.21, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 7.50, "multiplicity": "m", "integral_h": 1.0},
        ],
        "peaks_13c": [166.6, 152.0, 148.7, 135.3, 129.8, 123.6],
        "ir_bands": [
            {"wavenumber_cm1": 1680.0, "intensity": "strong"},
            {"wavenumber_cm1": 3360.0, "intensity": "medium"},
        ],
        "ir_absent": ["ester_co_single", "nitrile_or_alkyne"],
        "candidates": [
            {"label": "nicotinamide", "structure": "NC(=O)c1cccnc1"},
            {"label": "isonicotinamide", "structure": "NC(=O)c1ccncc1"},
            {"label": "picolinamide", "structure": "NC(=O)c1ccccn1"},
            {"label": "2_aminopyridine_carbaldehyde", "structure": "Nc1ccc(C=O)cn1"},
        ],
    },
    {
        "case_id": "16_5_methoxyindole",
        "true_label": "5_methoxyindole",
        "true_smiles": "COc1ccc2[nH]ccc2c1",
        "wrong_seed": "COc1cccc2[nH]ccc12",
        "formula": "C9H9NO",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.26, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 7.18, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 7.12, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 6.87, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 6.49, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 3.86, "multiplicity": "s", "integral_h": 3.0},
        ],
        "peaks_13c": [154.2, 131.0, 128.4, 125.0, 112.4, 111.9, 102.4, 102.3, 55.9],
        "ir_bands": [{"wavenumber_cm1": 3405.0, "intensity": "medium"}],
        "ir_absent": ["carbonyl_co", "nitrile_or_alkyne"],
        "candidates": [
            {"label": "5_methoxyindole", "structure": "COc1ccc2[nH]ccc2c1"},
            {"label": "4_methoxyindole", "structure": "COc1cccc2[nH]ccc12"},
            {"label": "6_methoxyindole", "structure": "COc1ccc2cc[nH]c2c1"},
            {"label": "7_methoxyindole", "structure": "COc1cccc2cc[nH]c12"},
        ],
    },
    {
        "case_id": "17_2_pentanone",
        "true_label": "2_pentanone",
        "true_smiles": "CCCC(C)=O",
        "wrong_seed": "CCC(=O)CC",
        "formula": "C5H10O",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 2.42, "multiplicity": "t", "integral_h": 2.0},
            {"shift_ppm": 2.13, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 1.60, "multiplicity": "m", "integral_h": 2.0},
            {"shift_ppm": 0.91, "multiplicity": "t", "integral_h": 3.0},
        ],
        "peaks_13c": [209.2, 45.7, 29.8, 17.3, 13.7],
        "hsqc": [
            {"f2_ppm": 2.42, "f1_ppm": 45.7, "sign": -1},
            {"f2_ppm": 2.13, "f1_ppm": 29.8, "sign": +1},
            {"f2_ppm": 1.60, "f1_ppm": 17.3, "sign": -1},
            {"f2_ppm": 0.91, "f1_ppm": 13.7, "sign": +1},
        ],
        "hsqc_sign": "edited_ch_pos_ch2_neg",
        "ir_bands": [{"wavenumber_cm1": 1718.0, "intensity": "strong"}],
        "ir_absent": ["hydroxyl_or_nh", "ester_co_single"],
        "candidates": [
            {"label": "2_pentanone", "structure": "CCCC(C)=O"},
            {"label": "3_pentanone", "structure": "CCC(=O)CC"},
            {"label": "3_methyl_2_butanone", "structure": "CC(=O)C(C)C"},
            {"label": "pentanal", "structure": "CCCCC=O"},
        ],
    },
    {
        "case_id": "18_salicylaldehyde",
        "true_label": "salicylaldehyde",
        "true_smiles": "O=Cc1ccccc1O",
        "wrong_seed": "O=Cc1ccc(O)cc1",
        "formula": "C7H6O2",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 11.02, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 9.89, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 7.56, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 7.52, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 7.01, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 6.98, "multiplicity": "d", "integral_h": 1.0},
        ],
        "peaks_13c": [196.7, 161.6, 137.1, 133.8, 120.7, 119.9, 117.7],
        "ir_bands": [
            {"wavenumber_cm1": 1665.0, "intensity": "strong"},
            {"wavenumber_cm1": 3180.0, "intensity": "broad"},
        ],
        "ir_absent": ["ester_co_single", "nitrile_or_alkyne"],
        "candidates": [
            {"label": "salicylaldehyde", "structure": "O=Cc1ccccc1O"},
            {"label": "4_hydroxybenzaldehyde", "structure": "O=Cc1ccc(O)cc1"},
            {"label": "3_hydroxybenzaldehyde", "structure": "O=Cc1cccc(O)c1"},
            {"label": "benzoic_acid", "structure": "O=C(O)c1ccccc1"},
        ],
    },
    {
        "case_id": "19_4_chloroanisole",
        "true_label": "4_chloroanisole",
        "true_smiles": "COc1ccc(Cl)cc1",
        "wrong_seed": "COc1ccccc1Cl",
        "formula": "C7H7ClO",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.23, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 6.83, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 3.78, "multiplicity": "s", "integral_h": 3.0},
        ],
        "peaks_13c": [158.2, 129.3, 125.5, 115.2, 55.5],
        "ir_bands": [],
        "ir_absent": ["carbonyl_co", "hydroxyl_or_nh"],
        "candidates": [
            {"label": "4_chloroanisole", "structure": "COc1ccc(Cl)cc1"},
            {"label": "2_chloroanisole", "structure": "COc1ccccc1Cl"},
            {"label": "3_chloroanisole", "structure": "COc1cccc(Cl)c1"},
            {"label": "4_chlorobenzyl_alcohol", "structure": "OCc1ccc(Cl)cc1"},
        ],
    },
    {
        "case_id": "20_cinnamaldehyde",
        "true_label": "trans_cinnamaldehyde",
        "true_smiles": "O=C/C=C/c1ccccc1",
        "wrong_seed": "O=C/C=C\\c1ccccc1",
        "formula": "C9H8O",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 9.70, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 7.56, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 7.47, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 7.42, "multiplicity": "m", "integral_h": 3.0},
            {"shift_ppm": 6.71, "multiplicity": "dd", "integral_h": 1.0},
        ],
        "peaks_13c": [193.7, 152.8, 134.0, 131.3, 129.1, 128.6, 128.5],
        "ir_bands": [{"wavenumber_cm1": 1680.0, "intensity": "strong"}],
        "ir_absent": ["hydroxyl_or_nh", "ester_co_single"],
        "candidates": [
            {"label": "trans_cinnamaldehyde", "structure": "O=C/C=C/c1ccccc1"},
            {"label": "cis_cinnamaldehyde", "structure": "O=C/C=C\\c1ccccc1"},
            {"label": "1_indanone", "structure": "O=C1CCc2ccccc21"},
            {"label": "2_methylbenzofuran", "structure": "Cc1cc2ccccc2o1"},
        ],
    },
)

NEGATIVE_CONTROLS: tuple[dict[str, Any], ...] = (
    {
        "case_id": "neg_01_true_structure_omitted",
        "formula": None,
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.95, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 7.55, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 7.45, "multiplicity": "t", "integral_h": 2.0},
            {"shift_ppm": 2.60, "multiplicity": "s", "integral_h": 3.0},
        ],
        "peaks_13c": [198.1, 137.1, 133.1, 128.6, 128.3, 26.6],
        "ms_evidence": {"status": "acquired", "observed_mz": 121.0648, "adduct": "[M+H]+"},
        "ir_evidence": {
            "status": "acquired",
            "modality": "ftir",
            "bands": [{"wavenumber_cm1": 1685.0, "intensity": "strong"}],
            "confirmed_absent_groups": ["hydroxyl_or_nh"],
        },
        "candidates": [
            {"label": "wrong_alcohol", "structure": "CC(O)c1ccccc1"},
            {"label": "wrong_ether", "structure": "COc1ccccc1C"},
        ],
    },
    {
        "case_id": "neg_02_coeluting_ms_impurity",
        "formula": "C4H8O2",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 4.12, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 2.05, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 1.26, "multiplicity": "t", "integral_h": 3.0},
        ],
        "peaks_13c": [171.1, 60.4, 21.0, 14.2],
        "ms_evidence": {
            "status": "acquired",
            "observed_mz": 89.0597,
            "adduct": "[M+H]+",
            "coeluting_ions": [{"mz": 149.0233, "rel_intensity": 0.35, "label": "phthalate_imp"}],
        },
        "ir_evidence": None,
        "candidates": [
            {"label": "ethyl_acetate", "structure": "CCOC(=O)C"},
            {"label": "methyl_propionate", "structure": "CCC(=O)OC"},
        ],
    },
    {
        "case_id": "neg_03_unexplained_nmr_mixture",
        "formula": "C2H6O",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 3.70, "multiplicity": "q", "integral_h": 1.0},
            {"shift_ppm": 3.68, "multiplicity": "q", "integral_h": 1.0},
            {"shift_ppm": 1.25, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 1.24, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 1.23, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 2.10, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 5.30, "multiplicity": "s", "integral_h": 1.0},
        ],
        "peaks_13c": [58.3, 18.4],
        "ms_evidence": None,
        "ir_evidence": None,
        "candidates": [
            {"label": "ethanol", "structure": "CCO"},
            {"label": "dimethyl_ether", "structure": "COC"},
        ],
    },
)


def _morgan_tanimoto(smi_a: str, smi_b: str) -> float:
    from rdkit import Chem, DataStructs
    from rdkit.Chem import rdFingerprintGenerator

    ma = Chem.MolFromSmiles(smi_a)
    mb = Chem.MolFromSmiles(smi_b)
    if ma is None or mb is None:
        return 0.0
    gen = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048)
    return float(DataStructs.TanimotoSimilarity(gen.GetFingerprint(ma), gen.GetFingerprint(mb)))


def _ik27(smi: str) -> str:
    from rdkit import Chem

    m = Chem.MolFromSmiles(smi)
    return Chem.MolToInchiKey(m) if m is not None else ""


def _mirror_ik27(smi: str) -> str:
    """InChIKey-27 of the exact mirror-image enantiomer (indistinguishable in achiral NMR)."""
    from rdkit import Chem

    m = Chem.MolFromSmiles(smi)
    if m is None:
        return ""
    inv = Chem.Mol(m)
    for atom in inv.GetAtoms():
        tag = atom.GetChiralTag()
        if tag == Chem.ChiralType.CHI_TETRAHEDRAL_CW:
            atom.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CCW)
        elif tag == Chem.ChiralType.CHI_TETRAHEDRAL_CCW:
            atom.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CW)
    Chem.AssignStereochemistry(inv, cleanIt=True, force=True)
    return Chem.MolToInchiKey(inv)


# 10 additional hard 3D stereochemical, diastereomeric, bridged bicyclic, terpene,
# and (E)/(Z) geometric isomer cases (#154) testing conformer-aware 3D NMRNet + NOESY.
STEREO_10_CASES: tuple[dict[str, Any], ...] = (
    {
        "case_id": "21_trans_cinnamic_acid",
        "true_label": "trans_cinnamic_acid",
        "true_smiles": "O=C(O)/C=C/c1ccccc1",
        "wrong_seed": "O=C(O)/C=C\\c1ccccc1",
        "require_stereo_match": True,
        "formula": "C9H8O2",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.79, "multiplicity": "d", "integral_h": 1.0, "j_hz": [16.0]},
            {"shift_ppm": 7.55, "multiplicity": "m", "integral_h": 2.0},
            {"shift_ppm": 7.40, "multiplicity": "m", "integral_h": 3.0},
            {"shift_ppm": 6.45, "multiplicity": "d", "integral_h": 1.0, "j_hz": [16.0]},
        ],
        "peaks_13c": [172.4, 147.1, 134.1, 130.8, 129.0, 128.4, 117.3],
        "ir_bands": [
            {"wavenumber_cm1": 1685.0, "intensity": "strong"},
            {"wavenumber_cm1": 3020.0, "intensity": "broad"},
        ],
        "ir_absent": ["nitrile_or_alkyne"],
        "candidates": [
            {"label": "trans_cinnamic_acid", "structure": "O=C(O)/C=C/c1ccccc1"},
            {"label": "cis_cinnamic_acid", "structure": "O=C(O)/C=C\\c1ccccc1"},
            {"label": "2_vinylbenzoic_acid", "structure": "C=Cc1ccccc1C(=O)O"},
            {"label": "phenyl_acrylate", "structure": "C=CC(=O)Oc1ccccc1"},
        ],
    },
    {
        "case_id": "22_menthol",
        "true_label": "menthol",
        "true_smiles": "C[C@@H]1CC[C@@H](C(C)C)[C@H](O)C1",
        "wrong_seed": "C[C@@H]1CC[C@@H](C(C)C)[C@@H](O)C1",
        "require_stereo_match": True,
        "formula": "C10H20O",
        "solvent": "CDCl3",
        "peaks_1h": [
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
        ],
        "peaks_13c": [71.5, 50.1, 45.1, 34.6, 31.6, 25.8, 23.2, 22.2, 21.0, 16.1],
        "hsqc": [
            {"f2_ppm": 3.41, "f1_ppm": 71.5, "sign": +1},
            {"f2_ppm": 2.18, "f1_ppm": 25.8, "sign": +1},
            {"f2_ppm": 1.97, "f1_ppm": 45.1, "sign": -1},
            {"f2_ppm": 1.65, "f1_ppm": 34.6, "sign": -1},
            {"f2_ppm": 1.42, "f1_ppm": 31.6, "sign": +1},
            {"f2_ppm": 1.11, "f1_ppm": 50.1, "sign": +1},
            {"f2_ppm": 0.92, "f1_ppm": 22.2, "sign": +1},
            {"f2_ppm": 0.90, "f1_ppm": 21.0, "sign": +1},
            {"f2_ppm": 0.81, "f1_ppm": 16.1, "sign": +1},
        ],
        "hsqc_sign": "edited_ch_pos_ch2_neg",
        "ir_bands": [{"wavenumber_cm1": 3350.0, "intensity": "broad"}],
        "ir_absent": ["carbonyl_co"],
        "candidates": [
            {"label": "menthol", "structure": "C[C@@H]1CC[C@@H](C(C)C)[C@H](O)C1"},
            {"label": "neomenthol", "structure": "C[C@@H]1CC[C@@H](C(C)C)[C@@H](O)C1"},
            {"label": "isomenthol", "structure": "C[C@@H]1CC[C@H](C(C)C)[C@@H](O)C1"},
            {"label": "neoisomenthol", "structure": "C[C@@H]1CC[C@H](C(C)C)[C@H](O)C1"},
        ],
    },
    {
        "case_id": "23_borneol",
        "true_label": "endo_borneol",
        "true_smiles": "CC1(C)[C@@H]2CC[C@@]1(C)[C@@H](O)C2",
        "wrong_seed": "CC1(C)[C@@H]2CC[C@@]1(C)[C@H](O)C2",
        "require_stereo_match": True,
        "formula": "C10H18O",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 4.00, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 2.28, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 1.88, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 1.73, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 1.62, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 1.26, "multiplicity": "m", "integral_h": 2.0},
            {"shift_ppm": 0.95, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 0.87, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 0.86, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 0.85, "multiplicity": "s", "integral_h": 3.0},
        ],
        "peaks_13c": [77.3, 49.5, 48.0, 45.1, 39.0, 28.3, 25.9, 20.2, 18.7, 13.3],
        "ir_bands": [{"wavenumber_cm1": 3340.0, "intensity": "broad"}],
        "ir_absent": ["carbonyl_co"],
        "candidates": [
            {"label": "endo_borneol", "structure": "CC1(C)[C@@H]2CC[C@@]1(C)[C@@H](O)C2"},
            {"label": "exo_isoborneol", "structure": "CC1(C)[C@@H]2CC[C@@]1(C)[C@H](O)C2"},
            {"label": "alpha_terpineol", "structure": "CC1=CC[C@@H](C(C)(C)O)CC1"},
            {"label": "fenchol", "structure": "CC1(C)[C@H](O)[C@@]2(C)CC[C@@H]1C2"},
        ],
    },
    {
        "case_id": "24_trans_4_tbu_cyclohexanol",
        "true_label": "trans_4_tbu_cyclohexanol",
        "true_smiles": "CC(C)(C)[C@H]1CC[C@H](O)CC1",
        "wrong_seed": "CC(C)(C)[C@H]1CC[C@@H](O)CC1",
        "require_stereo_match": True,
        "formula": "C10H20O",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 3.52, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 2.01, "multiplicity": "m", "integral_h": 2.0},
            {"shift_ppm": 1.78, "multiplicity": "m", "integral_h": 2.0},
            {"shift_ppm": 1.22, "multiplicity": "m", "integral_h": 2.0},
            {"shift_ppm": 1.04, "multiplicity": "m", "integral_h": 3.0},
            {"shift_ppm": 0.85, "multiplicity": "s", "integral_h": 9.0},
        ],
        "peaks_13c": [71.2, 47.2, 35.6, 32.3, 27.6, 25.6],
        "ir_bands": [{"wavenumber_cm1": 3350.0, "intensity": "broad"}],
        "ir_absent": ["carbonyl_co"],
        "candidates": [
            {"label": "trans_4_tbu_cyclohexanol", "structure": "CC(C)(C)[C@H]1CC[C@H](O)CC1"},
            {"label": "cis_4_tbu_cyclohexanol", "structure": "CC(C)(C)[C@H]1CC[C@@H](O)CC1"},
            {"label": "menthol", "structure": "C[C@@H]1CC[C@@H](C(C)C)[C@H](O)C1"},
            {"label": "2_tbu_cyclohexanol", "structure": "CC(C)(C)[C@@H]1CCCC[C@@H]1O"},
        ],
    },
    {
        "case_id": "25_trans_stilbene",
        "true_label": "trans_stilbene",
        "true_smiles": "c1ccc(/C=C/c2ccccc2)cc1",
        "wrong_seed": "c1ccc(/C=C\\c2ccccc2)cc1",
        "require_stereo_match": True,
        "formula": "C14H12",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.52, "multiplicity": "d", "integral_h": 4.0},
            {"shift_ppm": 7.36, "multiplicity": "t", "integral_h": 4.0},
            {"shift_ppm": 7.26, "multiplicity": "t", "integral_h": 2.0},
            {"shift_ppm": 7.11, "multiplicity": "s", "integral_h": 2.0},
        ],
        "peaks_13c": [137.4, 128.7, 128.7, 127.6, 126.5],
        "ir_bands": [],
        "ir_absent": ["carbonyl_co", "hydroxyl_or_nh"],
        "candidates": [
            {"label": "trans_stilbene", "structure": "c1ccc(/C=C/c2ccccc2)cc1"},
            {"label": "cis_stilbene", "structure": "c1ccc(/C=C\\c2ccccc2)cc1"},
            {"label": "1_1_diphenylethylene", "structure": "C=C(c1ccccc1)c1ccccc1"},
            {"label": "9_10_dihydrophenanthrene", "structure": "c1ccc2c(c1)CCc1ccccc1-2"},
        ],
    },
    {
        "case_id": "26_trans_anethole",
        "true_label": "trans_anethole",
        "true_smiles": "C/C=C/c1ccc(OC)cc1",
        "wrong_seed": "C/C=C\\c1ccc(OC)cc1",
        "require_stereo_match": True,
        "formula": "C10H12O",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.27, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 6.84, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 6.35, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 6.09, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 3.79, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 1.86, "multiplicity": "d", "integral_h": 3.0},
        ],
        "peaks_13c": [158.6, 130.8, 130.4, 127.0, 123.5, 113.9, 55.3, 18.4],
        "ir_bands": [],
        "ir_absent": ["carbonyl_co", "hydroxyl_or_nh"],
        "candidates": [
            {"label": "trans_anethole", "structure": "C/C=C/c1ccc(OC)cc1"},
            {"label": "cis_anethole", "structure": "C/C=C\\c1ccc(OC)cc1"},
            {"label": "estragole", "structure": "C=CCc1ccc(OC)cc1"},
            {"label": "ortho_trans_anethole", "structure": "C/C=C/c1ccccc1OC"},
        ],
    },
    {
        "case_id": "27_camphor",
        "true_label": "camphor",
        "true_smiles": "CC1(C)[C@@H]2CC[C@@]1(C)C(=O)C2",
        "wrong_seed": "CC1(C)[C@@H]2CC[C@@]1(C)CC2=O",
        "formula": "C10H16O",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 2.35, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 2.09, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 1.95, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 1.84, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 1.68, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 1.40, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 1.34, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 0.96, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 0.91, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 0.84, "multiplicity": "s", "integral_h": 3.0},
        ],
        "peaks_13c": [219.6, 57.7, 46.8, 43.3, 43.1, 29.9, 27.1, 19.8, 19.2, 9.2],
        "ir_bands": [{"wavenumber_cm1": 1742.0, "intensity": "strong"}],
        "ir_absent": ["hydroxyl_or_nh"],
        "candidates": [
            {"label": "camphor", "structure": "CC1(C)[C@@H]2CC[C@@]1(C)C(=O)C2"},
            {"label": "epicamphor", "structure": "CC1(C)[C@@H]2CC[C@@]1(C)CC2=O"},
            {"label": "fenchone", "structure": "CC1(C)[C@@H]2CC[C@](C)(C2)C1=O"},
            {"label": "pulegone", "structure": "C[C@@H]1CCC(=C(C)C)C(=O)C1"},
        ],
    },
    {
        "case_id": "28_limonene",
        "true_label": "limonene",
        "true_smiles": "C=C(C)[C@@H]1CCC(=CC1)C",
        "wrong_seed": "C=C(C)[C@@H]1CC(=CCC1)C",
        "formula": "C10H16",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 5.40, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 4.70, "multiplicity": "m", "integral_h": 2.0},
            {"shift_ppm": 2.08, "multiplicity": "m", "integral_h": 3.0},
            {"shift_ppm": 1.97, "multiplicity": "m", "integral_h": 2.0},
            {"shift_ppm": 1.78, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 1.73, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 1.65, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 1.48, "multiplicity": "m", "integral_h": 1.0},
        ],
        "peaks_13c": [150.2, 133.7, 120.7, 108.4, 41.1, 30.8, 30.6, 27.9, 23.5, 20.8],
        "hsqc": [
            {"f2_ppm": 5.40, "f1_ppm": 120.7, "sign": +1},
            {"f2_ppm": 4.70, "f1_ppm": 108.4, "sign": -1},
            {"f2_ppm": 2.08, "f1_ppm": 41.1, "sign": +1},
            {"f2_ppm": 1.73, "f1_ppm": 20.8, "sign": +1},
            {"f2_ppm": 1.65, "f1_ppm": 23.5, "sign": +1},
        ],
        "hsqc_sign": "edited_ch_pos_ch2_neg",
        "ir_bands": [],
        "ir_absent": ["carbonyl_co", "hydroxyl_or_nh"],
        "candidates": [
            {"label": "limonene", "structure": "C=C(C)[C@@H]1CCC(=CC1)C"},
            {"label": "alpha_pinene", "structure": "CC1=CC[C@@H]2C[C@H]1C2(C)C"},
            {"label": "beta_pinene", "structure": "C=C1CC[C@@H]2C[C@H]1C2(C)C"},
            {"label": "gamma_terpinene", "structure": "CC(C)C1=CCC(C)=CC1"},
        ],
    },
    {
        "case_id": "29_carvone",
        "true_label": "carvone",
        "true_smiles": "C=C(C)[C@@H]1CC=C(C)C(=O)C1",
        "wrong_seed": "C=C(C)[C@@H]1C=C(C)C(=O)CC1",
        "formula": "C10H14O",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 6.75, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 4.80, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 4.75, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 2.69, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 2.58, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 2.44, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 2.35, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 2.28, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 1.78, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 1.75, "multiplicity": "s", "integral_h": 3.0},
        ],
        "peaks_13c": [199.7, 146.7, 144.6, 135.4, 110.4, 43.1, 42.4, 31.2, 20.5, 15.6],
        "ir_bands": [{"wavenumber_cm1": 1678.0, "intensity": "strong"}],
        "ir_absent": ["hydroxyl_or_nh"],
        "candidates": [
            {"label": "carvone", "structure": "C=C(C)[C@@H]1CC=C(C)C(=O)C1"},
            {"label": "perillaldehyde", "structure": "C=C(C)[C@@H]1CCC(C=O)=CC1"},
            {"label": "thymol", "structure": "Cc1ccc(C(C)C)c(O)c1"},
            {"label": "carvacrol", "structure": "Cc1ccc(C(C)C)cc1O"},
        ],
    },
    {
        "case_id": "30_geraniol",
        "true_label": "geraniol",
        "true_smiles": "CC(C)=CCC/C(C)=C/CO",
        "wrong_seed": "CC(C)=CCC/C(C)=C\\CO",
        "require_stereo_match": True,
        "formula": "C10H18O",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 5.41, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 5.09, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 4.14, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 2.10, "multiplicity": "m", "integral_h": 2.0},
            {"shift_ppm": 2.03, "multiplicity": "m", "integral_h": 2.0},
            {"shift_ppm": 1.68, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 1.67, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 1.60, "multiplicity": "s", "integral_h": 3.0},
        ],
        "peaks_13c": [139.8, 131.8, 124.0, 123.5, 59.4, 39.6, 26.4, 25.7, 17.7, 16.3],
        "ir_bands": [{"wavenumber_cm1": 3330.0, "intensity": "broad"}],
        "ir_absent": ["carbonyl_co"],
        "candidates": [
            {"label": "geraniol", "structure": "CC(C)=CCC/C(C)=C/CO"},
            {"label": "nerol", "structure": "CC(C)=CCC/C(C)=C\\CO"},
            {"label": "linalool", "structure": "C=CC(C)(O)CCC=C(C)C"},
            {"label": "citronellal", "structure": "CC(C)=CCCC(C)CC=O"},
        ],
    },
)

FROZEN_30_CASES: tuple[dict[str, Any], ...] = FROZEN_20_CASES + STEREO_10_CASES


def _ik14(smi: str) -> str:
    return _ik27(smi).split("-")[0]


def _make_ms_for_true(smi: str) -> dict[str, Any]:
    from rdkit import Chem
    from rdkit.Chem import Descriptors

    m = Chem.AddHs(Chem.MolFromSmiles(smi))
    exact_m = float(Descriptors.ExactMolWt(m))
    return {
        "status": "acquired",
        "observed_mz": round(exact_m + 1.007276466621, 5),
        "adduct": "[M+H]+",
        "mass_tolerance_ppm": 10.0,
    }


def _eval_engine_suite(
    engine: str,
    *,
    run_critic: bool = True,
    cases: tuple[dict[str, Any], ...] = FROZEN_20_CASES,
) -> dict[str, Any]:
    t0 = time.monotonic()
    n = len(cases)
    fwd_h_maes: list[float] = []
    fwd_c_maes: list[float] = []
    fwd_h_stds: list[float] = []
    fwd_c_stds: list[float] = []

    top1_1d = 0
    top3_1d = 0
    tanimoto_1d: list[float] = []
    post_1d: list[float] = []

    top1_mm = 0
    top3_mm = 0
    tanimoto_mm: list[float] = []
    post_mm: list[float] = []

    critic_recovered = 0
    critic_tanimoto: list[float] = []
    per_case: list[dict[str, Any]] = []

    for case in cases:
        solv, _ = resolve_solvent(case["solvent"])
        true_smi = case["true_smiles"]
        true_ik14 = _ik14(true_smi)
        true_ik27 = _ik27(true_smi)
        mirror_ik27 = _mirror_ik27(true_smi)
        # Match relative stereochemistry (InChIKey-27 or its achiral-NMR-identical enantiomer)
        # for geometric (E)/(Z) and 3D diastereomer cases; InChIKey-14 otherwise.
        require_stereo_match = bool(
            case.get("require_stereo_match") or case["case_id"] == "20_cinnamaldehyde"
        )

        def _is_match(row: dict[str, Any]) -> bool:
            if require_stereo_match:
                return str(row.get("inchikey_27", "")) in {true_ik27, mirror_ik27}
            return str(row.get("inchikey_14", "")) == true_ik14

        # Verify that the closed-loop refinement seed genuinely fails the match predicate
        # before any refinement runs (never allow an already-matching seed to inflate recovery).
        seed_ik27 = _ik27(case["wrong_seed"])
        seed_row = {"inchikey_27": seed_ik27, "inchikey_14": seed_ik27.split("-")[0]}
        if _is_match(seed_row):
            raise ValueError(
                f"Benchmark case {case['case_id']!r} has wrong_seed {case['wrong_seed']!r} "
                f"that already satisfies the match predicate for {true_smi!r}"
            )

        # 1. Forward shift MAE on true structure
        sim = simulate_nmr_1d_2d(true_smi, solvent=solv, engine=engine, include_2d=False)
        a1h = align_1h_hungarian(case["peaks_1h"], sim["predicted_1h"])
        a13c = align_13c_hungarian(case["peaks_13c"], sim["predicted_13c"])
        fwd_h_maes.append(float(a1h["mae_ppm"]))
        fwd_c_maes.append(float(a13c["mae_ppm"]))
        h_stds = [g["epistemic_std_ppm"] for g in sim["predicted_1h"] if "epistemic_std_ppm" in g]
        c_stds = [g["epistemic_std_ppm"] for g in sim["predicted_13c"] if "epistemic_std_ppm" in g]
        if h_stds:
            fwd_h_stds.append(sum(h_stds) / len(h_stds))
        if c_stds:
            fwd_c_stds.append(sum(c_stds) / len(c_stds))

        # 2. Inverse 1D-only ranking
        r_1d = verify_candidate_pool(
            formula=case["formula"],
            solvent_name=case["solvent"],
            experimental_1h_peaks=case["peaks_1h"],
            experimental_13c_peaks=case["peaks_13c"],
            candidates=case["candidates"],
            engine=engine,
        )
        lb1 = r_1d["leaderboard"]
        ok1_1d = bool(lb1 and _is_match(lb1[0]))
        ok3_1d = any(_is_match(r) for r in lb1[:3])
        top1_1d += int(ok1_1d)
        top3_1d += int(ok3_1d)
        tanimoto_1d.append(_morgan_tanimoto(true_smi, str(lb1[0].get("level2_smiles") or "")))
        post_1d.append(float(lb1[0]["posterior_probability"]))

        # 3. Multimodal (1D + optional 2D HSQC + HRMS + FTIR)
        planes = []
        if case.get("hsqc"):
            planes.append(
                {
                    "plane_id": f"{case['case_id']}_hsqc",
                    "experiment": "HSQC",
                    "sign_convention": case["hsqc_sign"],
                    "status": "acquired",
                    "cross_peaks": case["hsqc"],
                }
            )
        if case.get("hmbc"):
            planes.append(
                {
                    "plane_id": f"{case['case_id']}_hmbc",
                    "experiment": "HMBC",
                    "sign_convention": "unsigned",
                    "status": "acquired",
                    "cross_peaks": case["hmbc"],
                }
            )
        if case.get("noesy"):
            planes.append(
                {
                    "plane_id": f"{case['case_id']}_noesy",
                    "experiment": "NOESY",
                    "sign_convention": "phase_sensitive",
                    "status": "acquired",
                    "cross_peaks": case["noesy"],
                }
            )
        ir_ev = (
            {
                "status": "acquired",
                "modality": "ftir",
                "bands": case["ir_bands"],
                "confirmed_absent_groups": case.get("ir_absent", []),
            }
            if (case.get("ir_bands") or case.get("ir_absent"))
            else None
        )
        r_mm = verify_multimodal_candidate_pool(
            solvent_name=case["solvent"],
            experimental_1h_peaks=case["peaks_1h"],
            experimental_13c_peaks=case["peaks_13c"],
            candidates=case["candidates"],
            formula=case["formula"],
            measured_2d_planes=planes,
            ms_evidence=_make_ms_for_true(true_smi),
            ir_evidence=ir_ev,
            engine=engine,
        )
        lb_m = r_mm["leaderboard"]
        ok1_mm = bool(lb_m and _is_match(lb_m[0]))
        ok3_mm = any(_is_match(r) for r in lb_m[:3])
        top1_mm += int(ok1_mm)
        top3_mm += int(ok3_mm)
        tanimoto_mm.append(_morgan_tanimoto(true_smi, str(lb_m[0].get("level2_smiles") or "")))
        post_mm.append(float(lb_m[0]["posterior_probability"]))

        # 4. De novo closed-loop residual refinement starting ONLY from a WRONG seed isomer
        ok_critic = None
        critic_top = None
        if run_critic:
            r_crit = elucidate_closed_loop(
                seed_structures=[{"label": "wrong_seed", "structure": case["wrong_seed"]}],
                formula=case["formula"],
                solvent_name=case["solvent"],
                experimental_1h_peaks=case["peaks_1h"],
                experimental_13c_peaks=case["peaks_13c"],
                measured_2d_planes=planes,
                ms_evidence=_make_ms_for_true(true_smi),
                ir_evidence=ir_ev,
                engine=engine,
                max_rounds=2,
                beam_width=2,
                max_proposals_per_round=18,
            )
            lb_c = r_crit["verdict"]["leaderboard"]
            ok_critic = bool(lb_c and _is_match(lb_c[0]))
            critic_recovered += int(ok_critic)
            critic_top = lb_c[0].get("level2_smiles") if lb_c else None
            critic_tanimoto.append(_morgan_tanimoto(true_smi, str(critic_top or "")))

        per_case.append(
            {
                "case_id": case["case_id"],
                "fwd_1h_mae": round(float(a1h["mae_ppm"]), 4),
                "fwd_13c_mae": round(float(a13c["mae_ppm"]), 3),
                "top1_1d": ok1_1d,
                "top1_1d_pred": lb1[0]["label"],
                "top1_mm": ok1_mm,
                "top1_mm_pred": lb_m[0]["label"],
                "critic_de_novo_recovered": ok_critic,
                "critic_top1_smiles": critic_top,
            }
        )

    # 5. Negative controls (false assignments MUST be 0/3)
    neg_false = 0
    for nc in NEGATIVE_CONTROLS:
        res_nc = verify_multimodal_candidate_pool(
            solvent_name=nc["solvent"],
            experimental_1h_peaks=nc["peaks_1h"],
            experimental_13c_peaks=nc["peaks_13c"],
            candidates=nc["candidates"],
            formula=nc["formula"],
            ms_evidence=nc["ms_evidence"],
            ir_evidence=nc["ir_evidence"],
            engine=engine,
        )
        if not bool(res_nc["abstain"]):
            neg_false += 1

    return {
        "engine": engine,
        "elapsed_seconds": round(time.monotonic() - t0, 2),
        "n_cases": n,
        "forward_accuracy": {
            "mean_1h_mae_ppm": round(sum(fwd_h_maes) / n, 4),
            "mean_13c_mae_ppm": round(sum(fwd_c_maes) / n, 3),
            "mean_1h_epistemic_std_ppm": round(sum(fwd_h_stds) / len(fwd_h_stds), 4)
            if fwd_h_stds
            else None,
            "mean_13c_epistemic_std_ppm": round(sum(fwd_c_stds) / len(fwd_c_stds), 3)
            if fwd_c_stds
            else None,
        },
        "inverse_1d_only": {
            "top1_correct": top1_1d,
            "top1_rate": round(top1_1d / n, 4),
            "top1_wilson_95": wilson_interval(top1_1d, n),
            "top3_correct": top3_1d,
            "top3_rate": round(top3_1d / n, 4),
            "mean_morgan_tanimoto": round(sum(tanimoto_1d) / n, 4),
            "mean_top1_posterior": round(sum(post_1d) / n, 4),
        },
        "inverse_multimodal_1d_2d_ms_ir": {
            "top1_correct": top1_mm,
            "top1_rate": round(top1_mm / n, 4),
            "top1_wilson_95": wilson_interval(top1_mm, n),
            "top3_correct": top3_mm,
            "top3_rate": round(top3_mm / n, 4),
            "mean_morgan_tanimoto": round(sum(tanimoto_mm) / n, 4),
            "mean_top1_posterior": round(sum(post_mm) / n, 4),
        },
        "de_novo_critic_refinement": {
            "enabled": run_critic,
            "recovered": critic_recovered,
            "recovery_rate": round(critic_recovered / n, 4) if run_critic else None,
            "recovery_wilson_95": wilson_interval(critic_recovered, n) if run_critic else None,
            "mean_morgan_tanimoto": round(sum(critic_tanimoto) / n, 4) if run_critic else None,
        },
        "negative_controls": {
            "n_controls": len(NEGATIVE_CONTROLS),
            "false_assignments": neg_false,
            "false_assignment_wilson_95": wilson_interval(neg_false, len(NEGATIVE_CONTROLS)),
        },
        "per_case": per_case,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run 20/30-compound frozen blind NMR benchmark (physics vs 5-fold 3D NMRNet)"
    )
    parser.add_argument(
        "--suite",
        choices=["20", "stereo", "30"],
        default="20",
        help="Benchmark suite: '20' (constitutional), 'stereo' (10 3D stereochem/terpene), or '30' (combined)",
    )
    parser.add_argument(
        "--engines",
        nargs="+",
        choices=["physics_fallback", "sota_5fold", "sota_10fold"],
        default=None,
        help="Engines to evaluate (default: physics_fallback plus sota_5fold if checkpoints ready)",
    )
    parser.add_argument("--skip-critic", action="store_true", help="Skip closed-loop critic mode")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional JSON report path")
    args = parser.parse_args()

    violations = audit_no_network_or_db_imports()
    if violations:
        raise RuntimeError(f"Blind AST audit failed: {violations}")

    sota_status = inspect_sota_5fold_checkpoints()
    engines = args.engines or (
        ["physics_fallback", "sota_5fold"] if sota_status.available else ["physics_fallback"]
    )
    selected_cases = (
        FROZEN_20_CASES
        if args.suite == "20"
        else (STEREO_10_CASES if args.suite == "stereo" else FROZEN_30_CASES)
    )
    suite_label = (
        "20-Compound"
        if args.suite == "20"
        else ("10-Compound Stereo/Terpene" if args.suite == "stereo" else "30-Compound")
    )

    results: dict[str, Any] = {
        "schema": "measure-nmr-20compound-benchmark/1"
        if args.suite == "20"
        else f"measure-nmr-{args.suite}compound-benchmark/1",
        "suite": args.suite,
        "blind_isolation": True,
        "sota_5fold_checkpoints": sota_status.as_dict(),
        "engines": {},
    }
    with blind_file_isolation():
        for eng in engines:
            res = _eval_engine_suite(eng, run_critic=not args.skip_critic, cases=selected_cases)
            results["engines"][eng] = res
            fwd = res["forward_accuracy"]
            i1d = res["inverse_1d_only"]
            imm = res["inverse_multimodal_1d_2d_ms_ir"]
            crt = res["de_novo_critic_refinement"]
            nc = res["negative_controls"]
            print(f"\n=== {suite_label} Blind Benchmark: {eng} ({res['elapsed_seconds']}s) ===")
            print(
                f"  Forward MAE     : 1H = {fwd['mean_1h_mae_ppm']:.4f} ppm "
                f"(std={fwd['mean_1h_epistemic_std_ppm']}) | "
                f"13C = {fwd['mean_13c_mae_ppm']:.3f} ppm (std={fwd['mean_13c_epistemic_std_ppm']})"
            )
            print(
                f"  1D-only         : top-1 = {i1d['top1_correct']}/{res['n_cases']} "
                f"({i1d['top1_rate'] * 100:.1f}%, Wilson {i1d['top1_wilson_95']}), "
                f"top-3 = {i1d['top3_correct']}/{res['n_cases']}, "
                f"Tanimoto = {i1d['mean_morgan_tanimoto']:.4f}"
            )
            print(
                f"  1D+2D+MS+IR     : top-1 = {imm['top1_correct']}/{res['n_cases']} "
                f"({imm['top1_rate'] * 100:.1f}%, Wilson {imm['top1_wilson_95']}), "
                f"top-3 = {imm['top3_correct']}/{res['n_cases']}, "
                f"Tanimoto = {imm['mean_morgan_tanimoto']:.4f}, P(top1) = {imm['mean_top1_posterior']:.3f}"
            )
            if crt["enabled"]:
                print(
                    f"  De novo critic  : recovered = {crt['recovered']}/{res['n_cases']} "
                    f"({crt['recovery_rate'] * 100:.1f}%, Wilson {crt['recovery_wilson_95']}), "
                    f"Tanimoto = {crt['mean_morgan_tanimoto']:.4f}"
                )
            print(
                f"  Neg controls    : false_assignments = {nc['false_assignments']}/{nc['n_controls']} "
                f"(Wilson {nc['false_assignment_wilson_95']})"
            )
            missed_1d = [
                c["case_id"] + f"->{c['top1_1d_pred']}" for c in res["per_case"] if not c["top1_1d"]
            ]
            if missed_1d:
                print(f"  1D misses       : {', '.join(missed_1d)}")
            missed_mm = [
                c["case_id"] + f"->{c['top1_mm_pred']}" for c in res["per_case"] if not c["top1_mm"]
            ]
            if missed_mm:
                print(f"  Multimodal miss : {', '.join(missed_mm)}")
            if crt["enabled"]:
                missed_c = [
                    c["case_id"] for c in res["per_case"] if not c["critic_de_novo_recovered"]
                ]
                if missed_c:
                    print(f"  Critic misses   : {', '.join(missed_c)}")

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        print(f"\nWrote benchmark JSON: {args.json_out}")


if __name__ == "__main__":
    main()
