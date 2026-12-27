"""Tests for SEC-MALS multi-angle absolute MW, Rg, conformation, and ISO GUM uncertainty."""

from __future__ import annotations

import asyncio
import math
import os

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from pydantic import ValidationError

from measure_service import sec_mals, server
from measure_service.storage import sha256


def _debye_form_factor(rg_cm: float, angle_deg: float, n0: float, wl_cm: float) -> float:
    q = 4.0 * math.pi * n0 / wl_cm * math.sin(angle_deg * math.pi / 360.0)
    x = (q * rg_cm) ** 2
    if x < 1e-3:
        return 1.0 - x / 3.0 + (x**2) / 12.0
    return 2.0 * (math.exp(-x) - 1.0 + x) / (x**2)


def _synthetic_sec_mals_dataset(
    angles: list[float] | None = None,
    dust_angle_idx: int | None = None,
) -> tuple[dict, float, float]:
    """Build a synthetic 5-angle SEC-MALS dataset with known Mw, Rg, and nu = 0.588."""
    angles = [35.0, 60.0, 90.0, 120.0, 145.0] if angles is None else angles
    elution = [round(5.0 + i * 0.05, 4) for i in range(161)]  # 5.0 .. 13.0 mL
    dn_dc = 0.185
    n0 = 1.407
    wl_nm = 658.0
    wl_cm = wl_nm * 1e-7
    k_opt = 4.0 * (math.pi**2) * (n0**2) * (dn_dc**2) / (6.02214076e23 * (wl_cm**4))

    true_mw = [10.0 ** (6.4 - 0.14 * v) for v in elution]
    true_rg_nm = [0.014 * (m**0.588) for m in true_mw]
    conc_g_ml = [0.001 * math.exp(-0.5 * ((v - 9.0) / 0.45) ** 2) for v in elution]
    conc_mg_ml = [c * 1000.0 for c in conc_g_ml]

    # Exact concentration-weighted Mw inside [7.5, 10.5]
    in_win = [i for i, v in enumerate(elution) if 7.5 <= v <= 10.5]
    sum_c = sum(conc_g_ml[i] for i in in_win)
    expected_mw = sum(conc_g_ml[i] * true_mw[i] for i in in_win) / sum_c
    expected_rg_z = math.sqrt(
        sum(conc_g_ml[i] * true_mw[i] * (true_rg_nm[i] ** 2) for i in in_win)
        / sum(conc_g_ml[i] * true_mw[i] for i in in_win)
    )

    traces = [
        {
            "trace_id": "conc_ri",
            "sample_id": "ps_std",
            "injection_id": "inj1",
            "channel": "ri",
            "separation": "SEC",
            "detector": "RI",
            "axis_unit": "mL",
            "signal_unit": "mg/mL",
            "axis": elution,
            "signal": conc_mg_ml,
        }
    ]
    for j, ang in enumerate(angles):
        sig = [
            k_opt
            * conc_g_ml[i]
            * true_mw[i]
            * _debye_form_factor(true_rg_nm[i] * 1e-7, ang, n0, wl_cm)
            for i in range(len(elution))
        ]
        if dust_angle_idx is not None and j == dust_angle_idx:
            # Corrupt one angle at peak center with a 5x dust spike
            for i in range(len(elution)):
                if 8.5 <= elution[i] <= 9.5:
                    sig[i] *= 5.0
        traces.append(
            {
                "trace_id": f"ls_{int(ang)}",
                "sample_id": "ps_std",
                "injection_id": "inj1",
                "channel": f"mals_{int(ang)}",
                "separation": "SEC",
                "detector": "MALS",
                "axis_unit": "mL",
                "signal_unit": "cm^-1",
                "axis": elution,
                "signal": sig,
            }
        )
    return {"title": "Synthetic SEC-MALS", "traces": traces}, expected_mw, expected_rg_z


