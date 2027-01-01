"""Pick the programs that go to the stress tests and to ``recheck.R``.

    python select_programs.py DECLARATION WORK

Writes ``stress.json``, ``recheck.csv`` and ``space.json``. The column model
is slow, so it checks the first repeat of the main arms in every case. A
declaration may name its own arms under ``checked``.
"""

import csv
import json
import sys
from pathlib import Path

import study

MAIN = ("fixed-7x", "flexible-7x")
ALSO = ("open-support", "nominal-only", "coarse-model")


def main():
    d, _ = study.load(sys.argv[1])
    checked = d.get("checked", {"main": MAIN, "also": ALSO})
    main_arms, also = tuple(checked["main"]), tuple(checked["also"])
    work = Path(sys.argv[2])
    rows = json.loads((work / "verified-verification.json").read_text())["rows"]
    chosen = [r for r in rows if r["found"] and r["arm"] in main_arms + also]
    items = [
        {
            **{k: r[k] for k in ("case", "arm", "seed")},
            "time": r["final"]["time"],
            "B": r["final"]["B"],
            "column": r["seed"] == 0 and r["arm"] in main_arms,
        }
        for r in chosen
    ]
    (work / "stress.json").write_text(json.dumps(items))
    with open(work / "recheck.csv", "w", newline="") as stream:
        out = csv.writer(stream, lineterminator="\n")
        out.writerow(["case", "program_id", "time", "B"])
        for x in items:
            for t, b in zip(x["time"], x["B"], strict=True):
                out.writerow([x["case"], f"{x['arm']}/{x['seed']}", t, b])
    (work / "space.json").write_text(json.dumps(d["space"] | d["recheck_space"]))


if __name__ == "__main__":
    main()
