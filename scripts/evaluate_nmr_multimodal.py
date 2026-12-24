"""Frozen blind multimodal NMR benchmark: 1D-only vs 1D+2D vs specimen-linked NMR+MS/IR (#145).

Runs entirely offline under blind_file_isolation() with zero external lookups,
evaluating exact-match top-1 recovery, ambiguity reduction, abstention rates,
and false-assignment negative controls with paired Wilson 95% confidence
intervals.
"""

from __future__ import annotations

from typing import Any

from measure_methods.nmr.isolation import audit_no_network_or_db_imports, blind_file_isolation
from measure_methods.nmr.multimodal import verify_multimodal_candidate_pool, wilson_interval

# Frozen evaluation cases (defined prior to execution; zero post-hoc tuning).
# Includes real 600 MHz Ibuprofen edited HSQC cross-peaks (measure#285) and
# challenging regioisomer / functional-group transposition families.
FROZEN_POSITIVE_CASES: tuple[dict[str, Any], ...] = (
    {
        "case_id": "ibuprofen_600mhz_hsqc",
        "true_label": "ibuprofen",
        "formula": "C13H18O2",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.25, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 7.13, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 3.73, "multiplicity": "q", "integral_h": 1.0},
            {"shift_ppm": 2.47, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 1.87, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 1.52, "multiplicity": "d", "integral_h": 3.0},
            {"shift_ppm": 0.92, "multiplicity": "d", "integral_h": 6.0},
        ],
        "peaks_13c": [180.83, 140.89, 136.97, 129.42, 127.30, 45.04, 30.21, 22.42, 18.11],
        # Measured 600 MHz Bruker hsqcedetgpsisp2.3 cross-peaks (edited_ch_neg_ch2_pos)
        "planes_2d": [
            {
                "plane_id": "ibuprofen-hsqc-600mhz",
                "experiment": "HSQC",
                "sign_convention": "edited_ch_neg_ch2_pos",
                "status": "acquired",
                "cross_peaks": [
                    {"f2_ppm": 0.921, "f1_ppm": 22.43, "sign": -1},
                    {"f2_ppm": 7.238, "f1_ppm": 127.26, "sign": -1},
                    {"f2_ppm": 1.527, "f1_ppm": 18.22, "sign": -1},
                    {"f2_ppm": 7.121, "f1_ppm": 129.53, "sign": -1},
                    {"f2_ppm": 2.466, "f1_ppm": 45.08, "sign": +1},
                    {"f2_ppm": 3.737, "f1_ppm": 45.08, "sign": -1},
                    {"f2_ppm": 1.860, "f1_ppm": 30.19, "sign": -1},
                ],
            }
        ],
        "ms_evidence": {
            "status": "acquired",
            "observed_mz": 205.1234,
            "adduct": "[M-H]-",
            "mass_tolerance_ppm": 10.0,
            "observed_m_plus_1_ratio": 0.143,
        },
        "ir_evidence": {
            "status": "acquired",
            "modality": "ftir",
            "bands": [
                {"wavenumber_cm1": 1720.0, "intensity": "strong"},
                {"wavenumber_cm1": 2955.0, "intensity": "broad"},
                {"wavenumber_cm1": 3180.0, "intensity": "broad"},
            ],
            "confirmed_absent_groups": ["nitrile_or_alkyne", "ester_co_single"],
        },
        "candidates": [
            {"label": "ibuprofen", "structure": "CC(C)Cc1ccc(C(C)C(=O)O)cc1"},
            {"label": "ethyl_phenyl_ester_isomer", "structure": "CCOC(=O)Cc1ccc(C(C)C)cc1"},
            {"label": "ortho_ibuprofen", "structure": "CC(C)Cc1ccccc1C(C)C(=O)O"},
            {"label": "butyl_benzoate_isomer", "structure": "CCCCc1ccc(C(C)C(=O)O)cc1"},
        ],
    },
    {
        "case_id": "ethyl_acetate_vs_isomers",
        "true_label": "ethyl_acetate",
        "formula": "C4H8O2",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 4.12, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 2.05, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 1.26, "multiplicity": "t", "integral_h": 3.0},
        ],
        "peaks_13c": [171.1, 60.4, 21.0, 14.2],
        "planes_2d": [
            {
                "plane_id": "etac-hsqc",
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
        "ms_evidence": {
            "status": "acquired",
            "observed_mz": 89.0598,
            "adduct": "[M+H]+",
            "mass_tolerance_ppm": 10.0,
        },
        "ir_evidence": {
            "status": "acquired",
            "modality": "ftir",
            "bands": [
                {"wavenumber_cm1": 1742.0, "intensity": "strong"},
                {"wavenumber_cm1": 1241.0, "intensity": "strong"},
            ],
            "confirmed_absent_groups": ["hydroxyl_or_nh", "carboxylic_acid_oh"],
        },
        "candidates": [
            {"label": "ethyl_acetate", "structure": "CCOC(=O)C"},
            {"label": "methyl_propionate", "structure": "CCC(=O)OC"},
            {"label": "butyric_acid", "structure": "CCCC(=O)O"},
            {"label": "acetoin", "structure": "CC(=O)C(C)O"},
        ],
    },
    {
        "case_id": "aspirin_vs_functional_isomers",
        "true_label": "aspirin",
        "formula": "C9H8O4",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 8.04, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 7.53, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 7.28, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 7.07, "multiplicity": "d", "integral_h": 1.0},
            {"shift_ppm": 2.29, "multiplicity": "s", "integral_h": 3.0},
        ],
        "peaks_13c": [170.2, 169.8, 151.1, 134.8, 132.4, 126.2, 124.0, 122.2, 21.1],
        "planes_2d": [
            {
                "plane_id": "aspirin-hsqc",
                "experiment": "HSQC",
                "sign_convention": "edited_ch_pos_ch2_neg",
                "status": "acquired",
                "cross_peaks": [
                    {"f2_ppm": 8.04, "f1_ppm": 132.4, "sign": +1},
                    {"f2_ppm": 7.53, "f1_ppm": 134.8, "sign": +1},
                    {"f2_ppm": 7.28, "f1_ppm": 126.2, "sign": +1},
                    {"f2_ppm": 7.07, "f1_ppm": 124.0, "sign": +1},
                    {"f2_ppm": 2.29, "f1_ppm": 21.1, "sign": +1},
                ],
            }
        ],
        "ms_evidence": {
            "status": "acquired",
            "observed_mz": 179.0350,
            "adduct": "[M-H]-",
            "mass_tolerance_ppm": 10.0,
        },
        "ir_evidence": {
            "status": "acquired",
            "modality": "ftir",
            "bands": [
                {"wavenumber_cm1": 1754.0, "intensity": "strong"},
                {"wavenumber_cm1": 1689.0, "intensity": "strong"},
                {"wavenumber_cm1": 1188.0, "intensity": "strong"},
                {"wavenumber_cm1": 2980.0, "intensity": "broad"},
                {"wavenumber_cm1": 3200.0, "intensity": "broad"},
            ],
            "confirmed_absent_groups": ["nitrile_or_alkyne"],
        },
        "candidates": [
            {"label": "aspirin", "structure": "CC(=O)Oc1ccccc1C(=O)O"},
            {"label": "4_acetoxybenzoic_acid", "structure": "CC(=O)Oc1ccc(C(=O)O)cc1"},
            {"label": "methyl_phthalate_mono", "structure": "COC(=O)c1ccccc1C(=O)O"},
            {"label": "methyl_salicylate_wrong_formula", "structure": "COC(=O)c1ccccc1O"},
        ],
    },
    {
        "case_id": "benzonitrile_ir_ms_disambiguation",
        "true_label": "benzonitrile",
        "formula": None,  # Formula unknown: HRMS + IR + NMR must rank across formulas!
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 7.66, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 7.60, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 7.47, "multiplicity": "t", "integral_h": 2.0},
        ],
        "peaks_13c": [132.8, 132.1, 129.1, 118.8, 112.4],
        "planes_2d": [
            {
                "plane_id": "bn-hsqc",
                "experiment": "HSQC",
                "sign_convention": "edited_ch_pos_ch2_neg",
                "status": "acquired",
                "cross_peaks": [
                    {"f2_ppm": 7.66, "f1_ppm": 132.1, "sign": +1},
                    {"f2_ppm": 7.60, "f1_ppm": 132.8, "sign": +1},
                    {"f2_ppm": 7.47, "f1_ppm": 129.1, "sign": +1},
                ],
            }
        ],
        "ms_evidence": {
            "status": "acquired",
            "observed_mz": 104.0495,
            "adduct": "[M+H]+",
            "mass_tolerance_ppm": 10.0,
        },
        "ir_evidence": {
            "status": "acquired",
            "modality": "ftir",
            "bands": [{"wavenumber_cm1": 2231.0, "intensity": "strong"}],
            "confirmed_absent_groups": ["carbonyl_co", "hydroxyl_or_nh"],
        },
        "candidates": [
            {"label": "benzonitrile", "structure": "N#Cc1ccccc1"},
            {"label": "benzaldehyde_wrong_formula", "structure": "O=Cc1ccccc1"},
            {"label": "phenylacetylene_wrong_formula", "structure": "C#Cc1ccccc1"},
        ],
    },
)

