"""Fixed preprocessing steps, checked against curves with known answers."""

from __future__ import annotations

import json
import math
import os
import subprocess
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from measure_service import batch_capture, batch_snapshot, batches, recipe_steps, server
from measure_service.batch_models import BatchSpec
from measure_service.recipe_steps import Recipe

AXIS = [index / 50 for index in range(501)]


def _peak(t: float, center: float = 5.0, sigma: float = 0.3) -> float:
    return math.exp(-0.5 * ((t - center) / sigma) ** 2)


def _trace(trace_id: str, signal: list[float], **changes) -> dict:
    return {
        "trace_id": trace_id,
        "sample_id": trace_id,
        "injection_id": trace_id,
        "channel": "RI",
        "separation": "SEC",
        "detector": "RI",
        "axis_unit": "min",
        "signal_unit": "mV",
        "sample_type": "unknown",
        "batch_id": None,
        "run_order": None,
        "axis": AXIS,
        "signal": signal,
        **changes,
    }


def _recipe(*steps: dict, **changes) -> Recipe:
    return Recipe.model_validate({"title": "processed", "steps": list(steps), **changes})


@pytest.fixture
def r_worker(monkeypatch):
    binary = os.environ.get("MEASURE_MCP_TEST_R")
    if not binary:
        pytest.skip("Set MEASURE_MCP_TEST_R to the qualified R executable")
    monkeypatch.setenv("MEASURE_MCP_R", binary)
    return binary


def _apply(traces: list[dict], recipe: Recipe):
    parent = {"title": "raw", "traces": traces}
    return recipe_steps.apply("parent", parent, "a" * 64, recipe, server.run_worker)


@pytest.mark.parametrize(
    ("step", "message"),
    [
        ({"kind": "system", "command": "ls"}, "does not match any of the expected tags"),
        ({"kind": "trim", "range": [5, 4]}, "lower limit"),
        ({"kind": "smooth", "window": 10}, "must be odd"),
        ({"kind": "smooth", "window": 5, "degree": 6}, "must exceed"),
        ({"kind": "baseline", "method": "snip", "stiffness": 10}, "does not use stiffness"),
        ({"kind": "normalize", "method": "max", "code": "x"}, "Extra inputs"),
    ],
)
def test_invalid_steps_are_refused(step, message):
    with pytest.raises(ValidationError, match=message):
        _recipe(step)


def test_traces_are_selected_and_compared_before_r_starts():
    def no_worker(payload):
        raise AssertionError("R must not start")

    traces = [_trace("a", AXIS), _trace("b", AXIS, channel="UV", signal_unit="mAU")]
    parent = {"title": "raw", "traces": traces}
    for recipe, message in (
        (_recipe({"kind": "despike"}, trace_ids=["c"]), "no trace 'c'"),
        (_recipe({"kind": "despike"}, trace_ids=["a", "a"]), "listed once"),
        (_recipe({"kind": "resample", "spacing": 1e-12}), "points per trace"),
        (_recipe({"kind": "resample", "spacing": 1e-12, "range": [0, 10]}), "points per trace"),
        (
            _recipe({"kind": "resample", "spacing": 1e-12}, {"kind": "trim", "range": [0, 1]}),
            "points",
        ),
        (_recipe({"kind": "normalize", "method": "msc"}), "one channel"),
        (_recipe({"kind": "normalize", "method": "msc"}, trace_ids=["a"]), "two traces"),
    ):
        with pytest.raises(ValueError, match=message):
            recipe_steps.apply("parent", parent, "a" * 64, recipe, no_worker)


@pytest.mark.r_backend
@pytest.mark.parametrize(
    "baseline",
    [
        {"method": "ends"},
        {"method": "als"},
        {"method": "airpls"},
        {"method": "arpls"},
        {"method": "snip", "iterations": 100},
        {"method": "polynomial", "degree": 1},
    ],
)
def test_baselines_recover_the_peak(r_worker, baseline):
    raw = [_peak(t) + 0.4 + 0.03 * t for t in AXIS]
    dataset, _, _ = _apply([_trace("a", raw)], _recipe({"kind": "baseline", **baseline}))
    signal = dataset.traces[0].signal
    area = sum(signal) / 50
    assert area == pytest.approx(0.3 * math.sqrt(2 * math.pi), rel=0.05)
    assert dataset.traces[0].signal_unit == "mV"


@pytest.mark.r_backend
def test_derivative_area_and_grid_have_the_stated_units(r_worker):
    traces = [_trace("a", [_peak(t) for t in AXIS])]
    slope, _, _ = _apply(traces, _recipe({"kind": "derivative"}))
    # The steepest slope of a unit Gaussian is exp(-1/2) / sigma.
    assert max(slope.traces[0].signal) == pytest.approx(math.exp(-0.5) / 0.3, rel=0.01)
    assert slope.traces[0].signal_unit == "mV/min"

    unit, _, _ = _apply(
        traces,
        _recipe(
            {"kind": "trim", "range": [3, 7]},
            {"kind": "resample", "spacing": 0.05},
            {"kind": "normalize", "method": "area"},
        ),
    )
    output = unit.traces[0]
    assert output.signal_unit == "1/min"
    assert [output.axis[0], output.axis[-1]] == pytest.approx([3, 7])
    assert output.axis[1] - output.axis[0] == pytest.approx(0.05)
    assert sum(output.signal) * 0.05 == pytest.approx(1, rel=0.001)


