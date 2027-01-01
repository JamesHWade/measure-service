"""Synthetic laboratories whose true retention law the study knows.

Each world perturbs the seven archived analytes, which then obey the Jandera adsorption law, which
neither the search model (quadratic) nor the check model (Neue-Kuss) can
represent exactly, and adds an extra-column width that no model contains. The world then "runs" the archive's 30 scouting programs
with timing noise, run-to-run width scatter and unresolved overlaps. Models see only that
table. Everything here is simulated and none of it is measured evidence.
"""

from __future__ import annotations

import csv
from pathlib import Path

import jax
import jax.numpy as jnp
import kernel
import numpy as np
from kernel import K_MAX, RS_FACTOR, Params
from scipy.optimize import least_squares

BOUNDS = {
    "neue-kuss": ([2, 5, 0.5], [20, 250, 10]),
    "jandera": ([0, 0.5, 0.2], [20, 60, 60]),
}
STARTS = {
    "neue-kuss": ([5, 15, 0.5], [5, 15, 2.0], [5, 15, 5.0]),
    "jandera": ([5, 8, 1.0], [7, 6, 5.0], [6, 4, 20.0]),
}


def read_case(folder: Path):
    """Programs (padded) and observations of one case, in file order."""
    programs, order = {}, []
    for row in csv.DictReader(open(folder / "methods.csv")):
        if row["run_id"] not in programs:
            programs[row["run_id"]] = {"split": row["split"], "time": [], "B": []}
            order.append(row["run_id"])
        programs[row["run_id"]]["time"].append(float(row["time"]))
        programs[row["run_id"]]["B"].append(float(row["B"]))
    peaks = {}
    for row in csv.DictReader(open(folder / "peaks.csv")):
        if row["status"] == "observed":
            peaks[row["run_id"], row["analyte_id"]] = (
                float(row["location"]),
                float(row["fwhm_min"]),
            )
    return programs, peaks


def pad(times, fractions):
    d = np.diff(np.asarray(times, float))
    phi = np.asarray(fractions, float)
    fill = K_MAX - len(d)
    return np.pad(d, (0, fill)), np.pad(phi, (0, fill), mode="edge")


def _predictor(law):
    def one(d, phi, theta, t0, dwell):
        return kernel._peak(d, phi, theta, 1.0, t0, dwell, law)[:2]

    run = jax.vmap(one, in_axes=(0, 0, None, None, None))
    return jax.jit(run), jax.jit(jax.jacfwd(lambda *a: run(*a)[0], argnums=2))


PREDICT = {law: _predictor(law) for law in BOUNDS}


def fit_law(law, programs, peaks, analyte, t0, dwell):
    """Least squares in minutes with bounds, from the declared starts."""
    runs = [r for r in programs if programs[r]["split"] == "train" and (r, analyte) in peaks]
    d, phi = map(
        np.array, zip(*(pad(programs[r]["time"], programs[r]["B"]) for r in runs), strict=True)
    )
    seen, width = np.array([peaks[r, analyte] for r in runs]).T
    predict, slope = PREDICT[law]

    def residual(theta):
        return np.clip(np.asarray(predict(d, phi, theta, t0, dwell)[0]) - seen, -50, 50)

    def jacobian(theta):
        return np.asarray(slope(d, phi, theta, t0, dwell))

    fits = [
        least_squares(residual, s, jac=jacobian, bounds=BOUNDS[law], x_scale=[1, 5, 1])
        for s in STARTS[law]
    ]
    best = min(fits, key=lambda f: f.cost)
    dof = len(runs) - 3
    sigma = float(np.sqrt(2 * best.cost / dof))
    nominal = np.asarray(predict(d, phi, best.x, t0, dwell)[1])
    ratio = np.log(width / nominal)
    return {
        "analyte_id": analyte,
        "theta": best.x.tolist(),
        "covariance": (sigma**2 * np.linalg.pinv(best.jac.T @ best.jac)).tolist(),
        "sigma_min": sigma,
        "plates": float(np.exp(-2 * ratio.mean())),
        "log_width_sigma": float(ratio.std(ddof=1)),
        "observed": len(runs),
        "at_bound": bool(np.any(best.active_mask)),
    }


