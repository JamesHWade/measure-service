"""Aggregate verified searches into the tables the write-up quotes.

    python report.py DECLARATION WORK STRESS.json OUTPUT_DIR

Cases are the unit of comparison. Repeats of one case are summarized first,
so a case with many successful repeats does not count more than another.
"""

from __future__ import annotations

import csv
import json
import sys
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


def write_csv(path, rows):
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with open(path, "w", newline="") as stream:
        out = csv.DictWriter(stream, keys, lineterminator="\n")
        out.writeheader()
        for r in rows:
            out.writerow({k: round(v, 5) if isinstance(v, float) else v for k, v in r.items()})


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
    table = [summary(rows, a, worlds) for a in arms]
    rng = np.random.default_rng(d["seeds"]["bootstrap"])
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
        "stress": json.loads(Path(stressed).read_text()),
    }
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
    print(json.dumps(primary, indent=1, default=float))


if __name__ == "__main__":
    main()
