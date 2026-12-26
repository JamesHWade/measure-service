"""Reproduce the four synthetic coating decisions offline with Python's standard library.

Run python examples/coating_decision.py. The script scores a fixed posterior
and prints alternatives. It never authorizes or submits an experiment.
"""

import json
import math
from pathlib import Path

FIXTURE = Path(__file__).with_suffix(".json")
TOLERANCE = 1e-9


def _decision_gain(gap, scale, df):
    """Integrate the improvement over acting now for this Student-t example."""
    if scale == 0:
        return 0.0
    # Integrate max(scale * t - gap, 0) against the t density. Substituting
    # t = sqrt(df) * tan(angle) gives a finite interval for Simpson's rule.
    width = scale * math.sqrt(df)
    start = math.atan2(gap, width)
    intervals = 4096
    step = (math.pi / 2 - start) / intervals
    norm = math.gamma((df + 1) / 2) / (math.sqrt(math.pi) * math.gamma(df / 2))

    def integrand(angle):
        cosine = math.cos(angle)
        return (width * math.sin(angle) - gap * cosine) * cosine ** (df - 2)

    # Both endpoints are zero for the fixture's 46 degrees of freedom.
    area = math.fsum((4 if i % 2 else 2) * integrand(start + i * step) for i in range(1, intervals))
    return norm * step * area / 3


def _dot(a, b):
    return math.fsum(u * v for u, v in zip(a, b, strict=True))


def _benefit(model, option, case):
    """Score one setting with independent preparations at that setting."""
    x = [1, (option["temperature_C"] - 150) / 10, (option["duration_min"] - 60) / 10]
    vx = [_dot(row, x) for row in model["V"]]
    contrast = model["contrast"]
    # Rank-one update for the drop in contrast variance per unit of noise variance.
    drop = _dot(contrast, vx) ** 2 / (1 / option["repeats"] + _dot(x, vx))
    rate, shape = model["rate"], model["shape"]
    if case["purpose"] == "estimate":
        return drop * rate / (shape - 1)
    gap = abs(_dot(contrast, model["mean"]) - case["penalty_MPa"])
    return _decision_gain(gap, math.sqrt(drop * rate / shape), 2 * shape)


def score(fixture, case):
    """Apply the preparation limit first and subtract each alternative's cost once."""
    if fixture["version"] != "coating-decision/v1":
        raise ValueError("Unsupported coating fixture version")
    units = {"estimate": "MPa^2", "decide": "MPa equivalent"}
    if (
        fixture["outcome_unit"] != "MPa"
        or case["purpose"] not in units
        or units[case["purpose"]] != case["unit"]
    ):
        raise ValueError("Incompatible purpose or units")
    cost = case["total_cost"]
    if not math.isfinite(cost) or cost < 0:
        raise ValueError("Expected a finite nonnegative total cost")
    gross = {
        key: _benefit(fixture["posterior"], opt, case)
        for key, opt in fixture["options"].items()
        if opt["repeats"] <= fixture["preparations_available"]
    }
    net = {key: value - cost for key, value in gross.items()}
    best = max(net.values(), default=0)
    choices = [key for key, value in net.items() if value > TOLERANCE and best - value <= TOLERANCE]
    status = "recommend" if choices else "no_positive_net_benefit" if net else "no_feasible_option"
    return dict(
        id=case["id"], unit=case["unit"], gross=gross, net=net, status=status, recommended=choices
    )


def replay():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    results = []
    for case in fixture["cases"]:
        result = score(fixture, case)
        if result["gross"].keys() != case["gross"].keys() or any(
            not math.isclose(value, case["gross"][key], rel_tol=0, abs_tol=TOLERANCE)
            for key, value in result["gross"].items()
        ):
            raise ValueError(f"Gross benefit mismatch in {case['id']}")
        if set(result["recommended"]) != set(case["recommended"]):
            raise ValueError(f"Recommendation mismatch in {case['id']}")
        results.append(result)
    return results


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2, allow_nan=False))
