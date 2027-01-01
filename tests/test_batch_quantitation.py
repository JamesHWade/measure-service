"""Whole-batch external calibration over frozen chromatogram inputs."""

from __future__ import annotations

import asyncio
import csv
import json
import math
import os
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import ValidationError

from measure_service import batch_quantitation, batches
from measure_service.analysis_models import Dataset
from measure_service.batch_quantitation import BatchQuantitationMethod, quantify_batch
from measure_service.server import register_dataset
from measure_service.storage import connect, sha256

ROLES = ("standard", "standard", "standard", "blank", "qc", "unknown")
NOMINAL = {0: 1.0, 1: 2.0, 2: 4.0, 4: 3.0}


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "store"))


def _trace(index: int, **changes) -> dict:
    return {
        "trace_id": f"trace-{index}",
        "sample_id": f"sample-{index}",
        "injection_id": f"injection-{index}",
        "channel": "UV 254 nm",
        "separation": "LC",
        "detector": "UV",
        "axis_unit": "min",
        "signal_unit": "mAU",
        "axis": [4.0, 5.0, 6.0],
        "signal": [0.0, 1.0, 0.0],
    } | changes


def _batch(roles=ROLES, method=None, changes=None, owner="owner") -> str:
    traces = [_trace(i, **(changes or {}).get(i, {})) for i in range(len(roles))]
    dataset = register_dataset(owner, Dataset(title="Synthetic batch", traces=traces))
    created = batches.create_batch(
        owner,
        {
            "title": "Calibration batch",
            "method": {"min_prominence": 0.5} | (method or {}),
            "inputs": [
                {"dataset_id": dataset["dataset_id"], "trace_id": f"trace-{i}", "role": role}
                for i, role in enumerate(roles)
            ],
        },
        "create",
    )
    return created["batch_id"]


def _method(nominal=NOMINAL, dilution=None, **changes) -> BatchQuantitationMethod:
    dilution = dilution or {}
    return BatchQuantitationMethod.model_validate(
        {
            "analyte": "Compound A",
            "concentration_unit": "mg/L",
            "calibration_revision": "cal-1",
            "retention_window": [4.5, 5.5],
            "injections": [
                {
                    "ordinal": i,
                    "nominal_concentration": nominal.get(i),
                    "dilution_factor": dilution.get(i, 1),
                }
                for i in sorted({*nominal, *dilution})
            ],
            "standards_use_same_area_basis": True,
        }
        | changes
    )


def _worker(seen=None, outcomes=None, drop=0, calibration=None):
    outcomes = outcomes or {}
    fitted = {"lower_limit": 1, "upper_limit": 4, "lowest_standard": 1, "highest_standard": 4}

    def run(payload):
        if seen is not None:
            seen.append(payload)
        items = payload["method"]["injections"]
        return {
            "calibration": fitted | (calibration or {}),
            "injections": [
                {
                    "ordinal": item["ordinal"],
                    "outcome": outcomes.get(item["ordinal"], ("ok", None))[0],
                    "acceptance": outcomes.get(item["ordinal"], ("ok", None))[1],
                    "peak_area": 1.0,
                }
                for item in items[: len(items) - drop]
            ],
            "warnings": [],
            "notes": [],
        }

    return run


def _unexpected_worker(payload):
    raise AssertionError("R must not start for an invalid request")


def test_frozen_inputs_and_settings_reach_the_worker_and_rows_keep_their_sources():
    batch_id, seen = _batch(), []
    result = quantify_batch("owner", batch_id, _method(dilution={5: 10}), worker=_worker(seen))
    (payload,) = seen
    assert payload["integration"]["min_prominence"] == 0.5
    assert [x["signal"] for x in payload["traces"]] == [[0.0, 1.0, 0.0]] * 6
    assert [x["role"] for x in payload["method"]["injections"]] == list(ROLES)
    assert payload["method"]["injections"][5]["dilution_factor"] == 10

    manifest = batches.get_batch("owner", batch_id)
    assert result["provenance"]["batch_manifest_sha256"] == manifest["manifest_sha256"]
    assert result["units"] == {
        "axis": "min",
        "signal": "mAU",
        "area": "mAU * min",
        "concentration": "mg/L",
    }
    for i, row in enumerate(result["injections"]):
        source = manifest["manifest"]["inputs"][i]
        assert row["ordinal"] == i and row["sample_id"] == f"sample-{i}"
        assert row["dataset_sha256"] == source["dataset_sha256"]
        assert row["analysis_id"] is None
    digest = result.pop("result_sha256")
    assert digest == sha256(result)
    assert result["retained"] is False


