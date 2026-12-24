"""Check the batch quantitation example against its simulated concentrations."""

import asyncio
import importlib.util
import math
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.r_backend
def test_example_recovers_the_simulated_concentrations(tmp_path, monkeypatch):
    r_command = os.environ.get("MEASURE_MCP_TEST_R")
    if not r_command:
        pytest.skip("set MEASURE_MCP_TEST_R to run the R-backed example")
    monkeypatch.setenv("MEASURE_MCP_R", r_command)
    path = ROOT / "examples" / "quantify_batch.py"
    spec = importlib.util.spec_from_file_location("quantify_batch_example", path)
    example = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(example)
    result = asyncio.run(example.run(str(tmp_path)))

    # Gaussian area = height * sigma * sqrt(2 * pi), with 20 mAU per mg/L.
    slope = 20 * 0.06 * math.sqrt(2 * math.pi)
    assert result["calibration"]["slope"] == pytest.approx(slope, rel=1e-6)
    for row, (role, injected, dilution) in zip(
        result["injections"], example.INJECTIONS, strict=True
    ):
        if role == "blank":
            assert row["outcome"] == "blank_ok" and row["peaks_in_window"] == 0
        elif injected > 10:
            assert row["outcome"] == "above_uloq" and row["reported_concentration"] is None
        else:
            assert row["reported_concentration"] == pytest.approx(injected * dilution, rel=1e-6)
    lines = example.table(result).splitlines()
    assert len(lines) == len(example.INJECTIONS) + 1

    # The guide shows this table, so it must match what the example prints.
    guide = (ROOT / "docs" / "chromatogram-batches.md").read_text(encoding="utf-8")
    assert "\n".join(lines) in guide
