"""Calibration uncertainty calculations independent of MCP, storage, and worker transport."""

from __future__ import annotations

import math
from typing import Literal

CalibrationWeighting = Literal["none", "1/x", "1/x2"]


def inverse_regression_concentration_se(
    estimated_conc: float | None,
    *,
    slope: float,
    residual_se: float | None,
    residual_df: int | None,
    vcov_intercept: float | None,
    vcov_slope: float | None,
    vcov_intercept_slope: float | None,
    weighting: CalibrationWeighting = "none",
    dilution_factor: float = 1.0,
) -> float | None:
    """Delta-method inverse-regression standard error for a calibrated concentration.

    For weighted linear calibration ``y = b0 + b1 * x`` with response weights
    ``w(x)`` (``1``, ``1/x``, or ``1/x^2``), the response variance of a single
    future injection at predicted concentration ``x_hat`` is:

    ``Var(y_new - y_hat(x_hat)) = sigma^2 / w(x_hat) + Var(b0) + 2 x_hat Cov(b0, b1) + x_hat^2 Var(b1)``

    Dividing its square root by ``slope`` and multiplying by ``dilution_factor``
    gives the reported concentration standard error. Returns ``None`` when any
    required fit parameter is unavailable, non-finite, or outside the positive
    domain required by weighted regression.
    """
    if estimated_conc is None or not math.isfinite(estimated_conc):
        return None
    if not math.isfinite(slope) or slope <= 0.0:
        return None
    if residual_se is None or not math.isfinite(residual_se) or residual_se < 0.0:
        return None
    if residual_df is None or residual_df <= 0:
        return None
    if (
        vcov_intercept is None
        or vcov_slope is None
        or vcov_intercept_slope is None
        or not all(math.isfinite(v) for v in (vcov_intercept, vcov_slope, vcov_intercept_slope))
    ):
        return None

    if weighting == "none":
        w_hat = 1.0
    elif weighting == "1/x":
        if estimated_conc <= 0.0:
            return None
        w_hat = 1.0 / estimated_conc
    elif weighting == "1/x2":
        if estimated_conc <= 0.0:
            return None
        w_hat = 1.0 / (estimated_conc * estimated_conc)
    else:
        raise ValueError(f"Unsupported calibration weighting: {weighting!r}")

    var_mean = (
        vcov_intercept
        + 2.0 * estimated_conc * vcov_intercept_slope
        + (estimated_conc * estimated_conc) * vcov_slope
    )
    var_resp = (residual_se * residual_se) / w_hat + max(var_mean, 0.0)
    se_inj = math.sqrt(max(var_resp, 0.0)) / slope
    scale = dilution_factor if math.isfinite(dilution_factor) and dilution_factor > 0.0 else 1.0
    return se_inj * scale
