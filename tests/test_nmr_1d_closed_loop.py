"""Tests for owned 1D NMR spectra, bounded ppm-window re-inspection, deconvolution, revisions, and mixture warnings (#146)."""

from __future__ import annotations

import math

import pytest

from measure_methods.nmr.isolation import audit_no_network_or_db_imports
from measure_methods.nmr.spectra_1d import (
    deconvolve_lorentzian_window,
    detect_unexplained_resonances,
    extract_initial_1d_peaks,
    slice_1d_ppm_window,
)
from measure_service import nmr_report, nmr_sessions
from measure_service.storage import connect


def _synthetic_lorentzian_trace() -> tuple[list[float], list[float]]:
    n = 1501
    ppm = [9.0 - i * (7.5 / (n - 1)) for i in range(n)]
    comps = [
        (8.040, 1.0, 0.012),
        (7.530, 0.9, 0.014),
        (7.285, 0.9, 0.014),
        (7.260, 0.85, 0.006),
        (7.070, 1.0, 0.012),
        (2.294, 3.0, 0.008),
    ]
    ys = []
    for x in ppm:
        val = 0.0
        for cen, amp, gam in comps:
            val += amp * (gam * gam) / ((x - cen) ** 2 + gam * gam)
        ys.append(val)
    return ppm, ys


def test_spectra_1d_module_keeps_blind_ast_audit_clean():
    assert audit_no_network_or_db_imports() == []


def test_excluded_interval_masking_refuses_silent_bridging_and_flags_saturation():
    ppm, ys = _synthetic_lorentzian_trace()

    # Slice overlapping an excluded CHCl3 interval masks points as None and refuses single-span integration
    win = slice_1d_ppm_window(
        ppm,
        ys,
        7.15,
        7.35,
        excluded_intervals=[{"lo_ppm": 7.24, "hi_ppm": 7.27, "label": "CDCl3_residual"}],
        integrate=True,
    )
    assert win["overlaps_excluded_interval"] is True
    assert win["n_masked_points"] > 0
    assert win["integral_area"] is None
    assert "no silent bridging" in (win["integral_refused_reason"] or "")
    assert any(p["intensity"] is None for p in win["points"])

    # Clean non-overlapping window integrates cleanly
    clean = slice_1d_ppm_window(
        ppm,
        ys,
        2.15,
        2.45,
        excluded_intervals=[{"lo_ppm": 7.24, "hi_ppm": 7.27, "label": "CDCl3_residual"}],
        integrate=True,
        frequency_mhz=300.13,
    )
    assert clean["overlaps_excluded_interval"] is False
    assert clean["integral_area"] is not None and clean["integral_area"] > 0.0
    assert clean["deconvolution"] is not None
    assert clean["deconvolution"]["r_squared"] > 0.99
    assert abs(clean["deconvolution"]["components"][0]["center_ppm"] - 2.294) < 0.003

    # Clipped flat-top peak triggers saturation_detected
    ys_clip = [min(y, 1.5) for y in ys]
    sat_win = slice_1d_ppm_window(ppm, ys_clip, 2.20, 2.40, deconvolve=False)
    assert sat_win["saturation_detected"] is True
    assert any("saturation" in w.lower() for w in sat_win["warnings"])


def test_lorentzian_deconvolution_resolves_overlapping_peaks_and_flags_missing_component():
    ppm, ys = _synthetic_lorentzian_trace()
    sub_x = [x for x in ppm if 7.18 <= x <= 7.36]
    sub_y = [y for x, y in zip(ppm, ys) if 7.18 <= x <= 7.36]

    # 1-component fit leaves an unexplained residual peak
    fit1 = deconvolve_lorentzian_window(sub_x, sub_y, peak_centers=[7.285], max_components=1)
    assert fit1["unexplained_residual_peak"] is True

    # 2-component fit resolves 7.285 and 7.260 ppm with high R^2
    fit2 = deconvolve_lorentzian_window(
        sub_x, sub_y, peak_centers=[7.285, 7.260], frequency_mhz=300.13, max_components=2
    )
    assert fit2["r_squared"] > 0.98
    centers = sorted(c["center_ppm"] for c in fit2["components"])
    assert abs(centers[0] - 7.260) < 0.005
    assert abs(centers[1] - 7.285) < 0.005

    # Coarse 5-point window must clamp initial linewidth inside optimizer bounds (no infeasible x0)
    coarse_fit = deconvolve_lorentzian_window([0.0, 0.1, 0.2, 0.3, 0.4], [0.1, 0.4, 1.0, 0.4, 0.1])
    assert coarse_fit["n_components"] >= 1
    assert math.isfinite(coarse_fit["r_squared"])

    # Supplying both inline peaks and a linked spectrum for the same nucleus must be rejected
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="not both"):
        nmr_sessions.NMRVerifyRequest(
            formula="C9H8O4",
            solvent="CDCl3",
            spectrum_1h_id="nmr_spec_1234567890ab",
            experimental_1h_peaks=[nmr_sessions.NMR1HPeak(shift_ppm=2.29)],
            candidates=[nmr_sessions.NMRCandidateInput(structure="CC(=O)Oc1ccccc1C(=O)O")],
        )
    with pytest.raises(ValidationError, match="not both"):
        nmr_sessions.NMRVerifyRequest(
            formula="C9H8O4",
            solvent="CDCl3",
            spectrum_13c_id="nmr_spec_1234567890ab",
            experimental_13c_peaks=[170.0],
            candidates=[nmr_sessions.NMRCandidateInput(structure="CC(=O)Oc1ccccc1C(=O)O")],
        )