def make_world(name: str, seed: int, base: list[dict], programs: dict, recipe: dict):
    """Draw the truth, then the scouting table the models are allowed to see."""
    rng = np.random.default_rng(seed)
    if "analytes" in recipe:  # another panel: how many, and which to vary, repeats allowed
        low, high = recipe["analytes"]
        pick = rng.integers(len(base), size=rng.integers(low, high + 1))
    else:
        pick = rng.permutation(len(base))
    theta = np.array([base[i]["theta"] for i in pick])
    theta[:, 0] += rng.normal(0, recipe["ln_k0_sd"], len(pick))
    theta[:, 1] *= np.exp(rng.normal(0, recipe["exponent_log_sd"], len(pick)))
    theta[:, 2] *= np.exp(rng.normal(0, recipe["scale_log_sd"], len(pick)))
    plates = np.array([base[i]["plates"] for i in pick])
    plates = plates * np.exp(rng.normal(0, recipe["plates_log_sd"], len(pick)))
    t0 = 0.5 * (1 + rng.normal(0, recipe["hold_up_rel_sd"]))
    dwell = 1.0 * (1 + rng.normal(0, recipe["dwell_rel_sd"]))
    truth = {
        "world": name,
        "seed": seed,
        "law": "jandera",
        "theta": theta.tolist(),
        "plates": plates.tolist(),
        "hold_up": t0,
        "dwell": dwell,
        "extra_fwhm": rng.uniform(*recipe["extra_fwhm_min"]),
        "width_log_sd": rng.uniform(*recipe["width_log_sd"], len(pick)).tolist(),
        "time_sd": recipe["time_sd_min"],
    }
    params = true_params(truth)
    ids = [f"analyte-{i + 1}" for i in range(len(pick))]
    rows = []
    for run, program in programs.items():
        d, phi = pad(program["time"], program["B"])
        time, fwhm, _, _ = map(np.asarray, kernel.panel(d, phi, params, "jandera"))
        order = np.argsort(time)
        rs = RS_FACTOR * np.diff(time[order]) / (fwhm[order][1:] + fwhm[order][:-1])
        merged = np.zeros(len(pick), bool)
        close = rs < recipe["unresolved_below"]
        merged[order[:-1][close]] = merged[order[1:][close]] = True
        for i, analyte in enumerate(ids):
            seen = time[i] + rng.normal(0, recipe["time_sd_min"])
            width = fwhm[i] * np.exp(rng.normal(0, truth["width_log_sd"][i]))
            if time[i] > program["time"][-1]:
                rows.append([run, analyte, "missing", "", "", ""])
            elif merged[i]:
                rows.append([run, analyte, "unresolved", "", "", ""])
            else:
                rows.append([run, analyte, "observed", seen, f"p{i + 1}", width])
    return truth, rows


def true_params(truth) -> Params:
    n = len(truth["plates"])
    return Params(
        jnp.array(truth["theta"]),
        jnp.array(truth["plates"]),
        jnp.zeros(n),
        jnp.array(truth["hold_up"]),
        jnp.array(truth["dwell"]),
        jnp.array(truth["extra_fwhm"]),
    )


def true_runs(truth, size: int, seed: int) -> Params:
    """Fresh injections in the true laboratory, with its run-to-run scatter."""
    rng = np.random.default_rng([seed, truth["seed"]])
    p, n = true_params(truth), len(truth["plates"])
    scatter = rng.normal(size=(size, n)) * truth["width_log_sd"]
    return Params(
        jnp.broadcast_to(p.theta, (size, n, 3)),
        p.plates * jnp.exp(-2 * scatter),
        jnp.asarray(rng.normal(0, truth["time_sd"], (size, n))),
        *(jnp.broadcast_to(x, (size,)) for x in (p.t0, p.dwell, p.floor)),
    )


def write_case(folder: Path, programs: dict, rows: list):
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "methods.csv", "w") as stream:
        out = csv.writer(stream, lineterminator="\n")
        out.writerow(["run_id", "split", "time", "B", "flow_rate"])
        for run, program in programs.items():
            for t, b in zip(program["time"], program["B"], strict=True):
                out.writerow([run, program["split"], t, b, 0.4])
    with open(folder / "peaks.csv", "w") as stream:
        out = csv.writer(stream, lineterminator="\n")
        out.writerow(["run_id", "analyte_id", "status", "location", "feature_id", "fwhm_min"])
        out.writerows(rows)
