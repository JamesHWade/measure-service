"""Aggregate verified searches into the tables the write-up quotes.

    python report.py DECLARATION WORK STRESS.json OUTPUT_DIR

Cases are the unit of comparison. Repeats of one case are summarized first,
so a case with many successful repeats does not count more than another.
"""

from __future__ import annotations

import csv
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import study


def by_case(rows, arm, stage="final"):
    out = {}
    for r in rows:
        if r["arm"] == arm:
            out.setdefault(r["case"], []).append(r.get(stage) if r["found"] else None)
    return out


def accepted(x) -> bool:
    return bool(x and x["accepted"])


def summary(rows, arm, worlds):
    cases = by_case(rows, arm)
    runs = [x for v in cases.values() for x in v]
    ok = [x for x in runs if accepted(x)]
    known = [x for c, v in cases.items() if c in worlds for x in v if accepted(x)]
    mine = [r for r in rows if r["arm"] == arm]
    pick = lambda key: float(np.median([x[key] for x in ok])) if ok else None  # noqa: E731
    return {
        "arm": arm,
        "runs": len(runs),
        "found": sum(x is not None for x in runs),
        "accepted": len(ok),
        "accepted_share": len(ok) / len(runs),
        "false_accepts": sum(not x["true_pass"] for x in known),
        "accepted_in_worlds": len(known),
        "median_cycle_min": pick("cycle_min"),
        "median_gradient_min": pick("gradient_min"),
        "median_segments": pick("segments"),
        "median_parameters": pick("parameters"),
        "median_quadratic_rate": pick("quadratic_rate"),
        "median_neue_kuss_rate": pick("neue_kuss_rate"),
        "median_true_rate": float(np.median([x["true_rate"] for x in known])) if known else None,
        "units": float(np.mean([r["units"] for r in mine])),
        "programs": float(np.mean([r["programs"] for r in mine])),
        "seconds": float(np.mean([r["seconds"] for r in mine])),
    }


def paired(rows, first, second, rule, rng):
    """Cycle minutes saved by ``second``, one value per case both arms solve."""
    a, b = by_case(rows, first), by_case(rows, second)
    saved, need = {}, rule["accepted_repeats"]
    for case in sorted(set(a) & set(b)):
        x = [v["cycle_min"] for v in a[case] if accepted(v)]
        y = [v["cycle_min"] for v in b[case] if accepted(v)]
        if len(x) >= need and len(y) >= need:
            saved[case] = float(np.median(x) - np.median(y))
    share = {
        c: np.mean([accepted(v) for v in b[c]]) - np.mean([accepted(v) for v in a[c]])
        for c in sorted(set(a) & set(b))
    }
    values, gain = np.array(list(saved.values())), np.array(list(share.values()))

    def interval(x, stat):
        if not len(x):
            return None
        draws = stat(rng.choice(x, (rule["bootstrap"], len(x))), axis=1)
        return [float(q) for q in np.quantile(draws, [0.025, 0.975])]

    return {
        "from": first,
        "to": second,
        "cases_compared": len(values),
        "median_minutes_saved": float(np.median(values)) if len(values) else None,
        "median_interval": interval(values, np.median),
        "minutes_saved_by_case": saved,
        "accepted_share_gain": float(gain.mean()),
        "accepted_share_interval": interval(gain, np.mean),
    }


def false_accept_change(rows, first, second, rule, rng):
    """Change in the share of runs that release a program that fails.

    Every laboratory counts, because the denominator is runs, not accepted runs.
    """
    a, b = by_case(rows, first), by_case(rows, second)
    bad = lambda runs: np.mean([accepted(v) and not v["true_pass"] for v in runs])  # noqa: E731
    change = np.array([bad(b[c]) - bad(a[c]) for c in sorted(set(a) & set(b))])
    draws = rng.choice(change, (rule["bootstrap"], len(change))).mean(axis=1)
    return {
        "false_accept_change": float(change.mean()),
        "false_accept_interval": [float(q) for q in np.quantile(draws, [0.025, 0.975])],
    }


def tails(compared, rule, rng):
    """What a median hides: the mean, and how often a case changes a lot."""
    x, large = np.array(list(compared["minutes_saved_by_case"].values())), rule["large_change_min"]
    if not len(x):
        return {}
    pick = rng.choice(x, (rule["bootstrap"], len(x)))
    interval = lambda stat: [float(q) for q in np.quantile(stat, [0.025, 0.975])]  # noqa: E731
    return {
        "mean_minutes_saved": float(x.mean()),
        "mean_interval": interval(pick.mean(axis=1)),
        "share_saving_large": float((x >= large).mean()),
        "share_saving_large_interval": interval((pick >= large).mean(axis=1)),
        "share_losing_large": float((x <= -large).mean()),
        "share_losing_large_interval": interval((pick <= -large).mean(axis=1)),
    }


