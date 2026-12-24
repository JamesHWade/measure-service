"""End-to-end local example for the opt-in NMR structure verification MCP tools."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from measure_service import nmr_report, nmr_sessions


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="measure-nmr-example-") as tmp:
        os.environ["MEASURE_MCP_DATA_DIR"] = tmp
        caps = nmr_sessions.nmr_capabilities()
        print("NMR sidecar Python:", caps["capabilities"]["python_version"])
        print("RDKit version:", caps["capabilities"]["packages"]["rdkit"])
        print("Blind AST audit clean:", caps["capabilities"]["blind_isolation_audit_clean"])

        # Example: ethyl acetate vs methyl propionate (C4H8O2 in CDCl3)
        h_peaks = [
            nmr_sessions.NMR1HPeak(shift_ppm=4.12, multiplicity="q", integral_h=2.0, j_hz=[7.1]),
            nmr_sessions.NMR1HPeak(shift_ppm=2.05, multiplicity="s", integral_h=3.0),
            nmr_sessions.NMR1HPeak(shift_ppm=1.26, multiplicity="t", integral_h=3.0, j_hz=[7.1]),
        ]
        c_peaks = [171.1, 60.4, 21.0, 14.2]

        verify_req = nmr_sessions.NMRVerifyRequest(
            title="C4H8O2 ester isomer check",
            formula="C4H8O2",
            solvent="CDCl3",
            experimental_1h_peaks=h_peaks,
            experimental_13c_peaks=c_peaks,
            candidates=[
                nmr_sessions.NMRCandidateInput(label="ethyl_acetate", structure="CCOC(=O)C"),
                nmr_sessions.NMRCandidateInput(label="methyl_propionate", structure="CCC(=O)OC"),
            ],
        )
        eval_rec = nmr_sessions.verify_and_record_nmr_session("local", verify_req)
        print("Session ID:", eval_rec["session_id"])
        for row in eval_rec["result"]["leaderboard"]:
            print(
                f"  #{row['rank']} {row['label']} ({row['inchikey_14']}): "
                f"score={row['score']}, 13C MAE={row['mae_13c_ppm']}, 1H MAE={row['mae_1h_ppm']}"
            )

        cmp_req = nmr_sessions.NMRCompareRequest(
            structure_a="CCOC(=O)C",
            structure_b="CCC(=O)OC",
            formula="C4H8O2",
            solvent="CDCl3",
            experimental_1h_peaks=h_peaks,
            experimental_13c_peaks=c_peaks,
            session_id=eval_rec["session_id"],
        )
        cmp_rec = nmr_sessions.compare_and_record_nmr_isomers("local", cmp_req)
        print("MCS verdict:", cmp_rec["result"]["six_part_judge"]["6_verdict"])

        pred_2d = nmr_sessions.predict_nmr_2d_discriminators(
            nmr_sessions.NMRPredict2DRequest(
                structure_a="CCOC(=O)C",
                structure_b="CCC(=O)OC",
                solvent="CDCl3",
            )
        )
        print(
            "Unique HMBC discriminators (A vs B):",
            len(pred_2d["result"]["discriminators"]["hmbc"]["unique_to_candidate_a"]),
            "vs",
            len(pred_2d["result"]["discriminators"]["hmbc"]["unique_to_candidate_b"]),
        )

        report_path = Path(tmp) / "nmr-verification-report.html"
        nmr_report.write_nmr_report(report_path, eval_rec, comparison_record=cmp_rec)
        print("Wrote offline HTML report:", report_path, f"({report_path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