def test_sec_mals_method_validation():
    base = {
        "concentration_trace_id": "conc",
        "scattering_trace_ids": ["ls_45", "ls_90"],
        "angles": [45.0, 90.0],
        "dn_dc": 0.185,
        "formalism": "berry",
        "baseline_corrected": True,
    }
    valid = sec_mals.SECMALSMethod(**base)
    assert valid.formalism == "berry"

    with pytest.raises(ValidationError, match="identical lengths"):
        sec_mals.SECMALSMethod(**{**base, "angles": [90.0]})

    with pytest.raises(ValidationError, match="at least 2 detection angles"):
        sec_mals.SECMALSMethod(
            **{
                **base,
                "scattering_trace_ids": ["ls_90"],
                "angles": [90.0],
                "formalism": "berry",
            }
        )

    with pytest.raises(ValidationError, match="at least 3 distinct detection angles"):
        sec_mals.SECMALSMethod(**{**base, "fit_order": 2})

    with pytest.raises(ValidationError, match="nonzero"):
        sec_mals.SECMALSMethod(**{**base, "dn_dc": 0.0})

    with pytest.raises(ValidationError, match="increasing"):
        sec_mals.SECMALSMethod(**{**base, "integration_range": [10.0, 8.0]})


def test_sec_mals_rejects_misaligned_or_non_sec_traces():
    dataset, _, _ = _synthetic_sec_mals_dataset(angles=[45.0, 90.0])
    method = sec_mals.SECMALSMethod(
        concentration_trace_id="conc_ri",
        scattering_trace_ids=["ls_45", "ls_90"],
        angles=[45.0, 90.0],
        dn_dc=0.185,
        formalism="zimm",
        baseline_corrected=True,
    )
    with pytest.raises(ValueError, match="calibration_constants"):
        sec_mals.analyze_sec_mals(
            "ds-1", dataset, sha256(dataset), method, worker=lambda _: pytest.fail("reached R")
        )
    bad_sep = {
        "traces": [
            {**dataset["traces"][0], "separation": "LC"},
            *dataset["traces"][1:],
        ]
    }
    with pytest.raises(ValueError, match="SEC traces"):
        sec_mals.analyze_sec_mals("ds-1", bad_sep, "a" * 64, method, worker=lambda _: {})

    bad_grid = {
        "traces": [
            dataset["traces"][0],
            {**dataset["traces"][1], "axis": [x + 0.1 for x in dataset["traces"][1]["axis"]]},
            dataset["traces"][2],
        ]
    }
    with pytest.raises(ValueError, match="elution coordinates"):
        sec_mals.analyze_sec_mals("ds-1", bad_grid, "a" * 64, method, worker=lambda _: {})

    bad_inj = {
        "traces": [
            dataset["traces"][0],
            {**dataset["traces"][1], "injection_id": "inj2"},
            dataset["traces"][2],
        ]
    }
    with pytest.raises(ValueError, match="same injection_id"):
        sec_mals.analyze_sec_mals("ds-1", bad_inj, "a" * 64, method, worker=lambda _: {})


