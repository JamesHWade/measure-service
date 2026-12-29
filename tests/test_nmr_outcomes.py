"""Simulated readings of a 2D plane under each candidate structure."""

import json
import runpy
from pathlib import Path

import pytest

pytest.importorskip("rdkit")
pytest.importorskip("scipy")

from measure_methods.nmr.outcomes import (  # noqa: E402
    UNRESOLVED,
    count_readings,
    read_plane,
)

pytestmark = pytest.mark.nmr_backend
EXAMPLES = Path(__file__).parents[1] / "examples"
CLEAN = {"sd_1h_ppm": 0.0, "sd_13c_ppm": 0.0, "margin": 2.0, "n_planes": 5, "seed": 1}


@pytest.fixture(scope="module")
def predictions():
    case = json.loads((EXAMPLES / "nmr_blind_step_case.json").read_bytes())
    predict = runpy.run_path(str(EXAMPLES / "blind_measurement_step.py"))["predict"]
    return predict(case["hypotheses"], case["assumptions"]["solvent"])


def test_perfect_planes_never_name_the_wrong_structure(predictions):
    perfect = {name: {"detection": 1.0, "false_peaks": 0.0} for name in ("HSQC", "HMBC", "NOESY")}
    for table in count_readings(predictions, perfect, **CLEAN).values():
        for truth, row in table.items():
            assert row[truth] + row[UNRESOLVED] == 5


def test_a_plane_without_peaks_is_unresolved(predictions):
    blank = {"HMBC": {"detection": 0.0, "false_peaks": 0.0}}
    for row in count_readings(predictions, blank, **CLEAN)["HMBC"].values():
        assert row[UNRESOLVED] == 5
    assert read_plane(predictions, "HMBC", [], margin=2.0)[0] == UNRESOLVED
