"""Write pump tables for scouting a new column, from the archived gradients.

    python scouting_plan.py CASE_FOLDER PROTOCOL OUTPUT.csv

CASE_FOLDER is a prepare_bench.R folder with all 30 scouting gradients. The first
17 are the ten that start below 23.6% acetonitrile and every third of the rest,
as ``prepare_bench.R ... short`` keeps them.
"""

import csv
import json
import sys
from pathlib import Path

from bench import pump_table

LOW_START = 0.236


def plan(knots: list[dict[str, str]], pump: dict) -> list[tuple]:
    runs: dict[str, list[tuple[float, float]]] = {}
    for row in knots:
        runs.setdefault(row["run_id"], []).append((float(row["time"]), float(row["B"])))
    names = sorted(runs, key=lambda name: int(name.rsplit("_", 1)[1]))
    low = [n for n in names if runs[n][0][1] < LOW_START]
    rest = [n for n in names if runs[n][0][1] >= LOW_START]
    first = low + rest[::3]
    rows = []
    for number, name in enumerate(first + [n for n in rest if n not in first], 1):
        time, fraction = zip(*runs[name], strict=True)
        program = {"time": [round(t, 2) for t in time], "B": [round(b, 3) for b in fraction]}
        stage = "first 17" if name in first else "only if needed"
        rows += [
            (number, stage, name, t, round(100 * (1 - b), 1), round(100 * b, 1))
            for t, b in pump_table(program, pump)
        ]
    return rows


def main() -> None:
    folder, protocol, output = sys.argv[1:]
    with (Path(folder) / "methods.csv").open(newline="", encoding="utf-8") as stream:
        knots = list(csv.DictReader(stream))
    pump = json.loads(Path(protocol).read_text(encoding="utf-8"))["pump"]
    with open(output, "w", newline="", encoding="utf-8") as stream:
        out = csv.writer(stream, lineterminator="\n")
        out.writerow(("order", "stage", "archived_run", "time_min", "A_%", "B_%"))
        out.writerows(plan(knots, pump))


if __name__ == "__main__":
    main()
