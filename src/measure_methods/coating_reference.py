"""Independent numerical reference for the four synthetic coating decisions.

The supported model has a diagonal coefficient scale matrix, 46 Student-t
degrees of freedom and the coded columns of the public coating example.
This reference scores one setting at a time and has no campaign state.
"""

import math
from collections.abc import Sequence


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


def coating_benefit(
    *,
    mean: Sequence[float],
    v: Sequence[Sequence[float]],
    shape: float,
    rate: float,
    contrast: Sequence[float],
    temperature_c: float,
    duration_min: float,
    repeats: int,
    penalty_mpa: float | None = None,
) -> float:
    """Return gross variance reduction (MPa²) or decision value (MPa equivalent).

    With no penalty supplied, use squared error for the contrast. A supplied
    penalty, including zero, selects linear two-action decision loss. The
    posterior variance has inverse-gamma parameters shape and rate. Given this
    variance, the coefficient covariance equals the variance times v.
    """
    if type(repeats) is not int or not 1 <= repeats <= 6:
        raise ValueError("Expected one to six independent preparations")
    if len(mean) != 3 or len(contrast) != 3 or len(v) != 3 or any(len(row) != 3 for row in v):
        raise ValueError("Expected three coefficients for the coating example")
    inputs = [*mean, *contrast, shape, rate, temperature_c, duration_min]
    inputs.extend(value for row in v for value in row)
    if penalty_mpa is not None:
        inputs.append(penalty_mpa)
    if any(type(value) not in (int, float) or not math.isfinite(value) for value in inputs):
        raise ValueError("Expected finite numerical inputs")
    if shape != 23 or rate <= 0:
        raise ValueError("This example requires shape 23 and a positive rate")
    if any(
        value <= 0 if i == j else value != 0
        for i, row in enumerate(v)
        for j, value in enumerate(row)
    ):
        raise ValueError("Expected a positive diagonal scale matrix")
    if temperature_c not in (140, 160) or duration_min != 60:
        raise ValueError("The reference compares 140 and 160 degrees C at 60 minutes")
    x = [1, (temperature_c - 150) / 10, (duration_min - 60) / 10]
    vx = [_dot(row, x) for row in v]
    # Rank-one drop in contrast variance per unit of measurement variance.
    drop = _dot(contrast, vx) ** 2 / (1 / repeats + _dot(x, vx))
    if penalty_mpa is None:
        return drop * rate / (shape - 1)
    gap = abs(_dot(contrast, mean) - penalty_mpa)
    return _decision_gain(gap, math.sqrt(drop * rate / shape), 2 * shape)
