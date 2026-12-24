"""Executable local multimodal NMR + 2D edited HSQC + HRMS + FTIR client workflow (#145).

Reopens digest-verified 1D NMR, measured 600 MHz Ibuprofen 2D edited HSQC
cross-peaks (from measure#285), specimen-linked HRMS ([M-H]- exact mass and
M+1 isotope ratio), and FTIR functional-group bands behind a single candidate
ranking, verifying strict specimen_id linkage and exporting an offline HTML
multimodal report.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from measure_service import nmr_report, nmr_sessions
from measure_service.storage import connect


def main() -> None:
    tmp_dir = Path(tempfile.mkdtemp(prefix="measure-nmr-multimodal-"))
    os.environ["MEASURE_MCP_DATA_DIR"] = str(tmp_dir)
    connect().close()
    owner = "local"
    specimen_id = "spec-ibuprofen-lot-2026"

    # 1. Register measured 600 MHz Ibuprofen edited HSQC plane (CH/CH3 negative, CH2 positive)
    plane = nmr_sessions.register_2d_nmr_plane(
        owner,
        nmr_sessions.NMRRegister2DPlaneRequest(
            title="Ibuprofen 600 MHz Bruker hsqcedetgpsisp2.3 (CDCl3)",
            specimen_id=specimen_id,
            aliquot_id="aliquot-nmr-01",
            material_label="Ibuprofen Reference",
            experiment="HSQC",
            f2_nucleus="1H",
            f1_nucleus="13C",
            sign_convention="edited_ch_neg_ch2_pos",
            solvent="CDCl3",
            f2_freq_mhz=600.13,
            f1_freq_mhz=150.903,
            cross_peaks=[
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=0.921, f1_ppm=22.43, sign=-1),
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=7.238, f1_ppm=127.26, sign=-1),
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=1.527, f1_ppm=18.22, sign=-1),
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=7.121, f1_ppm=129.53, sign=-1),
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=2.466, f1_ppm=45.08, sign=1),
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=3.737, f1_ppm=45.08, sign=-1),
                nmr_sessions.NMR2DCrossPeakInput(f2_ppm=1.860, f1_ppm=30.19, sign=-1),
            ],
        ),
    )

    # 2. Register specimen-linked HRMS ([M-H]- at 205.1234 Da, M+1 = 0.143)
    ms_ev = nmr_sessions.register_modality_evidence(
        owner,
        nmr_sessions.NMRRegisterModalityEvidenceRequest(
            specimen_id=specimen_id,
            aliquot_id="aliquot-lcms-02",
            material_label="Ibuprofen Reference",
            modality="ms_hrms",
            status="acquired",
            observed_mz=205.1234,
            adduct="[M-H]-",
            mass_tolerance_ppm=10.0,
            observed_m_plus_1_ratio=0.143,
        ),
    )

    # 3. Register specimen-linked FTIR (strong carboxylic acid C=O at 1720 cm^-1 + broad O-H)
    ir_ev = nmr_sessions.register_modality_evidence(
        owner,
        nmr_sessions.NMRRegisterModalityEvidenceRequest(
            specimen_id=specimen_id,
            aliquot_id="aliquot-ir-03",
            material_label="Ibuprofen Reference",
            modality="ftir",
            status="acquired",
            bands=[
                nmr_sessions.IRBandInput(wavenumber_cm1=1720.0, intensity="strong"),
                nmr_sessions.IRBandInput(wavenumber_cm1=2955.0, intensity="broad"),
                nmr_sessions.IRBandInput(wavenumber_cm1=3180.0, intensity="broad"),
            ],
            confirmed_absent_groups=["nitrile_or_alkyne", "ester_co_single"],
        ),
    )

    # 4. Run blind multimodal verification across structural isomers AND a wrong-formula decoy
    verdict = nmr_sessions.verify_and_record_nmr_multimodal(
        owner,
        nmr_sessions.NMRVerifyMultimodalRequest(
            specimen_id=specimen_id,
            formula=None,  # Let HRMS + 1D + 2D + IR resolve formula and structure jointly!
            solvent="CDCl3",
            experimental_1h_peaks=[
                nmr_sessions.NMR1HPeak(shift_ppm=7.25, multiplicity="d", integral_h=2.0),
                nmr_sessions.NMR1HPeak(shift_ppm=7.13, multiplicity="d", integral_h=2.0),
                nmr_sessions.NMR1HPeak(shift_ppm=3.73, multiplicity="q", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=2.47, multiplicity="d", integral_h=2.0),
                nmr_sessions.NMR1HPeak(shift_ppm=1.87, multiplicity="m", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=1.52, multiplicity="d", integral_h=3.0),
                nmr_sessions.NMR1HPeak(shift_ppm=0.92, multiplicity="d", integral_h=6.0),
            ],
            experimental_13c_peaks=[
                180.83,
                140.89,
                136.97,
                129.42,
                127.30,
                45.04,
                30.21,
                22.42,
                18.11,
            ],
            plane_2d_ids=[plane["plane_id"]],
            ms_evidence_id=ms_ev["evidence_id"],
            ir_evidence_id=ir_ev["evidence_id"],
            candidates=[
                nmr_sessions.NMRCandidateInput(
                    label="ibuprofen", structure="CC(C)Cc1ccc(C(C)C(=O)O)cc1"
                ),
                nmr_sessions.NMRCandidateInput(
                    label="ethyl_ester_isomer", structure="CCOC(=O)Cc1ccc(C(C)C)cc1"
                ),
                nmr_sessions.NMRCandidateInput(
                    label="ortho_ibuprofen", structure="CC(C)Cc1ccccc1C(C)C(=O)O"
                ),
                nmr_sessions.NMRCandidateInput(
                    label="wrong_formula_ketone", structure="CC(C)Cc1ccc(C(=O)C)cc1"
                ),
            ],
        ),
    )

    print(f"Multimodal evaluation ID: {verdict['evaluation_id']} (specimen: {specimen_id})")
    print(
        f"Confidence tier: {verdict['result']['confidence_tier']}, abstain={verdict['result']['abstain']}"
    )
    for row in verdict["result"]["leaderboard"]:
        print(
            f"  #{row['rank']} {row['label']:22s} score={row['score']:6.2f} "
            f"(1D={row['score_1d']:5.2f}, 2D={row['evidence_2d']['score_delta']:+5.2f}, "
            f"MS={row['evidence_ms']['score_delta']:+5.2f}, IR={row['evidence_ir']['score_delta']:+5.2f}) "
            f"P={row['posterior_probability']:.3f}"
        )

    out_html = nmr_report.write_nmr_report(
        tmp_dir / "ibuprofen-multimodal-report.html",
        verdict,
        title="Ibuprofen Multimodal (1D + 2D HSQC + HRMS + FTIR) Verification Report",
    )
    print(f"Wrote offline multimodal HTML report: {out_html}")


if __name__ == "__main__":
    main()
