"""Simulated readings of one 2D NMR experiment under each candidate structure.

The result is a table of counts. Divided by the number of simulated planes, a row
estimates P(reading | structure, experiment) under the declared assumptions. The
assumptions are inputs. Nothing here estimates them from measured spectra.
"""

from __future__ import annotations

import math
import random
from typing import Any

from .multimodal import score_measured_2d_planes

UNRESOLVED = "unresolved"
HOMONUCLEAR = frozenset({"COSY", "NOESY"})
RANGE_1H_PPM = (0.0, 10.0)
RANGE_13C_PPM = (0.0, 200.0)
HSQC_SIGN_CONVENTION = "edited_ch_pos_ch2_neg"


def read_plane(
    predictions: dict[str, dict[str, list[dict[str, Any]]]],
    experiment: str,
    cross_peaks: list[dict[str, Any]],
    *,
    margin: float,
    sign_convention: str = "unsigned",
) -> tuple[str, dict[str, float]]:
    """Name the structure the existing 2D scorer favors by at least ``margin`` points.

    An acquired plane without peaks scores every structure equally, so it reads
    as unresolved.
    """
    if len(predictions) < 2 or not margin > 0:
        raise ValueError("Expected at least two structures and a positive margin")
    plane = {
        "experiment": experiment,
        "sign_convention": sign_convention,
        "f1_nucleus": "1H" if experiment in HOMONUCLEAR else "13C",
        "cross_peaks": cross_peaks,
    }
    scores = {
        name: float(score_measured_2d_planes(predicted, [plane])["score_delta"])
        for name, predicted in predictions.items()
    }
    (best, top), (_, second) = sorted(scores.items(), key=lambda item: -item[1])[:2]
    return (best if top - second >= margin else UNRESOLVED), scores


def simulate_plane(
    predicted: list[dict[str, Any]],
    experiment: str,
    *,
    detection: float,
    false_peaks: float,
    sd_1h_ppm: float,
    sd_13c_ppm: float,
    rng: random.Random,
) -> list[dict[str, Any]]:
    """Draw one peak list. Peaks on the same proton or carbon share its shift error."""
    homonuclear = experiment in HOMONUCLEAR
    f2_group, f1_group, f1_shift = (
        ("h1_group", "h2_group", "f1_1h_ppm")
        if homonuclear
        else ("h_group", "c_group", "f1_13c_ppm")
    )
    errors: dict[tuple[str, str], float] = {}

    def shifted(value: float, nucleus: str, group: str) -> float:
        key = (nucleus, group)
        if key not in errors:
            errors[key] = rng.gauss(0.0, sd_1h_ppm if nucleus == "1H" else sd_13c_ppm)
        return round(value + errors[key], 4)

    f1_nucleus = "1H" if homonuclear else "13C"
    peaks = []
    for peak in predicted:
        # Draw the error before detection so a missed peak does not change later draws.
        f2 = shifted(float(peak["f2_1h_ppm"]), "1H", peak[f2_group])
        f1 = shifted(float(peak[f1_shift]), f1_nucleus, peak[f1_group])
        if rng.random() < detection:
            peaks.append({"f2_ppm": f2, "f1_ppm": f1, "sign": peak.get("phase")})
    # Poisson count by multiplying uniforms (Knuth).
    limit, product = math.exp(-false_peaks), rng.random()
    while product > limit:
        peaks.append(
            {
                "f2_ppm": round(rng.uniform(*RANGE_1H_PPM), 4),
                "f1_ppm": round(rng.uniform(*(RANGE_1H_PPM if homonuclear else RANGE_13C_PPM)), 4),
                "sign": rng.choice((-1, 1)) if experiment == "HSQC" else None,
            }
        )
        product *= rng.random()
    return peaks


def count_readings(
    predictions: dict[str, dict[str, list[dict[str, Any]]]],
    experiments: dict[str, dict[str, float]],
    *,
    sd_1h_ppm: float,
    sd_13c_ppm: float,
    margin: float,
    n_planes: int,
    seed: int,
) -> dict[str, dict[str, dict[str, int]]]:
    """Count readings as experiment, then true structure, then reading.

    Each experiment supplies ``detection`` (probability per predicted peak) and
    ``false_peaks`` (mean count per plane).
    """
    if type(n_planes) is not int or not 1 <= n_planes <= 10_000:
        raise ValueError("Expected 1 to 10,000 simulated planes")
    if UNRESOLVED in predictions:
        raise ValueError(f"{UNRESOLVED!r} is reserved for readings")
    if not all(math.isfinite(sd) and sd >= 0 for sd in (sd_1h_ppm, sd_13c_ppm)):
        raise ValueError("Expected finite nonnegative shift SDs")
    counts: dict[str, dict[str, dict[str, int]]] = {}
    for experiment, assumed in experiments.items():
        detection, false_peaks = assumed["detection"], assumed["false_peaks"]
        if not 0 <= detection <= 1 or not 0 <= false_peaks <= 50:
            raise ValueError("Expected a detection probability and 0 to 50 false peaks")
        counts[experiment] = {}
        for truth, predicted in predictions.items():
            rng = random.Random(f"{seed}:{experiment}:{truth}")
            row = dict.fromkeys([*predictions, UNRESOLVED], 0)
            for _ in range(n_planes):
                peaks = simulate_plane(
                    predicted[experiment.lower()],
                    experiment,
                    detection=detection,
                    false_peaks=false_peaks,
                    sd_1h_ppm=sd_1h_ppm,
                    sd_13c_ppm=sd_13c_ppm,
                    rng=rng,
                )
                reading, _ = read_plane(
                    predictions,
                    experiment,
                    peaks,
                    margin=margin,
                    sign_convention=HSQC_SIGN_CONVENTION if experiment == "HSQC" else "unsigned",
                )
                row[reading] += 1
            counts[experiment][truth] = row
    return counts
