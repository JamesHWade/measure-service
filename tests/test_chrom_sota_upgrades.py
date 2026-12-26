"""Tests for SOTA chromatogram upgrades: recipes (iarpls/aspls/icoshift), SST, BEMG/cluster deconv, skim, and ISTD batch quantitation."""

from __future__ import annotations

import math
import os

import pytest
from pydantic import ValidationError

from measure_service import batches, recipe_steps, server
from measure_service.analysis_models import ChromatogramMethod, Dataset
from measure_service.batch_quantitation import BatchQuantitationMethod, quantify_batch
from measure_service.recipe_steps import Recipe
from measure_service.storage import canonical

AXIS = [i * 0.04 for i in range(401)]  # 0 to 16 min


def _gauss(x: float, c: float, s: float, h: float = 1.0) -> float:
    return h * math.exp(-0.5 * ((x - c) / s) ** 2)


@pytest.fixture
def r_worker(monkeypatch):
    binary = os.environ.get("MEASURE_MCP_TEST_R")
    if not binary:
        pytest.skip("Set MEASURE_MCP_TEST_R to run R-backed checks")
    monkeypatch.setenv("MEASURE_MCP_R", binary)
    return binary


def test_chromatogram_method_omits_new_defaults_for_digest_stability():
    default = ChromatogramMethod().model_dump(mode="json")
    assert "overlap" not in default
    assert "cluster_deconvolution" not in default
    assert "skim" not in default
    assert "skim_ratio" not in default
    assert "include_sst" not in default
    assert "dead_time" not in default
    assert canonical(default) == canonical(
        {
            "baseline": "none",
            "baseline_lambda": 1e6,
            "baseline_p": 0.01,
            "smoothing": "none",
            "smoothing_sigma": 1.0,
            "min_height": 0.0,
            "min_prominence": 0.0,
            "min_distance": 0.0,
            "integration_baseline": "local",
        }
    )


def test_recipe_validation_for_new_baselines_and_align():
    rec = Recipe.model_validate(
        {
            "title": "aligned",
            "steps": [
                {"kind": "baseline", "method": "iarpls", "stiffness": 1e5},
                {"kind": "baseline", "method": "aspls", "stiffness": 1e6, "alpha": 0.5},
                {"kind": "align", "method": "icoshift", "intervals": 4, "max_shift": 15},
            ],
        }
    )
    assert len(rec.steps) == 3

    with pytest.raises(ValidationError, match="does not use alpha"):
        Recipe.model_validate(
            {"title": "bad", "steps": [{"kind": "baseline", "method": "iarpls", "alpha": 0.5}]}
        )


def test_batch_quantitation_istd_validation():
    base = {
        "analyte": "Analyte X",
        "concentration_unit": "mg/L",
        "calibration_revision": "cal-1",
        "retention_window": [4.0, 6.0],
        "injections": [
            {"ordinal": 0, "nominal_concentration": 1.0},
            {"ordinal": 1, "nominal_concentration": 2.0},
            {"ordinal": 2, "nominal_concentration": 4.0},
        ],
        "standards_use_same_area_basis": True,
    }
    with pytest.raises(ValidationError, match="must not overlap"):
        BatchQuantitationMethod.model_validate(base | {"internal_standard_window": [5.5, 7.5]})

    with pytest.raises(ValidationError, match="requires internal_standard_window"):
        BatchQuantitationMethod.model_validate(base | {"internal_standard_conc": 5.0})

    valid = BatchQuantitationMethod.model_validate(
        base | {"internal_standard_window": [8.0, 10.0], "internal_standard_conc": 5.0}
    )
    assert valid.internal_standard_window == [8.0, 10.0]