def test_unexplained_resonance_mixture_warning_does_not_drop_extra_peaks():
    align_1h = {
        "matches": [
            {"obs_ppm": 4.12, "pred_ppm": 4.08, "abs_error_ppm": 0.04, "unmatched": False},
            {"obs_ppm": 3.45, "pred_ppm": None, "abs_error_ppm": 2.5, "unmatched": True},
        ]
    }
    align_13c = {"matches": []}
    out = detect_unexplained_resonances(align_1h, align_13c)
    assert out["mixture_or_impurity_warning"] is True
    assert out["n_flagged"] == 1
    assert "mixture" in (out["warning"] or "").lower()

    # If the peak sits inside an explicitly declared excluded solvent interval, it is not flagged
    out_masked = detect_unexplained_resonances(
        align_1h,
        align_13c,
        excluded_1h_intervals=[{"lo_ppm": 3.40, "hi_ppm": 3.50, "label": "MeOH_impurity"}],
    )
    assert out_masked["mixture_or_impurity_warning"] is False
    assert out_masked["n_flagged"] == 0


def test_owned_1d_spectrum_lifecycle_append_only_revisions_and_owner_isolation(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    connect().close()

    ppm, ys = _synthetic_lorentzian_trace()
    extracted = extract_initial_1d_peaks(ppm, ys, nucleus="1H")
    assert len(extracted["peaks"]) >= 5

    reg = nmr_sessions.register_1d_nmr_spectrum(
        "alice",
        nmr_sessions.NMRRegister1DSpectrumRequest(
            title="Alice Aspirin 1H",
            nucleus="1H",
            solvent="CDCl3",
            frequency_mhz=300.13,
            ppm=ppm,
            intensity=ys,
            specimen_id="spec-001",
            excluded_intervals=[
                nmr_sessions.NMRExcludedInterval(lo_ppm=7.24, hi_ppm=7.27, label="CDCl3")
            ],
        ),
    )
    assert reg["observed_measurement"] is True
    spec_id = reg["spectrum_id"]
    rev1_id = reg["initial_revision"]["revision_id"]

    # Cross-owner inspection and peak revision must be rejected
    with pytest.raises(ValueError, match="not found"):
        nmr_sessions.inspect_1d_nmr_window(
            "bob",
            nmr_sessions.NMRInspectWindowRequest(spectrum_id=spec_id, ppm_lo=2.15, ppm_hi=2.45),
        )
    with pytest.raises(ValueError, match="not found"):
        nmr_sessions.revise_1d_nmr_peaks(
            "bob",
            nmr_sessions.NMRRevisePeaksRequest(
                spectrum_id=spec_id,
                parent_revision_id=rev1_id,
                rationale="unauthorized edit",
                revised_1h_peaks=[nmr_sessions.NMR1HPeak(shift_ppm=2.29)],
            ),
        )

    # Owner inspects window and appends immutable revision #2
    insp = nmr_sessions.inspect_1d_nmr_window(
        "alice",
        nmr_sessions.NMRInspectWindowRequest(
            spectrum_id=spec_id, ppm_lo=2.15, ppm_hi=2.45, deconvolve=True
        ),
    )
    assert insp["observed_measurement"] is True
    assert insp["result"]["deconvolution"]["r_squared"] > 0.99

    rev2 = nmr_sessions.revise_1d_nmr_peaks(
        "alice",
        nmr_sessions.NMRRevisePeaksRequest(
            spectrum_id=spec_id,
            parent_revision_id=rev1_id,
            inspection_id=insp["inspection_id"],
            rationale="Confirmed acetyl CH3 at 2.294 ppm by Lorentzian fit",
            revised_1h_peaks=[
                nmr_sessions.NMR1HPeak(shift_ppm=2.294, multiplicity="s", integral_h=3.0)
            ],
        ),
    )
    assert rev2["revision_number"] == 2
    assert rev2["parent_revision_id"] == rev1_id
    assert rev2["inspection_id"] == insp["inspection_id"]
    assert rev2["peaks_sha256"] != reg["initial_revision"]["peaks_sha256"]

    # Schema initialization must preserve active BEGIN IMMEDIATE write transactions
    from measure_service.nmr_schema import ensure_nmr_schema
    from measure_service.storage import registry_connection

    with registry_connection(write=True) as con:
        assert con.in_transaction is True
        ensure_nmr_schema(con)
        assert con.in_transaction is True

    # Solvent mismatch between linked owned spectrum (CDCl3) and verify request (D2O) must fail closed
    with pytest.raises(ValueError, match="Solvent mismatch"):
        nmr_sessions.verify_and_record_nmr_session(
            "alice",
            nmr_sessions.NMRVerifyRequest(
                formula="C9H8O4",
                solvent="D2O",
                spectrum_1h_id=spec_id,
                candidates=[nmr_sessions.NMRCandidateInput(structure="CC(=O)Oc1ccccc1C(=O)O")],
            ),
        )

    # Offline HTML report embeds the measured 1D window SVG without external dependencies
    fake_eval = {
        "session_id": "nmr_sess_test",
        "evaluation_id": "nmr_eval_test",
        "result": {
            "engine": "physics_fallback",
            "blind_isolation": True,
            "apply_calibration": False,
            "stoichiometry": {"normalized_formula": "C9H8O4"},
            "solvent": {"canonical_name": "CDCl3"},
            "confidence_tier": "ambiguous",
            "reserve_h0_probability": 0.2,
            "abstain": False,
            "abstention_reasons": [],
            "leaderboard": [],
        },
        "provenance": {
            "request_sha256": "a" * 64,
            "response_sha256": "b" * 64,
            "subprocess_elapsed_seconds": 0.1,
            "linked_spectra": {
                "1H": {
                    "spectrum_id": spec_id,
                    "revision_id": rev2["revision_id"],
                    "revision_number": 2,
                    "peaks_sha256": rev2["peaks_sha256"],
                }
            },
        },
    }
    html_out = nmr_report.render_nmr_report_html(fake_eval, window_inspections=[insp])
    assert "Inspected Measured 1D Trace Windows" in html_out
    assert spec_id in html_out
    assert "<polyline" in html_out
    assert "http://" not in html_out and "https://" not in html_out


@pytest.mark.nmr_backend
def test_end_to_end_1d_closed_loop_challenge_and_history_preservation(tmp_path, monkeypatch):
    try:
        __import__("rdkit")
        __import__("scipy")
    except ImportError:
        pytest.skip("optional measure_methods.nmr dependencies not installed")

    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    connect().close()
    ppm, ys = _synthetic_lorentzian_trace()

    # Deliberate peak-picking artifact in rev 1: extra unmatched 4.65 ppm peak + wrong 7.26 singlet
    reg = nmr_sessions.register_1d_nmr_spectrum(
        "alice",
        nmr_sessions.NMRRegister1DSpectrumRequest(
            title="Aspirin challenge",
            nucleus="1H",
            solvent="CDCl3",
            frequency_mhz=300.13,
            ppm=ppm,
            intensity=ys,
            initial_1h_peaks=[
                nmr_sessions.NMR1HPeak(shift_ppm=8.04, multiplicity="d", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=7.53, multiplicity="t", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=7.26, multiplicity="s", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=7.07, multiplicity="d", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=4.65, multiplicity="s", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=3.60, multiplicity="s", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=2.294, multiplicity="s", integral_h=3.0),
            ],
        ),
    )
    spec_id = reg["spectrum_id"]
    rev1_id = reg["initial_revision"]["revision_id"]

    # Cross-owner linkage in verify request must fail closed
    with pytest.raises(ValueError, match="not found"):
        nmr_sessions.verify_and_record_nmr_session(
            "bob",
            nmr_sessions.NMRVerifyRequest(
                formula="C9H8O4",
                solvent="CDCl3",
                spectrum_1h_id=spec_id,
                candidates=[nmr_sessions.NMRCandidateInput(structure="CC(=O)Oc1ccccc1C(=O)O")],
            ),
        )

    cands = [
        nmr_sessions.NMRCandidateInput(label="aspirin", structure="CC(=O)Oc1ccccc1C(=O)O"),
        nmr_sessions.NMRCandidateInput(label="para_isomer", structure="CC(=O)Oc1ccc(C(=O)O)cc1"),
    ]
    c13 = [170.2, 169.8, 151.1, 134.8, 132.4, 126.2, 124.0, 122.2, 21.1]

    ev1 = nmr_sessions.verify_and_record_nmr_session(
        "alice",
        nmr_sessions.NMRVerifyRequest(
            formula="C9H8O4",
            solvent="CDCl3",
            spectrum_1h_id=spec_id,
            peak_revision_1h_id=rev1_id,
            experimental_13c_peaks=c13,
            candidates=cands,
        ),
    )
    assert ev1["result"]["unexplained_resonances"]["has_unexplained_resonances"] is True
    assert math.isfinite(ev1["result"]["leaderboard"][0]["score"])

    insp = nmr_sessions.inspect_1d_nmr_window(
        "alice",
        nmr_sessions.NMRInspectWindowRequest(
            spectrum_id=spec_id,
            ppm_lo=7.18,
            ppm_hi=7.36,
            peak_centers=[7.285, 7.260],
            max_components=2,
        ),
    )
    rev2 = nmr_sessions.revise_1d_nmr_peaks(
        "alice",
        nmr_sessions.NMRRevisePeaksRequest(
            spectrum_id=spec_id,
            parent_revision_id=rev1_id,
            inspection_id=insp["inspection_id"],
            rationale="Separated H-5 from CHCl3 and removed extra artifact peaks",
            revised_1h_peaks=[
                nmr_sessions.NMR1HPeak(shift_ppm=8.04, multiplicity="d", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=7.53, multiplicity="t", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=7.285, multiplicity="t", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=7.07, multiplicity="d", integral_h=1.0),
                nmr_sessions.NMR1HPeak(shift_ppm=2.294, multiplicity="s", integral_h=3.0),
            ],
        ),
    )

    ev2 = nmr_sessions.verify_and_record_nmr_session(
        "alice",
        nmr_sessions.NMRVerifyRequest(
            session_id=ev1["session_id"],
            formula="C9H8O4",
            solvent="CDCl3",
            spectrum_1h_id=spec_id,
            peak_revision_1h_id=rev2["revision_id"],
            experimental_13c_peaks=c13,
            candidates=cands,
        ),
    )
    assert ev2["result"]["leaderboard"][0]["score"] > ev1["result"]["leaderboard"][0]["score"]
    assert ev2["provenance"]["linked_spectra"]["1H"]["revision_number"] == 2

    # Both failed/degraded attempt #1 and restored attempt #2 remain preserved in session history
    sess = nmr_sessions.get_nmr_session("alice", ev1["session_id"])
    assert len(sess["evaluations"]) == 2
    assert sess["evaluations"][0]["provenance"]["linked_spectra"]["1H"]["revision_id"] == rev1_id
    assert (
        sess["evaluations"][1]["provenance"]["linked_spectra"]["1H"]["revision_id"]
        == rev2["revision_id"]
    )


def test_nonuniform_ppm_separation_and_small_scale_area_fractions():
    # 1. Nonuniform strictly monotonic grid: 1,000 dense zeros in [0, 0.001] ppm
    #    followed by coarse points with peaks at 1.05 and 1.25 ppm (0.20 ppm apart).
    dense_x = [i * 1e-6 for i in range(1000)]
    dense_y = [0.0] * 1000
    coarse_x = [1.0, 1.05, 1.1, 1.15, 1.2, 1.25, 1.3]
    coarse_y = [0.0, 10.0, 0.0, 0.0, 0.0, 9.0, 0.0]
    extracted = extract_initial_1d_peaks(
        dense_x + coarse_x,
        dense_y + coarse_y,
        nucleus="1H",
        min_separation_ppm=0.05,
    )
    shifts = [pk["shift_ppm"] for pk in extracted["peaks"]]
    assert shifts == pytest.approx([1.25, 1.05], abs=1e-4)

    # 2. Small-scale Lorentzian trace (amplitude 1e-5, HWHM 0.01 ppm -> area ~3.14e-7):
    #    area_fraction MUST be computed from full-precision areas before rounding -> 1.0,
    #    and window points / observed / fitted arrays MUST preserve non-zero signal.
    xs = [7.20 + i * 0.002 for i in range(61)]
    amp_true = 1e-5
    gam_true = 0.01
    cen_true = 7.26
    ys = [amp_true * (gam_true**2) / ((x - cen_true) ** 2 + gam_true**2) for x in xs]
    win = slice_1d_ppm_window(xs, ys, 7.20, 7.32, peak_centers=[7.26], max_components=1)
    assert max(
        p["intensity"] for p in win["points"] if p["intensity"] is not None
    ) == pytest.approx(amp_true, rel=1e-4)
    assert win["max_intensity"] == pytest.approx(amp_true, rel=1e-4)
    fit = win["deconvolution"]
    assert fit is not None
    assert fit["r_squared"] > 0.99
    assert max(fit["observed"]) == pytest.approx(amp_true, rel=1e-4)
    assert max(fit["fitted"]) == pytest.approx(amp_true, rel=1e-2)
    assert len(fit["components"]) == 1
    assert fit["components"][0]["lorentzian_area"] > 0.0
    assert fit["components"][0]["area_fraction"] == pytest.approx(1.0, abs=1e-4)

    # 3. Ultra-low amplitude (1e-10) scale invariance:
    #    - Unclipped single peak must NOT be flagged as flat-top saturation
    #    - Underfit 2-peak signal with 1 component must give same R^2 as unit scale (not 1.0)
    xs2 = [i * 0.002 for i in range(201)]
    ys_unit = [
        (0.01**2) / ((x - 0.12) ** 2 + 0.01**2) + (0.01**2) / ((x - 0.28) ** 2 + 0.01**2)
        for x in xs2
    ]
    ys_tiny = [1e-10 * y for y in ys_unit]
    win_tiny = slice_1d_ppm_window(xs2, ys_tiny, 0.0, 0.4, peak_centers=[0.12], max_components=1)
    assert win_tiny["saturation_detected"] is False
    fit_unit = deconvolve_lorentzian_window(xs2, ys_unit, peak_centers=[0.12], max_components=1)
    fit_tiny = deconvolve_lorentzian_window(xs2, ys_tiny, peak_centers=[0.12], max_components=1)
    assert fit_tiny["r_squared"] < 0.7
    assert fit_tiny["r_squared"] == pytest.approx(fit_unit["r_squared"], abs=1e-3)


@pytest.mark.nmr_backend
def test_mixture_warning_forces_abstain_even_with_high_candidate_score():
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    # Well-matched larger-molecule peaks dilute 1 extra unmatched 13C resonance so
    # confidence_tier stays non-underdetermined; mixture evidence MUST still flip
    # abstain=True consistently with abstention_reasons.
    from measure_methods.nmr.forward import simulate_nmr_1d_2d
    from measure_methods.nmr.scoring import verify_candidate_pool
    from measure_methods.nmr.solvents import resolve_solvent

    solv, _ = resolve_solvent("CDCl3")
    smi = "CC(C)Cc1ccc(C(C)C(=O)O)cc1"  # C13H18O2 (13 carbons)
    sim = simulate_nmr_1d_2d(smi, solvent=solv, include_2d=False)
    h1_obs = [
        {
            "shift_ppm": float(g["shift_ppm"]) + 0.002 * k,
            "multiplicity": g["multiplicity"],
            "integral_h": 1.0,
        }
        for g in sim["predicted_1h"]
        for k in range(g["n_protons"])
    ] + [{"shift_ppm": 5.30, "multiplicity": "s", "integral_h": 1.0}]
    c13_obs = [float(g["shift_ppm"]) for g in sim["predicted_13c"]]

    res = verify_candidate_pool(
        formula="C13H18O2",
        solvent_name="CDCl3",
        experimental_1h_peaks=h1_obs,
        experimental_13c_peaks=c13_obs,
        candidates=[
            {"label": "ibuprofen", "structure": smi},
            {"label": "isomer", "structure": "CCOC(=O)Cc1ccc(C(C)C)cc1"},
        ],
    )
    assert res["confidence_tier"] != "underdetermined"
    assert res["mixture_or_impurity_warning"] is True
    assert res["abstain"] is True
    assert any("mixture or impurity" in msg for msg in res["abstention_reasons"])


def test_automatic_deconvolution_ranks_strongest_peaks_before_max_components():
    # Two Lorentzians: dominant peak at 0.2 ppm (amp 10) and weak high-ppm peak at 0.8 ppm (amp 1).
    # With max_components=1 and no manual peak_centers, automatic seeding MUST pick 0.2 ppm.
    xs = [i * 0.002 for i in range(501)]
    gam = 0.005
    ys = [
        10.0 * (gam**2) / ((x - 0.2) ** 2 + gam**2) + 1.0 * (gam**2) / ((x - 0.8) ** 2 + gam**2)
        for x in xs
    ]
    fit = deconvolve_lorentzian_window(xs, ys, max_components=1)
    assert len(fit["components"]) == 1
    assert fit["components"][0]["center_ppm"] == pytest.approx(0.2, abs=0.01)
    assert fit["r_squared"] > 0.95


def test_high_resolution_window_preserves_unrounded_seed_and_enforces_auto_peak_limit(
    tmp_path, monkeypatch
):
    # High-resolution window where 5-decimal rounding of 1.000003 -> 1.0 would lie outside
    # [1.000001, 1.000005] and invert optimizer bounds if rounded before optimization.
    hi_res_xs = [1.000001, 1.000002, 1.000003, 1.000004, 1.000005]
    hi_res_ys = [0.0, 1.0, 5.0, 1.0, 0.0]
    fit = deconvolve_lorentzian_window(hi_res_xs, hi_res_ys, max_components=2)
    assert len(fit["components"]) == 1
    assert 1.0 <= fit["components"][0]["center_ppm"] <= 1.00001
    assert fit["r_squared"] > 0.9

    # Registering a trace whose automatic peak extraction exceeds MAX_13C_PEAKS (256)
    # must fail closed with an actionable ValueError instead of storing oversized revisions.
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    connect().close()
    n_pts = 1501
    ppm_many = [round(i * 0.1, 4) for i in range(n_pts)]
    inten_many = [1.0 if (i % 5 == 2) else 0.0 for i in range(n_pts)]
    with pytest.raises(ValueError, match="exceeding the 256-peak limit"):
        nmr_sessions.register_1d_nmr_spectrum(
            "alice",
            nmr_sessions.NMRRegister1DSpectrumRequest(
                title="Oversized 13C comb",
                nucleus="13C",
                solvent="CDCl3",
                frequency_mhz=150.9,
                ppm=ppm_many,
                intensity=inten_many,
            ),
        )


def test_nonuniform_ppm_axis_derives_local_linewidth_bounds(monkeypatch):
    # Dense region [0..0.01] sampled at 1e-5 ppm + sparse tail [1, 2, 3]:
    # global average spacing (~0.003) is 30x larger than true HWHM=0.0001 ppm.
    xs = [i * 0.00001 for i in range(1001)] + [1.0, 2.0, 3.0]
    gam = 0.0001
    ys = [(gam**2) / ((x - 0.005) ** 2 + gam**2) for x in xs]

    fit = deconvolve_lorentzian_window(xs, ys, max_components=1)
    assert fit["r_squared"] > 0.99
    assert fit["unexplained_residual_peak"] is False
    assert fit["components"][0]["center_ppm"] == pytest.approx(0.005, abs=1e-4)
    assert fit["components"][0]["hwhm_ppm"] == pytest.approx(0.0001, abs=5e-5)

    # Pure-Python coordinate-descent fallback must also converge cleanly on the same grid
    import builtins

    real_import = builtins.__import__

    def _no_scipy(name, *args, **kwargs):
        if name == "scipy" or name.startswith("scipy."):
            raise ImportError("simulated missing scipy")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_scipy)
    fit_py = deconvolve_lorentzian_window(xs, ys, max_components=1)
    assert fit_py["solver"] == "pure_python_coordinate_descent"
    assert fit_py["r_squared"] > 0.99
    assert fit_py["unexplained_residual_peak"] is False


