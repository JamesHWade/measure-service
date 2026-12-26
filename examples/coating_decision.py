"""Reproduce the four synthetic coating decisions offline with the installed numerical package.

Run python examples/coating_decision.py. The script scores a fixed posterior
and prints alternatives. It never authorizes or submits an experiment.
"""

import json
import math
from pathlib import Path

from measure_methods.coating_reference import coating_benefit

FIXTURE = Path(__file__).with_suffix(".json")
TOLERANCE = 1e-9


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
    model = fixture["posterior"]
    penalty = case["penalty_MPa"] if case["purpose"] == "decide" else None
    if case["purpose"] == "decide" and penalty is None:
        raise ValueError("A decision requires a penalty in MPa")
    gross = {
        key: coating_benefit(
            mean=model["mean"],
            v=model["V"],
            shape=model["shape"],
            rate=model["rate"],
            contrast=model["contrast"],
            temperature_c=opt["temperature_C"],
            duration_min=opt["duration_min"],
            repeats=opt["repeats"],
            penalty_mpa=penalty,
        )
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