# Negative control: library-absent unknown (true compound absent from candidate pool)
FROZEN_NEGATIVE_CONTROLS: tuple[dict[str, Any], ...] = (
    {
        "case_id": "absent_unknown_camphor_wrong_pool",
        "formula": "C10H16O",
        "solvent": "CDCl3",
        "peaks_1h": [
            {"shift_ppm": 2.35, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 2.09, "multiplicity": "t", "integral_h": 1.0},
            {"shift_ppm": 0.96, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 0.91, "multiplicity": "s", "integral_h": 3.0},
            {"shift_ppm": 0.84, "multiplicity": "s", "integral_h": 3.0},
        ],
        "peaks_13c": [219.6, 57.7, 46.8, 43.3, 43.0, 29.9, 27.0, 19.8, 19.1, 9.2],
        "ms_evidence": {
            "status": "acquired",
            "observed_mz": 153.1274,
            "adduct": "[M+H]+",
            "mass_tolerance_ppm": 10.0,
            "coeluting_ions": [
                {"mz": 195.1401, "rel_intensity": 0.32, "label": "coeluting_impurity"}
            ],
        },
        "ir_evidence": {
            "status": "acquired",
            "modality": "ftir",
            "bands": [{"wavenumber_cm1": 1744.0, "intensity": "strong"}],
            "confirmed_absent_groups": ["hydroxyl_or_nh"],
        },
        # Pool contains only wrong alcohols/ethers lacking ketone carbonyl -> must fail/abstain!
        "candidates": [
            {"label": "wrong_terpene_alcohol", "structure": "CC1=CCC(C(C)(C)O)CC1"},
            {"label": "wrong_ether", "structure": "CC1(C)OC2CCC1(C)CC2"},
        ],
    },
)


