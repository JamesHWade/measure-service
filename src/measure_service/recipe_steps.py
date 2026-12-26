"""Typed preprocessing steps that turn one stored dataset into another.

Callers choose from fixed operations with bounded numbers. The worker maps each
operation to one ``measure`` recipe step; no R code, function name or path comes
from the caller. The result is stored as a new dataset, so every analysis tool
can use it, and its source record states the parent dataset and the steps.
"""

from __future__ import annotations

import hashlib
from typing import Annotated, Any, Callable, Literal

from pydantic import Field, model_validator

from .analysis_models import (
    MAX_DATASET_POINTS,
    MAX_POINTS,
    MAX_TRACES,
    Dataset,
    StrictModel,
)
from .storage import canonical, sha256

SOURCE_KIND = "recipe"
SOURCE_PROFILE = "measure-recipe/1"
MAX_STEPS = 10

Window = Annotated[int, Field(ge=3, le=5001, description="Width in points.")]
Limits = Annotated[
    list[float], Field(min_length=2, max_length=2, description="Lower and upper axis limits.")
]


def _ascending(limits: list[float] | None) -> None:
    if limits is not None and limits[0] >= limits[1]:
        raise ValueError("The lower limit must be below the upper limit")


class Trim(StrictModel):
    """Keep one axis range."""

    kind: Literal["trim"]
    range: Limits

    @model_validator(mode="after")
    def validate_range(self) -> Trim:
        _ascending(self.range)
        return self


class Resample(StrictModel):
    """Interpolate linearly onto an even grid shared by all traces."""

    kind: Literal["resample"]
    spacing: float = Field(gt=0, description="Distance between points in axis units.")
    range: Limits | None = None

    @model_validator(mode="after")
    def validate_range(self) -> Resample:
        _ascending(self.range)
        return self


class Despike(StrictModel):
    """Replace isolated spikes up to max_width points by interpolation."""

    kind: Literal["despike"]
    window: Window = 5
    threshold: float = Field(default=5, gt=0, le=1000, description="Robust standard deviations.")
    max_width: int = Field(default=3, ge=1, le=100)


class Baseline(StrictModel):
    """Subtract a baseline.

    `ends` joins the averaged first and last parts of the trace and suits SEC.
    `als`, `airpls`, `arpls`, `iarpls` and `aspls` fit a smooth curve whose
    stiffness is `stiffness` (`aspls` also takes `alpha`). `fastchrom` uses
    `window`. `snip` clips peaks over `iterations`. `polynomial` uses `degree`.
    """

    kind: Literal["baseline"]
    method: Literal[
        "ends", "als", "airpls", "arpls", "iarpls", "aspls", "fastchrom", "snip", "polynomial"
    ]
    stiffness: float | None = Field(default=None, gt=0, le=1e12)
    asymmetry: float | None = Field(default=None, gt=0, lt=1)
    alpha: float | None = Field(default=None, ge=0, le=1)
    window: int | None = Field(default=None, ge=3, le=5001)
    iterations: int | None = Field(default=None, ge=1, le=1000)
    degree: int | None = Field(default=None, ge=0, le=10)
    end_fraction: float | None = Field(default=None, gt=0, lt=0.5)

    @model_validator(mode="after")
    def validate_settings(self) -> Baseline:
        allowed = {
            "ends": {"end_fraction"},
            "als": {"stiffness", "asymmetry"},
            "airpls": {"stiffness"},
            "arpls": {"stiffness"},
            "iarpls": {"stiffness"},
            "aspls": {"stiffness", "alpha"},
            "fastchrom": {"window"},
            "snip": {"iterations"},
            "polynomial": {"degree"},
        }[self.method]
        given = {
            name
            for name in (
                "stiffness",
                "asymmetry",
                "alpha",
                "window",
                "iterations",
                "degree",
                "end_fraction",
            )
            if getattr(self, name) is not None
        }
        if extra := sorted(given - allowed):
            raise ValueError(f"baseline method {self.method} does not use {', '.join(extra)}")
        return self


class Align(StrictModel):
    """Align retention-time or spectral shifts across traces sharing one grid.

    `shift` applies a single global cross-correlation shift. `icoshift` runs
    FFT interval-correlated shifting across `intervals` segments while
    preserving peak areas.
    """

    kind: Literal["align"]
    method: Literal["shift", "icoshift"] = "icoshift"
    intervals: int = Field(default=10, ge=1, le=200)
    max_shift: int = Field(default=10, ge=1, le=1000)
    reference: Literal["median", "mean", "first"] = "median"
    co_shift: bool = True


class Smooth(StrictModel):
    """Smooth with a Savitzky-Golay filter, moving average or median. The window is odd.

    Savitzky-Golay needs the R package prospectr.
    """

    kind: Literal["smooth"]
    method: Literal["savitzky_golay", "moving_average", "median"] = "savitzky_golay"
    window: Window = 11
    degree: int = Field(default=2, ge=1, le=6, description="Savitzky-Golay polynomial degree.")

    @model_validator(mode="after")
    def validate_window(self) -> Smooth:
        if self.window % 2 == 0:
            raise ValueError("The smoothing window must be odd")
        if self.method == "savitzky_golay" and self.window <= self.degree:
            raise ValueError("The smoothing window must exceed the polynomial degree")
        return self


class Derivative(StrictModel):
    """Differentiate by the axis. Smooth first, because this amplifies noise."""

    kind: Literal["derivative"]
    order: Literal[1, 2] = 1


class Normalize(StrictModel):
    """Scale each trace.

    `area`, `sum`, `max` and `vector` divide by that quantity. `snv` centers and
    scales each trace. `msc` regresses each trace on the mean of all traces, which
    must share one channel and grid.
    """

    kind: Literal["normalize"]
    method: Literal["area", "sum", "max", "vector", "snv", "msc"]


