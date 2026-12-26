"""Offline reference comparisons with the same synthetic coating posterior."""

import json
import runpy
from pathlib import Path

import pytest

EXAMPLE = runpy.run_path(str(Path(__file__).parents[1] / "examples" / "coating_decision.py"))


def test_cost_and_preference_change_the_choice():
    free, costly, far, near = EXAMPLE["replay"]()
    assert free["gross"] == costly["gross"]
    assert set(free["recommended"]) == set(near["recommended"]) == {"low-6", "high-6"}
    assert far["status"] == costly["status"] == "no_positive_net_benefit"
    assert near["net"]["high-6"] == pytest.approx(0.130700657784549 - 0.01)
    assert far["net"]["high-6"] < 0


def test_budget_excludes_alternatives_before_ranking():
    data = json.loads(EXAMPLE["FIXTURE"].read_text(encoding="utf-8"))
    data["preparations_available"] = 1
    assert set(EXAMPLE["score"](data, data["cases"][0])["recommended"]) == {"low-1", "high-1"}
    data["preparations_available"] = 0
    assert EXAMPLE["score"](data, data["cases"][0])["status"] == "no_feasible_option"


def test_reject_incompatible_utility_units():
    data = json.loads(EXAMPLE["FIXTURE"].read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="units"):
        EXAMPLE["score"](data, dict(data["cases"][0], unit="minutes"))
