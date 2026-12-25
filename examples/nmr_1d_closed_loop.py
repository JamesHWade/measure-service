"""End-to-end closed-loop 1D NMR verification with bounded ppm-window re-inspection.

Demonstrates the acceptance workflow from issue #146 using an isolated temporary
SQLite store:
1. Registers an owned 300 MHz 1H NMR spectrum (Aspirin in CDCl3 with an
   overlapping residual CHCl3 peak at 7.260 ppm right beside the H-5 aromatic
   resonance at 7.285 ppm, plus an initial deliberate peak-picking mistake that
   includes the unmasked solvent spike and shifts the H-5 multiplet).
2. Runs verification #1 against the initial peak revision, observing degraded
   score and an unexplained resonance warning.
3. Reopens the disputed [7.16, 7.40] ppm interval via
   ``inspect_1d_nmr_window``, using Lorentzian deconvolution to separate the
   sharp CHCl3 singlet from the broader Aspirin H-5 signal.
4. Appends an immutable peak-list revision #2 via ``revise_1d_nmr_peaks``
   linked to the inspection ID while keeping revision #1 untouched.
5. Re-runs verification #2 inside the same session, confirming improved
   Aspirin verification while preserving both evaluation #1 and evaluation #2
   in SQLite history, and writes a standalone offline HTML report with the
   measured window + Lorentzian deconvolution SVG.
"""

from __future__ import annotations

import math
import os
import tempfile
from pathlib import Path

from measure_service import nmr_report, nmr_sessions
from measure_service.storage import connect


def _build_aspirin_1h_trace() -> tuple[list[float], list[float]]:
    """Build a 300.13 MHz 1H NMR trace (9.0..1.5 ppm) modeling Aspirin + overlapping CHCl3."""
    n = 3001
    ppm = [9.0 - i * (7.5 / (n - 1)) for i in range(n)]
    # Lorentzian peaks: (center_ppm, amplitude, hwhm_ppm)
    components = [
        (8.040, 1.0, 0.012),  # H-6 doublet (ortho to COOH)
        (7.530, 0.9, 0.014),  # H-4 triplet
        (7.285, 0.9, 0.014),  # H-5 triplet
        (7.260, 0.85, 0.005),  # Residual CHCl3 singlet overlapping H-5!
        (7.070, 1.0, 0.012),  # H-3 doublet (ortho to OAc)
        (2.294, 3.0, 0.008),  # Acetyl CH3 singlet (3H)
    ]
    intensity = []
    for x in ppm:
        val = 0.002 * math.sin(19.0 * x)
        for cen, amp, gam in components:
            val += amp * (gam * gam) / ((x - cen) ** 2 + gam * gam)
        intensity.append(round(val, 6))
    return ppm, intensity


