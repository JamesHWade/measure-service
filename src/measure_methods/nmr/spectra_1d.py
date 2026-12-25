"""Bounded 1D NMR ppm-window slicing, Lorentzian deconvolution, and mixture warnings.

Pure-Python + optional SciPy/NumPy numerical routines belonging to
``measure_methods.nmr``. Zero MCP, SQLite, network, or HTTP imports so the
blind-isolation AST audit stays strictly clean.
"""

from __future__ import annotations

import math
from typing import Any


def _round_scale_aware(val: float, decimals: int = 4, sig: int = 6) -> float:
    """Round normally for O(1)+ values while preserving significant digits on small-scale traces."""
    v = float(val)
    if v == 0.0 or not math.isfinite(v):
        return 0.0 if v == 0.0 else v
    if abs(v) >= 10.0 ** (-decimals):
        return round(v, decimals)
    return float(f"{v:.{sig}g}")


def _validate_curve(
    ppm: list[float], intensity: list[float]
) -> tuple[list[float], list[float], bool]:
    if len(ppm) != len(intensity):
        raise ValueError("ppm and intensity arrays must have identical length")
    if len(ppm) < 5:
        raise ValueError("1D NMR spectrum must contain at least 5 points")
    xs = [float(v) for v in ppm]
    ys = [float(v) for v in intensity]
    if not all(math.isfinite(v) for v in xs):
        raise ValueError("ppm axis must contain only finite numbers")
    if not all(math.isfinite(v) for v in ys):
        raise ValueError("intensity array must contain only finite numbers")
    diffs = [xs[i + 1] - xs[i] for i in range(len(xs) - 1)]
    strictly_inc = all(d > 0.0 for d in diffs)
    strictly_dec = all(d < 0.0 for d in diffs)
    if not (strictly_inc or strictly_dec):
        raise ValueError("ppm axis must be strictly monotonic (ascending or descending)")
    return xs, ys, strictly_dec


def _normalize_excluded_intervals(
    excluded_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...],
) -> list[dict[str, Any]]:
    norm: list[dict[str, Any]] = []
    for item in excluded_intervals:
        lo = float(item["lo_ppm"])
        hi = float(item["hi_ppm"])
        if not (math.isfinite(lo) and math.isfinite(hi)):
            raise ValueError("Excluded interval bounds must be finite numbers")
        if lo > hi:
            lo, hi = hi, lo
        norm.append(
            {
                "lo_ppm": lo,
                "hi_ppm": hi,
                "label": str(item.get("label") or "excluded_solvent"),
            }
        )
    return norm


def _in_any_interval(x: float, intervals: list[dict[str, Any]]) -> bool:
    return any(iv["lo_ppm"] <= x <= iv["hi_ppm"] for iv in intervals)


