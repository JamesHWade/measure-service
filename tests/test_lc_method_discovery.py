"""Integrity checks for the published offline LC method-discovery study."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
STUDY = REPOSITORY / "docs" / "reference-data" / "lc-method-discovery"
SCRIPTS = REPOSITORY / "scripts" / "lc_discovery"


@pytest.fixture(scope="module")
def declaration() -> dict:
    return json.loads((STUDY / "declaration.json").read_text())


@pytest.fixture(scope="module")
def results() -> dict:
    return json.loads((STUDY / "results.json").read_text())


@pytest.fixture(scope="module")
def programs() -> list[dict[str, str]]:
    with (STUDY / "programs.csv").open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _numbers(text: str) -> list[float]:
    return [float(value) for value in text.split()]


def test_results_belong_to_the_frozen_declaration(results: dict) -> None:
    digest = hashlib.sha256((STUDY / "declaration.json").read_bytes()).hexdigest()
    assert results["declaration"] == digest
    assert results["stress"]["declaration"] == digest


def test_every_planned_run_is_reported(
    declaration: dict, results: dict, programs: list[dict[str, str]]
) -> None:
    cases = results["worlds_modelable"] + 1  # the archived anchor case
    planned = len(declaration["arms"]) * cases * declaration["seeds"]["repeats"]
    bo = declaration["bo"]
    planned += bo["cases"] * bo["repeats"] * len(bo["families"])
    keys = {(row["case"], row["arm"], row["seed"]) for row in programs}
    assert len(programs) == len(keys) == planned
    assert results["worlds_drawn"] == len(declaration["cases"]["verification"])


def test_published_programs_stay_inside_the_declared_space(
    declaration: dict, programs: list[dict[str, str]]
) -> None:
    space = declaration["space"]
    low, high = space["fraction"]
    for row in programs:
        if row["found"] != "True":
            assert row["time"] == ""
            continue
        times, levels = _numbers(row["time"]), _numbers(row["B"])
        steps = [b - a for a, b in zip(times, times[1:])]
        changes = [b - a for a, b in zip(levels, levels[1:])]
        assert times[0] == 0
        assert space["runtime_min"][0] - 1e-9 <= times[-1] <= space["runtime_min"][1] + 1e-9
        assert min(steps) >= space["min_segment_min"] - 0.0101  # rounded to 0.01 min
        assert low - 1e-9 <= min(levels) and max(levels) <= high + 1e-9
        limit = space["max_slope_per_min"]
        assert all(abs(c) <= limit * (s + 0.0101) + 0.0011 for c, s in zip(changes, steps))
        if row["arm"] != "any-direction-1x":
            assert min(changes) >= 0


def test_primary_comparisons_follow_from_the_program_table(
    declaration: dict, results: dict, programs: list[dict[str, str]]
) -> None:
    rule = declaration["decision_rule"]
    cycles: dict[tuple[str, str], list[float]] = defaultdict(list)
    shares: dict[tuple[str, str], list[bool]] = defaultdict(list)
    for row in programs:
        key = row["arm"], row["case"]
        shares[key].append(row["accepted"] == "True")
        if row["accepted"] == "True":
            cycles[key].append(float(row["cycle_min"]))
    cases = {row["case"] for row in programs}
    for comparison, verdict in zip(results["comparisons"], results["primary"]):
        old, new = comparison["from"], comparison["to"]
        saved = [
            statistics.median(cycles[old, case]) - statistics.median(cycles[new, case])
            for case in cases
            if min(len(cycles[old, case]), len(cycles[new, case])) >= rule["accepted_repeats"]
        ]
        gain = statistics.mean(
            statistics.mean(shares[new, case]) - statistics.mean(shares[old, case])
            for case in cases
        )
        assert len(saved) == comparison["cases_compared"]
        assert statistics.median(saved) == pytest.approx(
            comparison["median_minutes_saved"], abs=1e-4
        )
        assert gain == pytest.approx(comparison["accepted_share_gain"])
        assert verdict["faster"] == (statistics.median(saved) >= rule["cycle_min"])
        assert verdict["solves_more"] == (gain >= rule["accepted_share"])


def _peak(times, levels, fit, t0=0.5, dwell=1.0, step=1e-3):
    """Midpoint integration of the documented equations, without the study code."""
    a, b, c = (float(fit[name]) for name in ("ln_k0", "slope", "curvature"))
    moved = area = clock = 0.0
    segment = 0
    while True:
        at = clock + step / 2 - dwell
        while segment < len(times) - 2 and at > times[segment + 1]:
            segment += 1
        share = (at - times[segment]) / (times[segment + 1] - times[segment])
        share = min(max(share, 0.0), 1.0)
        level = levels[segment] + share * (levels[segment + 1] - levels[segment])
        k = math.exp(a - b * level + c * level * level)
        part = min(1.0, (t0 - moved) * k / step)
        moved += part * step / k
        area += part * step * (1 + k) ** 2 / k**3
        clock += part * step
        if part < 1.0:
            plates = float(fit["effective_plates"])
            return clock + t0, k * math.sqrt(8 * math.log(2) * t0 * area / plates)


def test_nominal_resolution_is_reproduced_without_the_search_kernel(
    declaration: dict, programs: list[dict[str, str]]
) -> None:
    fits = defaultdict(list)
    with (STUDY / "nominal-fits.csv").open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            fits[row["case"]].append(row)
    rules = declaration["rules"]
    checked = 0
    for row in programs:
        if row["arm"] not in ("fixed-7x", "flexible-7x") or row["seed"] != "0" or not row["time"]:
            continue
        times, levels = _numbers(row["time"]), _numbers(row["B"])
        peaks = [_peak(times, levels, fit) for fit in fits[row["case"]]]
        peaks.append((rules["neighbor_min"], rules["neighbor_fwhm"]))
        lowest = min(
            math.sqrt(2 * math.log(2)) * abs(t - s) / (w + v)
            for i, (t, w) in enumerate(peaks)
            for s, v in peaks[:i]
        )
        assert lowest == pytest.approx(float(row["nominal_resolution"]), rel=5e-3)
        checked += 1
    assert checked >= 20


def test_archived_control_keeps_the_known_false_rejection(results: dict) -> None:
    control = {row["run"]: row for row in results["stress"]["control"]}
    assert len(control) == 12
    known = control["Experiment_124"]
    assert known["measured_resolution"] > 1.5 > known["nominal_resolution"]
    assert known["accepted"] is False


@pytest.fixture(scope="module")
def kernel():
    pytest.importorskip("jax")
    sys.path.insert(0, str(SCRIPTS))
    try:
        import families
        import kernel as module

        yield module, families
    finally:
        sys.path.remove(str(SCRIPTS))


def test_search_kernel_derivative_matches_central_differences(kernel) -> None:
    import numpy as np

    module, families = kernel
    space = families.Space((0.08, 1.0), (3.0, 20.0), 0.5, 1.35)
    structure = families.FAMILIES["flexible"]
    fit = np.array([7.8, 23.0, 16.0])

    def width_and_time(u):
        duration, level = families.decode(u, structure.arrays(), space)
        time, width, _, _ = module._peak(duration, level, fit, 8000.0, 0.5, 1.0, "quadratic")
        return time + 10 * width

    u = families.sample(structure, space, np.random.default_rng(4))
    exact = np.asarray(module.jax.grad(width_and_time)(u))
    for i in structure.free:
        h = np.zeros_like(u)
        h[i] = 1e-5
        slope = (width_and_time(u + h) - width_and_time(u - h)) / 2e-5
        assert exact[i] == pytest.approx(float(slope), rel=1e-4, abs=1e-6)
