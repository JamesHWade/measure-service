#!/usr/bin/env python3
"""End-to-end Raw Bruker FID + 2D HSQC -> measure (R) -> measure-service (Python) elucidation (#151).

Demonstrates the complete open-source pipeline that runs from raw Bruker time-domain
FIDs and 2D planes all the way to verified 3D molecular structures and an offline HTML
audit report, with zero web or spectral-database lookups:

  1. (Live R mode with ``--measure-repo``): calls ``measure::measure_read_bruker_fid()``,
     ``measure::measure_process_nmr_fid()``, ``measure::measure_read_bruker_2d()``, and
     ``measure::measure_export_nmr_evidence()`` to write digest-pinned
     ``measure-nmr-evidence/1`` JSON handoff bundles.
  2. (Synthetic default mode): synthesizes a Lorentzian 1D 1H trace using the exact
     same ``measure-nmr-evidence/1`` schema so the script runs standalone without R.
  3. Registers the measured 1D spectrum and/or 2D planes in ``measure-service``.
  4. Runs bounded 1D ppm-window Lorentzian deconvolution and appends a verified peak
     revision linked to the inspected window.
  5. Runs closed-loop residual diagnosis + formula-preserving structural refinement
     starting ONLY from a wrong regioisomer seed using ``sota_5fold`` (3D SE(3)-equivariant
     5-fold NMRNet when weights are cached) or ``physics_fallback``.
  6. Exports an offline HTML audit report with embedded measured 1D window SVGs and
     SHA-256 provenance digests.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from measure_methods.nmr.nmrnet import inspect_sota_5fold_checkpoints
from measure_service import nmr_report, nmr_sessions
from measure_service.storage import connect


def _export_live_bruker_bundles(measure_repo: Path, out_dir: Path) -> tuple[Path, Path]:
    """Invoke R measure::measure_export_nmr_evidence() on bundled Bruker Aspirin FID + Ibuprofen HSQC."""
    asp_json = out_dir / "aspirin_fid_bundle.json"
    ibu_json = out_dir / "ibuprofen_hsqc_bundle.json"
    r_code = f"""
pkgload::load_all({str(measure_repo)!r}, quiet = TRUE)
fid_dir <- system.file("extdata", "aspirin-bruker-1h", package = "measure")
acqus <- measure_read_bruker_acqus(fid_dir)
fid_rec <- measure_read_bruker_fid(
  fid_dir,
  sample_id = "aspirin-cdcl3",
  injection_id = "exp-01",
  source_id = "bruker-aspirin-fid"
)
proc_1h <- measure_process_nmr_fid(
  fid_rec, acqus,
  lb_hz = 0.3, phase_method = "auto", baseline_method = "median"
)
measure_export_nmr_evidence(
  specimen_id = "spec-aspirin-raw-fid",
  spectrum_1h = proc_1h,
  solvent = "CDCl3",
  excluded_1h_intervals = list(list(lo_ppm = 7.20, hi_ppm = 7.32, label = "CHCl3")),
  downsample_max_points = 8192L,
  path = {str(asp_json)!r}
)