def _robust_noise_sigma(values: list[float]) -> float:
    if len(values) < 4:
        return 0.0
    # Use lower half of absolute first differences for a peak-resistant noise estimate
    diffs = sorted(abs(values[i + 1] - values[i]) for i in range(len(values) - 1))
    mid = diffs[len(diffs) // 2]
    # For iid Gaussian noise sigma, median(|d|) = 0.6745 * sqrt(2) * sigma = 0.9539 * sigma
    return float(mid / 0.9539) if mid > 0.0 else 0.0


def _detect_flat_top_saturation(
    values: list[float],
    saturation_threshold: float | None = None,
) -> tuple[bool, int]:
    n_sat = 0
    if saturation_threshold is not None:
        thr = float(saturation_threshold)
        n_sat = sum(1 for v in values if abs(v) >= thr)
        if n_sat > 0:
            return True, n_sat
    if len(values) < 5:
        return False, 0
    max_v = max(values)
    if max_v <= 0.0:
        return False, 0
    tol = 1e-9 * abs(max_v)
    run = 0
    max_run = 0
    for v in values:
        if abs(v - max_v) <= tol:
            run += 1
            if run > max_run:
                max_run = run
        else:
            run = 0
    return (max_run >= 3), (max_run if max_run >= 3 else 0)


def _endpoint_baseline_integral(xs: list[float], ys: list[float]) -> float:
    if len(xs) < 2:
        return 0.0
    if xs[0] > xs[-1]:
        xs = list(reversed(xs))
        ys = list(reversed(ys))
    span = xs[-1] - xs[0]
    if span <= 0.0:
        return 0.0
    y0, y1 = ys[0], ys[-1]
    corr = [y - (y0 + (y1 - y0) * (x - xs[0]) / span) for x, y in zip(xs, ys)]
    area = 0.0
    for i in range(len(xs) - 1):
        area += 0.5 * (corr[i] + corr[i + 1]) * (xs[i + 1] - xs[i])
    return float(area)


def _find_local_maxima_1d(
    xs: list[float],
    ys: list[float | None],
    *,
    min_height: float,
    min_prominence: float = 0.0,
    min_sep_pts: int = 2,
    min_separation_ppm: float = 0.0,
) -> list[dict[str, Any]]:
    peaks: list[dict[str, Any]] = []
    n = len(xs)
    i = 1
    while i < n - 1:
        y = ys[i]
        if y is None or y < min_height:
            i += 1
            continue
        # Handle flat-top plateaus cleanly without skipping
        j = i
        while j + 1 < n - 1 and ys[j + 1] is not None and ys[j + 1] == y:
            j += 1
        left = ys[i - 1]
        right = ys[j + 1]
        if left is not None and right is not None and y > left and y >= right:
            if min_prominence > 0.0:
                left_min = float(left)
                k = i - 2
                while k >= 0:
                    yk = ys[k]
                    if yk is None or yk >= y:
                        break
                    if yk < left_min:
                        left_min = float(yk)
                    k -= 1
                right_min = float(right)
                k = j + 2
                while k < n:
                    yk = ys[k]
                    if yk is None or yk >= y:
                        break
                    if yk < right_min:
                        right_min = float(yk)
                    k += 1
                prom = float(y) - max(left_min, right_min)
                if prom < min_prominence:
                    i = j + 1
                    continue
            center_idx = (i + j) // 2
            raw_ppm = float(xs[center_idx])
            peaks.append(
                {
                    "index": center_idx,
                    "raw_ppm": raw_ppm,
                    "shift_ppm": round(raw_ppm, 5),
                    "intensity": float(y),
                }
            )
            i = j + 1
            continue
        i += 1

    # Greedy suppression using both point separation and actual ppm separation
    # (critical for strictly monotonic nonuniform ppm axes; strongest wins)
    peaks.sort(key=lambda p: -p["intensity"])
    kept: list[dict[str, Any]] = []
    for pk in peaks:
        if all(
            abs(pk["index"] - other["index"]) >= min_sep_pts
            and abs(pk["raw_ppm"] - other["raw_ppm"]) >= min_separation_ppm
            for other in kept
        ):
            kept.append(pk)
    kept.sort(key=lambda p: -p["raw_ppm"])
    return [
        {
            "index": pk["index"],
            "raw_ppm": pk["raw_ppm"],
            "shift_ppm": pk["shift_ppm"],
            "intensity": pk["intensity"],
        }
        for pk in kept
    ]


def filter_1h_peaks_by_exclusions(
    peaks_1h: list[dict[str, Any]],
    excluded_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
) -> tuple[list[dict[str, Any]], int]:
    """Filter 1H peak observations falling inside declared excluded solvent intervals."""
    excl = _normalize_excluded_intervals(excluded_intervals)
    if not excl:
        return list(peaks_1h), 0
    kept = [pk for pk in peaks_1h if not _in_any_interval(float(pk["shift_ppm"]), excl)]
    return kept, len(peaks_1h) - len(kept)


def filter_13c_peaks_by_exclusions(
    peaks_13c: list[float],
    excluded_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
) -> tuple[list[float], int]:
    """Filter 13C peak observations falling inside declared excluded solvent intervals."""
    excl = _normalize_excluded_intervals(excluded_intervals)
    if not excl:
        return [float(v) for v in peaks_13c], 0
    kept = [float(v) for v in peaks_13c if not _in_any_interval(float(v), excl)]
    return kept, len(peaks_13c) - len(kept)


def _spans_excluded_interval(ppm_a: float, ppm_b: float, excluded: list[dict[str, Any]]) -> bool:
    lo, hi = (ppm_a, ppm_b) if ppm_a <= ppm_b else (ppm_b, ppm_a)
    return any(not (iv["hi_ppm"] < lo or iv["lo_ppm"] > hi) for iv in excluded)


def group_1h_multiplet_lines(
    raw_peaks: list[dict[str, Any]],
    *,
    frequency_mhz: float | None = None,
    excluded_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    cluster_ppm: float | None = None,
    max_span_ppm: float | None = None,
    baseline: float = 0.0,
) -> list[dict[str, Any]]:
    """Collapse resolved 1H spin-spin multiplet sub-lines into multiplet-level peaks."""
    if not raw_peaks:
        return []
    excl = _normalize_excluded_intervals(excluded_intervals)
    if cluster_ppm is None:
        cluster_ppm = (
            max(0.025, min(0.080, 20.0 / float(frequency_mhz)))
            if frequency_mhz is not None and frequency_mhz > 0.0
            else 0.040
        )
    if max_span_ppm is None:
        max_span_ppm = (
            max(0.14, min(0.30, 55.0 / float(frequency_mhz)))
            if frequency_mhz is not None and frequency_mhz > 0.0
            else 0.18
        )

    ordered = sorted(raw_peaks, key=lambda p: -float(p["raw_ppm"]))
    clusters: list[list[dict[str, Any]]] = [[ordered[0]]]
    for pk in ordered[1:]:
        cur_cluster = clusters[-1]
        prev_ppm = float(cur_cluster[-1]["raw_ppm"])
        head_ppm = float(cur_cluster[0]["raw_ppm"])
        cur_ppm = float(pk["raw_ppm"])
        if (
            abs(prev_ppm - cur_ppm) <= cluster_ppm
            and abs(head_ppm - cur_ppm) <= max_span_ppm
            and not _spans_excluded_interval(prev_ppm, cur_ppm, excl)
        ):
            cur_cluster.append(pk)
        else:
            clusters.append([pk])

    grouped: list[dict[str, Any]] = []
    for cl in clusters:
        weights = [max(float(p["intensity"]) - baseline, 1e-12) for p in cl]
        w_sum = sum(weights)
        centroid = sum(float(p["raw_ppm"]) * w for p, w in zip(cl, weights)) / w_sum
        apex_int = max(float(p["intensity"]) for p in cl)
        k = len(cl)
        mult: str | None = None
        j_hz: list[float] = []
        if k >= 2:
            gaps_ppm = [
                abs(float(cl[i]["raw_ppm"]) - float(cl[i + 1]["raw_ppm"])) for i in range(k - 1)
            ]
            gaps_hz = (
                [g * float(frequency_mhz) for g in gaps_ppm]
                if frequency_mhz is not None and frequency_mhz > 0.0
                else []
            )
            min_gap = min(gaps_ppm)
            max_gap = max(gaps_ppm)
            uniform = min_gap > 1e-9 and (max_gap / min_gap) <= 1.35
            ints = [max(float(p["intensity"]) - baseline, 0.0) for p in cl]
            if k == 2:
                mult = "d" if (min(ints) / max(max(ints), 1e-12)) >= 0.40 else "m"
                if gaps_hz:
                    j_hz = [round(gaps_hz[0], 2)]
            elif k == 3:
                if uniform and ints[1] >= ints[0] and ints[1] >= ints[2]:
                    mult = "t"
                    if gaps_hz:
                        j_hz = [round(sum(gaps_hz) / len(gaps_hz), 2)]
                else:
                    mult = "m"
            elif k == 4:
                if uniform and min(ints[1], ints[2]) > max(ints[0], ints[3]):
                    mult = "q"
                    if gaps_hz:
                        j_hz = [round(sum(gaps_hz) / len(gaps_hz), 2)]
                elif (
                    abs(gaps_ppm[0] - gaps_ppm[2]) / max(gaps_ppm[0], gaps_ppm[2], 1e-9) <= 0.35
                    and (min(ints) / max(max(ints), 1e-12)) >= 0.40
                ):
                    mult = "dd"
                    if gaps_hz:
                        j_small = 0.5 * (gaps_hz[0] + gaps_hz[2])
                        j_large = gaps_hz[0] + gaps_hz[1]
                        j_hz = sorted([round(j_large, 2), round(j_small, 2)], reverse=True)
                else:
                    mult = "m"
            else:
                mult = "m"
                if uniform and gaps_hz:
                    j_hz = [round(sum(gaps_hz) / len(gaps_hz), 2)]
            j_hz = [j for j in j_hz if 0.0 < j <= 500.0]

        grouped.append(
            {
                "raw_ppm": centroid,
                "shift_ppm": round(centroid, 4),
                "intensity": apex_int,
                "multiplicity": mult,
                "j_hz": j_hz,
                "line_count": k,
                "sub_peaks_ppm": [round(float(p["raw_ppm"]), 4) for p in cl],
            }
        )
    return grouped


def extract_initial_1d_peaks(
    ppm: list[float],
    intensity: list[float],
    *,
    nucleus: str = "1H",
    excluded_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    frequency_mhz: float | None = None,
    group_multiplets: bool = True,
    prominence_fraction: float = 0.02,
    min_separation_ppm: float | None = None,
    saturation_threshold: float | None = None,
) -> dict[str, Any]:
    """Deterministically extract initial 1D NMR peaks while honoring excluded intervals."""
    xs, ys, _ = _validate_curve(ppm, intensity)
    excl = _normalize_excluded_intervals(excluded_intervals)
    masked_ys: list[float | None] = [
        None if _in_any_interval(x, excl) else y for x, y in zip(xs, ys)
    ]
    valid_ys = [y for y in masked_ys if y is not None]
    if not valid_ys:
        raise ValueError("All spectral points fall inside excluded intervals")

    max_y = max(valid_ys)
    sorted_ys = sorted(valid_ys)
    baseline_y = float(sorted_ys[len(sorted_ys) // 2])
    max_above_baseline = max(0.0, float(max_y) - baseline_y)
    noise_sigma = _robust_noise_sigma(valid_ys)
    min_prominence = max(prominence_fraction * max_above_baseline, 5.0 * noise_sigma)
    min_height = baseline_y + min_prominence
    is_1h = nucleus.upper() == "1H"
    if min_separation_ppm is None:
        if is_1h:
            min_separation_ppm = (
                min(0.012, 2.5 / float(frequency_mhz))
                if frequency_mhz is not None and frequency_mhz > 0.0
                else 0.010
            )
        else:
            min_separation_ppm = 0.15

    raw_peaks = (
        _find_local_maxima_1d(
            xs,
            masked_ys,
            min_height=min_height,
            min_prominence=min_prominence,
            min_sep_pts=1,
            min_separation_ppm=float(min_separation_ppm),
        )
        if max_above_baseline > 0.0
        else []
    )
    sat_flag, sat_count = _detect_flat_top_saturation(valid_ys, saturation_threshold)

    effective_peaks = (
        group_1h_multiplet_lines(
            raw_peaks,
            frequency_mhz=frequency_mhz,
            excluded_intervals=excl,
            baseline=baseline_y,
        )
        if (is_1h and group_multiplets)
        else raw_peaks
    )

    peaks_out: list[dict[str, Any]] = []
    for pk in effective_peaks:
        pk_int = float(pk["intensity"])
        pk_above = max(0.0, pk_int - baseline_y)
        snr = float(pk_above / noise_sigma) if noise_sigma > 0.0 else 999.0
        rel_int = float(pk_above / max_above_baseline) if max_above_baseline > 0.0 else 0.0
        entry: dict[str, Any] = {
            "shift_ppm": round(float(pk["shift_ppm"]), 4),
            "intensity": _round_scale_aware(pk_int, 4),
            "rel_intensity": round(rel_int, 4),
            "snr": round(min(snr, 9999.0), 2),
            "multiplicity": pk.get("multiplicity"),
            "integral_h": None,
            "j_hz": list(pk.get("j_hz", [])),
        }
        if "line_count" in pk:
            entry["line_count"] = int(pk["line_count"])
            entry["sub_peaks_ppm"] = list(pk.get("sub_peaks_ppm", []))
        peaks_out.append(entry)

    return {
        "nucleus": nucleus,
        "n_points": len(xs),
        "n_masked_points": sum(1 for y in masked_ys if y is None),
        "n_raw_lines": len(raw_peaks),
        "noise_sigma": _round_scale_aware(noise_sigma, 6),
        "max_intensity": _round_scale_aware(float(max_y), 4),
        "saturation_detected": sat_flag,
        "saturated_point_count": sat_count,
        "peaks": peaks_out,
    }


def deconvolve_lorentzian_window(
    ppm: list[float],
    intensity: list[float],
    *,
    peak_centers: list[float] | None = None,
    frequency_mhz: float | None = None,
    max_components: int = 6,
) -> dict[str, Any]:
    """Fit a sum of Lorentzian lineshapes plus linear baseline inside a bounded 1D window."""
    if len(ppm) != len(intensity) or len(ppm) < 5:
        raise ValueError("Deconvolution window requires at least 5 finite unmasked points")
    xs = [float(v) for v in ppm]
    ys = [float(v) for v in intensity]
    if xs[0] > xs[-1]:
        xs = list(reversed(xs))
        ys = list(reversed(ys))

    n = len(xs)
    x_mid = 0.5 * (xs[0] + xs[-1])
    span = max(xs[-1] - xs[0], 1e-6)
    step = span / max(1, n - 1)
    y_min = min(ys)
    y_max = max(ys)
    raw_y_span = y_max - y_min
    y_span = raw_y_span if raw_y_span > 0.0 else 1.0
    noise_sigma = _robust_noise_sigma(ys)

    if peak_centers:
        init_centers = [float(c) for c in peak_centers if xs[0] <= float(c) <= xs[-1]]
    else:
        found = _find_local_maxima_1d(
            xs,
            [y for y in ys],
            min_height=y_min + 0.08 * y_span,
            min_sep_pts=1,
            min_separation_ppm=0.008,
        )
        # Rank detected peaks by intensity before applying max_components so
        # automatic fitting never drops a dominant resonance in favor of a weak high-ppm peak.
        # Use unrounded peak positions (raw_ppm / xs[index]) so high-resolution windows
        # never round a seed outside [xs[0], xs[-1]] and invert optimizer bounds.
        found_ranked = sorted(
            found,
            key=lambda p: (
                -float(p["intensity"]),
                -float(p.get("raw_ppm", xs[int(p["index"])])),
            ),
        )
        init_centers = [
            float(p.get("raw_ppm", xs[int(p["index"])])) for p in found_ranked[:max_components]
        ]
    if not init_centers:
        best_i = max(range(n), key=lambda idx: ys[idx])
        init_centers = [xs[best_i]]
    init_centers = init_centers[:max_components]
    k_comp = len(init_centers)

    # Initial baseline & component parameters: [b0, b1, (amp_k, center_k, gamma_k)...]
    b0_init = 0.5 * (ys[0] + ys[-1])
    b1_init = (ys[-1] - ys[0]) / span

    init_params: list[float] = [b0_init, b1_init]
    lb: list[float] = [y_min - y_span, -10.0 * y_span / span]
    ub: list[float] = [y_max + y_span, 10.0 * y_span / span]
    comp_init_gammas: list[float] = []
    comp_center_steps: list[float] = []
    for c0 in init_centers:
        nearest_i = min(range(n), key=lambda idx: abs(xs[idx] - c0))
        base_at_c0 = b0_init + b1_init * (c0 - x_mid)
        amp0 = max(0.05 * y_span, ys[nearest_i] - base_at_c0)
        # Derive linewidth bounds and starting HWHM from local grid sampling near each
        # seed so nonuniform ppm axes never force linewidths above narrow peaks.
        dx_neighbors = []
        if nearest_i > 0:
            dx_neighbors.append(xs[nearest_i] - xs[nearest_i - 1])
        if nearest_i + 1 < n:
            dx_neighbors.append(xs[nearest_i + 1] - xs[nearest_i])
        local_step = min(dx_neighbors) if dx_neighbors else step
        if local_step <= 0.0:
            local_step = step
        comp_lb_gamma = max(local_step * 0.5, 1e-7)
        comp_ub_gamma = max(0.35 * span, 0.02, comp_lb_gamma * 4.0)
        half_level = base_at_c0 + 0.5 * amp0
        left_hw = None
        for idx_l in range(nearest_i - 1, -1, -1):
            if ys[idx_l] <= half_level:
                left_hw = abs(xs[nearest_i] - xs[idx_l])
                break
        right_hw = None
        for idx_r in range(nearest_i + 1, n):
            if ys[idx_r] <= half_level:
                right_hw = abs(xs[idx_r] - xs[nearest_i])
                break
        hw_estimates = [v for v in (left_hw, right_hw) if v is not None and v > 0.0]
        if hw_estimates:
            est_gamma = sum(hw_estimates) / len(hw_estimates)
        else:
            est_gamma = max(local_step * 2.0, min(0.015, span / (8.0 * max(1, k_comp))))
        comp_gamma = max(comp_lb_gamma, min(comp_ub_gamma, est_gamma))
        comp_init_gammas.append(comp_gamma)
        comp_center_steps.append(max(local_step, min(0.01 * span, 0.25 * comp_gamma)))
        init_params.extend([amp0, c0, comp_gamma])
        lb.extend([0.0, max(xs[0], c0 - 0.15 * span), comp_lb_gamma])
        ub.extend([3.0 * y_span, min(xs[-1], c0 + 0.15 * span), comp_ub_gamma])
    # Strictly clamp every initial parameter inside [lb, ub] so SciPy TRF never rejects x0
    init_params = [max(lo_v, min(hi_v, p0)) for p0, lo_v, hi_v in zip(init_params, lb, ub)]

    def _eval_model(params: list[float]) -> list[float]:
        b0, b1 = params[0], params[1]
        out = [b0 + b1 * (x - x_mid) for x in xs]
        for c_idx in range(k_comp):
            amp = params[2 + 3 * c_idx]
            cen = params[3 + 3 * c_idx]
            gam = max(params[4 + 3 * c_idx], 1e-9)
            g2 = gam * gam
            for i, x in enumerate(xs):
                dx = x - cen
                out[i] += amp * g2 / (dx * dx + g2)
        return out

    solver = "pure_python_coordinate_descent"
    fitted_params = list(init_params)
    try:
        import numpy as np
        from scipy.optimize import least_squares

        x_arr = np.asarray(xs, dtype=float)
        # Normalize intensities to O(1) so TRF tolerances (ftol/gtol) are scale-invariant
        # across arbitrary instrument ADC gains or small-amplitude normalized traces.
        y_arr = (np.asarray(ys, dtype=float) - y_min) / y_span

        def _scale_params(params: list[float]) -> np.ndarray:
            scaled = list(params)
            scaled[0] = (scaled[0] - y_min) / y_span
            scaled[1] = scaled[1] / y_span
            for c_idx in range(k_comp):
                scaled[2 + 3 * c_idx] = scaled[2 + 3 * c_idx] / y_span
            return np.asarray(scaled, dtype=float)

        def _unscale_params(scaled: Any) -> list[float]:
            out_p = [float(v) for v in scaled]
            out_p[0] = y_min + out_p[0] * y_span
            out_p[1] = out_p[1] * y_span
            for c_idx in range(k_comp):
                out_p[2 + 3 * c_idx] = out_p[2 + 3 * c_idx] * y_span
            return out_p

        def _res_vec(p: Any) -> Any:
            pred = p[0] + p[1] * (x_arr - x_mid)
            for c_idx in range(k_comp):
                amp = p[2 + 3 * c_idx]
                cen = p[3 + 3 * c_idx]
                gam = p[4 + 3 * c_idx]
                g2 = gam * gam
                pred = pred + amp * g2 / ((x_arr - cen) ** 2 + g2)
            return pred - y_arr

        opt = least_squares(
            _res_vec,
            x0=_scale_params(init_params),
            bounds=(_scale_params(lb), _scale_params(ub)),
            max_nfev=400,
        )
        fitted_params = _unscale_params(opt.x)
        solver = "scipy_trf_least_squares"
    except ImportError:
        # Deterministic RDKit/SciPy-free coordinate refinement fallback
        best_p = list(init_params)

        def _sse(p: list[float]) -> float:
            pred = _eval_model(p)
            return sum((a - b) * (a - b) for a, b in zip(pred, ys))

        best_err = _sse(best_p)
        steps = [
            0.05 * y_span,
            0.05 * y_span / span,
        ] + [
            v
            for c_step, c_gam in zip(comp_center_steps, comp_init_gammas)
            for v in (0.1 * y_span, c_step, 0.25 * c_gam)
        ]
        for _ in range(18):
            improved = False
            for j in range(len(best_p)):
                for sign in (-1.0, 1.0):
                    cand = list(best_p)
                    cand[j] = max(lb[j], min(ub[j], cand[j] + sign * steps[j]))
                    err = _sse(cand)
                    if err < best_err:
                        best_err = err
                        best_p = cand
                        improved = True
            if not improved:
                steps = [s * 0.5 for s in steps]
        fitted_params = best_p

    fitted_curve = _eval_model(fitted_params)
    residuals = [y - f for y, f in zip(ys, fitted_curve)]
    res_rms = math.sqrt(sum(r * r for r in residuals) / n)
    y_mean = sum(ys) / n
    if raw_y_span > 0.0:
        # Compute R^2 in span-normalized coordinates so fit quality is strictly
        # invariant to intensity scale even for sub-1e-9 normalized traces.
        ss_tot_n = sum(((y - y_mean) / y_span) ** 2 for y in ys)
        ss_res_n = sum((r / y_span) ** 2 for r in residuals)
        r_squared = 1.0 - (ss_res_n / ss_tot_n) if ss_tot_n > 0.0 else 1.0
    else:
        r_squared = 1.0 if all(r == 0.0 for r in residuals) else 0.0

    # Check whether a coherent residual peak remains unexplained
    max_pos_res = max(residuals)
    max_res_idx = max(range(n), key=lambda idx: residuals[idx])
    unexplained_residual = (
        noise_sigma > 0.0 and max_pos_res > max(5.0 * noise_sigma, 0.06 * y_span)
    ) or (max_pos_res > 0.12 * y_span)

    components_with_raw: list[tuple[float, dict[str, Any]]] = []
    total_area = 0.0
    for c_idx in range(k_comp):
        amp = float(fitted_params[2 + 3 * c_idx])
        cen = float(fitted_params[3 + 3 * c_idx])
        gam = float(fitted_params[4 + 3 * c_idx])
        # Analytical Lorentzian area: pi * amplitude * gamma
        area = math.pi * amp * gam
        total_area += area
        components_with_raw.append(
            (
                area,
                {
                    "component_index": c_idx + 1,
                    "center_ppm": round(cen, 5),
                    "amplitude": _round_scale_aware(amp, 4),
                    "hwhm_ppm": round(gam, 5),
                    "fwhm_hz": round(2.0 * gam * float(frequency_mhz), 3)
                    if frequency_mhz is not None
                    else None,
                    "lorentzian_area": _round_scale_aware(area, 6),
                },
            )
        )
    components_with_raw.sort(key=lambda item: -item[1]["center_ppm"])
    components: list[dict[str, Any]] = []
    for raw_area, comp in components_with_raw:
        comp["area_fraction"] = round(raw_area / total_area if total_area > 0.0 else 0.0, 4)
        components.append(comp)

    return {
        "solver": solver,
        "n_components": k_comp,
        "baseline_intercept": _round_scale_aware(float(fitted_params[0]), 4),
        "baseline_slope": _round_scale_aware(float(fitted_params[1]), 4),
        "residual_rms": _round_scale_aware(float(res_rms), 6),
        "r_squared": round(float(r_squared), 6),
        "max_positive_residual": _round_scale_aware(float(max_pos_res), 4),
        "max_residual_ppm": round(float(xs[max_res_idx]), 5),
        "unexplained_residual_peak": bool(unexplained_residual),
        "components": components,
        "ppm": [round(x, 6) for x in xs],
        "observed": [_round_scale_aware(y, 4) for y in ys],
        "fitted": [_round_scale_aware(f, 4) for f in fitted_curve],
        "residual": [_round_scale_aware(r, 4) for r in residuals],
    }


def slice_1d_ppm_window(
    ppm: list[float],
    intensity: list[float],
    ppm_lo: float,
    ppm_hi: float,
    *,
    excluded_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    frequency_mhz: float | None = None,
    max_points: int = 4000,
    saturation_threshold: float | None = None,
    deconvolve: bool = True,
    peak_centers: list[float] | None = None,
    max_components: int = 6,
    integrate: bool = True,
) -> dict[str, Any]:
    """Extract a bounded 1D ppm window with masked exclusion guards and Lorentzian fit."""
    xs, ys, _ = _validate_curve(ppm, intensity)
    lo, hi = float(ppm_lo), float(ppm_hi)
    if not (math.isfinite(lo) and math.isfinite(hi)):
        raise ValueError("ppm_lo and ppm_hi must be finite numbers")
    if lo > hi:
        lo, hi = hi, lo
    if hi - lo <= 0.0:
        raise ValueError("ppm window must have positive width (ppm_lo < ppm_hi)")

    excl = _normalize_excluded_intervals(excluded_intervals)
    indices = [i for i, x in enumerate(xs) if lo <= x <= hi]
    if not indices:
        raise ValueError(f"Requested ppm window [{lo}, {hi}] contains zero spectral points")
    if len(indices) > max_points:
        raise ValueError(
            f"Requested ppm window contains {len(indices)} points, exceeding max_points={max_points}"
        )

    win_x = [xs[i] for i in indices]
    win_y_raw = [ys[i] for i in indices]
    overlapped_exclusions = [iv for iv in excl if not (iv["hi_ppm"] < lo or iv["lo_ppm"] > hi)]
    win_y_masked: list[float | None] = [
        None if _in_any_interval(x, excl) else y for x, y in zip(win_x, win_y_raw)
    ]
    masked_count = sum(1 for y in win_y_masked if y is None)
    unmasked_x = [x for x, y in zip(win_x, win_y_masked) if y is not None]
    unmasked_y = [y for y in win_y_masked if y is not None]

    warnings: list[str] = []
    if overlapped_exclusions:
        labels = ", ".join(iv["label"] for iv in overlapped_exclusions)
        warnings.append(
            f"Window [{lo:.3f}, {hi:.3f}] ppm overlaps excluded solvent interval(s) ({labels}); "
            f"{masked_count} point(s) masked as null and single-span integration refused to prevent silent bridging"
        )

    sat_flag, sat_count = _detect_flat_top_saturation(unmasked_y, saturation_threshold)
    if sat_flag:
        warnings.append(
            f"Possible detector/ADC saturation detected ({sat_count} clipped points) inside window"
        )

    noise_sigma = _robust_noise_sigma(unmasked_y) if len(unmasked_y) >= 4 else 0.0
    max_y = max(unmasked_y) if unmasked_y else None
    if unmasked_y and max_y is not None:
        win_sorted = sorted(unmasked_y)
        win_base = float(win_sorted[len(win_sorted) // 10])
        win_above = max(0.0, float(max_y) - win_base)
        win_prom = max(0.05 * win_above, 5.0 * noise_sigma)
        local_peaks = (
            _find_local_maxima_1d(
                win_x,
                win_y_masked,
                min_height=win_base + win_prom,
                min_prominence=win_prom,
                min_sep_pts=2,
            )
            if win_above > 0.0
            else []
        )
    else:
        local_peaks = []

    integral_area: float | None = None
    integral_refused_reason: str | None = None
    if integrate:
        if overlapped_exclusions or masked_count > 0:
            integral_refused_reason = "Refused single-span integration across an excluded solvent interval (no silent bridging)"
        elif len(unmasked_x) >= 2:
            integral_area = _round_scale_aware(
                _endpoint_baseline_integral(unmasked_x, unmasked_y), 6
            )

    deconv: dict[str, Any] | None = None
    if deconvolve and len(unmasked_x) >= 5 and not overlapped_exclusions:
        deconv = deconvolve_lorentzian_window(
            unmasked_x,
            unmasked_y,
            peak_centers=peak_centers,
            frequency_mhz=frequency_mhz,
            max_components=max_components,
        )
        if deconv["unexplained_residual_peak"]:
            warnings.append(
                f"Deconvolution left an unexplained residual peak near {deconv['max_residual_ppm']:.4f} ppm; "
                "consider adding a component or inspecting for an overlapping solvent/impurity resonance"
            )

    local_peaks_ser = [
        {
            "index": pk["index"],
            "shift_ppm": pk["shift_ppm"],
            "intensity": _round_scale_aware(pk["intensity"], 4),
        }
        for pk in local_peaks
    ]

    return {
        "ppm_lo": lo,
        "ppm_hi": hi,
        "n_points": len(win_x),
        "n_masked_points": masked_count,
        "overlaps_excluded_interval": bool(overlapped_exclusions),
        "overlapped_exclusions": overlapped_exclusions,
        "saturation_detected": sat_flag,
        "saturated_point_count": sat_count,
        "noise_sigma": _round_scale_aware(noise_sigma, 6),
        "max_intensity": _round_scale_aware(float(max_y), 4) if max_y is not None else None,
        "integral_area": integral_area,
        "integral_refused_reason": integral_refused_reason,
        "local_peaks": local_peaks_ser,
        "deconvolution": deconv,
        "warnings": warnings,
        "points": [
            {"ppm": round(x, 6), "intensity": None if y is None else _round_scale_aware(y, 4)}
            for x, y in zip(win_x, win_y_masked)
        ],
    }


def detect_unexplained_resonances(
    alignment_1h: dict[str, Any],
    alignment_13c: dict[str, Any],
    *,
    excluded_1h_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    excluded_13c_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    h1_residual_threshold_ppm: float = 0.80,
    c13_residual_threshold_ppm: float = 12.0,
    observed_13c_peaks: list[float] | tuple[float, ...] = (),
    candidate_total_carbons: int | None = None,
    allowed_extra_13c_lines: int = 0,
) -> dict[str, Any]:
    """Surface unexplained extra resonances as explicit mixture/impurity ambiguity warnings."""
    excl_1h = _normalize_excluded_intervals(excluded_1h_intervals)
    excl_13c = _normalize_excluded_intervals(excluded_13c_intervals)
    het_allowance = max(0, int(allowed_extra_13c_lines))
    flagged: list[dict[str, Any]] = []

    for m in alignment_1h.get("matches", []):
        obs = m.get("obs_ppm")
        if obs is None or _in_any_interval(float(obs), excl_1h):
            continue
        unmatched = bool(m.get("unmatched", False))
        err = float(m.get("abs_error_ppm") or 0.0)
        if unmatched or err >= h1_residual_threshold_ppm:
            flagged.append(
                {
                    "nucleus": "1H",
                    "obs_ppm": round(float(obs), 4),
                    "pred_ppm": m.get("pred_ppm"),
                    "abs_error_ppm": round(err, 4),
                    "unmatched": unmatched,
                    "reason": (
                        "Unmatched extra 1H resonance outside candidate proton stoichiometry"
                        if unmatched
                        else f"Large unexplained 1H residual ({err:.2f} ppm >= {h1_residual_threshold_ppm:.2f} ppm)"
                    ),
                }
            )

    c13_matches = alignment_13c.get("matches", [])
    unmatched_c13_entries: list[dict[str, Any]] = []
    for m in c13_matches:
        obs = m.get("obs_ppm")
        if obs is None or _in_any_interval(float(obs), excl_13c):
            continue
        unmatched = bool(m.get("unmatched", False))
        err = float(m.get("abs_error_ppm") or 0.0)
        if unmatched:
            unmatched_c13_entries.append(
                {
                    "nucleus": "13C",
                    "obs_ppm": round(float(obs), 3),
                    "pred_ppm": m.get("pred_ppm"),
                    "abs_error_ppm": round(err, 3),
                    "unmatched": True,
                    "reason": (
                        "Unmatched extra 13C resonance outside candidate carbon stoichiometry"
                        + (
                            f" and 19F/31P splitting allowance (+{het_allowance})"
                            if het_allowance > 0
                            else ""
                        )
                    ),
                }
            )
        elif err >= c13_residual_threshold_ppm:
            flagged.append(
                {
                    "nucleus": "13C",
                    "obs_ppm": round(float(obs), 3),
                    "pred_ppm": m.get("pred_ppm"),
                    "abs_error_ppm": round(err, 3),
                    "unmatched": False,
                    "reason": (
                        f"Large unexplained 13C residual ({err:.2f} ppm >= {c13_residual_threshold_ppm:.1f} ppm)"
                    ),
                }
            )

    het_explained_13c = min(len(unmatched_c13_entries), het_allowance)
    if len(unmatched_c13_entries) > het_allowance:
        flagged.extend(unmatched_c13_entries[het_allowance:])

    # When RDKIT_GATE_16 rejects a candidate before alignment because observed 13C peaks
    # exceed the candidate's carbon count plus heteronuclear splitting allowance, preserve
    # the count-derived mixture diagnostic.
    if not c13_matches and observed_13c_peaks and candidate_total_carbons is not None:
        active_13c = [
            float(v) for v in observed_13c_peaks if not _in_any_interval(float(v), excl_13c)
        ]
        max_allowed_c = int(candidate_total_carbons) + het_allowance
        if len(active_13c) > max_allowed_c:
            n_excess = len(active_13c) - max_allowed_c
            flagged.append(
                {
                    "nucleus": "13C",
                    "obs_ppm": None,
                    "pred_ppm": None,
                    "abs_error_ppm": None,
                    "unmatched": True,
                    "n_observed_13c": len(active_13c),
                    "candidate_total_carbons": int(candidate_total_carbons),
                    "allowed_extra_13c_lines": het_allowance,
                    "n_excess": n_excess,
                    "reason": (
                        f"Observed {len(active_13c)} non-excluded 13C resonance(s) exceed "
                        f"candidate carbon limit ({max_allowed_c}) by {n_excess}"
                    ),
                }
            )

    has_unmatched = any(item["unmatched"] for item in flagged)
    has_large_outlier = any(not item["unmatched"] for item in flagged)
    warning_msg: str | None = None
    if has_unmatched:
        warning_msg = (
            f"Detected {sum(1 for x in flagged if x['unmatched'])} unmatched extra resonance(s) "
            "outside excluded solvent intervals: possible mixture, impurity, or unmasked solvent peak; "
            "re-inspect the bounded ppm window rather than silently dropping peaks"
        )
    elif has_large_outlier:
        warning_msg = (
            f"Detected {len(flagged)} large unexplained spectral residual(s); "
            "re-inspect the corresponding bounded ppm window(s) for overlap, mis-picking, or wrong isomer"
        )

    return {
        "mixture_or_impurity_warning": bool(has_unmatched),
        "has_unexplained_resonances": bool(flagged),
        "heteronuclear_13c_splitting_explained": int(het_explained_13c),
        "n_flagged": len(flagged),
        "warning": warning_msg,
        "flagged_resonances": flagged,
    }
