"""Integrity checks for the follow-up study of one ramp-hold-ramp-hold family."""

from __future__ import annotations

import csv
import hashlib
import json
import random
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
FIRST = REPOSITORY / "docs" / "reference-data" / "lc-method-discovery"
STUDY = REPOSITORY / "docs" / "reference-data" / "lc-fixed-shape"
SCRIPTS = REPOSITORY / "scripts" / "lc_discovery"
RHRH = "ramp-hold-ramp-hold"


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


def test_results_belong_to_the_frozen_declaration(results: dict) -> None:
    digest = hashlib.sha256((STUDY / "declaration.json").read_bytes()).hexdigest()
    assert results["declaration"] == digest
    assert results["stress"]["declaration"] == digest


def test_every_drawn_world_and_planned_run_is_reported(
    declaration: dict, results: dict, programs: list[dict[str, str]]
) -> None:
    cases = declaration["cases"]
    groups = {
        "primary": set(cases["verification"]),
        "transfer": set(cases["transfer"]),
        "archived": {cases["anchor"]},
    }
    reported = {(row["case"], row["arm"], row["seed"]) for row in programs}
    planned = set()
    for group, drawn in groups.items():
        counted = results["worlds"][group]
        searched = drawn - set(counted["not_calibrated"])
        assert (counted["drawn"], counted["searched"]) == (len(drawn), len(searched))
        planned |= {
            (case, arm, str(seed))
            for case in searched
            for arm in declaration["arms"]
            for seed in range(declaration["seeds"]["repeats"])
        }
    assert len(programs) == len(reported)
    assert reported == planned


def test_primary_decision_follows_from_the_program_table(
    declaration: dict, results: dict, programs: list[dict[str, str]]
) -> None:
    rule, decision = declaration["decision_rule"], results["decision"]
    old, new = declaration["comparisons"][0]
    assert (decision["from"], decision["to"]) == (old, new)
    runs: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for row in programs:
        if row["case"] in declaration["cases"]["verification"]:
            runs[row["arm"], row["case"]].append(row)
    cases = sorted({case for _, case in runs})

    def cycles(arm: str, case: str) -> list[float]:
        return [float(r["cycle_min"]) for r in runs[arm, case] if r["accepted"] == "True"]

    def change(count) -> list[float]:
        return [
            statistics.mean(map(count, runs[new, case]))
            - statistics.mean(map(count, runs[old, case]))
            for case in cases
        ]

    saved = [
        statistics.median(cycles(old, case)) - statistics.median(cycles(new, case))
        for case in cases
        if min(len(cycles(old, case)), len(cycles(new, case))) >= rule["accepted_repeats"]
    ]
    share = change(lambda r: r["accepted"] == "True")
    harm = change(lambda r: r["accepted"] == "True" and r["true_pass"] == "False")
    assert len(saved) == decision["cases_compared"]
    assert statistics.median(saved) == pytest.approx(decision["median_minutes_saved"], abs=1e-4)
    assert statistics.mean(share) == pytest.approx(decision["accepted_share_gain"])
    assert statistics.mean(harm) == pytest.approx(decision["false_accept_change"])

    draw = random.Random(1)
    for values, middle, published in (
        (saved, statistics.median, decision["median_interval"]),
        (share, statistics.mean, decision["accepted_share_interval"]),
        (harm, statistics.mean, decision["false_accept_interval"]),
    ):
        again = sorted(middle(draw.choices(values, k=len(values))) for _ in range(4000))
        assert again[100] == pytest.approx(published[0], abs=0.03)
        assert again[-101] == pytest.approx(published[1], abs=0.03)

    def side(interval: list[float], limit: float) -> str:
        low, high = interval
        return "yes" if low >= limit else "no" if high < limit else "unsettled"

    assert decision["faster"] == side(decision["median_interval"], rule["cycle_min"])
    assert decision["solves_more"] == side(
        decision["accepted_share_interval"], rule["accepted_share"]
    )


def test_draw_seed_check_changes_one_seed_and_follows_from_its_table(declaration: dict) -> None:
    check = json.loads((STUDY / "draw-seed-check.json").read_text())
    assert check["status"].startswith("post hoc")
    assert check["seeds"]["frozen"] == declaration["seeds"]["development_draws"]
    assert check["seeds"]["check"] != check["seeds"]["frozen"]
    with (STUDY / "draw-seed-check.csv").open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    cycles: dict[tuple[str, str], list[float]] = defaultdict(list)
    for row in rows:
        if row["accepted"] == "True":
            cycles[row["arm"], row["case"]].append(float(row["cycle_min"]))
    old, new = declaration["comparisons"][0]
    need = declaration["decision_rule"]["accepted_repeats"]
    saved = {
        case: statistics.median(cycles[old, case]) - statistics.median(cycles[new, case])
        for case in {row["case"] for row in rows}
        if min(len(cycles[old, case]), len(cycles[new, case])) >= need
    }
    assert saved == pytest.approx(check["comparison"]["minutes_saved_by_case"])


def test_measure_reproduces_every_rechecked_program(declaration: dict, results: dict) -> None:
    rechecked = {row["arm"]: row for row in results["measure_recheck"]}
    checked = declaration["checked"]
    assert set(rechecked) == {*checked["main"], *checked["also"]}
    for row in rechecked.values():
        assert row["not_eluted"] == row["infeasible"] == 0
        assert row["largest_resolution_difference"] < 1e-9