def settle(interval, limit, at_most=False):
    """``yes`` or ``no`` only when the whole interval is on one side of the limit."""
    if interval is None:
        return "unsettled"
    low, high = interval
    if at_most:
        return "yes" if high <= limit else "no" if low > limit else "unsettled"
    return "yes" if low >= limit else "no" if high < limit else "unsettled"


def decide(compared, rule):
    """The declared rule: a benefit that is settled, and no settled or possible harm."""
    out = {
        "faster": settle(compared["median_interval"], rule["cycle_min"]),
        "solves_more": settle(compared["accepted_share_interval"], rule["accepted_share"]),
        "as_safe": settle(compared["false_accept_interval"], rule["false_accept_share"], True),
    }
    gains = (out["faster"], out["solves_more"])
    if "yes" in gains and out["as_safe"] == "yes":
        out["verdict"] = "earns its place"
    elif gains == ("no", "no") or out["as_safe"] == "no":
        out["verdict"] = "does not earn its place"
    else:
        out["verdict"] = "inconclusive"
    return out


def acceptance_rules(rows, arms, rules):
    """Every declared acceptance rule on the same programs, counted by truth and world."""
    out = []
    for arm in arms:
        found = [r for r in rows if r["arm"] == arm and r["found"]]
        good = [r for r in found if r["final"]["true_pass"]]
        for rule in rules:
            passed = [r for r in found if r["final"][f"accepted_{rule}"]]
            wrong = [r for r in passed if not r["final"]["true_pass"]]
            out.append(
                {
                    "arm": arm,
                    "rule": rule,
                    "programs": len(found),
                    "good_programs": len(good),
                    "accepted": len(passed),
                    "false_accepts": len(wrong),
                    "false_accept_worlds": sorted({r["case"] for r in wrong}),
                    "good_rejected": sum(not r["final"][f"accepted_{rule}"] for r in good),
                }
            )
    return out


def shape(program) -> str:
    """Ramps and holds of a rounded program, for example ``rhrh``."""
    levels = program["B"]
    return "".join("h" if a == b else "r" for a, b in zip(levels, levels[1:], strict=False))


def shapes(rows, arms):
    """What each search returned: the family that won and the simplified shape."""
    out = {}
    for arm in arms:
        found = [r["final"] for r in rows if r["arm"] == arm and r["found"]]
        count = lambda x: dict(Counter(x).most_common())  # noqa: E731
        out[arm] = {
            "family": count(p["family"] for p in found),
            "final_shape": count(shape(p) for p in found),
        }
    return out


def group_report(rows, d, worlds, rng):
    """Every table for one group of cases. Groups are never pooled."""
    rule, arms = d["decision_rule"], list(d["arms"])
    known = all(r["case"] in worlds for r in rows)
    out = {
        "cases": len({r["case"] for r in rows}),
        "arms": [summary(rows, a, worlds) for a in arms],
        "comparisons": [],
        "shapes": shapes(rows, arms),
    }
    for a, b in d["comparisons"]:
        compared = paired(rows, a, b, rule, rng)
        if known:
            compared |= false_accept_change(rows, a, b, rule, rng)
            compared |= decide(compared, rule) | tails(compared, rule, rng)
        out["comparisons"].append(compared)
    if known:
        out["acceptance_rules"] = acceptance_rules(rows, arms, d["acceptance_rules"])
        out["decision_loss"] = losses(rows, arms, worlds, d["preference"])
    return out


def stress_summary(stressed, groups, limit):
    """Drift and column-model checks by group and search, not program by program."""
    drift, column = [], []
    for group, cases in groups.items():
        mine = [x for x in stressed["programs"] if x["case"] in cases]
        for arm in dict.fromkeys(x["arm"] for x in mine):
            kept = [x["drift"] for x in mine if x["arm"] == arm]
            share = {k: float(np.mean([x[k] >= limit for x in kept])) for k in kept[0]}
            drift.append(
                {"group": group, "arm": arm, "programs": len(kept), "still_resolved": share}
            )
        checked = [x["column"] for x in mine if "column" in x]
        change = [x["column_resolution"] - x["equation_resolution"] for x in checked]
        column.append(
            {
                "group": group,
                "programs": len(checked),
                "largest_resolution_change": float(np.abs(change).max()),
                "largest_time_difference_s": max(x["largest_time_difference_s"] for x in checked),
                "below_limit": sum(x["column_resolution"] < limit for x in checked),
            }
        )
    return {
        "declaration": stressed["declaration"],
        "control": stressed["control"],
        "drift": drift,
        "column_model": column,
    }


