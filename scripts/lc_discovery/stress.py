"""Try to break the programs a search returned.

    python stress.py DECLARATION WORK PROGRAMS.json OUTPUT.json

Three independent questions. Do small drifts after calibration break the
method? Does a finite-band column model agree with the width equation? How
would the same acceptance rule have treated archived runs whose outcome is
already known? The last one is a retrospective control, not a validation set.
"""

from __future__ import annotations

import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import problem as pb
import reference
import study
import worlds as wd
from kernel import RS_FACTOR, Params


def drifts(d, clock) -> dict:
    """One declared change at a time around the nominal fit, without refitting."""
    fits = clock["fits"]
    n = len(fits)
    theta = np.array([f["theta"] for f in fits], float)
    plates = np.array([f["plates"] for f in fits], float)
    t0, dwell = float(clock["hold_up"]), float(clock["dwell"])

    def one(theta=theta, plates=plates, t0=t0, dwell=dwell):
        return Params(theta[None], plates[None], np.zeros((1, n)), *map(
            lambda x: np.array([x], float), (t0, dwell, 0.0)
        ))  # fmt: skip

    out = {"nominal": one()}
    for name, value in d["drift"]["hold_up_factor"].items():
        out[name] = one(t0=t0 * value)
    for name, value in d["drift"]["dwell_shift_min"].items():
        out[name] = one(dwell=dwell + value)
    for name, value in d["drift"]["width_factor"].items():
        out[name] = one(plates=plates / value**2)
    for name, value in d["drift"]["ln_k_shift"].items():
        shifted = theta.copy()
        shifted[:, 0] += value
        out[name] = one(theta=shifted)
    for name, value in d["drift"]["slope_factor"].items():
        steeper = theta.copy()
        steeper[:, 1] *= value
        out[name] = one(theta=steeper)
    return out


def stress(args):
    d, work, item = args
    clock = study._models(str(work / "models.json"))["cases"][item["case"]][0]
    rules, support = study.rules_of(d), pb.support_of(clock["fits"], False)
    dur, phi = pb.pad(np.diff(item["time"]), item["B"])
    resolution = {
        name: float(pb.check(dur, phi, p, support, rules)["resolution"][0])
        for name, p in drifts(d, clock).items()
    }
    out = {k: item[k] for k in ("case", "arm", "seed")} | {"drift": resolution}
    if item["column"]:
        peaks = []
        for f in clock["fits"]:
            call = (item["time"], item["B"], "quadratic", f["theta"], f["plates"])
            clock_ = (float(clock["hold_up"]), float(clock["dwell"]))
            peaks.append(
                (*reference.quad_peak(*call, *clock_), *reference.column_peak(*call, *clock_)[:2])
            )
        eq_t, eq_w, col_t, col_w = np.array(peaks).T
        i, j = np.triu_indices(len(eq_t), 1)
        out["column"] = {
            "equation_resolution": critical(eq_t, eq_w, i, j),
            "column_resolution": critical(col_t, col_w, i, j),
            "largest_time_difference_s": float(60 * np.abs(eq_t - col_t).max()),
            "largest_width_ratio": float(np.abs(np.log(col_w / eq_w)).max()),
        }
    return out


def critical(time, width, i, j):
    return float((RS_FACTOR * np.abs(time[i] - time[j]) / (width[i] + width[j])).min())


def control(d, work: Path):
    """Archived held-out gradients with all seven targets, judged as candidates."""
    case = d["cases"]["anchor"]
    programs, peaks = wd.read_case(work / "cases" / case)
    analytes = sorted({a for _, a in peaks})
    rules, rows = study.rules_of(d), []
    for run, p in programs.items():
        if p["split"] != "holdout" or any((run, a) not in peaks for a in analytes):
            continue
        t, w = np.array([peaks[run, a] for a in analytes]).T
        i, j = np.triu_indices(len(t), 1)
        verdict = study.judge(d, work, case, {"time": p["time"], "B": p["B"]})
        rows.append(
            {
                "run": run,
                "gradient_min": p["time"][-1],
                "measured_resolution": critical(t, w, i, j),
                "measured_against_neighbor": float(
                    (RS_FACTOR * np.abs(t - rules.neighbor_min) / (w + rules.neighbor_fwhm)).min()
                ),
                **{
                    k: verdict[k]
                    for k in (
                        "nominal_resolution",
                        "neue_kuss_resolution",
                        "quadratic_rate",
                        "neue_kuss_rate",
                        "supported",
                        "accepted",
                    )
                },
            }
        )
    return rows


def main():
    declaration, work, programs, output = sys.argv[1:]
    d, digest = study.load(declaration)
    work = Path(work)
    items = json.loads(Path(programs).read_text())
    with ProcessPoolExecutor(study.WORKERS) as pool:
        rows = list(pool.map(stress, [(d, work, x) for x in items]))
    result = {"declaration": digest, "control": control(d, work), "programs": rows}
    Path(output).write_text(json.dumps(result))
    print(len(rows), "programs stressed")


if __name__ == "__main__":
    main()
