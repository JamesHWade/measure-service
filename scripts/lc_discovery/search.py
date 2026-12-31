"""Search strategies that share one budget rule, one start distribution and
one incumbent rule. SciPy does the optimizing. A strategy sees a ``Problem``
and the structures it may use, and stops when the budget is spent.
"""

from __future__ import annotations

import families
import numpy as np
from families import DIMENSION, Space, Structure
from problem import Best, Problem, Spent
from scipy.optimize import Bounds, differential_evolution, minimize

SCREEN = 32  # random programs scored before a local search picks its start


def _starts(problem: Problem, structure, rng, count: int, screen: str):
    """Best ``count`` of ``SCREEN * count`` random programs, or plain random."""
    if screen == "none":
        return [families.sample(structure, problem.space, rng) for _ in range(count)]
    pool = np.array([families.sample(structure, problem.space, rng) for _ in range(SCREEN * count)])
    score = problem.values(pool, structure, nominal=screen == "nominal")
    return list(pool[np.argsort(score, kind="stable")[:count]])


def _local(problem: Problem, structure: Structure, u, iterations: int):
    """Bounded L-BFGS-B on the free coordinates with exact derivatives."""
    free = structure.free

    def call(x):
        full = u.copy()
        full[free] = x
        score, slope = problem.gradient(full, structure)
        return score, slope[free]

    found = minimize(
        call,
        u[free],
        jac=True,
        method="L-BFGS-B",
        bounds=Bounds(0, 1),
        options={"maxiter": iterations, "maxfun": 2 * iterations, "ftol": 1e-10, "gtol": 1e-6},
    )
    end = u.copy()
    end[free] = np.clip(found.x, 0, 1)
    return end, float(found.fun)


def random_search(problem, structure, rng):
    while True:
        problem.values(
            np.array([families.sample(structure, problem.space, rng) for _ in range(32)]), structure
        )


def evolution(problem, structure, rng, start=None):
    """``start`` replaces one random member of the first population only."""
    free = structure.free

    def call(x):
        full = np.full((x.shape[1], DIMENSION), 0.5)
        full[:, free] = x.T
        return problem.values(full, structure)

    while True:
        pool = np.array(
            [families.sample(structure, problem.space, rng)[free] for _ in range(8 * len(free))]
        )
        if start is not None:
            pool[-1], start = start[free], None
        differential_evolution(
            call,
            Bounds(np.zeros(len(free)), np.ones(len(free))),
            init=pool,
            maxiter=100_000,
            tol=1e-4,
            mutation=(0.4, 0.9),
            recombination=0.8,
            polish=False,
            updating="deferred",
            vectorized=True,
            rng=rng,
        )


def simplex(problem, structure, rng):
    free = structure.free
    while True:
        (u,) = _starts(problem, structure, rng, 1, "robust")

        def call(x, u=u):
            full = u.copy()
            full[free] = np.clip(x, 0, 1)
            return float(problem.values(full, structure)[0])

        minimize(
            call,
            u[free],
            method="Nelder-Mead",
            bounds=Bounds(0, 1),
            options={"maxfev": 200 * len(free), "adaptive": True, "xatol": 1e-4, "fatol": 1e-3},
        )


def gradient(problem, structure, rng, screen="robust", iterations=60):
    while True:
        (u,) = _starts(problem, structure, rng, 1, screen)
        _local(problem, structure, u, iterations)


def halving(problem, structure, rng, lanes=16, rung=8):
    """Many short descents, then keep the better half and double the length."""
    while True:
        live = _starts(problem, structure, rng, lanes, "nominal")
        steps = rung
        while live:
            ended = [_local(problem, structure, u, steps) for u in live]
            ended.sort(key=lambda x: x[1])
            live = [u for u, _ in ended[: len(ended) // 2]]
            steps *= 2


STRATEGIES = {
    "random": random_search,
    "evolution": evolution,
    "simplex": simplex,
    "gradient": gradient,
    "gradient-unscreened": lambda p, s, r: gradient(p, s, r, screen="none"),
    "gradient-nominal-screen": lambda p, s, r: gradient(p, s, r, screen="nominal"),
    "gradient-halving": halving,
}


def run(problem: Problem, structure: Structure, strategy: str, rng, **options):
    try:
        STRATEGIES[strategy](problem, structure, rng, **options)
    except Spent:
        pass
    return problem.best


def embed(problem: Problem, target: Structure, base: Best) -> np.ndarray:
    """The best smaller program, written as a program of the larger structure.

    A program near the shortest runtime may not split into enough segments of
    the shortest allowed length. It is then moved to the closest one that does.
    """
    u0, small = (base.u, base.structure) if base.u is not None else base.fallback
    d, phi = families.refine(*problem.decode(u0, small), target.segments)
    return families.encode(d, phi, target, problem.space)


def grow(problem: Problem, target: Structure, base: Best, rng, spread=0.03):
    """Start the larger structure at a tuned smaller program, then perturb."""
    seed = embed(problem, target, base)
    free = target.free
    try:
        u = seed
        while True:
            _local(problem, target, u, 60)
            anchor = problem.best.u if problem.best.u is not None else problem.best.fallback[0]
            u = anchor.copy()
            u[free] = np.clip(u[free] + rng.normal(0, spread, len(free)), 0, 1)
    except Spent:
        pass
    return problem.best


def simplify(problem: Problem, best: Best, tolerance_min: float, tries=3, iterations=25):
    """Remove knots or flatten ramps while cycle time stays within tolerance.

    Uses its own reserved budget. The allowance is measured from the program
    that entered, so repeated small losses cannot add up past it.
    """
    if best.u is None:
        return None
    u, structure, minutes = best.u, best.structure, best.minutes
    limit = minutes + tolerance_min
    removed = 0
    try:
        while True:
            options = []
            for d, phi, smaller in families.simpler(*problem.decode(u, structure), structure):
                v = families.encode(d, phi, smaller, problem.space)
                options.append((float(problem.values(v, smaller)[0]), len(options), v, smaller))
            options.sort(key=lambda x: x[:2])
            for _, _, v, smaller in options[:tries]:
                problem.lane = Best()
                problem.values(v, smaller)
                _local(problem, smaller, v, iterations)
                if problem.lane.minutes <= limit:
                    u, structure, minutes = problem.lane.u, smaller, problem.lane.minutes
                    removed += 1
                    break
            else:
                break
    except Spent:
        if problem.lane.minutes <= limit and problem.lane.structure is not structure:
            if problem.lane.structure.parameters < structure.parameters:
                u, structure, minutes = problem.lane.u, problem.lane.structure, problem.lane.minutes
                removed += 1
    return Best(minutes=minutes, u=u, structure=structure, family=best.family), removed


def rounded(problem: Problem, best: Best, minute=0.01, fraction=0.001):
    """The program an operator would enter, on the instrument's grid."""
    d, phi = problem.decode(best.u, best.structure)
    times = np.round(np.concatenate([[0], np.cumsum(d)]) / minute) * minute
    phi = np.round(phi / fraction) * fraction
    return np.round(times, 6), np.round(phi, 6)


__all__ = ["STRATEGIES", "Space", "embed", "grow", "rounded", "run", "simplify"]