def small_budget(rows, d):
    """All strategies at the budget Bayesian optimization can afford, raw."""
    solved = {r["case"] for r in rows if r["arm"].startswith("bo-")}
    out = []
    for family in d["bo"]["families"]:
        for strategy in ("bo", *d["bo"]["against"]):
            arm = f"{strategy}-{d['bo']['programs']}:{family}"
            mine = [r for r in rows if r["arm"] == arm and r["case"] in solved]
            best = {}
            for r in mine:
                if r["found"]:
                    best.setdefault(r["case"], []).append(r["raw"]["cycle_min"])
            out.append(
                {
                    "strategy": strategy,
                    "structure": family,
                    "cases": len(solved),
                    "runs": len(mine),
                    "found_share": float(np.mean([r["found"] for r in mine])) if mine else None,
                    "median_cycle_min": float(np.median([np.median(v) for v in best.values()]))
                    if best
                    else None,
                    "seconds": float(np.mean([r["seconds"] for r in mine])) if mine else None,
                }
            )
    return out


def losses(rows, arms, worlds, preference):
    """Mean decision loss in the synthetic laboratories, in minutes."""
    out = []
    for fail in preference["failed_release_min"]:
        for arm in arms:
            loss = []
            for case, runs in by_case(rows, arm).items():
                if case not in worlds:
                    continue
                for x in runs:
                    if not accepted(x):
                        loss.append(preference["no_method_min"])
                    else:
                        loss.append(x["cycle_min"] + (0 if x["true_pass"] else fail))
            out.append({"failed_release_min": fail, "arm": arm, "mean_loss_min": np.mean(loss)})
    return out


def claims(name, table, compared, d):
    rule = d["decision_rule"]
    by = {r["arm"]: r for r in table}
    rate = {
        k: by[k]["false_accepts"] / max(by[k]["accepted_in_worlds"], 1)
        for k in (compared["from"], compared["to"])
    }
    speed = compared["median_minutes_saved"]
    return {
        "comparison": name,
        "faster": speed is not None and speed >= rule["cycle_min"],
        "solves_more": compared["accepted_share_gain"] >= rule["accepted_share"],
        "false_accept_share": rate,
        "as_safe": rate[compared["to"]] - rate[compared["from"]] <= rule["false_accept_share"],
    }


def measure_recheck(rows, d, path):
    """Compare the study's numbers with the public measure API, by arm."""
    peaks = {}
    for x in csv.DictReader(open(path)):
        peaks.setdefault((x["case"], x["program_id"]), []).append(x)
    study_rs = {
        (r["case"], f"{r['arm']}/{r['seed']}"): r["final"]["nominal_resolution"]
        for r in rows
        if r["found"]
    }
    at, wide = d["rules"]["neighbor_min"], d["rules"]["neighbor_fwhm"]
    out = {}
    for (case, program), panel in peaks.items():
        arm = program.split("/")[0]
        row = out.setdefault(
            arm,
            {
                "arm": arm,
                "programs": 0,
                "largest_resolution_difference": 0.0,
                "not_eluted": 0,
                "infeasible": 0,
                "extrapolated": 0,
                "outside_hull": 0,
                "increasing_k": 0,
            },
        )
        row["programs"] += 1
        row["infeasible"] += panel[0]["feasible"] != "TRUE"
        for flag in ("extrapolated", "outside_hull", "increasing_k"):
            row[flag] += any(x[flag] == "TRUE" for x in panel)
        if any(x["status"] != "eluted" for x in panel):
            row["not_eluted"] += 1
            continue
        t = np.array([float(x["time_min"]) for x in panel] + [at])
        w = np.array([float(x["fwhm_min"]) for x in panel] + [wide])
        i, j = np.triu_indices(len(t), 1)
        lowest = (np.sqrt(2 * np.log(2)) * np.abs(t[i] - t[j]) / (w[i] + w[j])).min()
        row["largest_resolution_difference"] = max(
            row["largest_resolution_difference"], abs(lowest - study_rs[case, program])
        )
    return list(out.values())


def write_csv(path, rows, digits=6):
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with open(path, "w", newline="") as stream:
        out = csv.DictWriter(stream, keys, lineterminator="\n")
        out.writeheader()
        for r in rows:
            out.writerow({k: round(v, digits) if isinstance(v, float) else v for k, v in r.items()})


