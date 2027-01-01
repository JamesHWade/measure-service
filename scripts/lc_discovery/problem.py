"""What a program must do, how it is scored, and what each evaluation costs.

A program is *feasible* when every development parameter set gives resolution
of at least ``min_resolution`` for every pair of required analytes and against
the assumed fixed neighbor, every band leaves inside the acquisition window,
and the nominal fit is used only inside its support. The search score adds a
penalty to gradient time. The first parameter set is always the nominal
fit. One cost unit is one program under one parameter set.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import NamedTuple

import families
import jax
import jax.numpy as jnp
import kernel
import numpy as np
from families import FAMILIES, Space, Structure
from kernel import K_MAX, RS_FACTOR, Params

SUPPORT_MARGIN = 0.001  # keeps a program inside support after rounding to 0.1%


@dataclass(frozen=True)
class Rules:
    min_resolution: float
    search_resolution: float  # slightly stricter target inside the search
    tail_widths: float  # FWHMs after the apex that must fit in the window
    neighbor_min: float
    neighbor_fwhm: float
    overhead_min: float  # flush, equilibration and idle time added to a gradient
    penalty: float
    dwell_sd_min: float
    gradient_charge: float


class Support(NamedTuple):
    """Nominal-fit limits per analyte: mean and highest composition."""

    mean_low: jnp.ndarray
    mean_high: jnp.ndarray
    turning: jnp.ndarray


def ensemble(clocks: list, law: str, size: int, seed: int, dwell_sd: float, nominal: bool):
    """Draw plausible parameter sets around the refits at each assumed clock.

    Each set picks one clock, then adds retention discrepancy, width scatter
    and dwell jitter. Quadratic coefficients also move with their covariance.
    Nonlinear laws use point estimates, because a linear covariance step can
    leave their domain. The discrepancy term dominates in either case.
    """
    rng = np.random.default_rng(seed)
    rows = []
    for draw in range(size):
        fixed = nominal and draw == 0
        clock = clocks[0 if fixed else rng.integers(len(clocks))]
        fits = clock["fits"]
        n = len(fits)
        theta = np.array([f["theta"] for f in fits], float)
        plates = np.array([f["plates"] for f in fits], float)
        offset, dwell = np.zeros(n), float(clock["dwell"])
        if not fixed:
            if law == "quadratic":
                for i, f in enumerate(fits):
                    root = np.linalg.cholesky(np.array(f["covariance"]) + 1e-14 * np.eye(3))
                    theta[i] += root @ rng.normal(size=3)
            offset = rng.normal(size=n) * [f["sigma_min"] for f in fits]
            plates = plates * np.exp(-2 * rng.normal(size=n) * [f["log_width_sigma"] for f in fits])
            dwell += rng.normal(0, dwell_sd)
        rows.append(Params(theta, plates, offset, float(clock["hold_up"]), dwell, 0.0))
    return Params(*(jnp.asarray(np.stack(x)) for x in zip(*rows, strict=True)))


def support_of(fits: list, constrained: bool = True) -> Support:
    n = len(fits)
    if not constrained:
        return Support(jnp.full(n, -1.0), jnp.full(n, 2.0), jnp.full(n, 2.0))
    theta = np.array([f["theta"] for f in fits], float)
    low, high = np.array([f["support"] for f in fits], float).T
    curve = theta[:, 2]
    turning = np.where(curve > 0, theta[:, 1] / (2 * np.maximum(curve, 1e-12)), 2.0)
    return Support(jnp.asarray(low), jnp.asarray(high), jnp.asarray(turning))


def _coarse_panel(d, phi, params: Params, law, step=0.1):
    """Planted defect: whole-step integration, as a positive control only."""
    s = jnp.arange(0, 26, step)
    knots = jnp.concatenate([jnp.zeros(1), jnp.cumsum(d)]) + params.dwell
    level = jnp.interp(s, knots, phi)

    def one(theta, plates):
        k = jnp.exp(kernel.ln_k(level, theta, law))
        index = jnp.argmax(jnp.cumsum(step / k) >= params.t0)
        area = jnp.where(jnp.arange(s.size) <= index, step * (1 + k) ** 2 / k**3, 0).sum()
        width = k[index] * jnp.sqrt(8 * jnp.log(2.0) * params.t0 * area / plates)
        inside = jnp.where(jnp.arange(s.size) <= index, level, 0.0)
        mean = jnp.where(jnp.arange(s.size) <= index, level * step / k, 0.0).sum() / params.t0
        return s[index] + params.t0, width, mean, inside.max()

    time, width, mean, top = jax.vmap(one)(params.theta, params.plates)
    return time + params.offset, width, mean, top


def excess(x):
    """Linear plus squared excess. The linear part makes the penalty exact, so
    the search does not settle just outside a limit."""
    v = jax.nn.relu(x)
    return v + v * v


def _judge(d, phi, params: Params, support: Support, rules, law, coarse):
    """Penalty terms and the plain measurements of one program."""
    simulate = _coarse_panel if coarse else kernel.panel
    time, fwhm, mean, top = jax.vmap(lambda p: simulate(d, phi, p, law))(params)
    minimum, target, tail, at, wide = rules
    pairs = jax.vmap(kernel.pair_resolution)(time, fwhm)
    against = RS_FACTOR * jnp.abs(time - at) / (fwhm + wide)
    rs = jnp.concatenate([pairs, against], axis=1)
    end = d.sum()
    late = (time + tail * fwhm - end) / end
    outside = jnp.stack(
        [support.mean_low - mean[0], mean[0] - support.mean_high, top[0] - support.turning]
    )
    violation = (
        excess(1 - rs / target).sum(1).mean()
        + excess(late + 0.002).sum(1).mean()
        + excess(outside + 0.002).sum()
    )
    passes = (rs.min(1) >= minimum) & (late.max(1) <= 0)
    return violation, passes, outside.max(), rs.min(1), end


def check(d, phi, params, support, rules: Rules, law="quadratic"):
    """Pass or fail of one decoded program under each parameter set."""
    call = _CHECK[law]
    violation, passes, outside, rs, end = call(d, phi, params, support, numbers(rules))
    return {
        "violation": float(violation),
        "passes": np.asarray(passes),
        "supported": bool(outside <= 0),
        "resolution": np.asarray(rs),
        "gradient_min": float(end),
    }


_CHECK = {
    law: jax.jit(lambda d, p, e, s, r, law=law: _judge(d, p, e, s, r, law, False))
    for law in ("quadratic", "neue-kuss", "jandera")
}


def numbers(rules: Rules):
    return (
        rules.min_resolution,
        rules.search_resolution,
        rules.tail_widths,
        rules.neighbor_min,
        rules.neighbor_fwhm,
    )


def _score(u, shape, space, params, support, rules, penalty, coarse):
    d, phi = families.decode(u, shape, space)
    violation, passes, outside, _, end = _judge(d, phi, params, support, rules, "quadratic", coarse)
    return end + penalty * violation, (passes.all() & (outside <= -SUPPORT_MARGIN), end)


_VALUE, _GRAD = {}, {}


def _programs(space: Space, coarse: bool):
    key = (space, coarse)
    if key not in _VALUE:

        def score(u, shape, params, support, rules, penalty):
            return _score(u, shape, space, params, support, rules, penalty, coarse)

        batch = jax.vmap(score, in_axes=(0, None, None, None, None, None))
        _VALUE[key] = jax.jit(batch)
        _GRAD[key] = jax.jit(jax.value_and_grad(score, has_aux=True))
    return _VALUE[key], _GRAD[key]


class Spent(Exception):
    """The declared budget is used up."""


@dataclass
class Best:
    minutes: float = np.inf  # gradient time of the best feasible program
    u: np.ndarray | None = None
    structure: Structure | None = None
    family: str = ""
    score: float = np.inf  # best penalized score, feasible or not
    fallback: tuple | None = None


@dataclass
class Problem:
    """One case with a budget. Every simulator call goes through here."""

    space: Space
    rules: Rules
    params: Params
    support: Support
    budget: float
    coarse: bool = False
    used: float = 0.0
    calls: int = 0
    best: Best = field(default_factory=Best)
    trace: list = field(default_factory=list)
    lane: Best = field(default_factory=Best)

    def __post_init__(self):
        self.sets = int(self.params.t0.shape[0])
        self._value, self._grad = _programs(self.space, self.coarse)
        self._numbers = numbers(self.rules)
        self._nominal = jax.tree.map(lambda x: x[:1], self.params)

    def fork(self, budget: float) -> Problem:
        return Problem(self.space, self.rules, self.params, self.support, budget, self.coarse)

    @property
    def left(self) -> float:
        return self.budget - self.used

    def _spend(self, units: float):
        if self.used + units > self.budget + 1e-9:
            raise Spent
        self.used += units

    def _record(self, u, structure, score, feasible, minutes):
        for best in (self.best, self.lane):
            if feasible and minutes < best.minutes - 1e-12:
                best.minutes, best.u, best.structure = float(minutes), np.array(u), structure
                if best is self.best:
                    self.trace.append((self.used, float(minutes)))
            if score < best.score:
                best.score, best.fallback = float(score), (np.array(u), structure)

    def values(self, units_box: np.ndarray, structure: Structure, nominal: bool = False):
        """Scores of many programs. ``nominal`` uses only the first set."""
        units_box = np.atleast_2d(units_box)
        params = self._nominal if nominal else self.params
        cost = 1 if nominal else self.sets
        room = int(self.left // cost)
        if room == 0:
            raise Spent
        cut = units_box[:room]
        out = np.full(len(units_box), 1e6)
        for start in range(0, len(cut), 32):
            part = cut[start : start + 32]
            size = 1 if len(part) == 1 else 32
            full = np.concatenate([part, np.repeat(part[-1:], size - len(part), 0)])
            score, (ok, minutes) = self._value(
                full, structure.arrays(), params, self.support, self._numbers, self.rules.penalty
            )
            score, ok, minutes = (np.asarray(x)[: len(part)] for x in (score, ok, minutes))
            self._spend(cost * len(part))
            self.calls += len(part)
            out[start : start + len(part)] = score
            if not nominal or self.sets == 1:
                for row in zip(part, score, ok, minutes, strict=True):
                    self._record(row[0], structure, *row[1:])
        if len(cut) < len(units_box):
            raise Spent
        return out

    def gradient(self, u: np.ndarray, structure: Structure):
        self._spend(self.rules.gradient_charge * self.sets)
        self.calls += 1
        (score, (ok, minutes)), slope = self._grad(
            u, structure.arrays(), self.params, self.support, self._numbers, self.rules.penalty
        )
        self._record(u, structure, float(score), bool(ok), float(minutes))
        return float(score), np.asarray(slope)

    def decode(self, u, structure):
        d, phi = families.decode(jnp.asarray(u), structure.arrays(), self.space)
        k = structure.segments
        return np.asarray(d)[:k], np.asarray(phi)[: k + 1]


def pad(d, phi):
    fill = K_MAX - len(d)
    return np.pad(np.asarray(d, float), (0, fill)), np.pad(
        np.asarray(phi, float), (0, fill), mode="edge"
    )


__all__ = ["FAMILIES", "Problem", "Rules", "Spent", "check", "ensemble", "pad", "support_of"]
