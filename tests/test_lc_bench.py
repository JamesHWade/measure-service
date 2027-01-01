"""The bench plan matches its protocol, and scoring follows the frozen rule.

Every record here is invented. No instrument has run this protocol.
"""

from __future__ import annotations

import csv
import importlib.util
import json
from itertools import permutations
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
FOLDER = REPOSITORY / "docs" / "reference-data" / "lc-bench"

spec = importlib.util.spec_from_file_location(
    "lc_bench", REPOSITORY / "scripts" / "lc_discovery" / "bench.py"
)
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


@pytest.fixture(scope="module")
def protocol() -> dict:
    return json.loads((FOLDER / "protocol.json").read_text())


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def _save(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        out = csv.DictWriter(stream, rows[0].keys())
        out.writeheader()
        out.writerows(rows)


def _spaced(compounds: list[str], resolution: float) -> list[tuple[str, float, float]]:
    """Equal widths, with the first pair at the given resolution."""
    times = [1.0, 1.0 + resolution * 0.1 / bench.RS_FACTOR]
    times += [times[1] + 0.5 * i for i in range(1, len(compounds) - 1)]
    return [(c, t, 0.05) for c, t in zip(compounds, times, strict=True)]


@pytest.fixture
def record(protocol: dict, tmp_path: Path):
    """Write an invented record. ``resolution`` maps a program to six values."""

    def write(resolution: dict[str, list[float]], edit=None) -> dict:
        bench.plan(protocol, tmp_path)
        injections, peaks = _rows(tmp_path / "injections.csv"), []
        used = {name: iter(values) for name, values in resolution.items()}
        for row in injections:
            row["status"] = "valid"
            row["cycle_min"] = bench.cycle(protocol["programs"][row["program"]], protocol["pump"])
            values = used.get(row["program"], iter(()))
            for c, t, w in _spaced(protocol["compounds"], next(values, 3.0)):
                peaks.append(
                    {"injection": row["injection"], "compound": c, "time_min": t, "fwhm_min": w}
                )
        if edit:
            injections, peaks = edit(injections, peaks)
        _save(tmp_path / "injections.csv", injections)
        _save(tmp_path / "peaks.csv", peaks)
        return bench.score(protocol, tmp_path)

    return write


STEADY = [1.80, 1.82, 1.78, 1.81, 1.79, 1.80]


def test_published_plan_comes_from_the_protocol(protocol: dict, tmp_path: Path) -> None:
    bench.plan(protocol, tmp_path)
    for name in ("pump.csv", "injections.csv", "peaks.csv"):
        assert (tmp_path / name).read_bytes() == (FOLDER / name).read_bytes()
    assert not any(row["status"] for row in _rows(FOLDER / "injections.csv"))
    assert not any(row["time_min"] for row in _rows(FOLDER / "peaks.csv"))


def test_every_order_is_used_once(protocol: dict) -> None:
    order = bench.run_order(protocol)
    blocks = [tuple(n for b, n in order if b == i) for i in range(1, 7)]
    assert sorted(blocks) == sorted(permutations(protocol["programs"]))


def test_pump_tables_keep_the_programs_and_reequilibrate_alike(protocol: dict) -> None:
    pump = protocol["pump"]
    for program in protocol["programs"].values():
        table = bench.pump_table(program, pump)
        assert table[: len(program["time"])] == list(
            zip(program["time"], program["B"], strict=True)
        )
        assert table[-1][1] == program["B"][0]
        assert bench.cycle(program, pump) == pytest.approx(program["time"][-1] + 11.25)


def test_scouting_starts_with_the_runs_that_show_the_early_peak() -> None:
    tables: dict[tuple[int, str], list[dict[str, str]]] = {}
    for row in _rows(FOLDER / "scouting.csv"):
        tables.setdefault((int(row["order"]), row["stage"]), []).append(row)
    assert [order for order, _ in tables] == list(range(1, 31))
    first = [rows for (_, stage), rows in tables.items() if stage == "first 17"]
    assert len(first) == 17
    assert [float(rows[0]["B_%"]) < 23.6 for rows in first] == [True] * 10 + [False] * 7
    for rows in tables.values():
        times = [float(row["time_min"]) for row in rows]
        assert times == sorted(set(times))
        assert rows[0]["B_%"] == rows[-1]["B_%"]


def test_predictions_cover_the_protocol(protocol: dict) -> None:
    summary = {r["program"]: r for r in _rows(FOLDER / "predicted-resolution.csv")}
    assert list(summary) == list(protocol["programs"])
    for row in summary.values():
        assert float(row["resolution_q05"]) <= float(row["resolution_q95"])
    peaks = _rows(FOLDER / "predicted-peaks.csv")
    for name, program in protocol["programs"].items():
        named = {r["analyte_id"]: r for r in peaks if r["program"] == name}
        assert named.keys() == {*protocol["compounds"], "unnamed early peak"}
        end = program["time"][-1]
        assert all(float(r["retention_time"]) < end for r in named.values())


def test_steady_programs_pass_and_report_the_time_saved(protocol: dict, record) -> None:
    result = record({"three-ramp": STEADY, "ramp-hold": STEADY})
    assert result["programs"]["three-ramp"]["verdict"] == "pass"
    assert result["conclusion"].startswith("Both gradients work")
    ends = [protocol["programs"][n]["time"][-1] for n in ("three-ramp", "ramp-hold")]
    assert result["cycle_saved_min"] == pytest.approx(ends[0] - ends[1])
    assert not result["drift"]["exceeded"]


def test_time_saved_follows_the_gradients_the_protocol_names(
    protocol: dict, record, tmp_path: Path
) -> None:
    saved = record({"three-ramp": STEADY, "ramp-hold": STEADY})["cycle_saved_min"]
    named = {"from": "ramp-hold", "to": "three-ramp"}
    turned = {**protocol, "design": {**protocol["design"], "time_saved": named}}
    assert bench.score(turned, tmp_path)["cycle_saved_min"] == pytest.approx(-saved)


def test_resolution_matches_measure_on_an_archived_run(protocol: dict) -> None:
    """Values from ``measure_separation_objectives()`` at measure commit 8ba9c8b."""
    peaks = [  # Experiment_128, Zenodo 22109729, CC BY 4.0
        ("Terpyridine", 0.9765833333, 0.03666666667),
        ("2-Bromo-5-chloropyridine", 6.016583333, 0.1),
        ("4-Bromo-2-nitrobenzoic acid", 3.46325, 0.1233333333),
        ("1-(p-Toluenesulfonyl)pyrrole-2-boronic acid MIDA ester", 9.486583333, 0.1366666667),
        ("3,6-Dimethylcarbazole", 10.72325, 0.02333333333),
        ("1,3,5-Trimethoxybenzene", 7.91325, 0.1233333333),
        ("3-Chloro-benzo[B]thiophene-2-carboxylic acid", 10.03658333, 0.03),
        ("unnamed", 0.55325, 0.0974478967),
        ("unnamed", 0.6265833333, 0.0392200179),
        ("unnamed", 0.8899166667, 0.0579611001),
    ]
    named = [p for p in peaks if p[0] != "unnamed"]
    compounds = protocol["compounds"]
    assert bench.critical_resolution(named, compounds) == pytest.approx(3.8854530743, abs=1e-6)
    assert bench.critical_resolution(peaks, compounds) == pytest.approx(1.0783536951, abs=1e-6)


def test_scatter_near_the_limit_is_inconclusive(record) -> None:
    result = record({"three-ramp": STEADY, "ramp-hold": [1.52, 1.60, 1.55, 1.70, 1.58, 1.65]})
    assert result["programs"]["ramp-hold"]["below_limit"] == 0
    assert result["programs"]["ramp-hold"]["verdict"] == "inconclusive"
    assert result["conclusion"] == "Only three-ramp is shown to work. Use it."


def test_three_failures_reject_and_two_do_not(record) -> None:
    result = record(
        {"three-ramp": [1.4, 1.4, 1.4, 1.8, 1.8, 1.8], "ramp-hold": [1.4, 1.4, 1.8, 1.8, 1.8, 1.8]}
    )
    assert result["programs"]["three-ramp"]["verdict"] == "fail"
    assert result["programs"]["ramp-hold"]["verdict"] == "inconclusive"


def test_a_merged_or_missing_compound_counts_as_unresolved(protocol: dict, record) -> None:
    def merge(injections, peaks):
        first = next(r["injection"] for r in injections if r["program"] == "three-ramp")
        lost = protocol["compounds"][3]
        for row in peaks:
            if row["injection"] == first and row["compound"] == lost:
                row["time_min"] = row["fwhm_min"] = ""
        return injections, peaks

    slow = record({"three-ramp": STEADY, "ramp-hold": STEADY}, merge)["programs"]["three-ramp"]
    assert slow["resolution"][0] == 0
    assert slow["below_limit"] == 1
    assert slow["verdict"] == "inconclusive"


@pytest.mark.parametrize(("label", "counts"), [("unnamed", True), ("blank", False)])
def test_an_unnamed_peak_counts_unless_the_blank_shows_it(record, label, counts) -> None:
    def add(injections, peaks):
        extra = [
            {"injection": r["injection"], "compound": label, "time_min": 0.95, "fwhm_min": 0.05}
            for r in injections
            if r["program"] == "ramp-hold"
        ]
        return injections, peaks + extra

    fast = record({"three-ramp": STEADY, "ramp-hold": STEADY}, add)["programs"]["ramp-hold"]
    assert fast["with_blank_peaks"] == pytest.approx([bench.RS_FACTOR * 0.5] * 6)
    assert fast["resolution"] == (fast["with_blank_peaks"] if counts else pytest.approx(STEADY))
    assert fast["verdict"] == ("fail" if counts else "pass")


def test_a_failed_injection_stays_in_the_record(record) -> None:
    def fail(injections, peaks):
        row = next(r for r in injections if r["program"] == "three-ramp")
        row |= {"status": "invalid", "reason": "pressure trip"}
        return injections, peaks

    result = record({"three-ramp": STEADY, "ramp-hold": STEADY}, fail)
    assert result["programs"]["three-ramp"]["verdict"] == "inconclusive"
    assert result["programs"]["three-ramp"]["injections"] == 5
    assert [r["reason"] for r in result["not_valid"]] == ["pressure trip"]


def test_one_replacement_restores_the_planned_count(record) -> None:
    def replace(injections, peaks):
        row = next(r for r in injections if r["program"] == "three-ramp")
        new = {**row, "injection": "19", "replaces": row["injection"]}
        moved = [{**p, "injection": "19"} for p in peaks if p["injection"] == row["injection"]]
        row |= {"status": "invalid", "reason": "pressure trip"}
        return [*injections, new], peaks + moved

    result = record({"three-ramp": STEADY, "ramp-hold": STEADY}, replace)
    assert result["programs"]["three-ramp"]["verdict"] == "pass"
    assert len(result["not_valid"]) == 1


def test_drift_is_reported(record) -> None:
    def move(injections, peaks):
        last = [r["injection"] for r in injections if r["program"] == "past-rejection"][-1]
        for row in peaks:
            if row["injection"] == last:
                row["time_min"] += 0.06
        return injections, peaks

    assert record({"three-ramp": STEADY, "ramp-hold": STEADY}, move)["drift"]["exceeded"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda i, p: (i[1:], p), "missing from the record"),
        (lambda i, p: ([*i, i[0]], p), "recorded twice"),
        (lambda i, p: ([{**i[0], "status": "invalid"}, *i[1:]], p), "gives no reason"),
        (lambda i, p: ([{**i[0], "block": "2"}, *i[1:]], p), "does not match the plan"),
        (lambda i, p: ([*i, {**i[0], "injection": "19"}], p), "neither planned"),
        (lambda i, p: ([*i, {**i[0], "injection": "19", "replaces": "1"}], p), "cannot be"),
        (lambda i, p: (i, [*p, {**p[0], "injection": "40"}]), "unknown injection"),
    ],
)
def test_a_record_that_departs_from_the_plan_is_refused(record, change, message) -> None:
    with pytest.raises(ValueError, match=message):
        record({}, change)
