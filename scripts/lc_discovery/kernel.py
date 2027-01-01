"""Differentiable gradient-elution kernel for the offline LC method study.

Study code. It exists so that a search can take exact derivatives cheaply.
Results that leave the study are recalculated by the ``measure`` R package,
by ``measure_methods.retention`` and by the finite-band model in
``reference.py``. Times are minutes, compositions are strong-solvent fractions.

For one analyte the crossing solves ``integral(0, z, ds / k(phi(s))) = t0`` on
the delayed inlet clock, ``tR = z + t0`` and

    FWHM = k(z) * sqrt(8 ln 2 * t0 * integral(0, z, (1 + k)^2 / k^3 ds) / N)

which are the equations ``measure`` documents for its fitted models.
"""

from __future__ import annotations

from typing import NamedTuple

import jax
import jax.numpy as jnp
import numpy as np

jax.config.update("jax_enable_x64", True)
jax.config.update("jax_cpu_enable_async_dispatch", False)

K_MAX = 6  # every program is padded to six segments, so one compilation serves all
SUBCELLS = 4
RS_FACTOR = float(np.sqrt(2.0 * np.log(2.0)))
_X, _W = np.polynomial.legendre.leggauss(8)
NODE = jnp.asarray((_X + 1.0) / 2.0)
WEIGHT = jnp.asarray(_W / 2.0)


class Params(NamedTuple):
    """One parameter set for a panel. Leading axes are analytes, 3 coefficients."""

    theta: jnp.ndarray  # [A, 3]
    plates: jnp.ndarray  # [A]
    offset: jnp.ndarray  # [A] additive retention discrepancy, min
    t0: jnp.ndarray
    dwell: jnp.ndarray
    floor: jnp.ndarray  # extra-column FWHM, min; zero in every search model


def ln_k(phi, theta, law: str):
    a, b, c = theta[0], theta[1], theta[2]
    if law == "quadratic":  # measure's sign convention
        return a - b * phi + c * phi**2
    if law == "neue-kuss":
        d = 1.0 + c * phi
        return a + 2.0 * jnp.log(d) - b * phi / d
    if law == "jandera":  # k = k0 * (1 + c * phi) ** -b, monotone everywhere
        return a - b * jnp.log1p(c * phi)
    raise ValueError(law)


def _peak(duration, phi, theta, plates, t0, dwell, law):
    """Crossing, width and support statistics of one peak."""
    start = jnp.concatenate([phi[:1], phi[:-1]])
    seg = jnp.concatenate([jnp.asarray([dwell]), duration])
    frac = jnp.arange(SUBCELLS) / SUBCELLS
    left = (start[:, None] + (phi - start)[:, None] * frac).ravel()
    step = jnp.repeat((phi - start) / SUBCELLS, SUBCELLS)
    dur = jnp.repeat(seg / SUBCELLS, SUBCELLS)

    def moments(lo, slope, length):
        x = lo[..., None] + slope[..., None] * NODE
        e = jnp.exp(-ln_k(x, theta, law))
        w = length[..., None] * WEIGHT * e
        return w.sum(-1), (w * x).sum(-1), (w * (1.0 + e) ** 2).sum(-1)

    i1, i1phi, i3 = moments(left, step, dur)
    cum = jnp.cumsum(i1)
    reached = cum[-1] >= t0
    index = jnp.where(reached, jnp.argmax(cum >= t0), 0)
    before = jnp.where(index > 0, cum[index - 1], 0.0)
    lo, slope, length = left[index], step[index], dur[index]

    def partial(x):
        return moments(lo, slope * x, length * x)

    rest = t0 - before
    fixed = jax.lax.stop_gradient((lo, slope, length, rest, theta))

    def amount(x):
        lo_, slope_, length_, _, theta_ = fixed
        e = jnp.exp(-ln_k(lo_ + slope_ * x * NODE, theta_, law))
        return length_ * x * (WEIGHT * e).sum()

    def rate(x):
        lo_, slope_, length_, _, theta_ = fixed
        return length_ * jnp.exp(-ln_k(lo_ + slope_ * x, theta_, law))

    def halve(state, _):
        a, b = state
        m = 0.5 * (a + b)
        high = amount(m) >= fixed[3]
        return (jnp.where(high, a, m), jnp.where(high, m, b)), None

    (a, b), _ = jax.lax.scan(halve, (0.0, 1.0), None, length=12)
    x = 0.5 * (a + b)
    for _ in range(4):
        x = jnp.clip(x - (amount(x) - fixed[3]) / jnp.maximum(rate(x), 1e-300), a, b)
    x = jax.lax.stop_gradient(x)
    # One differentiable Newton step at the root carries the implicit derivative.
    p1, p1phi, p3 = partial(x)
    x = x - (p1 - rest) / jnp.maximum(jax.lax.stop_gradient(rate(x)), 1e-300)
    p1, p1phi, p3 = partial(x)

    ends = jnp.cumsum(dur)
    z_in = ends[index] - length + length * x
    before3 = jnp.where(index > 0, jnp.cumsum(i3)[index - 1], 0.0)
    before_phi = jnp.where(index > 0, jnp.cumsum(i1phi)[index - 1], 0.0)

    # After the program the last composition persists. The peak then leaves
    # after the acquisition window, which the coverage constraint penalizes.
    e_last = jnp.exp(-ln_k(phi[-1], theta, law))
    extra = (t0 - cum[-1]) / e_last
    z = jnp.where(reached, z_in, ends[-1] + extra)
    area = jnp.where(reached, before3 + p3, i3.sum() + extra * e_last * (1.0 + e_last) ** 2)
    phi_exit = jnp.where(reached, lo + slope * x, phi[-1])
    k_exit = jnp.exp(ln_k(phi_exit, theta, law))
    fwhm = k_exit * jnp.sqrt(8.0 * jnp.log(2.0) * t0 * area / plates)
    mean_phi = jnp.where(reached, before_phi + p1phi, i1phi.sum() + extra * e_last * phi[-1]) / t0
    seen = jnp.where(jnp.arange(left.size) < jnp.where(reached, index, left.size), left + step, 0.0)
    phi_max = jnp.maximum(jnp.maximum(seen.max(), phi[0]), phi_exit)
    return z + t0, fwhm, mean_phi, phi_max


def panel(duration, phi, params: Params, law: str = "quadratic"):
    """Retention time, FWHM, mean and maximum fraction for each analyte."""
    time, fwhm, mean_phi, phi_max = jax.vmap(
        lambda th, n: _peak(duration, phi, th, n, params.t0, params.dwell, law)
    )(params.theta, params.plates)
    return time + params.offset, jnp.hypot(fwhm, params.floor), mean_phi, phi_max


def pair_resolution(time, fwhm):
    """Gaussian resolution of every unordered pair, as in measure (FWHM widths)."""
    i, j = np.triu_indices(time.shape[0], 1)
    return RS_FACTOR * jnp.abs(time[i] - time[j]) / (fwhm[i] + fwhm[j])


batch_panel = jax.jit(
    jax.vmap(panel, in_axes=(None, None, 0, None)), static_argnames="law"
)  # one program, many parameter sets
grid_panel = jax.jit(
    jax.vmap(panel, in_axes=(0, 0, None, None)), static_argnames="law"
)  # many programs, one parameter set
