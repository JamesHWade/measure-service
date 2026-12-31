"""Tests for 2D DAD spectral purity/deconvolution and cross-run correspondence tools."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from pydantic import ValidationError

from measure_service import (
    acquisition_store,
    correspondence,
    dad_analysis,
    server,
)
from measure_service.acquisition_models import CSV_MEMBER_NAMES

FIXTURE = Path(__file__).parent / "fixtures" / "native_dad_v1"


def _synthetic_dad_bundle() -> dict[str, str]:
    """Build a synthetic 2-component coeluting 2D DAD acquisition bundle."""
    files = {}
    for name in CSV_MEMBER_NAMES:
        with (FIXTURE / name).open("r", encoding="utf-8", newline="") as stream:
            files[name] = stream.read()

    times = [round(4.0 + i * 0.05, 4) for i in range(41)]  # 4.0 .. 6.0 min
    wavelengths = [220.0 + j * 10.0 for j in range(11)]  # 220 .. 320 nm

    # Two overlapping Gaussian peaks with distinct UV chromophores
    s1 = [math.exp(-0.5 * ((wl - 240.0) / 14.0) ** 2) for wl in wavelengths]
    s2 = [math.exp(-0.5 * ((wl - 295.0) / 16.0) ** 2) for wl in wavelengths]
    rows = [
        ["array_id", "point_index", "location_1", "location_2", "value", "source_row", "saturated"]
    ]
    point_index = 1
    for t in times:
        c1 = 120.0 * math.exp(-0.5 * ((t - 4.85) / 0.16) ** 2)
        c2 = 90.0 * math.exp(-0.5 * ((t - 5.12) / 0.18) ** 2)
        for j, wl in enumerate(wavelengths):
            val = c1 * s1[j] + c2 * s2[j]
            rows.append(
                [
                    "dad-1",
                    str(point_index),
                    f"{t:.4f}",
                    f"{wl:.1f}",
                    f"{val:.6f}",
                    str(point_index),
                    "0",
                ]
            )
            point_index += 1

    buf = io.StringIO(newline="")
    csv.writer(buf, lineterminator="\n", quoting=csv.QUOTE_ALL).writerows(rows)
    files["array_points.csv"] = buf.getvalue()

    arrays_rows = list(csv.reader(io.StringIO(files["arrays.csv"], newline="")))
    arrays_rows[1][-1] = str(point_index - 1)
    abuf = io.StringIO(newline="")
    csv.writer(abuf, lineterminator="\n", quoting=csv.QUOTE_ALL).writerows(arrays_rows)
    files["arrays.csv"] = abuf.getvalue()

    def _replace_manifest(text: str, key: str, value: str) -> str:
        prefix = f"{key}:"
        return "".join(
            (f"{prefix} {value}\n" if line.startswith(prefix) else line)
            for line in text.splitlines(keepends=True)
        )

    files["manifest.dcf"] = _replace_manifest(
        files["manifest.dcf"], "ArrayPoints-Rows", str(point_index - 1)
    )
    files["manifest.dcf"] = _replace_manifest(
        files["manifest.dcf"],
        "Arrays-SHA256",
        hashlib.sha256(files["arrays.csv"].encode("utf-8")).hexdigest(),
    )
    files["manifest.dcf"] = _replace_manifest(
        files["manifest.dcf"],
        "ArrayPoints-SHA256",
        hashlib.sha256(files["array_points.csv"].encode("utf-8")).hexdigest(),
    )
    return files


def test_dad_analysis_method_validation_and_bounds():
    method = dad_analysis.DADAnalysisMethod(n_components=3, max_components=2)
    assert method.max_components == 3

    with pytest.raises(ValidationError):
        dad_analysis.DADAnalysisMethod(method="invalid")
    with pytest.raises(ValidationError):
        dad_analysis.DADAnalysisMethod(max_components=5)
    with pytest.raises(ValidationError):
        dad_analysis.DADAnalysisMethod(max_spectral_cosine=0.2)


def test_correspondence_spec_rejects_duplicate_features_and_mismatched_spectra():
    with pytest.raises(ValidationError, match="Duplicate feature"):
        correspondence.CorrespondenceSpec(
            observations=[
                {"run_id": "r1", "feature_id": "p1", "location": 3.0},
                {"run_id": "r1", "feature_id": "p1", "location": 4.0},
            ]
        )

    with pytest.raises(ValidationError, match="identical length"):
        correspondence.CorrespondenceSpec(
            observations=[
                {"run_id": "r1", "feature_id": "p1", "location": 3.0, "uv_spectrum": [1.0, 0.2]},
                {
                    "run_id": "r2",
                    "feature_id": "p1",
                    "location": 3.1,
                    "uv_spectrum": [1.0, 0.2, 0.1],
                },
            ]
        )


def test_correspondence_mcp_tool_exposed_and_callable(monkeypatch):
    monkeypatch.setattr(server.mcp, "_selected_groups", frozenset({"batches"}))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")
    seen = []

    def fake_correspond(spec, *, worker=None):
        seen.append(spec)
        return {
            "profile": correspondence.PROFILE,
            "tracks": [],
            "assignments": [],
            "edges": [],
            "matrix": [],
            "reference_matches": [],
        }

    monkeypatch.setattr(correspondence, "correspond_peaks", fake_correspond)

    async def exercise():
        async with create_connected_server_and_client_session(server.mcp._mcp_server) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert "measurement_correspond_peaks" in tools
            assert tools["measurement_correspond_peaks"].annotations.readOnlyHint
            res = await client.call_tool(
                "measurement_correspond_peaks",
                {
                    "spec": {
                        "observations": [
                            {"run_id": "r1", "feature_id": "p1", "location": 3.0},
                            {"run_id": "r2", "feature_id": "p1", "location": 3.02},
                        ]
                    }
                },
            )
            assert not res.isError
            assert res.structuredContent["profile"] == correspondence.PROFILE

    asyncio.run(exercise())
    assert len(seen) == 1


@pytest.mark.r_backend
def test_dad_deconvolution_resolves_coeluting_components_via_r_worker(tmp_path, monkeypatch):
    r_binary = os.environ.get("MEASURE_MCP_TEST_R")
    if not r_binary:
        pytest.skip("Set MEASURE_MCP_TEST_R to the qualified R executable")
    monkeypatch.setenv("MEASURE_MCP_R", r_binary)
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))

    files = _synthetic_dad_bundle()
    registered = acquisition_store.register_acquisition("alice", files)
    evidence = dad_analysis.analyze_dad_plane(
        "alice",
        registered["acquisition_id"],
        "dad-1",
        time_axis=1,
        method=dad_analysis.DADAnalysisMethod(
            method="parametric",
            shape="gaussian",
            n_components=2,
        ),
    )
    assert evidence["profile"] == dad_analysis.PROFILE
    assert evidence["status"] == "resolved"
    assert evidence["n_components"] == 2
    assert evidence["r_squared"] > 0.99
    assert evidence["purity"]["is_spectrally_homogeneous"] is False
    assert evidence["purity"]["estimated_rank"] >= 2
    apex_times = sorted(comp["apex_time"] for comp in evidence["components"])
    assert abs(apex_times[0] - 4.85) < 0.05
    assert abs(apex_times[1] - 5.12) < 0.05
    assert (evidence["time_unit"], evidence["wavelength_unit"]) == ("min", "nm")
    assert evidence["value_unit"] == "mAU"

    # The fits must match the values that were registered, cell by cell.
    points = list(csv.DictReader(io.StringIO(files["array_points.csv"], newline="")))
    names = [component["component_id"] for component in evidence["components"]]
    for fit in evidence["wavelength_fits"]:
        column = evidence["wavelengths"].index(fit["wavelength"])
        registered = [
            float(row["value"]) for row in points if float(row["location_2"]) == fit["wavelength"]
        ]
        assert fit["observed"] == pytest.approx(registered, abs=1e-9)
        assert fit["fitted"] == pytest.approx(
            [
                sum(
                    evidence["profiles"][k][row] * evidence["spectra"][k][column]
                    for k in range(len(names))
                )
                for row in range(len(evidence["times"]))
            ],
            abs=1e-9,
        )
        assert fit["residual"] == pytest.approx(
            [a - b for a, b in zip(fit["observed"], fit["fitted"], strict=True)], abs=1e-9
        )
        assert evidence["residual_rms"]["by_wavelength"][column] == pytest.approx(
            math.sqrt(sum(value**2 for value in fit["residual"]) / len(fit["residual"]))
        )
    assert {component["max_wavelength"] for component in evidence["components"]} <= {
        fit["wavelength"] for fit in evidence["wavelength_fits"]
    }
    assert math.sqrt(
        sum(value**2 for value in evidence["residual_rms"]["by_time"]) / len(evidence["times"])
    ) == pytest.approx(evidence["rmse"])


@pytest.mark.r_backend
def test_correspondence_resolves_elution_order_swap_with_uv_spectra_via_r_worker(monkeypatch):
    r_binary = os.environ.get("MEASURE_MCP_TEST_R")
    if not r_binary:
        pytest.skip("Set MEASURE_MCP_TEST_R to the qualified R executable")
    monkeypatch.setenv("MEASURE_MCP_R", r_binary)

    spec_a = [1.0, 0.8, 0.2, 0.05, 0.01]
    spec_b = [0.05, 0.1, 0.4, 0.9, 1.0]
    spec = correspondence.CorrespondenceSpec(
        observations=[
            {
                "run_id": "run1",
                "feature_id": "p1",
                "location": 5.0,
                "area": 100.0,
                "uv_spectrum": spec_a,
            },
            {
                "run_id": "run1",
                "feature_id": "p2",
                "location": 5.3,
                "area": 80.0,
                "uv_spectrum": spec_b,
            },
            # Elution order swapped in run2!
            {
                "run_id": "run2",
                "feature_id": "p1",
                "location": 5.05,
                "area": 78.0,
                "uv_spectrum": spec_b,
            },
            {
                "run_id": "run2",
                "feature_id": "p2",
                "location": 5.35,
                "area": 95.0,
                "uv_spectrum": spec_a,
            },
        ],
        reference_standards=[
            {
                "analyte_id": "std_a",
                "analyte_name": "Compound A",
                "location": 5.1,
                "uv_spectrum": spec_a,
                "rt_tolerance": 0.4,
            },
            {
                "analyte_id": "std_b",
                "analyte_name": "Compound B",
                "location": 5.2,
                "uv_spectrum": spec_b,
                "rt_tolerance": 0.4,
            },
        ],
        rt_sigma=0.35,
        uv_weight=3.0,
        min_uv_cosine=0.95,
    )
    out = correspondence.correspond_peaks(spec)
    assert out["profile"] == correspondence.PROFILE
    assert len(out["tracks"]) == 2
    by_obs = {(row["run_id"], row["feature_id"]): row["track_id"] for row in out["assignments"]}
    # run1:p1 (spec_a) matches run2:p2 (spec_a), and run1:p2 (spec_b) matches run2:p1 (spec_b)
    assert by_obs[("run1", "p1")] == by_obs[("run2", "p2")]
    assert by_obs[("run1", "p2")] == by_obs[("run2", "p1")]
    assert by_obs[("run1", "p1")] != by_obs[("run1", "p2")]
    assert len(out["reference_matches"]) >= 2


@pytest.mark.r_backend
def test_peak_correspondence_guide_describes_what_the_tool_returns(monkeypatch):
    r_binary = os.environ.get("MEASURE_MCP_TEST_R")
    if not r_binary:
        pytest.skip("Set MEASURE_MCP_TEST_R to the qualified R executable")
    monkeypatch.setenv("MEASURE_MCP_R", r_binary)
    guide = Path(__file__).resolve().parents[1] / "docs" / "peak-correspondence.md"
    spec = json.loads(guide.read_text(encoding="utf-8").split("```json\n")[1].split("```")[0])

    def tracks(request):
        result = correspondence.correspond_peaks(correspondence.CorrespondenceSpec(**request))
        return {
            (row["track_id"], row["run_id"]): (row["feature_id"], row["assignment_status"])
            for row in result["matrix"]
        }

    with_spectra = tracks(spec)
    assert with_spectra["TRK-001", "run-1"] == ("P1", "matched")
    assert with_spectra["TRK-001", "run-2"] == ("P2", "matched")
    assert with_spectra["TRK-003", "run-2"] == (None, "missing")

    # The guide's warning: retention alone pairs the swapped peaks wrongly.
    del spec["min_uv_cosine"]
    for observation in spec["observations"]:
        del observation["uv_spectrum"]
    assert tracks(spec)["TRK-001", "run-2"] == ("P1", "matched")