def test_sec_mals_mcp_tool_exposed_under_sec_group(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")
    monkeypatch.setattr(server.mcp, "_selected_groups", frozenset({"sec"}))
    seen = []

    def fake_dataset_for(owner, dataset_id):
        return {"traces": []}, "b" * 64

    def fake_analyze(dataset_id, dataset, digest, method, *, worker=None):
        seen.append((dataset_id, method))
        return {"profile": sec_mals.PROFILE, "dataset_id": dataset_id}

    monkeypatch.setattr(server, "dataset_for", fake_dataset_for)
    monkeypatch.setattr(sec_mals, "analyze_sec_mals", fake_analyze)

    async def exercise():
        async with create_connected_server_and_client_session(server.mcp._mcp_server) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert "measurement_analyze_sec_mals" in tools
            assert tools["measurement_analyze_sec_mals"].annotations.readOnlyHint
            res = await client.call_tool(
                "measurement_analyze_sec_mals",
                {
                    "dataset_id": "ds-sec-1",
                    "method": {
                        "concentration_trace_id": "conc_ri",
                        "scattering_trace_ids": ["ls_45", "ls_90"],
                        "angles": [45.0, 90.0],
                        "dn_dc": 0.185,
                        "formalism": "berry",
                        "baseline_corrected": True,
                    },
                },
            )
            assert not res.isError
            assert res.structuredContent["profile"] == sec_mals.PROFILE

    asyncio.run(exercise())
    assert len(seen) == 1


@pytest.mark.r_backend
def test_sec_mals_multiangle_berry_conformation_and_gum_uncertainty_via_r_worker(monkeypatch):
    r_binary = os.environ.get("MEASURE_MCP_TEST_R")
    if not r_binary:
        pytest.skip("Set MEASURE_MCP_TEST_R to the qualified R executable")
    monkeypatch.setenv("MEASURE_MCP_R", r_binary)

    angles = [35.0, 60.0, 90.0, 120.0, 145.0]
    dataset, expected_mw, expected_rg_z = _synthetic_sec_mals_dataset(angles=angles)
    digest = sha256(dataset)

    def _run(dn_dc_in_conc: bool) -> dict:
        method = sec_mals.SECMALSMethod(
            concentration_trace_id="conc_ri",
            scattering_trace_ids=[f"ls_{int(a)}" for a in angles],
            angles=angles,
            dn_dc=0.185,
            wavelength_nm=658.0,
            solvent_ri=1.407,
            formalism="berry",
            fit_order=1,
            calibration_constants=[1.0],
            concentration_unit="mg/mL",
            integration_range=[7.5, 10.5],
            dn_dc_rel_error=0.03,
            calibration_constant_rel_error=0.02,
            dn_dc_in_concentration=dn_dc_in_conc,
            baseline_corrected=True,
        )
        return sec_mals.analyze_sec_mals("ds-mals-1", dataset, digest, method)

    out_indep = _run(False)
    assert out_indep["profile"] == sec_mals.PROFILE
    assert out_indep["calibrated"] is True
    assert out_indep["n_angles"] == 5

    # Accurate absolute Mw and Rg
    assert abs(out_indep["summary"]["mw_g_mol"] - expected_mw) / expected_mw < 0.02
    assert abs(out_indep["summary"]["rg_z_nm"] - expected_rg_z) / expected_rg_z < 0.03

    # Conformation plot recovers Flory random-coil exponent nu = 0.588
    conf = out_indep["conformation"]
    assert conf is not None
    assert abs(conf["slope"] - 0.588) < 0.02
    assert conf["r_squared"] > 0.99
    assert conf["regime"] == "random_coil"

    # Exact ISO GUM uncertainty propagation (independent: sens=2, RI-coupled: sens=1)
    rel_indep = out_indep["uncertainty"]["mw_g_mol"] / out_indep["summary"]["mw_g_mol"]
    assert abs(rel_indep - math.hypot(2.0 * 0.03, 0.02)) < 0.004

    out_ri = _run(True)
    rel_ri = out_ri["uncertainty"]["mw_g_mol"] / out_ri["summary"]["mw_g_mol"]
    assert abs(rel_ri - math.hypot(0.03, 0.02)) < 0.004

    # Shared multiplicative calibration error cancels in dispersity
    assert out_indep["uncertainty"]["dispersity"] / out_indep["summary"]["dispersity"] < 0.01
    assert out_ri["uncertainty"]["dispersity"] / out_ri["summary"]["dispersity"] < 0.01


@pytest.mark.r_backend
def test_sec_mals_rejects_dust_spike_angle_via_r_worker(monkeypatch):
    r_binary = os.environ.get("MEASURE_MCP_TEST_R")
    if not r_binary:
        pytest.skip("Set MEASURE_MCP_TEST_R to the qualified R executable")
    monkeypatch.setenv("MEASURE_MCP_R", r_binary)

    angles = [35.0, 60.0, 90.0, 120.0, 145.0]
    dataset, expected_mw, _ = _synthetic_sec_mals_dataset(angles=angles, dust_angle_idx=2)
    method = sec_mals.SECMALSMethod(
        concentration_trace_id="conc_ri",
        scattering_trace_ids=[f"ls_{int(a)}" for a in angles],
        angles=angles,
        dn_dc=0.185,
        wavelength_nm=658.0,
        solvent_ri=1.407,
        formalism="berry",
        calibration_constants=[1.0],
        concentration_unit="mg/mL",
        integration_range=[7.5, 10.5],
        reject_outliers=True,
        baseline_corrected=True,
    )
    out = sec_mals.analyze_sec_mals("ds-mals-dust", dataset, sha256(dataset), method)
    assert out["diagnostics"]["n_outlier_angles"] > 0
    assert abs(out["summary"]["mw_g_mol"] - expected_mw) / expected_mw < 0.03


def _berry_method(**kwargs):
    angles = [35.0, 60.0, 90.0, 120.0, 145.0]
    return sec_mals.SECMALSMethod(
        concentration_trace_id="conc_ri",
        scattering_trace_ids=[f"ls_{int(a)}" for a in angles],
        angles=angles,
        dn_dc=0.185,
        solvent_ri=1.407,
        formalism="berry",
        fit_order=1,
        calibration_constants=[1.0],
        integration_range=[7.5, 10.5],
        baseline_corrected=True,
        **kwargs,
    )


@pytest.mark.parametrize("unit", [None, "mV", "g/mL"])
def test_sec_mals_requires_compatible_concentration_metadata(unit):
    dataset, _, _ = _synthetic_sec_mals_dataset()
    trace = dataset["traces"][0]
    if unit is None:
        del trace["signal_unit"]
    else:
        trace["signal_unit"] = unit
    with pytest.raises(ValueError, match="signal_unit"):
        sec_mals.analyze_sec_mals(
            "ds",
            dataset,
            sha256(dataset),
            _berry_method(concentration_unit="mg/mL"),
            worker=lambda _: pytest.fail("invalid concentration reached R"),
        )


@pytest.mark.r_backend
def test_sec_mals_infers_concentration_unit_without_changing_mass(monkeypatch):
    if not (r := os.environ.get("MEASURE_MCP_TEST_R")):
        pytest.skip("Set MEASURE_MCP_TEST_R to the qualified R executable")
    monkeypatch.setenv("MEASURE_MCP_R", r)
    dataset, expected_mw, _ = _synthetic_sec_mals_dataset()

    def analyze():
        return sec_mals.analyze_sec_mals("ds", dataset, sha256(dataset), _berry_method())

    mg = analyze()
    trace = dataset["traces"][0]
    trace["signal"] = [v / 1000 for v in trace["signal"]]
    trace["signal_unit"] = "g/mL"
    grams = analyze()
    assert mg["summary"]["mw_g_mol"] == pytest.approx(expected_mw, rel=0.02)
    assert grams["summary"]["mw_g_mol"] == pytest.approx(mg["summary"]["mw_g_mol"])
    assert grams["method"]["concentration_unit"] == "g/mL"
    assert mg["method"]["concentration_unit"] == "mg/mL"


@pytest.mark.r_backend
@pytest.mark.parametrize("coupled,virial", [(False, 0), (False, 0.001), (True, 0.001)])
def test_mals_budget_reconciles_with_propagated_uncertainty(monkeypatch, coupled, virial):
    if not (r := os.environ.get("MEASURE_MCP_TEST_R")):
        pytest.skip("Set MEASURE_MCP_TEST_R to the qualified R executable")
    monkeypatch.setenv("MEASURE_MCP_R", r)
    dataset, _, _ = _synthetic_sec_mals_dataset()
    if coupled:
        signal = dataset["traces"][1]["signal"]
        signal[80] *= 1.01
    method = _berry_method(
        dn_dc_in_concentration=coupled,
        second_virial=virial,
        dn_dc_rel_error=0.03 if virial else 0,
        calibration_constant_rel_error=0.02 if virial else 0,
    )
    out = sec_mals.analyze_sec_mals("ds", dataset, sha256(dataset), method)
    budget = out["uncertainty_budget"]
    if budget is None:
        assert any("no propagated uncertainty budget" in note for note in out["notes"])
        import subprocess

        supports_budget = subprocess.check_output(
            [
                r,
                "--vanilla",
                "--slave",
                "-e",
                'cat("include_budget" %in% names(formals(measure.sec::step_sec_mw_averages)))',
            ],
            text=True,
        )
        assert supports_budget.strip() == "FALSE"
        pytest.skip("Installed measure.sec lacks propagated budgets")
    rows = {row["source"]: row for row in budget}
    combined = rows.pop("combined")["relative_mw_contribution"]
    assert combined == pytest.approx(out["uncertainty"]["mw_g_mol"] / out["summary"]["mw_g_mol"])
    assert combined == pytest.approx(
        math.hypot(*(v["relative_mw_contribution"] for v in rows.values()))
    )
    assert rows["detector_and_angular_noise"]["relative_mw_contribution"] > 0
    assert rows["calibration_constant"]["cancels_in_dispersity"] is (virial == 0)