@pytest.mark.r_backend
def test_r_backed_recipe_iarpls_and_icoshift(r_worker):
    ref_sig = [_gauss(x, 4.0, 0.3, 2.0) + _gauss(x, 12.0, 0.35, 1.5) for x in AXIS]
    shifted_sig = [_gauss(x, 4.4, 0.3, 2.0) + _gauss(x, 11.6, 0.35, 1.5) + 0.1 * x for x in AXIS]

    traces = [
        {
            "trace_id": "t1",
            "sample_id": "s1",
            "injection_id": "i1",
            "channel": "UV",
            "separation": "LC",
            "detector": "UV",
            "axis_unit": "min",
            "signal_unit": "mAU",
            "sample_type": "reference",
            "batch_id": None,
            "run_order": 1,
            "axis": AXIS,
            "signal": ref_sig,
        },
        {
            "trace_id": "t2",
            "sample_id": "s2",
            "injection_id": "i2",
            "channel": "UV",
            "separation": "LC",
            "detector": "UV",
            "axis_unit": "min",
            "signal_unit": "mAU",
            "sample_type": "unknown",
            "batch_id": None,
            "run_order": 2,
            "axis": AXIS,
            "signal": shifted_sig,
        },
    ]
    rec = Recipe.model_validate(
        {
            "title": "baseline_and_align",
            "steps": [
                {"kind": "baseline", "method": "iarpls", "stiffness": 1e6},
                {
                    "kind": "align",
                    "method": "icoshift",
                    "intervals": 2,
                    "max_shift": 20,
                    "reference": "first",
                    "co_shift": False,
                },
            ],
        }
    )
    dataset, _, summary = recipe_steps.apply(
        "p1", {"title": "raw", "traces": traces}, "a" * 64, rec, server.run_worker
    )
    assert "step_measure_baseline_iarpls" in summary["r_code"]
    assert "step_measure_align_icoshift" in summary["r_code"]
    a1 = dataset.traces[0].signal
    a2 = dataset.traces[1].signal
    # Peak apexes align cleanly
    assert abs(AXIS[a1.index(max(a1))] - AXIS[a2.index(max(a2))]) <= 0.08


@pytest.mark.r_backend
def test_r_backed_chromatogram_sst_and_cluster_bemg(r_worker):
    sig = [
        _gauss(x, 4.0, 0.25, 2.0) + _gauss(x, 5.2, 0.25, 1.4) + _gauss(x, 11.0, 0.3, 1.8)
        for x in AXIS
    ]
    method = ChromatogramMethod(
        min_height=0.2,
        min_prominence=0.1,
        overlap="bemg",
        cluster_deconvolution=True,
        include_sst=True,
        dead_time=1.0,
    )
    result = server.run_worker(
        {
            "operation": "chromatogram",
            "trace": {"trace_id": "t1", "axis": AXIS, "signal": sig},
            "method": method.model_dump(mode="json"),
        }
    )
    assert result["peak_count"] == 3
    peaks = result["peaks"]
    assert all("tailing_factor" in p and "plates" in p and "snr_mad" in p for p in peaks)
    assert peaks[0]["retention_factor"] == pytest.approx(3.0, rel=0.05)
    # Analytical Rs for Gaussians at 4.0 and 5.2 with sigma=0.25 is (5.2-4.0)/(4*0.25) = 1.20
    assert peaks[1]["resolution"] == pytest.approx(1.20, rel=0.05)
    assert all(p["saturated"] is False for p in peaks)