def test_the_calculation_stores_nothing_and_leaves_the_batch_revision_alone():
    batch_id = _batch()
    before = batches.get_batch("owner", batch_id)
    quantify_batch("owner", batch_id, _method(), worker=_worker())
    assert batches.get_batch("owner", batch_id) == before
    with connect() as con:
        assert con.execute("SELECT COUNT(*) FROM analyses").fetchone()[0] == 0


def test_failed_standards_and_controls_are_named_in_a_warning():
    outcomes = {4: ("qc_fail", "fail"), 3: ("blank_ok", "pass"), 0: ("missing_peak", "fail")}
    result = quantify_batch("owner", _batch(), _method(), worker=_worker(outcomes=outcomes))
    assert result["outcome_counts"] == {"blank_ok": 1, "missing_peak": 1, "ok": 3, "qc_fail": 1}
    (warning,) = result["warnings"]
    assert "0, 4." in warning and "still calculated" in warning


@pytest.mark.parametrize("lost", [{"lowest_standard": 2}, {"highest_standard": 2}])
def test_limits_beyond_the_fitted_standards_add_a_warning(lost):
    batch_id, method = _batch(), _method(lower_limit=1, upper_limit=4)
    assert quantify_batch("owner", batch_id, method, worker=_worker())["warnings"] == []
    result = quantify_batch("owner", batch_id, method, worker=_worker(calibration=lost))
    (warning,) = result["warnings"]
    assert "may be extrapolated" in warning


def test_a_worker_response_with_missing_rows_is_rejected():
    with pytest.raises(ValueError, match="unexpected set of injections"):
        quantify_batch("owner", _batch(), _method(), worker=_worker(drop=1))


def test_another_owner_cannot_quantify_the_batch():
    with pytest.raises(ValueError, match="not found or is not accessible"):
        quantify_batch("other", _batch(), _method(), worker=_unexpected_worker)


def test_changed_source_data_is_rejected():
    batch_id = _batch()
    with connect() as con:
        payload = con.execute("SELECT payload FROM datasets").fetchone()[0]
        con.execute("UPDATE datasets SET payload=?", (payload.replace("1.0", "9.0"),))
    with pytest.raises(ValueError, match="digest no longer matches"):
        quantify_batch("owner", batch_id, _method(), worker=_unexpected_worker)


@pytest.mark.parametrize(
    ("batch", "method", "message"),
    [
        ({"method": {"baseline": "als"}}, {}, "ALS baseline or smoothing"),
        ({"method": {"smoothing": "gaussian"}}, {}, "ALS baseline or smoothing"),
        ({"method": {"overlap": "emg"}}, {}, "fits overlapping peaks"),
        ({"changes": {5: {"signal_unit": "AU"}}}, {}, "same signal_unit"),
        ({"changes": {5: {"channel": "UV 280 nm"}}}, {}, "same channel"),
        ({"changes": {i: {"separation": "SEC"} for i in range(6)}}, {}, "does not support SEC"),
        (
            {"changes": {5: {"axis": [4.6, 5.0, 6.0]}, 3: {"axis": [4.0, 5.0, 5.4]}}},
            {},
            "beyond the recorded signal for batch items: 3, 5",
        ),
        ({"roles": (*ROLES[:5], "reference")}, {}, "item 5 has the role 'reference'"),
        ({}, {"nominal": NOMINAL | {9: 1.0}}, "not in this batch: 9"),
        ({}, {"nominal": {0: 1.0, 1: 2.0, 2: 4.0}}, r"item 4 \(qc\) needs a nominal"),
        ({}, {"nominal": {1: 2.0, 2: 4.0, 4: 3.0}}, r"item 0 \(standard\) needs a nominal"),
        ({}, {"nominal": NOMINAL | {4: 0.0}}, r"item 4 \(qc\) needs a positive"),
        ({}, {"nominal": NOMINAL | {3: 0.0}}, r"item 3 \(blank\) cannot have a nominal"),
        ({}, {"nominal": NOMINAL | {5: 2.0}}, r"item 5 \(unknown\) cannot have a nominal"),
        ({}, {"dilution": {0: 2}}, r"item 0 \(standard\) cannot have a dilution"),
        ({}, {"nominal": NOMINAL | {1: 1.0}}, "three distinct standard"),
        ({}, {"nominal": NOMINAL | {0: 0.0}, "weighting": "1/x"}, "requires positive standard"),
        ({}, {"lower_limit": 0.5}, "lower_limit must be at least the lowest standard"),
        ({}, {"lower_limit": 4}, "lower_limit must be at least .* and below the highest"),
        ({}, {"upper_limit": 4.1}, "upper_limit must be above .* no higher than the highest"),
        ({}, {"upper_limit": 1}, "upper_limit must be above the lowest positive"),
    ],
)
def test_unsupported_requests_fail_before_r_starts(batch, method, message):
    with pytest.raises(ValueError, match=message):
        quantify_batch("owner", _batch(**batch), _method(**method), worker=_unexpected_worker)


