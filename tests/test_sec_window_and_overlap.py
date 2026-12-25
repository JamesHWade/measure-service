"""SEC limits, uncertainty and overlap fitting against traces with known answers."""

from __future__ import annotations

import math
import os
import random

import pytest

from measure_service import analysis_runtime
from measure_service.analysis_models import ChromatogramMethod
from measure_service.server import SECMethod

MW = 100_000.0
DISPERSITY = 2.0
STANDARD_ERRORS = (0.012, -0.018, 0.007, 0.015, -0.011, -0.006, 0.009)


@pytest.fixture
def r_worker(monkeypatch):
    binary = os.environ.get("MEASURE_MCP_TEST_R")
    if not binary:
        pytest.skip("Set MEASURE_MCP_TEST_R to the qualified R executable")
    monkeypatch.setenv("MEASURE_MCP_R", binary)


def _trace(axis: list[float], signal: list[float], separation: str) -> dict:
    return {
        "trace_id": "t",
        "sample_id": "s",
        "injection_id": "i",
        "channel": "c",
        "separation": separation,
        "detector": "RI",
        "axis_unit": "min",
        "signal_unit": "mV",
        "sample_type": "unknown",
        "batch_id": None,
        "run_order": None,
        "axis": axis,
        "signal": signal,
    }


def _polymer(noise: float) -> dict:
    """A log-normal polymer eluting under log10(M) = 12 - 0.55 t."""
    generator = random.Random(1)
    width = math.sqrt(math.log(DISPERSITY))
    center = math.log(MW) - width**2 / 2
    axis = [8 + index / 100 for index in range(1001)]
    signal = [
        math.exp(-0.5 * (((12 - 0.55 * t) * math.log(10) - center) / width) ** 2)
        + generator.gauss(0, noise)
        for t in axis
    ]
    return _trace(axis, signal, "SEC")


def _sec_method(**changes) -> dict:
    masses = (3e7, 3e6, 5e5, 1e5, 2e4, 4e3, 5e2)
    return SECMethod.model_validate(
        {
            "standards": [
                {
                    "location": (12 - math.log10(mass)) / 0.55,
                    "molecular_weight_g_mol": mass * 10**error,
                }
                for mass, error in zip(masses, STANDARD_ERRORS, strict=True)
            ],
            "standard_description": "synthetic",
            "baseline_corrected": True,
            "signal_proportional_to_weight_concentration": True,
            **changes,
        }
    ).model_dump(mode="json")


def _require_automatic_window() -> None:
    # An older measure.sec integrates the whole trace, which can fail outright
    # where noise lies beyond the standards.
    if not analysis_runtime.run_worker({"operation": "capabilities"})["sec_automatic_window"]:
        pytest.skip("The installed measure.sec has no noise-aware integration window")


@pytest.mark.r_backend
def test_undeclared_sec_limits_ignore_detector_noise(r_worker):
    _require_automatic_window()
    result = analysis_runtime.run_worker(
        {"operation": "sec", "trace": _polymer(0.005), "method": _sec_method()}
    )
    assert result["diagnostics"]["integration_range_source"] == "automatic"
    summary = result["summary"]
    assert summary["mw_g_mol"] == pytest.approx(MW, rel=0.05)
    assert summary["mn_g_mol"] == pytest.approx(MW / DISPERSITY, rel=0.05)
    assert summary["mz_g_mol"] == pytest.approx(MW * DISPERSITY, rel=0.10)
    start, end = result["diagnostics"]["integration_range"]
    assert 8 < start < 11.5 and 14.5 < end < 18

    uncertainty = result["diagnostics"]["uncertainty"]
    assert uncertainty["degrees_of_freedom"] == 5
    # The shared calibration error mostly cancels in Mw / Mn.
    assert (
        uncertainty["dispersity"] / summary["dispersity"]
        < uncertainty["mw_g_mol"] / summary["mw_g_mol"]
    )


@pytest.mark.r_backend
def test_declared_sec_limits_are_used_as_given(r_worker):
    result = analysis_runtime.run_worker(
        {
            "operation": "sec",
            "trace": _polymer(0.0),
            "method": _sec_method(integration_range=[10.5, 15.5]),
        }
    )
    assert result["diagnostics"]["integration_range_source"] == "declared"
    assert result["diagnostics"]["integration_range"] == [10.5, 15.5]


@pytest.mark.r_backend
def test_fitted_overlap_recovers_the_smaller_peak(r_worker):
    axis = [index / 100 for index in range(1001)]
    sigma = 0.1
    signal = [
        sum(
            area * math.exp(-0.5 * ((t - center) / sigma) ** 2) / (sigma * math.sqrt(2 * math.pi))
            for area, center in ((1.0, 5.0), (0.3, 5.4))
        )
        for t in axis
    ]
    trace = _trace(axis, signal, "LC")
    settings = {"min_height": 0.3, "min_prominence": 0.05}
    cut = analysis_runtime.process_chromatogram(trace, settings)
    fitted = analysis_runtime.process_chromatogram(trace, settings | {"overlap": "gaussian"})
    assert cut["peak_count"] == fitted["peak_count"] == 2
    assert cut["peaks"][1]["area"] < 0.2
    assert fitted["peaks"][0]["area"] == pytest.approx(1.0, rel=0.02)
    assert fitted["peaks"][1]["area"] == pytest.approx(0.3, rel=0.05)
    assert {peak["area_basis"] for peak in fitted["peaks"]} == {"fitted_component"}
    assert fitted["diagnostics"]["overlap_fit_r_squared"] > 0.999
    assert "diagnostics" not in cut


def test_default_overlap_keeps_the_stored_form_of_older_methods():
    assert "overlap" not in ChromatogramMethod().model_dump(mode="json")
    assert ChromatogramMethod(overlap="emg").model_dump(mode="json")["overlap"] == "emg"
    stored = ChromatogramMethod(min_height=1).model_dump(mode="json")
    assert ChromatogramMethod.model_validate(stored).overlap == "valley"