def main() -> None:
    tmp_dir = Path(tempfile.mkdtemp(prefix="measure-nmr-1d-loop-"))
    os.environ["MEASURE_MCP_DATA_DIR"] = str(tmp_dir)
    connect().close()
    owner = "local"

    ppm, intensity = _build_aspirin_1h_trace()

    # 1. Register owned 1D 1H spectrum with deliberate peak-picking error in revision #1
    #    (residual CHCl3 at 7.260 ppm picked as an extra analyte peak + mis-picked spurious 4.65 ppm)
    bad_initial_1h = [
        nmr_sessions.NMR1HPeak(shift_ppm=8.04, multiplicity="d", integral_h=1.0),
        nmr_sessions.NMR1HPeak(shift_ppm=7.53, multiplicity="t", integral_h=1.0),
        nmr_sessions.NMR1HPeak(shift_ppm=7.26, multiplicity="s", integral_h=1.0),
        nmr_sessions.NMR1HPeak(shift_ppm=7.07, multiplicity="d", integral_h=1.0),
        nmr_sessions.NMR1HPeak(shift_ppm=4.65, multiplicity="s", integral_h=1.0),
        nmr_sessions.NMR1HPeak(shift_ppm=2.29, multiplicity="s", integral_h=3.0),
    ]
    reg = nmr_sessions.register_1d_nmr_spectrum(
        owner,
        nmr_sessions.NMRRegister1DSpectrumRequest(
            title="Aspirin 300 MHz 1H NMR in CDCl3 (closed-loop challenge)",
            nucleus="1H",
            solvent="CDCl3",
            frequency_mhz=300.13,
            ppm=ppm,
            intensity=intensity,
            specimen_id="spec-aspirin-lot42",
            processing_settings={"lb_hz": 0.3, "zf_size": 32768, "reference": "CHCl3=7.26"},
            excluded_intervals=[
                nmr_sessions.NMRExcludedInterval(lo_ppm=0.0, hi_ppm=0.1, label="TMS_region")
            ],
            initial_1h_peaks=bad_initial_1h,
        ),
    )
    spec_id = reg["spectrum_id"]
    rev1_id = reg["initial_revision"]["revision_id"]
    print(f"Registered owned 1D spectrum: {spec_id} (rev 1: {rev1_id})")
    print(f"  curve_sha256: {reg['curve_sha256'][:16]}...")

    candidates = [
        nmr_sessions.NMRCandidateInput(label="aspirin", structure="CC(=O)Oc1ccccc1C(=O)O"),
        nmr_sessions.NMRCandidateInput(
            label="4_acetoxybenzoic_acid", structure="CC(=O)Oc1ccc(C(=O)O)cc1"
        ),
    ]
    c13_peaks = [170.2, 169.8, 151.1, 134.8, 132.4, 126.2, 124.0, 122.2, 21.1]

    # 2. Verification attempt #1 using flawed revision #1
    eval1 = nmr_sessions.verify_and_record_nmr_session(
        owner,
        nmr_sessions.NMRVerifyRequest(
            title="Aspirin closed-loop elucidation",
            formula="C9H8O4",
            solvent="CDCl3",
            spectrum_1h_id=spec_id,
            peak_revision_1h_id=rev1_id,
            experimental_13c_peaks=c13_peaks,
            candidates=candidates,
        ),
    )
    sess_id = eval1["session_id"]
    top1 = eval1["result"]["leaderboard"][0]
    print(
        f"Eval #1 (rev 1): top={top1['label']}, score={top1['score']}, "
        f"1H MAE={top1['mae_1h_ppm']}, unexplained={eval1['result']['unexplained_resonances']['n_flagged']}"
    )

    # 3. Inspect disputed [7.18, 7.36] ppm window with 2-component Lorentzian deconvolution
    insp = nmr_sessions.inspect_1d_nmr_window(
        owner,
        nmr_sessions.NMRInspectWindowRequest(
            spectrum_id=spec_id,
            ppm_lo=7.18,
            ppm_hi=7.36,
            deconvolve=True,
            peak_centers=[7.285, 7.260],
            max_components=2,
        ),
    )
    deconv = insp["result"]["deconvolution"]
    print(
        f"Inspected window [7.18, 7.36] ppm ({insp['inspection_id']}): "
        f"R2={deconv['r_squared']:.5f}, components="
        + ", ".join(
            f"{c['center_ppm']:.4f} ppm (FWHM {c['fwhm_hz']:.1f} Hz)" for c in deconv["components"]
        )
    )

    # 4. Append immutable peak-list revision #2 correcting H-5 and removing spurious 4.65 ppm peak
    rev2 = nmr_sessions.revise_1d_nmr_peaks(
        owner,
        nmr_sessions.NMRRevisePeaksRequest(
            spectrum_id=spec_id,
            parent_revision_id=rev1_id,
            inspection_id=insp["inspection_id"],
            rationale="Deconvolved 7.285 ppm Aspirin H-5 triplet from sharp 7.260 ppm residual CHCl3 and removed spurious 4.65 ppm noise peak",
            revised_1h_peaks=[
                nmr_sessions.NMR1HPeak(shift_ppm=8.04, multiplicity="d", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=7.53, multiplicity="t", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=7.285, multiplicity="t", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=7.07, multiplicity="d", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=2.294, multiplicity="s", integral_h=3.0),
            ],
        ),
    )
    print(f"Appended peak revision #{rev2['revision_number']}: {rev2['revision_id']}")

    # 5. Re-run verification #2 inside the SAME session, keeping eval #1 intact in history
    eval2 = nmr_sessions.verify_and_record_nmr_session(
        owner,
        nmr_sessions.NMRVerifyRequest(
            session_id=sess_id,
            title="Aspirin closed-loop elucidation",
            formula="C9H8O4",
            solvent="CDCl3",
            spectrum_1h_id=spec_id,
            peak_revision_1h_id=rev2["revision_id"],
            experimental_13c_peaks=c13_peaks,
            candidates=candidates,
        ),
    )
    top2 = eval2["result"]["leaderboard"][0]
    print(
        f"Eval #2 (rev 2): top={top2['label']}, score={top2['score']}, "
        f"1H MAE={top2['mae_1h_ppm']} (improved by {top2['score'] - top1['score']:+.2f} pts)"
    )

    session = nmr_sessions.get_nmr_session(owner, sess_id)
    assert len(session["evaluations"]) == 2
    report_path = nmr_report.write_nmr_report(
        tmp_dir / "aspirin-closed-loop-report.html",
        eval2,
        window_inspections=[insp],
        title="Aspirin 1D NMR Closed-Loop Verification Report",
    )
    print(f"Session history preserves {len(session['evaluations'])} evaluations.")
    print(f"Wrote offline HTML report with measured window SVG: {report_path}")


if __name__ == "__main__":
    main()
