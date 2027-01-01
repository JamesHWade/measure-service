"""Post hoc check: does the shared seed of the search draws change the answer?

    python draw_seed.py prepare DECLARATION SEED CHANGED.json
    python study.py search CHANGED.json WORK --arms fixed-7x fixed-plus-rhrh-7x \\
        fixed-7x-first-margin
    python study.py verify CHANGED.json WORK
    python draw_seed.py summarize CHANGED.json WORK OUTPUT_DIR

Every case uses the same random numbers for its search draws, so one seed can
favor or neglect a clock everywhere at once. Resampling cases cannot show that.
WORK needs the cases, models, laws and truth of the study itself.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import problem as pb
import report
import study

KEEP = ("accepted", "accepted_first_rule", "accepted_strict_rule", "true_pass", "cycle_min")
RATES = ("quadratic_rate", "neue_kuss_rate", "true_rate")


def prepare(declaration, seed, output):
    d, _ = study.load(declaration)
    d["status"] = (
        "post hoc check: only the seed of the search draws differs from the frozen declaration"
    )
    d["seeds"]["development_draws"] = int(seed)
    d["cases"]["transfer"] = {}
    Path(output).write_text(json.dumps(d, indent=1))


def clock_counts(d, models, seed):
    """Search draws at each assumed hold-up time, in cases that have all five."""
    case = next(
        c for c in models if study.modelable(models[c]) and len(study.usable(models[c])) == 5
    )
    out = {}
    for size in (32, d["budget"]["sets"]):
        draws = pb.ensemble(
            study.usable(models[case]), "quadratic", size, seed, d["rules"]["dwell_sd_min"], True
        )
        out[size] = dict(sorted(Counter(f"{t:.2f}" for t in np.asarray(draws.t0)).items()))
    return out


def summarize(declaration, work, output):
    d, digest = study.load(declaration)
    work, output = Path(work), Path(output)
    verified = json.loads((work / "verified-verification.json").read_text())
    if verified["declaration"] != digest:
        sys.exit("the verified searches belong to another declaration")
    rows = [r for r in verified["rows"] if r["case"] in d["cases"]["verification"]]
    worlds = json.loads((work / "truth.json").read_text())
    models = json.loads((work / "models.json").read_text())["cases"]
    frozen = json.loads((output / "declaration.json").read_text())
    rule, rng = d["decision_rule"], np.random.default_rng(d["seeds"]["bootstrap"])
    arms = [a for a in d["arms"] if any(r["arm"] == a for r in rows)]
    first, second = d["comparisons"][0]
    compared = report.paired(rows, first, second, rule, rng)
    compared |= report.false_accept_change(rows, first, second, rule, rng)
    compared |= report.decide(compared, rule) | report.tails(compared, rule, rng)
    seeds = {
        "frozen": frozen["seeds"]["development_draws"],
        "check": d["seeds"]["development_draws"],
    }
    result = {
        "status": d["status"],
        "seeds": seeds,
        "draws_by_hold_up_min": {k: clock_counts(d, models, s) for k, s in seeds.items()},
        "arms": [report.summary(rows, a, worlds) for a in arms],
        "comparison": compared,
        "acceptance_rules": report.acceptance_rules(rows, arms, d["acceptance_rules"]),
    }
    (output / "draw-seed-check.json").write_text(json.dumps(result, indent=1, default=float) + "\n")
    table = [
        {k: r[k] for k in ("case", "arm", "seed", "found")}
        | ({k: r["final"][k] for k in KEEP + RATES} if r["found"] else {})
        for r in rows
    ]
    report.write_csv(output / "draw-seed-check.csv", table)
    print(json.dumps({k: v for k, v in compared.items() if k != "minutes_saved_by_case"}, indent=1))


if __name__ == "__main__":
    {"prepare": prepare, "summarize": summarize}[sys.argv[1]](*sys.argv[2:])
