"""Method structures, and feasible maps between them and the unit box.

A structure is a segment count, a hold flag per segment and a direction rule.
``decode`` returns a program that already satisfies the composition range, the
runtime range, the shortest segment and the slope limit. Every fixed family is
a special case of the flexible one, so a flexible search that ends worse than
a fixed family has failed as a search.
"""

from __future__ import annotations

from dataclasses import dataclass

import jax.numpy as jnp
import numpy as np
from kernel import K_MAX

DIMENSION = 2 * K_MAX + 1  # runtime, K-1 splits, first fraction, K later fractions


@dataclass(frozen=True)
class Space:
    fraction: tuple[float, float]
    runtime_min: tuple[float, float]
    min_segment_min: float
    max_slope_per_min: float


@dataclass(frozen=True)
class Structure:
    segments: int
    holds: tuple[bool, ...]
    monotone: bool = True

    def __post_init__(self):
        if len(self.holds) != self.segments or not 1 <= self.segments <= K_MAX:
            raise ValueError("one hold flag per segment, at most six segments")

    @property
    def free(self) -> np.ndarray:
        """Coordinates of the padded unit box that this structure uses."""
        splits = [1 + i for i in range(self.segments - 1)]
        ramps = [K_MAX + 1 + i for i, hold in enumerate(self.holds) if not hold]
        return np.array([0, *splits, K_MAX, *ramps])

    @property
    def parameters(self) -> int:
        return len(self.free)

    def arrays(self):
        holds = np.ones(K_MAX, bool)
        holds[: self.segments] = self.holds
        return self.segments, holds, self.monotone


def _family(pattern: str, monotone: bool = True) -> Structure:
    return Structure(len(pattern), tuple(c == "h" for c in pattern), monotone)


FAMILIES = {
    "isocratic": _family("h"),
    "ramp": _family("r"),
    "hold-ramp": _family("hr"),
    "ramp-hold": _family("rh"),
    "hold-ramp-hold": _family("hrh"),
    "two-ramp": _family("rr"),
    "three-ramp": _family("rrr"),  # the archive's method shape
    "flexible": _family("rrrrrr"),
    "flexible-any-direction": _family("rrrrrr", monotone=False),
    # Added after the first study. Keep it last: FIXED depends on the order.
    "ramp-hold-ramp-hold": _family("rhrh"),
}
FIXED = tuple(FAMILIES)[:7]
GROUPS = {"fixed": FIXED, "fixed-plus-rhrh": (*FIXED, "ramp-hold-ramp-hold")}


def decode(u, structure_arrays, space: Space):
    """Map the padded unit box to (durations[K_MAX], fractions[K_MAX + 1])."""
    k, holds, monotone = structure_arrays
    lo, hi = space.fraction
    runtime = space.runtime_min[0] + u[0] * (space.runtime_min[1] - space.runtime_min[0])
    left = runtime - space.min_segment_min * k
    phi = [lo + u[K_MAX] * (hi - lo)]
    durations = []
    for i in range(K_MAX):
        active = i < k
        share = jnp.where(i >= k - 1, 1.0, u[min(1 + i, K_MAX - 1)])
        d = jnp.where(active, space.min_segment_min + left * share, 0.0)
        left = jnp.where(active, left * (1.0 - share), left)
        reach = space.max_slope_per_min * d
        top = jnp.minimum(hi, phi[-1] + reach)
        bottom = jnp.where(monotone, phi[-1], jnp.maximum(lo, phi[-1] - reach))
        moved = bottom + u[K_MAX + 1 + i] * (top - bottom)
        phi.append(jnp.where(active & ~holds[i], moved, phi[-1]))
        durations.append(d)
    return jnp.stack(durations), jnp.stack(phi)


def encode(durations, phi, structure: Structure, space: Space) -> np.ndarray:
    """Closest padded coordinates for a program with this many segments."""
    k = structure.segments
    lo, hi = space.fraction
    d = np.maximum(np.asarray(durations, float)[:k], space.min_segment_min)
    u = np.full(DIMENSION, 0.5)
    runtime = np.clip(d.sum(), *space.runtime_min)
    u[0] = (runtime - space.runtime_min[0]) / np.diff(space.runtime_min)[0]
    left = runtime - space.min_segment_min * k
    extra = d - space.min_segment_min
    extra = extra * (left / extra.sum()) if extra.sum() > 0 else np.full(k, left / k)
    for i in range(k - 1):
        u[1 + i] = extra[i] / left if left > 1e-12 else 0.5
        left -= extra[i]
    d = space.min_segment_min + extra
    now = float(np.clip(phi[0], lo, hi))
    u[K_MAX] = (now - lo) / (hi - lo)
    for i in range(k):
        if structure.holds[i]:
            continue
        reach = space.max_slope_per_min * d[i]
        top = min(hi, now + reach)
        bottom = now if structure.monotone else max(lo, now - reach)
        target = float(np.clip(phi[i + 1], bottom, top))
        u[K_MAX + 1 + i] = (target - bottom) / (top - bottom) if top > bottom else 0.5
        now = target
    return np.clip(u, 0.0, 1.0)


def sample(structure: Structure, space: Space, rng: np.random.Generator) -> np.ndarray:
    """Uniform runtime and segment split; uniform (sorted if monotone) fractions."""
    k = structure.segments
    runtime = rng.uniform(*space.runtime_min)
    d = space.min_segment_min + (runtime - space.min_segment_min * k) * rng.dirichlet(np.ones(k))
    phi = rng.uniform(*space.fraction, k + 1)
    if structure.monotone:
        phi = np.sort(phi)
    return encode(d, phi, structure, space)


def refine(durations, phi, segments: int) -> tuple[np.ndarray, np.ndarray]:
    """Split the longest segments until the same program has more knots."""
    d, p = list(map(float, durations)), list(map(float, phi))
    while len(d) < segments:
        i = int(np.argmax(d))
        p.insert(i + 1, 0.5 * (p[i] + p[i + 1]))
        d[i : i + 1] = [0.5 * d[i]] * 2
    return np.array(d), np.array(p)


def simpler(durations, phi, structure: Structure):
    """Every program with one knot removed or one ramp flattened to a hold."""
    d, p = np.asarray(durations, float), np.asarray(phi, float)
    k = structure.segments
    for i in range(1, k):  # drop interior knot i, joining segments i-1 and i
        holds = list(structure.holds)
        joined = holds[i - 1] and holds[i]
        holds[i - 1 : i + 1] = [joined]
        yield (
            np.concatenate([d[: i - 1], [d[i - 1] + d[i]], d[i + 1 :]]),
            np.delete(p, i),
            Structure(k - 1, tuple(holds), structure.monotone),
        )
    for i in range(k):  # hold segment i at its starting composition
        if structure.holds[i]:
            continue
        holds = list(structure.holds)
        holds[i] = True
        level = p.copy()
        level[i + 1] = level[i]
        yield d.copy(), level, Structure(k, tuple(holds), structure.monotone)
