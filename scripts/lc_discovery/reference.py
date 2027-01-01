"""Independent checks that share no code with the search kernel.

``quad_peak`` integrates the documented equations with SciPy's adaptive
quadrature and a bracketed root. ``column_peak`` does not use those equations.
It moves a band through a column of N mixed stages, each at the composition
that has reached it, and reads the peak at the outlet. It therefore keeps what
the width equation drops: a band of finite width that straddles a knot.
"""

from __future__ import annotations

import math

import numpy as np
from scipy.integrate import quad
from scipy.optimize import brentq


def factor(law, theta):
    a, b, c = map(float, theta)
    if law == "quadratic":
        return lambda p: np.exp(a - b * p + c * p * p)
    if law == "neue-kuss":
        return lambda p: np.exp(a - b * p / (1 + c * p)) * (1 + c * p) ** 2
    return lambda p: np.exp(a) * (1 + c * p) ** -b


def inlet(times, fractions, dwell):
    times, fractions = np.asarray(times, float), np.asarray(fractions, float)
    return lambda s: np.interp(np.asarray(s) - dwell, times, fractions)


def quad_peak(times, fractions, law, theta, plates, t0, dwell):
    k, phi = factor(law, theta), inlet(times, fractions, dwell)
    knots = np.asarray(times, float) + dwell

    def integral(f, end):
        edges = [0.0, *knots[(knots > 0) & (knots < end)], end]
        return math.fsum(
            quad(f, a, b, epsabs=1e-13, epsrel=1e-12, limit=200)[0]
            for a, b in zip(edges, edges[1:])
            if b > a
        )

    end = float(times[-1]) - t0
    travelled = lambda z: integral(lambda s: 1.0 / k(phi(s)), z) - t0  # noqa: E731
    if travelled(end) < 0:
        return math.nan, math.nan
    z = brentq(travelled, 1e-12, end, xtol=1e-13)
    area = integral(lambda s: (1 + k(phi(s))) ** 2 / k(phi(s)) ** 3, z)
    return z + t0, float(k(phi(z))) * math.sqrt(8 * math.log(2) * t0 * area / plates)


def column_peak(times, fractions, law, theta, plates, t0, dwell, courant=0.6):
    """Apex, half-height width and signal of a band crossing N mixed stages."""
    k, phi = factor(law, theta), inlet(times, fractions, dwell)
    n = max(int(round(plates)), 50)
    delay = np.arange(n) * t0 / n
    mass = np.zeros(n)
    mass[0] = 1.0
    lo, hi, t = 0, 1, 0.0
    limit = float(times[-1]) + 5.0
    out_t, out_c = [], []
    rate = n / t0
    peak = 0.0
    while t < limit:
        span = slice(lo, hi)
        leave = rate / (1.0 + k(phi(t - delay[span])))
        dt = courant / leave.max()

        def flow(m, at):
            gone = m * rate / (1.0 + k(phi(at - delay[span])))
            change = -gone
            change[1:] += gone[:-1]
            return change

        # Room for the front: this many stages can fill in one step.
        hi = min(n, hi + 4)
        span = slice(lo, hi)
        m = mass[span]
        s1 = flow(m, t)
        s2 = flow(m + 0.5 * dt * s1, t + 0.5 * dt)
        s3 = flow(m + 0.5 * dt * s2, t + 0.5 * dt)
        s4 = flow(m + dt * s3, t + dt)
        mass[span] = m + dt * (s1 + 2 * s2 + 2 * s3 + s4) / 6
        t += dt
        window = mass[lo:hi]
        keep = np.flatnonzero(np.abs(window) > 1e-13)
        lo, hi = lo + int(keep[0]), lo + int(keep[-1]) + 1
        if hi == n:
            signal = mass[-1] / (1.0 + float(k(phi(t - delay[-1]))))
            out_t.append(t)
            out_c.append(signal)
            peak = max(peak, signal)
            if signal < 1e-6 * peak:
                break
    if len(out_t) < 5 or np.argmax(out_c) in (0, len(out_c) - 1):
        return math.nan, math.nan, None
    x, y = np.array(out_t), np.array(out_c)
    i = int(np.argmax(y))
    a, b, c = np.polyfit(x[i - 1 : i + 2] - x[i], y[i - 1 : i + 2], 2)
    apex, height = x[i] - b / (2 * a), c - b * b / (4 * a)
    left = np.interp(height / 2, y[: i + 1], x[: i + 1])
    right = np.interp(-height / 2, -y[i:], x[i:])
    return apex, right - left, (x, y)