def run_frozen_benchmark() -> dict[str, Any]:
    assert audit_no_network_or_db_imports() == []
    modes = ("nmr_1d_only", "nmr_1d_plus_2d", "nmr_1d_2d_ms_ir")
    summary: dict[str, Any] = {}

    with blind_file_isolation():
        for mode in modes:
            n_top1 = 0
            n_abstain = 0
            posteriors: list[float] = []
            details: list[dict[str, Any]] = []

            for case in FROZEN_POSITIVE_CASES:
                use_2d = mode in {"nmr_1d_plus_2d", "nmr_1d_2d_ms_ir"}
                use_mm = mode == "nmr_1d_2d_ms_ir"
                res = verify_multimodal_candidate_pool(
                    solvent_name=case["solvent"],
                    formula=case["formula"],
                    experimental_1h_peaks=case["peaks_1h"],
                    experimental_13c_peaks=case["peaks_13c"],
                    measured_2d_planes=case["planes_2d"] if use_2d else None,
                    ms_evidence=case["ms_evidence"] if use_mm else None,
                    ir_evidence=case["ir_evidence"] if use_mm else None,
                    candidates=case["candidates"],
                )
                top = res["leaderboard"][0]
                hit = top["label"] == case["true_label"]
                n_top1 += int(hit)
                n_abstain += int(bool(res["abstain"]))
                posteriors.append(float(top["posterior_probability"]))
                details.append(
                    {
                        "case_id": case["case_id"],
                        "top_label": top["label"],
                        "true_label": case["true_label"],
                        "top1_correct": hit,
                        "score": top["score"],
                        "posterior": top["posterior_probability"],
                        "abstain": res["abstain"],
                    }
                )

            n_cases = len(FROZEN_POSITIVE_CASES)
            summary[mode] = {
                "n_cases": n_cases,
                "top1_correct": n_top1,
                "top1_rate": round(n_top1 / n_cases, 4),
                "top1_wilson_95": wilson_interval(n_top1, n_cases),
                "abstention_rate": round(n_abstain / n_cases, 4),
                "abstention_wilson_95": wilson_interval(n_abstain, n_cases),
                "mean_top1_posterior": round(sum(posteriors) / len(posteriors), 4),
                "cases": details,
            }

        # Negative controls: false-assignment rate when true compound is absent / coeluting impurity
        neg_false = 0
        neg_details = []
        for neg in FROZEN_NEGATIVE_CONTROLS:
            res = verify_multimodal_candidate_pool(
                solvent_name=neg["solvent"],
                formula=neg["formula"],
                experimental_1h_peaks=neg["peaks_1h"],
                experimental_13c_peaks=neg["peaks_13c"],
                ms_evidence=neg["ms_evidence"],
                ir_evidence=neg["ir_evidence"],
                candidates=neg["candidates"],
            )
            false_assign = not bool(res["abstain"])
            neg_false += int(false_assign)
            neg_details.append(
                {
                    "case_id": neg["case_id"],
                    "abstain": res["abstain"],
                    "confidence_tier": res["confidence_tier"],
                    "false_assignment": false_assign,
                }
            )
        summary["negative_controls"] = {
            "n_controls": len(FROZEN_NEGATIVE_CONTROLS),
            "false_assignments": neg_false,
            "false_assignment_wilson_95": wilson_interval(neg_false, len(FROZEN_NEGATIVE_CONTROLS)),
            "cases": neg_details,
        }

    return summary


def main() -> None:
    res = run_frozen_benchmark()
    print("=== Frozen Blind Multimodal NMR Evaluation (#145) ===")
    for mode in ("nmr_1d_only", "nmr_1d_plus_2d", "nmr_1d_2d_ms_ir"):
        m = res[mode]
        print(
            f"  {mode:18s}: top-1={m['top1_correct']}/{m['n_cases']} "
            f"({m['top1_rate'] * 100:.1f}%, 95% Wilson {m['top1_wilson_95']}), "
            f"mean_P(top1)={m['mean_top1_posterior']:.3f}, "
            f"abstain={m['abstention_rate'] * 100:.1f}%"
        )
    nc = res["negative_controls"]
    print(
        f"  negative_controls : false_assignments={nc['false_assignments']}/{nc['n_controls']} "
        f"(95% Wilson {nc['false_assignment_wilson_95']})"
    )


if __name__ == "__main__":
    main()