@pytest.mark.nmr_backend
def test_excess_13c_impurity_preserves_mixture_warning_when_gate16_fails():
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    from measure_methods.nmr.scoring import verify_candidate_pool

    # Ethanol (C2H6O, 2 carbons) with a third unmasked 13C impurity peak at 30.0 ppm:
    # RDKIT_GATE_16 fails cleanly AND mixture_or_impurity_warning must still surface.
    res = verify_candidate_pool(
        formula="C2H6O",
        solvent_name="CDCl3",
        experimental_1h_peaks=[
            {"shift_ppm": 3.70, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 1.24, "multiplicity": "t", "integral_h": 3.0},
        ],
        experimental_13c_peaks=[58.3, 30.0, 18.4],
        candidates=[{"label": "ethanol", "structure": "CCO"}],
    )
    assert res["abstain"] is True
    assert res["leaderboard"][0]["passed_constitutional"] is False
    assert res["mixture_or_impurity_warning"] is True
    assert res["unexplained_resonances"]["has_unexplained_resonances"] is True
    assert res["unexplained_resonances"]["warning"] is not None
    assert any("mixture or impurity" in r for r in res["abstention_reasons"])


@pytest.mark.nmr_backend
def test_heteronuclear_19f_13c_splitting_does_not_trigger_false_mixture_abstention():
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    from measure_methods.nmr.scoring import verify_candidate_pool

    # Fluorobenzene (C6H5F): 6 carbons with 19F-13C doublet splitting produces 7 observed
    # 13C lines (within Gate 16's +4 allowance for F). The single extra split line must NOT
    # trigger a false mixture/impurity warning or forced mixture abstention.
    res = verify_candidate_pool(
        formula="C6H5F",
        solvent_name="CDCl3",
        experimental_1h_peaks=[
            {"shift_ppm": 7.34, "multiplicity": "m", "integral_h": 2.0},
            {"shift_ppm": 7.13, "multiplicity": "m", "integral_h": 1.0},
            {"shift_ppm": 7.05, "multiplicity": "m", "integral_h": 2.0},
        ],
        experimental_13c_peaks=[163.8, 162.1, 130.1, 130.0, 124.1, 115.6, 115.4],
        candidates=[{"label": "fluorobenzene", "structure": "Fc1ccccc1"}],
    )
    assert res["leaderboard"][0]["passed_constitutional"] is True
    assert res["mixture_or_impurity_warning"] is False
    assert res["unexplained_resonances"]["heteronuclear_13c_splitting_explained"] == 1
    assert not any("mixture or impurity" in r for r in res["abstention_reasons"])

    # Exceeding the +4 heteronuclear allowance (11 lines > 6 + 4) still flags a mixture
    res_excess = verify_candidate_pool(
        formula="C6H5F",
        solvent_name="CDCl3",
        experimental_1h_peaks=[{"shift_ppm": 7.2, "integral_h": 5.0}],
        experimental_13c_peaks=[
            163.8,
            162.1,
            130.1,
            130.0,
            124.1,
            115.6,
            115.4,
            50.0,
            40.0,
            30.0,
            20.0,
        ],
        candidates=[{"label": "fluorobenzene", "structure": "Fc1ccccc1"}],
    )
    assert res_excess["abstain"] is True
    assert res_excess["mixture_or_impurity_warning"] is True


