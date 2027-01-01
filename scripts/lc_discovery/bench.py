"""Plan and score the replicated LC comparison. Nothing here runs an instrument.

    python bench.py plan  PROTOCOL OUTPUT
    python bench.py score PROTOCOL RECORD

``plan`` writes the pump tables, the randomized run order and an empty peak
table. ``score`` reads the filled ``injections.csv`` and ``peaks.csv`` in RECORD
and applies the frozen rule. It needs only the Python standard library.

`measure` owns the resolution calculation. This copy lets someone at the
instrument score a record without R, and a test holds it to `measure`'s values.
"""

from __future__ import annotations

import csv
import json
import random
import statistics
import sys
from collections import defaultdict
from itertools import permutations
from pathlib import Path

RS_FACTOR = 1.1774100225154747  # sqrt(2 ln 2): resolution from FWHM
BLANK = "blank"  # an unnamed peak that the blank injection shows too
INJECTIONS = ("injection", "block", "program", "replaces", "status", "reason", "cycle_min")
PEAKS = ("injection", "compound", "time_min", "fwhm_min")


def pump_table(program: dict, pump: dict) -> list[tuple[float, float]]:
    """The gradient, then the flush, the return and the re-equilibration."""
    rows = list(zip(program["time"], program["B"], strict=True))
    first, (end, last) = rows[0][1], rows[-1]
    flushed = end + pump["flush_min"]
    back = flushed + pump["return_min"]
    rows += [(flushed, last), (back, first), (back + pump["equilibrate_min"], first)]
    return [(round(t, 2), round(b, 4)) for t, b in rows]


def cycle(program: dict, pump: dict) -> float:
    return round(pump_table(program, pump)[-1][0] + pump["autosampler_min"], 2)


def run_order(protocol: dict) -> list[tuple[int, str]]:
    """Shuffle the possible orders of a block, so none repeats until all are used."""
    design = protocol["design"]
    orders = list(permutations(protocol["programs"]))
    random.Random(design["seed"]).shuffle(orders)
    return [
        (block + 1, name)
        for block in range(design["blocks"])
        for name in orders[block % len(orders)]
    ]


def _write(path: Path, header, rows) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        out = csv.writer(stream, lineterminator="\n")
        out.writerow(header)
        out.writerows(rows)


def plan(protocol: dict, output: Path) -> None:
    pump = protocol["pump"]
    table = [
        (name, t, round(100 * (1 - b), 1), round(100 * b, 1), pump["flow_ml_min"])
        for name, program in protocol["programs"].items()
        for t, b in pump_table(program, pump)
    ]
    order = run_order(protocol)
    _write(output / "pump.csv", ("program", "time_min", "A_%", "B_%", "flow_ml_min"), table)
    _write(
        output / "injections.csv",
        INJECTIONS,
        [(i, block, name, "", "", "", "") for i, (block, name) in enumerate(order, 1)],
    )
    _write(
        output / "peaks.csv",
        PEAKS,
        [(i, c, "", "") for i in range(1, len(order) + 1) for c in protocol["compounds"]],
    )


def _read(path: Path, columns) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        missing = set(columns) - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path.name} lacks {', '.join(sorted(missing))}")
        return [{k: (row[k] or "").strip() for k in columns} for row in reader]


def _injections(protocol: dict, rows: list[dict[str, str]]) -> dict[str, dict]:
    """Check the record against the plan. No planned injection may disappear."""
    order = {str(i): entry for i, entry in enumerate(run_order(protocol), 1)}
    seen: dict[str, dict] = {}
    for row in rows:
        key = row["injection"]
        if key in seen:
            raise ValueError(f"injection {key} is recorded twice")
        if row["status"] not in ("valid", "invalid", ""):
            raise ValueError(f"injection {key}: status must be valid, invalid or blank")
        if row["status"] == "invalid" and not row["reason"]:
            raise ValueError(f"injection {key} is invalid but gives no reason")
        source = row["replaces"] or key
        if source not in order:
            raise ValueError(f"injection {key} is neither planned nor a replacement")
        if (int(row["block"]), row["program"]) != order[source]:
            raise ValueError(f"injection {key} does not match the plan for {source}")
        seen[key] = row
    lost = order.keys() - seen.keys()
    if lost:
        raise ValueError(f"planned injections missing from the record: {sorted(lost, key=int)}")
    replaced = [row["replaces"] for row in rows if row["replaces"]]
    for key in replaced:
        if seen[key]["replaces"] or seen[key]["status"] != "invalid" or replaced.count(key) > 1:
            raise ValueError(f"injection {key} cannot be replaced, or was replaced twice")
    return seen