Step = Annotated[
    Trim | Resample | Despike | Baseline | Align | Smooth | Derivative | Normalize,
    Field(discriminator="kind"),
]


class Recipe(StrictModel):
    title: str = Field(min_length=1, max_length=200, description="Title of the new dataset.")
    steps: list[Step] = Field(
        min_length=1, max_length=MAX_STEPS, description="Applied in the order given."
    )
    trace_ids: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_TRACES,
        description="Traces to process. Null processes all of them.",
    )


def _unit(signal_unit: str, axis_unit: str, steps: list[Any]) -> str:
    unit = signal_unit
    for step in steps:
        if isinstance(step, Derivative):
            power = "" if step.order == 1 else f"^{step.order}"
            unit = f"{unit}/{axis_unit}{power}"
        elif isinstance(step, Normalize):
            unit = f"1/{axis_unit}" if step.method == "area" else unit
            if step.method in {"sum", "max", "vector", "snv"}:
                unit = "1"
    if len(unit) > 40:
        raise ValueError("The resulting signal unit is too long; use fewer derivatives")
    return unit


def _check_grids(traces: list[dict[str, Any]], steps: list[Any]) -> None:
    """Refuse a resampling grid that is too large before R allocates it."""
    low = min(trace["axis"][0] for trace in traces)
    high = max(trace["axis"][-1] for trace in traces)
    limit = min(MAX_POINTS, MAX_DATASET_POINTS // len(traces))
    for step in steps:
        if isinstance(step, (Trim, Resample)) and step.range is not None:
            low, high = step.range
        if isinstance(step, Resample) and (high - low) / step.spacing + 1 > limit:
            raise ValueError(
                f"Resampling at this spacing gives more than {limit} points per trace; "
                "use a wider spacing or trim first"
            )


def apply(
    dataset_id: str,
    parent: dict[str, Any],
    parent_sha256: str,
    recipe: Recipe,
    worker: Callable[[dict], dict[str, Any]],
) -> tuple[Dataset, dict[str, Any], dict[str, Any]]:
    """Run a recipe. Return the new dataset, its source record and a summary."""
    traces = parent["traces"]
    if recipe.trace_ids is not None:
        wanted = set(recipe.trace_ids)
        if len(wanted) != len(recipe.trace_ids):
            raise ValueError("Each trace_id may be listed once")
        if absent := sorted(wanted - {trace["trace_id"] for trace in traces}):
            raise ValueError(f"The dataset has no trace {absent[0]!r}")
        traces = [trace for trace in traces if trace["trace_id"] in wanted]
    across = any(isinstance(s, (Resample, Align)) for s in recipe.steps) or any(
        isinstance(s, Normalize) and s.method == "msc" for s in recipe.steps
    )
    if across and len({trace["axis_unit"] for trace in traces}) != 1:
        raise ValueError("Resampling, alignment and msc need traces with one axis unit")
    if any(isinstance(s, Align) for s in recipe.steps):
        if len(traces) < 2:
            raise ValueError("align needs at least two traces; select them")
    if any(isinstance(s, Normalize) and s.method == "msc" for s in recipe.steps):
        if len(traces) < 2 or len({(t["channel"], t["signal_unit"]) for t in traces}) != 1:
            raise ValueError("msc needs at least two traces of one channel; select them")

    _check_grids(traces, recipe.steps)

    steps = [step.model_dump(mode="json", exclude_none=True) for step in recipe.steps]
    result = worker(
        {
            "operation": "recipe",
            "steps": steps,
            "traces": [{"axis": trace["axis"], "signal": trace["signal"]} for trace in traces],
        }
    )
    if len(result["traces"]) != len(traces):
        raise ValueError("The R analysis worker returned an unexpected number of traces")

    processed = []
    for trace, output in zip(traces, result["traces"], strict=True):
        if len(output["axis"]) < 3:
            raise ValueError(f"The recipe leaves fewer than three points in {trace['trace_id']!r}")
        if any(value is None for value in output["signal"]):
            raise ValueError(f"The recipe leaves missing values in {trace['trace_id']!r}")
        processed.append(
            trace
            | {
                "signal_unit": _unit(trace["signal_unit"], trace["axis_unit"], recipe.steps),
                "axis": output["axis"],
                "signal": output["signal"],
            }
        )
    dataset = Dataset.model_validate({"title": recipe.title, "traces": processed})
    mapping = {
        "profile": SOURCE_PROFILE,
        "parent_dataset_id": dataset_id,
        "parent_input_sha256": parent_sha256,
        "traces": [
            {"trace_id": trace["trace_id"], "parent_trace_sha256": sha256(trace)}
            for trace in traces
        ],
    }
    content = canonical(
        mapping
        | {
            "steps": steps,
            "r_code": result["r_code"],
            "packages": result.get("packages"),
            "installed_r_code_md5": result.get("installed_r_code_md5"),
            "r_version": result.get("r_version"),
            "worker_sha256": getattr(result, "worker_sha256", None),
            "warnings": result.get("warnings", []),
        }
    )
    source = {
        "kind": SOURCE_KIND,
        "source_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "content": content,
        "mapping": mapping,
    }
    summary = {
        "parent_dataset_id": dataset_id,
        "r_code": result["r_code"],
        "warnings": result.get("warnings", []),
        "traces": [
            {
                "trace_id": trace["trace_id"],
                "point_count": len(trace["axis"]),
                "axis_range": [trace["axis"][0], trace["axis"][-1]],
                "signal_range": [min(trace["signal"]), max(trace["signal"])],
                "signal_unit": trace["signal_unit"],
            }
            for trace in processed
        ],
    }
    return dataset, source, summary