@pytest.mark.nmr_backend
def test_resolved_1h_multiplets_group_and_solvent_exclusions_filter_before_gates(
    tmp_path, monkeypatch
):
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    connect().close()

    # 1. Synthetic 300 MHz ethanol 1H trace with resolved 7 Hz quartet (3.70 ppm, 1:3:3:1)
    #    and 7 Hz triplet (1.24 ppm, 1:2:1) — 7 raw lines total, exceeding ethanol's 6 H slots
    #    if left ungrouped. Auto-extraction must collapse them to 2 multiplets (q, t; J=7 Hz)
    #    so linked verification passes cleanly without spurious mixture abstention.
    freq_mhz = 300.0
    j_ppm = 7.0 / freq_mhz
    ppm = [round(4.5 - i * 0.001, 4) for i in range(4001)]
    gam = 0.0025
    lines = [
        (3.70 - 1.5 * j_ppm, 1.0),
        (3.70 - 0.5 * j_ppm, 3.0),
        (3.70 + 0.5 * j_ppm, 3.0),
        (3.70 + 1.5 * j_ppm, 1.0),
        (1.24 - 1.0 * j_ppm, 1.5),
        (1.24, 3.0),
        (1.24 + 1.0 * j_ppm, 1.5),
    ]
    ys = [sum(amp * (gam**2) / ((x - cen) ** 2 + gam**2) for cen, amp in lines) for x in ppm]

    reg_1h = nmr_sessions.register_1d_nmr_spectrum(
        "alice",
        nmr_sessions.NMRRegister1DSpectrumRequest(
            title="300 MHz Ethanol 1H resolved multiplets",
            nucleus="1H",
            solvent="CDCl3",
            frequency_mhz=freq_mhz,
            ppm=ppm,
            intensity=ys,
        ),
    )
    init_peaks = reg_1h["initial_revision"]["peaks"]
    assert len(init_peaks) == 2
    assert init_peaks[0]["shift_ppm"] == pytest.approx(3.70, abs=0.005)
    assert init_peaks[0]["multiplicity"] == "q"
    assert init_peaks[0]["j_hz"][0] == pytest.approx(7.0, abs=0.5)
    assert init_peaks[1]["shift_ppm"] == pytest.approx(1.24, abs=0.005)
    assert init_peaks[1]["multiplicity"] == "t"
    assert init_peaks[1]["j_hz"][0] == pytest.approx(7.0, abs=0.5)

    # 2. Linked 13C spectrum whose caller-supplied peak list includes the 77.0 ppm CDCl3
    #    solvent peak inside a declared excluded interval [76.5, 77.5] must pass Gate 16
    #    and align cleanly on the 2 effective analyte carbons [58.3, 18.4] while retaining
    #    the original 3-peak revision digest in provenance.
    ppm_c = [round(100.0 - i * 0.5, 2) for i in range(201)]
    ys_c = [0.0 for _ in ppm_c]
    reg_13c = nmr_sessions.register_1d_nmr_spectrum(
        "alice",
        nmr_sessions.NMRRegister1DSpectrumRequest(
            title="Ethanol 13C with CDCl3 excluded peak",
            nucleus="13C",
            solvent="CDCl3",
            frequency_mhz=75.47,
            ppm=ppm_c,
            intensity=ys_c,
            excluded_intervals=[
                nmr_sessions.NMRExcludedInterval(lo_ppm=76.5, hi_ppm=77.5, label="CDCl3_triplet")
            ],
            initial_13c_peaks=[77.0, 58.3, 18.4],
        ),
    )
    ev_1h_only = nmr_sessions.verify_and_record_nmr_session(
        "alice",
        nmr_sessions.NMRVerifyRequest(
            formula="C2H6O",
            solvent="CDCl3",
            spectrum_1h_id=reg_1h["spectrum_id"],
            candidates=[
                nmr_sessions.NMRCandidateInput(label="ethanol", structure="CCO"),
                nmr_sessions.NMRCandidateInput(label="dme", structure="COC"),
            ],
        ),
    )
    assert ev_1h_only["result"]["leaderboard"][0]["label"] == "ethanol"
    assert ev_1h_only["result"]["leaderboard"][0]["alignment_1h"]["n_unmatched_obs"] == 0
    assert ev_1h_only["result"]["mixture_or_impurity_warning"] is False
    assert ev_1h_only["result"]["abstain"] is False

    ev = nmr_sessions.verify_and_record_nmr_session(
        "alice",
        nmr_sessions.NMRVerifyRequest(
            formula="C2H6O",
            solvent="CDCl3",
            spectrum_1h_id=reg_1h["spectrum_id"],
            spectrum_13c_id=reg_13c["spectrum_id"],
            candidates=[
                nmr_sessions.NMRCandidateInput(label="ethanol", structure="CCO"),
                nmr_sessions.NMRCandidateInput(label="dme", structure="COC"),
            ],
        ),
    )
    top = ev["result"]["leaderboard"][0]
    assert top["label"] == "ethanol"
    assert top["passed_constitutional"] is True
    assert top["alignment_1h"]["n_unmatched_obs"] == 0
    assert top["alignment_13c"]["n_observed"] == 2
    assert top["alignment_13c"]["n_unmatched_obs"] == 0
    assert ev["result"]["mixture_or_impurity_warning"] is False
    assert not any("mixture or impurity" in r for r in ev["result"]["abstention_reasons"])
    assert (
        ev["provenance"]["linked_spectra"]["13C"]["peaks_sha256"]
        == reg_13c["initial_revision"]["peaks_sha256"]
    )


