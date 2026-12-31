"""Integrity checks for the follow-up study of one ramp-hold-ramp-hold family."""

from __future__ import annotations

import json
import sys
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