def test_new_worlds_share_no_seed_with_the_first_study(declaration: dict) -> None:
    first = json.loads((FIRST / "declaration.json").read_text())["cases"]
    seen = {*first["development"].values(), *first["verification"].values()}
    cases = declaration["cases"]
    primary, transfer = set(cases["verification"].values()), set(cases["transfer"].values())
    assert not (primary | transfer) & seen
    assert not primary & transfer
    assert set(cases["development"].values()) <= seen


def test_compared_arms_have_equal_program_budgets(declaration: dict) -> None:
    arms = declaration["arms"]
    first, second = declaration["comparisons"][0]
    assert arms[first]["structures"] == "fixed"
    assert arms[second]["structures"] == "fixed-plus-rhrh"
    assert arms[first] | {"structures": ""} == arms[second] | {"structures": ""}
    for a, b in declaration["comparisons"]:
        assert arms[a]["budget"] == arms[b]["budget"], (a, b)
        assert arms[a]["strategy"] == arms[b]["strategy"] == "evolution", (a, b)


@pytest.fixture(scope="module")
def study():
    pytest.importorskip("jax")
    pytest.importorskip("scipy")
    sys.path.insert(0, str(SCRIPTS))
    try:
        import families
        import problem
        import report
        import search

        yield families, problem, search, report
    finally:
        sys.path.remove(str(SCRIPTS))


def test_new_family_leaves_the_first_seven_in_place(study) -> None:
    families = study[0]
    assert families.FIXED == (
        "isocratic",
        "ramp",
        "hold-ramp",
        "ramp-hold",
        "hold-ramp-hold",
        "two-ramp",
        "three-ramp",
    )
    assert families.GROUPS["fixed-plus-rhrh"] == (*families.FIXED, RHRH)
    added, three = families.FAMILIES[RHRH], families.FAMILIES["three-ramp"]
    assert added.parameters == three.parameters == 7


def test_new_family_always_ramps_holds_ramps_and_holds(study) -> None:
    import numpy as np

    families = study[0]
    space = families.Space((0.08, 1.0), (3.0, 20.0), 0.5, 1.35)
    structure = families.FAMILIES[RHRH]
    rng = np.random.default_rng(3)
    for _ in range(20):
        u = families.sample(structure, space, rng)
        duration, level = families.decode(u, structure.arrays(), space)
        steps = np.diff(np.asarray(level))
        assert steps[1] == steps[3] == 0 and min(steps[0], steps[2]) >= 0
        assert np.asarray(duration)[:4].min() >= space.min_segment_min - 1e-12


def _problem(study, budget: float):
    import numpy as np

    families, problem, *_ = study
    fits = [
        {
            "theta": [a, 23.0, 16.0],
            "covariance": (1e-8 * np.eye(3)).tolist(),
            "sigma_min": 0.005,
            "plates": 9000.0,
            "log_width_sigma": 0.05,
            "support": [0.0, 1.0],
        }
        for a in (6.0, 7.0, 7.4)
    ]
    clock = [{"hold_up": 0.5, "dwell": 1.0, "fits": fits}]
    rules = problem.Rules(1.5, 1.53, 1.5, 0.92, 0.075, 11.25, 100.0, 0.02, 4.0)
    return problem.Problem(
        families.Space((0.08, 1.0), (3.0, 20.0), 0.5, 1.35),
        rules,
        problem.ensemble(clock, "quadratic", 2, 1, 0.02, True),
        problem.support_of(fits, constrained=False),
        budget,
    )


def test_warm_start_only_replaces_one_member_of_the_first_population(study) -> None:
    import numpy as np

    families, problem, search, _ = study
    target, two = families.FAMILIES["flexible"], families.FAMILIES["two-ramp"]
    small = _problem(study, 400)
    u = families.encode([4.0, 3.0], [0.1, 0.3, 0.6], two, small.space)
    base = problem.Best(u=u, structure=two)
    populations = []
    for start in (None, search.embed(small, target, base)):
        room = _problem(study, 2 * 8 * target.parameters)  # one population, two parameter sets
        seen, score = [], room.values
        room.values = lambda u, s, seen=seen, score=score: (seen.append(u.copy()), score(u, s))[1]
        search.run(room, target, "evolution", np.random.default_rng(6), start=start)
        populations.append(seen[0])
    plain, warm = populations
    np.testing.assert_array_equal(plain[:-1], warm[:-1])
    np.testing.assert_allclose(warm[-1], search.embed(small, target, base))
    # The larger structure reproduces the smaller program that was placed in it.
    score = small.values(warm[-1], target)[0]
    assert score == pytest.approx(small.values(u, two)[0], abs=1e-6)


@pytest.mark.parametrize(
    ("saved", "share", "harm", "verdict"),
    [
        ([0.3, 0.5], [-0.01, 0.01], [-0.02, 0.02], "earns its place"),
        ([0.0, 0.2], [-0.01, 0.01], [-0.02, 0.02], "does not earn its place"),
        ([0.2, 0.3], [-0.01, 0.01], [-0.02, 0.02], "inconclusive"),
        ([0.3, 0.5], [-0.01, 0.01], [0.02, 0.08], "inconclusive"),
        ([0.3, 0.5], [-0.01, 0.01], [0.06, 0.08], "does not earn its place"),
    ],
)
def test_decision_needs_the_whole_interval(study, saved, share, harm, verdict) -> None:
    rule = {"cycle_min": 0.25, "accepted_share": 0.1, "false_accept_share": 0.05}
    compared = {
        "median_interval": saved,
        "accepted_share_interval": share,
        "false_accept_interval": harm,
    }
    assert study[3].decide(compared, rule)["verdict"] == verdict