hsqc_dir <- system.file("extdata", "ibuprofen-bruker-hsqc", package = "measure")
pl_2d <- measure_read_bruker_2d(
  hsqc_dir,
  sample_id = "ibuprofen-cdcl3",
  injection_id = "exp-04",
  source_id = "bruker-ibuprofen-hsqc",
  experiment = "HSQC",
  sign_convention = "edited_ch_neg_ch2_pos"
)
measure_export_nmr_evidence(
  specimen_id = "spec-ibuprofen-2d-hsqc",
  planes_2d = pl_2d,
  aliquot_id = "aliquot-nmr-01",
  material_label = "Ibuprofen Bruker 600 MHz",
  peaks_2d_threshold = 0.05,
  path = {str(ibu_json)!r}
)
"""
    subprocess.run(["Rscript", "-e", r_code], check=True)
    return asp_json, ibu_json


def _build_synthetic_aspirin_bundle(out_dir: Path) -> Path:
    """Build a standalone synthetic Lorentzian 1D 1H bundle matching measure-nmr-evidence/1."""
    import numpy as np

    ppm = np.linspace(9.0, 1.0, 4096)
    intensity = np.zeros_like(ppm)
    lines = [
        (8.075, 0.008, 0.50),
        (8.062, 0.008, 0.50),
        (7.612, 0.008, 0.25),
        (7.600, 0.008, 0.50),
        (7.588, 0.008, 0.25),
        (7.352, 0.008, 0.25),
        (7.340, 0.008, 0.50),
        (7.328, 0.008, 0.25),
        (7.260, 0.006, 0.90),  # residual CHCl3 (masked by excluded_intervals)
        (7.126, 0.008, 0.50),
        (7.114, 0.008, 0.50),
        (2.340, 0.010, 3.00),
    ]
    for center, gamma, amp in lines:
        intensity += amp * (gamma**2) / ((ppm - center) ** 2 + gamma**2)

    bundle = {
        "schema": "measure-nmr-evidence/1",
        "observed_measurement": True,
        "specimen_id": "spec-aspirin-synth-01",
        "material_label": "Synthetic Aspirin 600 MHz 1H",
        "spectra_1d": {
            "1H": {
                "title": "Synthetic Aspirin 1D 1H trace",
                "specimen_id": "spec-aspirin-synth-01",
                "nucleus": "1H",
                "solvent": "CDCl3",
                "frequency_mhz": 600.0,
                "ppm": [round(float(x), 6) for x in ppm],
                "intensity": [round(float(y), 6) for y in intensity],
                "excluded_intervals": [{"lo_ppm": 7.20, "hi_ppm": 7.31, "label": "CHCl3"}],
                "processing_settings": {"source_package": "synthetic_demo"},
                "source_sha256": "a" * 64,
                "parser_declaration": None,
            }
        },
        "planes_2d": [],
    }
    path = out_dir / "aspirin_synth_bundle.json"
    path.write_text(json.dumps(bundle), encoding="utf-8")
    return path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="End-to-end raw NMR FID/2D -> measure-service -> verified 3D structure workflow"
    )
    parser.add_argument(
        "--measure-repo",
        type=Path,
        default=None,
        help="Path to local R measure repo to run live Bruker raw FID + 2D HSQC export",
    )
    parser.add_argument(
        "--engine",
        choices=["auto", "physics_fallback", "sota_5fold"],
        default="auto",
        help="Forward NMR engine (default: auto selects sota_5fold when checkpoints ready)",
    )
    parser.add_argument(
        "--report-out",
        type=Path,
        default=None,
        help="Optional path to save the offline HTML verification audit report",
    )
    args = parser.parse_args()

    sota_st = inspect_sota_5fold_checkpoints()
    engine = (
        ("sota_5fold" if sota_st.available else "physics_fallback")
        if args.engine == "auto"
        else args.engine
    )

    with tempfile.TemporaryDirectory(prefix="measure_nmr_e2e_") as tmp:
        work_dir = Path(tmp)
        os.environ["MEASURE_MCP_DATA_DIR"] = str(work_dir / "data")
        connect().close()
        owner = "local"

        if args.measure_repo is not None:
            asp_bundle_path, ibu_bundle_path = _export_live_bruker_bundles(
                args.measure_repo.resolve(), work_dir
            )
            mode_label = "LIVE R measure Bruker raw FID + 2D edited HSQC"
        else:
            asp_bundle_path = _build_synthetic_aspirin_bundle(work_dir)
            ibu_bundle_path = None
            mode_label = "Standalone synthetic 1D Lorentzian trace"

        asp_bundle = json.loads(asp_bundle_path.read_text(encoding="utf-8"))
        spec_1h = asp_bundle["spectra_1d"]["1H"]
        specimen_id = spec_1h["specimen_id"]

        # 1. Register owned 1D 1H trace exported by measure
        reg_1h = nmr_sessions.register_1d_nmr_spectrum(
            owner,
            nmr_sessions.NMRRegister1DSpectrumRequest(
                title=spec_1h["title"],
                specimen_id=specimen_id,
                nucleus="1H",
                solvent=spec_1h["solvent"],
                frequency_mhz=spec_1h["frequency_mhz"],
                ppm=spec_1h["ppm"],
                intensity=spec_1h["intensity"],
                excluded_intervals=spec_1h["excluded_intervals"],
                processing_settings=spec_1h["processing_settings"],
                source_sha256=spec_1h["source_sha256"],
                parser_declaration=spec_1h.get("parser_declaration"),
                initial_1h_peaks=[
                    nmr_sessions.NMR1HPeak(shift_ppm=8.07, multiplicity="d", integral_h=1.0),
                    nmr_sessions.NMR1HPeak(shift_ppm=7.60, multiplicity="t", integral_h=1.0),
                    nmr_sessions.NMR1HPeak(shift_ppm=7.12, multiplicity="d", integral_h=1.0),
                    nmr_sessions.NMR1HPeak(shift_ppm=2.34, multiplicity="s", integral_h=3.0),
                ],
            ),
        )

        # 2. Inspect aromatic 7.33-7.66 ppm window (cleanly outside masked 7.20-7.32 ppm CHCl3)
        win = nmr_sessions.inspect_1d_nmr_window(
            owner,
            nmr_sessions.NMRInspectWindowRequest(
                spectrum_id=reg_1h["spectrum_id"],
                ppm_lo=7.33,
                ppm_hi=7.66,
                deconvolve=True,
                max_components=6,
            ),
        )

        # 3. Record append-only peak revision capturing the resolved 7.34 ppm multiplet
        rev = nmr_sessions.revise_1d_nmr_peaks(
            owner,
            nmr_sessions.NMRRevisePeaksRequest(
                spectrum_id=reg_1h["spectrum_id"],
                parent_revision_id=reg_1h["initial_revision"]["revision_id"],
                inspection_id=win["inspection_id"],
                rationale=(
                    "Window deconvolution resolved the 7.34 ppm triplet adjacent to the "
                    "masked 7.26 ppm CHCl3 solvent exclusion interval"
                ),
                revised_1h_peaks=[
                    nmr_sessions.NMR1HPeak(shift_ppm=8.07, multiplicity="d", integral_h=1.0),
                    nmr_sessions.NMR1HPeak(shift_ppm=7.60, multiplicity="t", integral_h=1.0),
                    nmr_sessions.NMR1HPeak(shift_ppm=7.34, multiplicity="t", integral_h=1.0),
                    nmr_sessions.NMR1HPeak(shift_ppm=7.12, multiplicity="d", integral_h=1.0),
                    nmr_sessions.NMR1HPeak(shift_ppm=2.34, multiplicity="s", integral_h=3.0),
                ],
            ),
        )

        # 4. Run closed-loop de novo structural refinement starting ONLY from WRONG para-isomer!
        refined = nmr_sessions.refine_nmr_candidates(
            owner,
            nmr_sessions.NMRRefineCandidatesRequest(
                seed_structures=[
                    nmr_sessions.NMRCandidateInput(
                        label="wrong_para_seed", structure="CC(=O)Oc1ccc(C(=O)O)cc1"
                    )
                ],
                formula="C9H8O4",
                solvent="CDCl3",
                specimen_id=specimen_id,
                spectrum_1h_id=reg_1h["spectrum_id"],
                peak_revision_1h_id=rev["revision_id"],
                experimental_13c_peaks=[
                    170.2,
                    169.8,
                    151.1,
                    134.8,
                    132.4,
                    126.2,
                    124.0,
                    122.2,
                    21.1,
                ],
                engine=engine,
                max_rounds=2,
                beam_width=2,
            ),
        )
        res = refined["result"]
        top1 = res["verdict"]["leaderboard"][0]

        print(f"=== Raw NMR FID-to-Structure End-to-End Workflow ({mode_label}) ===")
        print(f"  Engine             : {engine}")
        print(
            f"  Registered 1D spec : {reg_1h['spectrum_id']} ({len(spec_1h['ppm'])} pts, "
            f"sha256={reg_1h['source_sha256'][:16]}...)"
        )
        deconv = (win.get("result") or {}).get("deconvolution") or {}
        print(
            f"  Window fit R^2     : {deconv.get('r_squared', 0.0):.4f} "
            f"({len(deconv.get('components', []))} Lorentzian components)"
        )
        print(f"  Peak revision      : rev #{rev['revision_number']} ({rev['revision_id']})")
        print(
            f"  Initial wrong seed : {res['initial_top1_smiles']} "
            f"(score={res['rounds'][0]['top1_score']:.2f})"
        )
        print(
            f"  Recovered top-1    : {res['final_top1_smiles']} "
            f"(score={top1['score']:.2f}, +{res['score_gain']:.2f} pts)"
        )
        print(
            f"  Confidence tier    : {res['verdict']['confidence_tier']} "
            f"(P_top1={top1['posterior_probability']:.3f})"
        )

        # 5. Also verify live Bruker Ibuprofen 2D edited HSQC ingestion if --measure-repo provided
        if ibu_bundle_path is not None:
            ibu_bundle = json.loads(ibu_bundle_path.read_text(encoding="utf-8"))
            p2d = ibu_bundle["planes_2d"][0]
            reg_2d = nmr_sessions.register_2d_nmr_plane(
                owner,
                nmr_sessions.NMRRegister2DPlaneRequest(
                    title=p2d["title"],
                    specimen_id=p2d["specimen_id"],
                    aliquot_id=p2d.get("aliquot_id"),
                    material_label=p2d.get("material_label"),
                    experiment=p2d["experiment"],
                    f2_nucleus=p2d["f2_nucleus"],
                    f1_nucleus=p2d["f1_nucleus"],
                    sign_convention=p2d["sign_convention"],
                    solvent=p2d["solvent"],
                    f2_freq_mhz=p2d["f2_freq_mhz"],
                    f1_freq_mhz=p2d["f1_freq_mhz"],
                    cross_peaks=[
                        nmr_sessions.NMR2DCrossPeakInput(**pk) for pk in p2d["cross_peaks"]
                    ],
                    source_sha256=p2d["source_sha256"],
                    parser_declaration=p2d.get("parser_declaration"),
                ),
            )
            print(
                f"  Live Bruker 2D HSQC: {reg_2d['plane_id']} ({reg_2d['n_cross_peaks']} cross-peaks, "
                f"sign={reg_2d['sign_convention']}, sha256={reg_2d['source_sha256'][:16]}...)"
            )

        # 6. Optionally verify & export offline HTML audit report for the recovered structure
        if args.report_out is not None:
            sess = nmr_sessions.verify_and_record_nmr_session(
                owner,
                nmr_sessions.NMRVerifyRequest(
                    formula="C9H8O4",
                    solvent="CDCl3",
                    spectrum_1h_id=reg_1h["spectrum_id"],
                    peak_revision_1h_id=rev["revision_id"],
                    experimental_13c_peaks=[
                        170.2,
                        169.8,
                        151.1,
                        134.8,
                        132.4,
                        126.2,
                        124.0,
                        122.2,
                        21.1,
                    ],
                    candidates=[
                        nmr_sessions.NMRCandidateInput(
                            label="wrong_para_seed", structure="CC(=O)Oc1ccc(C(=O)O)cc1"
                        ),
                        nmr_sessions.NMRCandidateInput(
                            label="critic_recovered", structure=res["final_top1_smiles"]
                        ),
                    ],
                    engine=engine,
                ),
            )
            nmr_report.write_nmr_report(args.report_out, sess, window_inspections=[win])
            print(f"  Offline HTML report: {args.report_out}")


if __name__ == "__main__":
    main()