@pytest.mark.r_backend
def test_msc_removes_offset_and_gain_between_samples(r_worker):
    shape = [_peak(t) + 0.2 * math.sin(t) for t in AXIS]
    traces = [
        _trace(name, [offset + gain * value for value in shape])
        for name, offset, gain in (("a", 0.1, 1.0), ("b", 0.5, 1.7), ("c", -0.2, 0.6))
    ]
    dataset, _, _ = _apply(traces, _recipe({"kind": "normalize", "method": "msc"}))
    first, *others = (trace.signal for trace in dataset.traces)
    for other in others:
        assert max(abs(x - y) for x, y in zip(first, other, strict=True)) < 1e-8


@pytest.mark.r_backend
def test_recorded_r_code_reproduces_the_result(r_worker, tmp_path):
    support = server.run_worker({"operation": "capabilities"})
    smooth = {"window": 9}
    if not support["savitzky_golay_support"]:
        smooth["method"] = "moving_average"
    raw = [_peak(t) + 0.4 + 0.03 * t + (0.8 if index == 100 else 0) for index, t in enumerate(AXIS)]
    dataset, source, summary = _apply(
        [_trace("a", raw)],
        _recipe(
            {"kind": "despike"},
            {"kind": "baseline", "method": "arpls", "stiffness": 1e6},
            {"kind": "smooth", **smooth},
            {"kind": "normalize", "method": "max"},
        ),
    )
    (tmp_path / "in.json").write_text(json.dumps({"axis": AXIS, "signal": raw}))
    script = f"""
      suppressPackageStartupMessages({{library(recipes); library(measure)}})
      x <- jsonlite::fromJSON("{tmp_path}/in.json")
      traces <- tibble::tibble(trace = 1L)
      traces$signal <- new_measure_list(list(new_measure_tbl(x$axis, x$signal)))
      out <- bake(prep({summary["r_code"]}), new_data = NULL)
      writeLines(jsonlite::toJSON(out$signal[[1]]$value, digits = 16), "{tmp_path}/out.json")
    """
    subprocess.run([r_worker, "--vanilla", "--slave", "-e", script], check=True, timeout=60)
    replay = json.loads((tmp_path / "out.json").read_text())
    assert replay == pytest.approx(dataset.traces[0].signal, abs=1e-12)

    record = json.loads(source["content"])
    assert record["parent_dataset_id"] == "parent"
    assert record["r_code"] == summary["r_code"]
    assert len(record["worker_sha256"]) == 64


@pytest.mark.r_backend
def test_processed_dataset_is_stored_and_accepted_by_snapshots(r_worker, tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "store"))
    raw = [_peak(t) + 0.4 for t in AXIS]
    dataset, source, _ = _apply([_trace("a", raw)], _recipe({"kind": "baseline", "method": "ends"}))
    receipt = server.register_dataset("local", dataset, source)
    stored, _ = server.dataset_for("local", receipt["dataset_id"])
    retained = server.source_for("local", receipt["dataset_id"])
    assert stored["traces"][0]["trace_id"] == "a"
    assert retained["kind"] == "recipe"

    batch_snapshot._source(retained, "self_contained", {"a"}, retained)
    batch_snapshot._validate_source_replay(retained, stored)
    changed = retained | {"content": json.dumps({"profile": "measure-recipe/1"})}
    with pytest.raises(ValueError, match="does not match its mapping"):
        batch_snapshot._validate_source_replay(changed, stored)


@pytest.mark.parametrize("mode", ["references", "self_contained"])
def test_batches_of_processed_traces_can_be_exported(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "store"))
    traces = [_trace(name, AXIS, separation="LC") for name in ("a", "b")]
    dataset, source, _ = recipe_steps.apply(
        "parent",
        {"title": "raw", "traces": traces},
        "a" * 64,
        _recipe({"kind": "despike"}),
        lambda payload: {"traces": payload["traces"], "r_code": "recipe(~., data = traces)"},
    )
    receipt = server.register_dataset("owner", dataset, source)
    batch = batches.create_batch(
        "owner",
        BatchSpec(
            title="processed",
            method={},
            inputs=[{"dataset_id": receipt["dataset_id"], "trace_id": "a", "role": "unknown"}],
        ),
        "create",
    )
    document = batch_snapshot.decode_snapshot(
        batch_capture.capture_snapshot("owner", batch["batch_id"], batch["revision"], mode)
    )
    assert document["datasets"][0]["source"]["kind"] == "recipe"


def test_worker_output_is_checked():
    traces = [_trace("a", AXIS)]
    parent = {"title": "raw", "traces": traces}
    recipe = _recipe({"kind": "despike"})
    for output, message in (
        ([], "unexpected number"),
        ([{"axis": [1, 2], "signal": [1, 2]}], "fewer than three"),
        ([{"axis": [1, 2, 3], "signal": [1, None, 2]}], "missing values"),
    ):
        worker = SimpleNamespace(run=lambda payload, o=output: {"traces": o, "r_code": ""})
        with pytest.raises(ValueError, match=message):
            recipe_steps.apply("parent", parent, "a" * 64, recipe, worker.run)