@pytest.mark.r_backend
def test_r_backed_batch_quantitation_istd_cancels_injection_drift(r_worker, tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "store"))
    # Vary injection volume by 0.7x..1.3x across injections: ISTD cancels it!
    specs = [
        ("standard", 1.0, 1.00),
        ("standard", 2.0, 0.75),
        ("standard", 5.0, 1.25),
        ("standard", 10.0, 0.90),
        ("blank", None, 1.00),
        ("unknown", None, 0.70),  # true conc = 4.0, injected at 0.70x volume!
    ]
    traces = []
    for idx, (role, conc, vol_scale) in enumerate(specs):
        a_conc = 0.0 if role == "blank" else (4.0 if role == "unknown" else conc)
        sig = [
            vol_scale * (_gauss(x, 5.0, 0.25, 0.5 * a_conc) + _gauss(x, 10.0, 0.25, 2.0))
            for x in AXIS
        ]
        traces.append(
            {
                "trace_id": f"t-{idx}",
                "sample_id": f"s-{idx}",
                "injection_id": f"inj-{idx}",
                "channel": "UV",
                "separation": "LC",
                "detector": "UV",
                "axis_unit": "min",
                "signal_unit": "mAU",
                "axis": AXIS,
                "signal": sig,
            }
        )
    ds = server.register_dataset("owner", Dataset(title="ISTD batch", traces=traces))
    created = batches.create_batch(
        "owner",
        {
            "title": "ISTD calibration batch",
            "method": {"min_prominence": 0.1},
            "inputs": [
                {"dataset_id": ds["dataset_id"], "trace_id": f"t-{i}", "role": role}
                for i, (role, _, _) in enumerate(specs)
            ],
        },
        "create",
    )
    method = BatchQuantitationMethod.model_validate(
        {
            "analyte": "Target",
            "concentration_unit": "mg/L",
            "calibration_revision": "cal-istd-1",
            "retention_window": [4.0, 6.0],
            "internal_standard_window": [9.0, 11.0],
            "internal_standard_name": "IS-d5",
            "injections": [
                {"ordinal": i, "nominal_concentration": conc}
                for i, (_, conc, _) in enumerate(specs)
                if conc is not None
            ],
            "standards_use_same_area_basis": True,
        }
    )
    out = quantify_batch("owner", created["batch_id"], method)
    assert out["calibration"]["response"] == "area_ratio"
    assert out["calibration"]["internal_standard"] == "IS-d5"
    unk = out["injections"][5]
    assert unk["outcome"] == "ok"
    assert unk["reported_concentration"] == pytest.approx(4.0, rel=0.02)
    assert unk["concentration_se"] is not None
    assert unk["concentration_se"] >= 0.0
    assert unk["saturated"] is False


def test_inverse_regression_concentration_se_and_skimmed_batch_rejection():
    from measure_methods.calibration import inverse_regression_concentration_se
    from measure_service.batch_quantitation import _check_frozen_method

    se_none = inverse_regression_concentration_se(
        4.0,
        slope=2.0,
        residual_se=0.1,
        residual_df=3,
        vcov_intercept=0.01,
        vcov_slope=0.002,
        vcov_intercept_slope=-0.003,
        weighting="none",
        dilution_factor=2.0,
    )
    assert se_none is not None
    expected_var = 0.1**2 + (0.01 + 2 * 4.0 * (-0.003) + 16.0 * 0.002)
    assert se_none == pytest.approx((expected_var**0.5 / 2.0) * 2.0)

    se_inv_x2 = inverse_regression_concentration_se(
        4.0,
        slope=2.0,
        residual_se=0.1,
        residual_df=3,
        vcov_intercept=0.01,
        vcov_slope=0.002,
        vcov_intercept_slope=-0.003,
        weighting="1/x2",
    )
    assert se_inv_x2 is not None and se_inv_x2 > se_none / 2.0

    assert (
        inverse_regression_concentration_se(
            0.0,
            slope=2.0,
            residual_se=0.1,
            residual_df=3,
            vcov_intercept=0.01,
            vcov_slope=0.002,
            vcov_intercept_slope=0.0,
            weighting="1/x",
        )
        is None
    )

    with pytest.raises(ValueError, match="rider-peak skimming"):
        _check_frozen_method({"baseline": "none", "smoothing": "none", "skim": "exponential"})


def test_analysis_evidence_accepts_sst_and_deconvolution_peak_fields():
    from measure_service import analysis_evidence

    peaks = analysis_evidence._validate_peaks(
        [
            {
                "peak_id": 1,
                "location": 5.0,
                "height": 2.0,
                "left_base": 4.2,
                "right_base": 5.8,
                "area": 1.2,
                "prominence": 1.9,
                "area_basis": "fitted_component",
                "fwhm": 0.4,
                "tailing_factor": 1.05,
                "asymmetry": 1.08,
                "plates": 8000.0,
                "resolution": None,
                "snr": 250.0,
                "saturated": False,
                "cluster_id": 1,
                "fit_model_name": "bemg",
            }
        ]
    )
    assert peaks[0]["tailing_factor"] == 1.05
    assert peaks[0]["saturated"] is False
    assert peaks[0]["fit_model_name"] == "bemg"