def test_nonzero_and_sloped_baseline_offsets_do_not_promote_noise_into_peaks():
    # Unit Lorentzian at 50.0 ppm (HWHM 0.01) sampled every 0.001 ppm over [49.5, 50.5]
    # plus sinusoidal noise (amp 0.001): adding a constant offset (+1.0, -5.0) or linear
    # drift must still extract exactly 1 13C peak at 50.0 ppm (not noise ripples).
    xs = [round(49.5 + i * 0.001, 4) for i in range(1001)]
    gam = 0.01
    base_sig = [
        (gam**2) / ((x - 50.0) ** 2 + gam**2) + 0.001 * math.sin(2.0 * math.pi * 8.0 * (x - 49.5))
        for x in xs
    ]
    for offset_ys in (
        base_sig,
        [y + 1.0 for y in base_sig],
        [y - 5.0 for y in base_sig],
        [y + 1.0 + 0.25 * (x - 50.0) for x, y in zip(xs, base_sig)],
    ):
        ext = extract_initial_1d_peaks(xs, offset_ys, nucleus="13C")
        assert len(ext["peaks"]) == 1
        assert ext["peaks"][0]["shift_ppm"] == pytest.approx(50.0, abs=0.002)

    # Pure constant baseline with zero signal extracts zero peaks cleanly
    flat = extract_initial_1d_peaks(xs, [2.5 for _ in xs], nucleus="13C")
    assert flat["peaks"] == []