def critical_resolution(peaks: list[tuple[str, float, float]], compounds: list[str]) -> float:
    """Lowest resolution of any neighboring pair that includes a required peak.

    A compound with no time or width of its own is not resolved, so it scores 0.
    """
    named = [name for name, _, _ in peaks]
    if any(named.count(c) != 1 for c in compounds):
        return 0.0
    ordered = sorted(peaks, key=lambda p: p[1])
    return min(
        RS_FACTOR * (b[1] - a[1]) / (a[2] + b[2])
        for a, b in zip(ordered, ordered[1:], strict=False)
        if a[0] in compounds or b[0] in compounds
    )


def verdict(values: list[float], blocks: int, rule: dict) -> dict:
    """Pass, fail or inconclusive for one program's valid injections."""
    limit = rule["min_resolution"]
    below = sum(v < limit for v in values)
    out = {"injections": len(values), "below_limit": below, "resolution": values}
    if len(values) < blocks:
        return {**out, "verdict": "inconclusive", "why": "too few valid injections"}
    mean, sd = statistics.fmean(values), statistics.stdev(values)
    bound = mean - rule["tolerance_factor"] * sd
    out |= {"mean": mean, "sd": sd, "lower_bound": bound}
    if below >= rule["failures_to_reject"]:
        return {**out, "verdict": "fail", "why": "too many injections below the limit"}
    if bound >= limit:
        return {**out, "verdict": "pass", "why": "the lower bound clears the limit"}
    return {**out, "verdict": "inconclusive", "why": "the lower bound is below the limit"}


def conclude(programs: dict[str, dict], candidates: list[str]) -> str:
    working = [name for name in candidates if programs[name]["verdict"] == "pass"]
    if len(working) == len(candidates):
        return "Both gradients work. Use the one with the shorter measured cycle."
    if working:
        return f"Only {working[0]} is shown to work. Use it."
    return "Neither gradient is shown to work. Adopt neither."


def score(protocol: dict, record: Path) -> dict:
    blocks, rule = protocol["design"]["blocks"], protocol["rule"]
    compounds = protocol["compounds"]
    injections = _injections(protocol, _read(record / "injections.csv", INJECTIONS))
    found = defaultdict(list)
    for row in _read(record / "peaks.csv", PEAKS):
        if row["injection"] not in injections:
            raise ValueError(f"peak recorded for unknown injection {row['injection']}")
        if row["time_min"] and row["fwhm_min"]:
            time, width = float(row["time_min"]), float(row["fwhm_min"])
            if not (time > 0 and width > 0):
                raise ValueError(f"injection {row['injection']}: time and width must be positive")
            found[row["injection"]].append((row["compound"], time, width))

    programs, cycles = {}, defaultdict(dict)
    for name in protocol["programs"]:
        valid = [
            k for k, r in injections.items() if r["program"] == name and r["status"] == "valid"
        ]
        own = {k: [p for p in found[k] if p[0] != BLANK] for k in valid}
        programs[name] = verdict(
            [critical_resolution(own[k], compounds) for k in valid], blocks, rule
        )
        programs[name]["with_blank_peaks"] = [
            critical_resolution(found[k], compounds) for k in valid
        ]
        for k in valid:
            if injections[k]["cycle_min"]:
                cycles[name][injections[k]["block"]] = float(injections[k]["cycle_min"])

    times = defaultdict(list)
    check = protocol["design"]["drift_check"]
    for k, row in injections.items():
        if row["program"] == check and row["status"] == "valid":
            for compound, time, _ in found[k]:
                times[compound].append(time)
    spread = {c: max(t) - min(t) for c, t in times.items() if c in compounds}

    candidates = [n for n, p in protocol["programs"].items() if p["role"] == "candidate"]
    change = protocol["design"]["time_saved"]
    old, new = cycles[change["from"]], cycles[change["to"]]
    saved = [old[block] - new[block] for block in old.keys() & new.keys()]
    return {
        "protocol": protocol["protocol"],
        "programs": programs,
        "conclusion": conclude(programs, candidates),
        "cycle_saved_min": statistics.median(saved) if saved else None,
        "drift": {
            "range_min": spread,
            "exceeded": any(v > rule["drift_range_min"] for v in spread.values()),
        },
        "not_valid": [
            {k: r[k] for k in ("injection", "program", "status", "reason")}
            for r in injections.values()
            if r["status"] != "valid"
        ],
    }


def main() -> None:
    if len(sys.argv) != 4 or sys.argv[1] not in ("plan", "score"):
        sys.exit(__doc__)
    protocol = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    folder = Path(sys.argv[3])
    if sys.argv[1] == "plan":
        plan(protocol, folder)
    else:
        print(json.dumps(score(protocol, folder), indent=2))


if __name__ == "__main__":
    main()