@pytest.mark.parametrize(
    "changes",
    [
        {"retention_window": [5.5, 4.5]},
        {"retention_window": [5.0]},
        {"lower_limit": 4, "upper_limit": 2},
        {"analyte": " "},
        {"standards_use_same_area_basis": False},
        {"injections": [{"ordinal": 0, "nominal_concentration": 1}] * 3},
        {"weighting": "1/y"},
    ],
)
def test_method_schema_rejects_inconsistent_declarations(changes):
    with pytest.raises(ValidationError):
        _method(**changes)


def _reference_batch(r_command: str, directory: Path) -> tuple[list[dict], list[dict], dict]:
    """Read measure's installed control batch and its direct result."""
    script = """
    path <- function(x) system.file("extdata", x, package = "measure", mustWork = TRUE)
    out <- commandArgs(TRUE)[[1]]
    invisible(file.copy(path("lc_batch_control.csv"), file.path(out, "data.csv")))
    invisible(file.copy(path("lc_batch_manifest.csv"), file.path(out, "manifest.csv")))
    names <- c("sample_id", "injection_id", "channel_id", "channel_name", "curve_id",
      "axis_name", "axis_unit", "value_name", "value_unit", "location", "value")
    record <- measure::read_measure_record_delim(path("lc_batch_control.csv"),
      stats::setNames(names, names), source_id = "control")
    batch <- measure::measure_quantify_batch(record, utils::read.csv(path("lc_batch_manifest.csv")),
      window = c(4.8, 5.6), analyte = "caffeine_control", conc_unit = "mg/L",
      min_prominence = 1)
    cat(jsonlite::toJSON(list(rows = as.data.frame(batch$results), lloq = batch$method$lloq,
      uloq = batch$method$uloq, blank = batch$method$blank_max_area),
      auto_unbox = TRUE, na = "null", digits = 16))
    """
    environment = {name: value for name, value in os.environ.items() if name != "R_HOME"}
    completed = subprocess.run(
        [r_command, "--vanilla", "--slave", "-e", script, "--args", str(directory)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    points, manifest = (
        list(csv.DictReader((directory / name).open(newline="", encoding="utf-8")))
        for name in ("data.csv", "manifest.csv")
    )
    return points, manifest, json.loads(completed.stdout)


@pytest.mark.r_backend
def test_reference_batch_matches_measure_and_an_independent_fit(tmp_path):
    r_command = os.environ.get("MEASURE_MCP_TEST_R")
    if not r_command:
        pytest.skip("set MEASURE_MCP_TEST_R to run the R-backed batch")
    points, manifest, direct = _reference_batch(r_command, tmp_path)
    traces = []
    for row in manifest:
        curve = [p for p in points if p["injection_id"] == row["injection_id"]]
        traces.append(
            {
                "trace_id": row["injection_id"],
                "sample_id": curve[0]["sample_id"],
                "injection_id": row["injection_id"],
                "channel": curve[0]["channel_name"],
                "separation": "LC",
                "detector": "UV",
                "axis_unit": curve[0]["axis_unit"],
                "signal_unit": curve[0]["value_unit"],
                "axis": [float(p["location"]) for p in curve],
                "signal": [float(p["value"]) for p in curve],
            }
        )
    declared = [
        {
            "ordinal": i,
            "nominal_concentration": float(row["nominal_conc"]) if row["nominal_conc"] else None,
            "dilution_factor": float(row["dilution_factor"]),
        }
        for i, row in enumerate(manifest)
    ]
    environment = dict(
        os.environ, MEASURE_MCP_R=r_command, MEASURE_MCP_DATA_DIR=str(tmp_path / "service")
    )
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "measure_service"], env=environment
    )

    async def exercise():
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()

            async def call(name, arguments):
                response = await client.call_tool(name, arguments)
                assert not response.isError, response.content
                return response.structuredContent

            dataset = await call(
                "measurement_register_dataset",
                {"dataset": {"title": "Simulated control batch", "traces": traces}},
            )
            batch = await call(
                "measurement_create_chromatogram_batch",
                {
                    "batch": {
                        "title": "Simulated control batch",
                        "method": {"min_prominence": 1},
                        "inputs": [
                            {
                                "dataset_id": dataset["dataset_id"],
                                "trace_id": row["injection_id"],
                                "role": row["injection_type"],
                            }
                            for row in manifest
                        ],
                    },
                    "idempotency_key": "reference",
                },
            )
            run = await call(
                "measurement_run_chromatogram_batch",
                {
                    "batch_id": batch["batch_id"],
                    "idempotency_key": "first",
                    "expected_revision": 1,
                },
            )
            assert run["batch_id"] == batch["batch_id"]
            arguments = {
                "batch_id": batch["batch_id"],
                "method": {
                    "analyte": "caffeine_control",
                    "concentration_unit": "mg/L",
                    "calibration_revision": "control",
                    "retention_window": [4.8, 5.6],
                    "injections": declared,
                    "standards_use_same_area_basis": True,
                },
            }
            first = await call("measurement_quantify_chromatogram_batch", arguments)
            again = await call("measurement_quantify_chromatogram_batch", arguments)
            save = arguments | {"idempotency_key": "save"}
            saved = await call("measurement_save_batch_quantitation", save)
            assert await call("measurement_save_batch_quantitation", save) == saved
            listed = await call(
                "measurement_list_batch_quantitations", {"batch_id": batch["batch_id"]}
            )
            assert [x["quantitation_id"] for x in listed["items"]] == [saved["quantitation_id"]]
            stored = {}
            for row in first["injections"]:
                if row["analysis_id"]:
                    stored[row["ordinal"]] = await call(
                        "measurement_read_analysis_data",
                        {"analysis_id": row["analysis_id"], "kind": "peaks"},
                    )
            return first, again, saved, stored

    result, again, saved, stored = asyncio.run(exercise())
    assert again == result
    for name in ("calibration", "injections", "warnings"):
        assert saved["result"][name] == result[name]

    # The service must reproduce measure's own calculation for every injection.
    fields = {
        "outcome": "outcome",
        "peaks_in_window": "peak_count",
        "peak_location": "peak_location",
        "peak_area": "area",
        "injected_concentration": "estimated_conc",
        "reported_concentration": "reported_conc",
        "deviation_percent": "deviation_pct",
    }
    for row, expected in zip(result["injections"], direct["rows"], strict=True):
        assert row["injection_id"] == expected["injection_id"]
        for name, source in fields.items():
            want = expected.get(source)
            if isinstance(want, (int, float)):
                assert row[name] == pytest.approx(want, rel=1e-10), (row["ordinal"], name)
            else:
                assert row[name] == want, (row["ordinal"], name)
    calibration = result["calibration"]
    assert calibration["lower_limit"] == direct["lloq"]
    assert calibration["upper_limit"] == direct["uloq"]
    assert calibration["blank_area_limit"] == pytest.approx(direct["blank"], rel=1e-10)

    # Refit the standards and back-calculate every reported value without R.
    rows = result["injections"]
    fitted = [(r["nominal_concentration"], r["peak_area"]) for r in rows if r["role"] == "standard"]
    mean_x, mean_y = (sum(values) / len(values) for values in zip(*fitted))
    slope = sum((x - mean_x) * (y - mean_y) for x, y in fitted) / sum(
        (x - mean_x) ** 2 for x, _ in fitted
    )
    intercept = mean_y - slope * mean_x
    assert calibration["slope"] == pytest.approx(slope, rel=1e-10)
    assert calibration["intercept"] == pytest.approx(intercept, abs=1e-10)
    reported = [r for r in rows if r["reported_concentration"] is not None]
    assert {r["role"] for r in reported} == {"standard", "qc", "unknown"}
    for row in reported:
        value = (row["peak_area"] - intercept) / slope * row["dilution_factor"]
        assert row["reported_concentration"] == pytest.approx(value, rel=1e-9)

    # Out-of-range, missing and interfered unknowns must stay unreported.
    unknown = {r["outcome"]: r["reported_concentration"] for r in rows if r["role"] == "unknown"}
    assert set(unknown) == {"ok", "above_uloq", "missing_peak", "interfered_peak"}
    assert [name for name, value in unknown.items() if value is not None] == ["ok"]
    assert "failed their acceptance check: 7." in " ".join(result["warnings"])

    # Areas agree with the analyses that the batch run stored for the same items.
    assert set(stored) == {0, 1}
    for ordinal, page in stored.items():
        inside = [p for p in page["data"] if 4.8 <= p["location"] <= 5.6]
        assert len(inside) == rows[ordinal]["peaks_in_window"]
        if inside:
            assert math.isclose(inside[0]["area"], rows[ordinal]["peak_area"], rel_tol=1e-12)


def test_role_names_stay_aligned_with_the_batch_registry():
    from typing import get_args

    from measure_service.batch_models import BatchRole

    assert set(batch_quantitation._ROLES) == set(get_args(BatchRole)) - {"reference"}