def test_mcp_1d_spectrum_and_window_handlers_offload_from_event_loop(tmp_path, monkeypatch):
    import asyncio
    import inspect
    from types import SimpleNamespace

    from measure_service import server

    assert inspect.iscoroutinefunction(server.measurement_nmr_register_1d_spectrum)
    assert inspect.iscoroutinefunction(server.measurement_nmr_inspect_window)

    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    connect().close()
    ctx = SimpleNamespace(request_context=SimpleNamespace(request=None))
    ppm, ys = _synthetic_lorentzian_trace()
    reg = asyncio.run(
        server.measurement_nmr_register_1d_spectrum(
            nmr_sessions.NMRRegister1DSpectrumRequest(
                title="Async register check",
                nucleus="1H",
                solvent="CDCl3",
                frequency_mhz=300.13,
                ppm=ppm,
                intensity=ys,
            ),
            ctx,
        )
    )
    insp = asyncio.run(
        server.measurement_nmr_inspect_window(
            nmr_sessions.NMRInspectWindowRequest(
                spectrum_id=reg["spectrum_id"],
                ppm_lo=2.15,
                ppm_hi=2.45,
                deconvolve=True,
            ),
            ctx,
        )
    )
    assert insp["observed_measurement"] is True
    assert insp["result"]["deconvolution"]["r_squared"] > 0.99
