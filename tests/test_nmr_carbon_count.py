"""The number of 13C lines is evidence about symmetry."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.nmr_backend

pytest.importorskip("rdkit")
pytest.importorskip("scipy")

from measure_methods.nmr.scoring import (  # noqa: E402
    align_13c_hungarian,
    split_nuclei,
    verify_candidate_pool,
)


def _groups(*shifts: float) -> list[dict]:
    return [
        {"group_id": f"C{i}", "shift_ppm": shift, "n_carbons": 2, "atom_indices": [i]}
        for i, shift in enumerate(shifts)
    ]


def test_mismatch_counts_extra_and_missing_lines():
    groups = _groups(120, 130, 140)
    assert align_13c_hungarian([120, 130, 140], groups)["n_line_mismatch"] == 0
    assert align_13c_hungarian([120, 121, 130, 140], groups)["n_line_mismatch"] == 1
    # The two matched lines fit perfectly, so only the count shows the problem.
    short = align_13c_hungarian([120, 130], groups)
    assert short["mae_ppm"] == 0
    assert short["n_line_mismatch"] == -1
    assert align_13c_hungarian([], groups)["n_line_mismatch"] == 0


def test_hidden_and_coupled_lines_are_not_evidence():
    groups = _groups(77, 130, 140)
    solvent = [{"lo_ppm": 76.0, "hi_ppm": 78.0, "reason": "CDCl3"}]
    hidden = align_13c_hungarian([130, 140], groups, excluded_intervals=solvent)
    assert hidden["n_line_mismatch"] == 0

    assert split_nuclei({"C": 6, "F": 1, "P": 1}) == 2
    lines = [77, 129, 131, 139, 141]
    assert align_13c_hungarian(lines, groups)["n_line_mismatch"] == 2
    assert align_13c_hungarian(lines, groups, n_split_nuclei=1)["n_line_mismatch"] == 0


def test_para_isomer_is_found_from_its_symmetry():
    # Textbook shifts of paracetamol in DMSO-d6: six carbon lines, where the meta
    # and ortho isomers would give eight. Without the count, meta ranks first.
    lines = [167.8, 153.4, 131.3, 121.0, 115.2, 24.0]
    result = verify_candidate_pool(
        formula="C8H9NO2",
        solvent_name="DMSO-d6",
        experimental_1h_peaks=[
            {"shift_ppm": 9.66, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 9.15, "multiplicity": "s", "integral_h": 1.0},
            {"shift_ppm": 7.34, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 6.68, "multiplicity": "d", "integral_h": 2.0},
            {"shift_ppm": 1.98, "multiplicity": "s", "integral_h": 3.0},
        ],
        experimental_13c_peaks=lines,
        candidates=[
            {"label": "ortho", "structure": "CC(=O)Nc1ccccc1O"},
            {"label": "meta", "structure": "CC(=O)Nc1cccc(O)c1"},
            {"label": "para", "structure": "CC(=O)Nc1ccc(O)cc1"},
        ],
        engine="physics_fallback",
    )
    assert result["leaderboard"][0]["label"] == "para"