def main():
    declaration, work, stressed, output = sys.argv[1:]
    d, digest = study.load(declaration)
    work, output = Path(work), Path(output)
    output.mkdir(parents=True, exist_ok=True)
    verified = json.loads((work / "verified-verification.json").read_text())
    if verified["declaration"] != digest:
        sys.exit("the verified searches belong to another declaration")
    rows = verified["rows"]
    worlds = json.loads((work / "truth.json").read_text())
    models = json.loads((work / "models.json").read_text())["cases"]
    arms = list(dict.fromkeys(r["arm"] for r in rows))
    rng = np.random.default_rng(d["seeds"]["bootstrap"])
    if "transfer" in d["cases"]:
        result, table = grouped(rows, d, worlds, models, rng)
        result = {"declaration": digest, **result}
        shared(result, rows, d, work, stressed, models, table, output)
        print(json.dumps(result["decision"], indent=1))
        return
    table = [summary(rows, a, worlds) for a in arms]
    comparisons = [
        paired(rows, a, b, d["decision_rule"], rng)
        for a, b in d["comparisons"]
        if a in arms and b in arms
    ]
    primary = [
        claims(f"{c['from']} to {c['to']}", table, c, d) for c in comparisons[: d["primary"]]
    ]
    drawn = [c for c in study.world_names(d, False)]
    result = {
        "declaration": digest,
        "worlds_drawn": len(drawn),
        "worlds_modelable": sum(study.modelable(models[c]) for c in drawn),
        "arms": table,
        "comparisons": comparisons,
        "primary": primary,
        "small_budget": small_budget(rows, d),
        "decision_loss": losses(rows, arms, worlds, d["preference"]),
    }
    shared(result, rows, d, work, stressed, models, table, output)
    print(json.dumps(primary, indent=1, default=float))


def grouped(rows, d, worlds, models, rng):
    """Primary worlds, transfer worlds and the archived case, kept apart."""
    names = {"primary": d["cases"]["verification"], "transfer": d["cases"]["transfer"]}
    result, table = {"worlds": {}, "groups": {}}, []
    for group, drawn in [*names.items(), ("archived", [d["cases"]["anchor"]])]:
        able = [c for c in drawn if study.modelable(models[c])]
        result["worlds"][group] = {
            "drawn": len(drawn),
            "searched": len(able),
            "not_calibrated": [c for c in drawn if c not in able],
        }
        result["groups"][group] = group_report(
            [r for r in rows if r["case"] in able], d, worlds, rng
        )
        table += [{"group": group, **x} for x in result["groups"][group]["arms"]]
    first = result["groups"]["primary"]["comparisons"][0]
    result["decision"] = {k: v for k, v in first.items() if k != "minutes_saved_by_case"}
    return result, table


def shared(result, rows, d, work, stressed, models, table, output):
    """Independent checks and the published tables, in the same form for any study."""
    result["measure_recheck"] = measure_recheck(rows, d, work / "rechecked.csv")
    result["stress"] = json.loads(Path(stressed).read_text())
    if "groups" in result:
        cases = {"primary": d["cases"]["verification"], "transfer": d["cases"]["transfer"]}
        cases["archived"] = [d["cases"]["anchor"]]
        limit = d["rules"]["min_resolution"]
        result["stress"] = stress_summary(result["stress"], cases, limit)
    (output / "results.json").write_text(json.dumps(result, indent=1, default=float) + "\n")
    write_csv(output / "arms.csv", table)
    flat = []
    for r in rows:
        x = r.get("final")
        flat.append(
            {k: r[k] for k in ("case", "arm", "seed", "found", "units", "programs")}
            | (
                {
                    k: v if not isinstance(v, list) else " ".join(f"{i:g}" for i in v)
                    for k, v in x.items()
                }
                if x
                else {}
            )
        )
    write_csv(output / "programs.csv", flat)
    fits = [
        {
            "case": case,
            "analyte_id": f["analyte_id"],
            **dict(zip(("ln_k0", "slope", "curvature"), f["theta"], strict=True)),
            "effective_plates": f["plates"],
            "retention_sigma_min": f["sigma_min"],
            "log_width_sigma": f["log_width_sigma"],
            "observed_runs": f["observed"],
        }
        for case, clocks in models.items()
        if study.modelable(clocks)
        for f in clocks[0]["fits"]
    ]
    write_csv(output / "nominal-fits.csv", fits, digits=12)
    write_csv(output / "control.csv", result["stress"]["control"])


if __name__ == "__main__":
    main()
