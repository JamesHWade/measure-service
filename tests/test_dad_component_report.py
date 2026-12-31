"""Portable reports for DAD component separation."""

from __future__ import annotations

import csv
import io
import math
import re

import pytest

from measure_service.dad_component_report import REPORT_FILENAMES, render_dad_components
from measure_service.storage import sha256

TIMES = [0.0, 0.5, 1.0, 1.5]
WAVELENGTHS = [240.0, 260.0, 280.0]


def _sealed(evidence: dict) -> dict:
    evidence.pop("evidence_sha256", None)
    return evidence | {"evidence_sha256": sha256(evidence)}


def _evidence(**changes) -> dict:
    """Two synthetic components with a known 0.5 mAU misfit at one cell."""
    profiles = [[0.0, 10.0, 2.0, 0.0], [0.0, 1.0, 8.0, 3.0]]
    spectra = [[0.8, 0.6, 0.0], [0.0, 0.6, 0.8]]
    fits = []
    for column, wavelength in ((0, 240.0), (2, 280.0)):
        fitted = [sum(p[row] * s[column] for p, s in zip(profiles, spectra)) for row in range(4)]
        residual = [0.0, 0.5 if column == 0 else 0.0, 0.0, 0.0]
        fits.append(
            {
                "wavelength": wavelength,
                "observed": [a + b for a, b in zip(fitted, residual)],
                "fitted": fitted,
                "residual": residual,
            }
        )
    evidence = {
        "profile": "measure-dad-analysis/2",
        "acquisition_id": "acquisition-1",
        "input_sha256": "a" * 64,
        "array_id": "dad-1",
        "time_axis": 1,
        "injection_id": "injection-1",
        "time_unit": "min",
        "wavelength_unit": "nm",
        "value_unit": "mAU",
        "selection": {"time_range": None, "wavelength_range": [240, 280]},
        "method": {"method": "parametric", "baseline": "none"},
        "status": "resolved",
        "n_components": 2,
        "r_squared": 0.99,
        "rmse": 0.5 / math.sqrt(12),
        "purity": {
            "is_spectrally_homogeneous": False,
            "purity_angle": 30.0,
            "purity_threshold": 2.0,
            "max_purity_ratio": 15.0,
            "estimated_rank": 2,
            "variance_explained_1": 0.8,
            "saturated_scans": 0,
        },
        "components": [
            {
                "component_id": name,
                "apex_time": apex,
                "total_area": 8.0,
                "relative_area": 0.5,
                "fwhm": None,
                "max_wavelength": strongest,
                "model_shape": "gaussian",
            }
            for name, apex, strongest in (("C1", 0.5, 240.0), ("C2", 1.0, 280.0))
        ],
        "times": TIMES,
        "wavelengths": WAVELENGTHS,
        "profiles": profiles,
        "spectra": spectra,
        "spectral_cosine": [[1.0, 0.36], [0.36, 1.0]],
        "wavelength_fits": fits,
        "residual_rms": {"by_time": [0.0, 0.3, 0.0, 0.0], "by_wavelength": [0.25, 0.0, 0.0]},
        "warnings": [],
        "caveat": "A clean fit does not prove purity.",
        "provenance": {
            "worker_sha256": "b" * 64,
            "packages": {"measure": "1.0.0"},
            "installed_r_code_md5": {"measure": "c" * 32},
            "r_version": "4.5.0",
        },
    }
    return _sealed(evidence | changes)


def _rows(artifacts: dict[str, bytes], name: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(artifacts[name].decode("utf-8"), newline="")))


def test_tables_and_charts_carry_the_supplied_values():
    evidence = _evidence()
    artifacts = render_dad_components(evidence)
    assert tuple(artifacts) == REPORT_FILENAMES
    assert artifacts == render_dad_components(evidence)

    profiles = _rows(artifacts, "profiles.csv")
    assert [float(row["C2"]) for row in profiles] == evidence["profiles"][1]
    assert [float(row["residual_rms"]) for row in profiles] == [0.0, 0.3, 0.0, 0.0]
    spectra = _rows(artifacts, "spectra.csv")
    assert [float(row["C1"]) for row in spectra] == evidence["spectra"][0]
    fits = _rows(artifacts, "fits.csv")
    assert len(fits) == 8
    assert [float(row["residual"]) for row in fits if row["wavelength"] == "240.0"][1] == 0.5
    assert _rows(artifacts, "components.csv")[0]["fwhm"] == ""

    report = artifacts["report.html"].decode("utf-8")
    assert re.findall(r'data-chart="(\w+)"', report) == ["fit", "residual"] * 2 + ["spectra"]
    # Each fit chart has one line per component plus the fit, and one dot per reading.
    first = report.split('data-chart="fit"')[1].split("</svg>")[0]
    assert first.count("<path") == 3
    assert first.count("<circle") == len(TIMES)
    for text in ("Time (min)", "Signal (mAU)", "Wavelength (nm)", "At 240 nm", "At 280 nm"):
        assert text in report


@pytest.mark.parametrize("status", ["failed", "unresolved_collinear"])
def test_unusable_results_say_so_before_the_components(status):
    evidence = _evidence(status=status, warnings=["Spectra are <collinear>."])
    report = render_dad_components(evidence)["report.html"].decode("utf-8")
    banner = report.index('class="status unusable"')
    assert banner < report.index("<h2>Components</h2>")
    assert f"<strong>{status}</strong>" in report
    assert "Spectra are &lt;collinear&gt;." in report


def test_undeclared_units_and_baseline_correction_are_stated():
    evidence = _evidence(value_unit=None, method={"baseline": "linear"})
    report = render_dad_components(evidence)["report.html"].decode("utf-8")
    assert "Signal (unit not declared)" in report
    assert "measured signal after baseline correction" in report


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"profile": "measure-dad-analysis/1"}, "measure-dad-analysis/2"),
        ({"n_components": 3}, "one entry per component"),
        ({"times": TIMES[:3]}, "must have 3 values"),
        ({"rmse": math.inf}, "finite"),
        ({"status": "pure"}, "known component separation status"),
    ],
)
def test_malformed_evidence_is_rejected(change, message):
    evidence = _evidence()
    evidence.update(change)
    with pytest.raises(ValueError, match=message):
        render_dad_components(evidence)


def test_edited_evidence_fails_its_digest():
    evidence = _evidence()
    evidence["profiles"][0][1] = 11.0
    with pytest.raises(ValueError, match="SHA-256"):
        render_dad_components(evidence)
