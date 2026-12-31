"""Render a batch quantitation result as a portable report and tables.

The renderer draws the areas, concentrations and calibration that R returned.
It checks the result digest and does not refit or recalculate anything.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from .batch_models import MAX_BATCH_ITEMS
from .batch_quantitation import PROFILE
from .dad_report import _digest, _finite, _identifier, _text
from .portable_report import (
    REPORT_STYLE,
    _axis_label,
    _axis_mapper,
    _csv_bytes,
    _e,
    _json,
    _short,
    _table,
    _ticks,
    write_report_files,
)
from .storage import sha256

REPORT_FILENAMES = ("report.html", "evidence.json", "results.csv", "calibration.csv")
MAX_RESULT_BYTES = 4 * 1024 * 1024

OUTCOMES = {
    "calibrated": "Standard used in the fit",
    "qc_pass": "QC within the acceptance limit",
    "qc_fail": "QC outside the acceptance limit",
    "blank_ok": "Blank within its limit",
    "blank_interference": "Blank above its limit",
    "ok": "Reported",
    "below_lloq": "Below the lower limit, so not reported",
    "above_uloq": "Above the upper limit, so not reported",
    "missing_peak": "No peak in the window, which is not zero",
    "interfered_peak": "Several peaks in the window, none chosen",
}

_TOP_FIELDS = {
    "profile",
    "kind",
    "qualification",
    "retained",
    "batch_id",
    "method",
    "integration",
    "units",
    "outcome_counts",
    "calibration",
    "injections",
    "warnings",
    "notes",
    "provenance",
    "result_sha256",
}
_UNITS = ("axis", "signal", "area", "concentration")
_ROW_NUMBERS = (
    "nominal_concentration",
    "dilution_factor",
    "injected_concentration",
    "reported_concentration",
    "concentration_se",
    "deviation_percent",
    "peak_area",
    "peak_height",
    "peak_location",
    "left_base",
    "right_base",
    "istd_area",
    "response_ratio",
)
_FIT_REQUIRED = (
    "slope",
    "intercept",
    "lowest_standard",
    "highest_standard",
    "lower_limit",
    "upper_limit",
)
_FIT_OPTIONAL = (
    "r_squared",
    "residual_standard_error",
    "residual_degrees_of_freedom",
    "blank_area_limit",
)
RESULT_FIELDS = (
    "analyte",
    "ordinal",
    "role",
    "sample_id",
    "injection_id",
    "outcome",
    "acceptance",
    "reported_concentration",
    "concentration_se",
    "injected_concentration",
    "nominal_concentration",
    "concentration_unit",
    "dilution_factor",
    "deviation_percent",
    "peak_area",
    "area_unit",
    "istd_area",
    "response_ratio",
    "peaks_in_window",
    "peak_location",
    "left_base",
    "right_base",
    "axis_unit",
    "peak_height",
    "signal_unit",
    "saturated",
    "dataset_id",
    "trace_id",
    "dataset_sha256",
    "source_sha256",
    "analysis_id",
)
CALIBRATION_FIELDS = (
    "analyte",
    "calibration_revision",
    "response",
    "response_unit",
    "internal_standard",
    "model",
    "weighting",
    "slope",
    "intercept",
    "r_squared",
    "residual_standard_error",
    "residual_degrees_of_freedom",
    "standards_fitted",
    "standards_declared",
    "lowest_standard",
    "highest_standard",
    "lower_limit",
    "upper_limit",
    "concentration_unit",
    "blank_area_limit",
    "batch_id",
    "result_sha256",
)
_STANDARD, _QC, _UNKNOWN, _LINE = "#257de0", "#f47230", "#182e31", "#8a9a9b"


def validate_batch_quantitation(result: Mapping[str, Any]) -> None:
    """Check the shape, numbers and digest of one batch quantitation result."""
    if set(result) != _TOP_FIELDS or result["profile"] != PROFILE:
        raise ValueError(f"Batch quantitation results must use the {PROFILE} fields")
    _identifier(result["batch_id"], "batch_id")
    _digest(result["result_sha256"], "result_sha256")
    for name in ("method", "integration", "units", "calibration", "provenance"):
        if not isinstance(result[name], Mapping):
            raise ValueError(f"{name} must be an object")
    for name in ("analyte", "concentration_unit", "calibration_revision"):
        _text(result["method"].get(name), f"method.{name}")
    for name in _UNITS:
        _text(result["units"].get(name), f"units.{name}")

    fit = result["calibration"]
    if fit.get("response") not in ("peak_area", "area_ratio"):
        raise ValueError("calibration.response must be peak_area or area_ratio")
    for name in _FIT_REQUIRED:
        _finite(fit.get(name), f"calibration.{name}")
    for name in _FIT_OPTIONAL:
        _finite(fit.get(name), f"calibration.{name}", nullable=True)

    rows = result["injections"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_BATCH_ITEMS:
        raise ValueError(f"injections must hold 1 to {MAX_BATCH_ITEMS} rows")
    for row in rows:
        if not isinstance(row, Mapping) or type(row.get("ordinal")) is not int:
            raise ValueError("Each injection needs an integer ordinal")
        for name in ("role", "outcome", "sample_id", "injection_id"):
            _text(row.get(name), name)
        for name in _ROW_NUMBERS:
            _finite(row.get(name), name, nullable=True)
    if len({row["ordinal"] for row in rows}) != len(rows):
        raise ValueError("Each batch item can appear only once in injections")
    for name in ("warnings", "notes"):
        if not isinstance(result[name], list):
            raise ValueError(f"{name} must be an array")
        for message in result[name]:
            _text(message, name)
    if result["result_sha256"] != sha256({k: v for k, v in result.items() if k != "result_sha256"}):
        raise ValueError("The batch quantitation result does not match its SHA-256 digest")


def read_batch_quantitation(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Read a saved result, or a report directory's ``evidence.json``."""
    candidate = Path(path)
    if candidate.is_dir():
        candidate = candidate / "evidence.json"
    if candidate.is_symlink() or not candidate.is_file():
        raise FileNotFoundError(f"Quantitation result file does not exist: {candidate}")
    with candidate.open("rb") as stream:
        encoded = stream.read(MAX_RESULT_BYTES + 1)
    if len(encoded) > MAX_RESULT_BYTES:
        raise ValueError("Quantitation result exceeds the file size limit")
    try:
        value = json.loads(encoded.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Quantitation result is not valid JSON") from error
    if not isinstance(value, dict):
        raise ValueError("Quantitation result must be a JSON object")
    return value


def _response_unit(result: Mapping[str, Any]) -> str:
    return "ratio" if result["calibration"]["response"] == "area_ratio" else result["units"]["area"]


def _injected_nominal(row: Mapping[str, Any]) -> float | None:
    """Declared concentration in the vial. QCs are declared before dilution."""
    nominal = row.get("nominal_concentration")
    return None if nominal is None else nominal / (row.get("dilution_factor") or 1)


def _calibration_chart(result: Mapping[str, Any]) -> str:
    fit, unit = result["calibration"], result["units"]["concentration"]
    response = "peak_area" if fit["response"] == "peak_area" else "response_ratio"
    points = []
    for row in result["injections"]:
        known = row["role"] in ("standard", "qc")
        at = _injected_nominal(row) if known else row.get("injected_concentration")
        if row["role"] != "blank" and at is not None and row.get(response) is not None:
            points.append((row, at, row[response]))
    ends = [fit["lowest_standard"], fit["highest_standard"]]
    # Unknowns beyond the standards need the rest of the line to sit on.
    reach = [min(ends[0], *(at for _, at, _ in points)), max(ends[1], *(at for _, at, _ in points))]

    def fitted(at: float) -> float:
        return fit["intercept"] + fit["slope"] * at

    width, height, left, right, top, bottom = 900, 380, 86.0, 24.0, 22.0, 58.0
    plot_width, plot_height = width - left - right, height - top - bottom
    xs = [0.0, *ends, fit["lower_limit"], fit["upper_limit"], *(at for _, at, _ in points)]
    ys = [0.0, *map(fitted, reach), *(value for _, _, value in points)]
    # Leave room so that a point at the edge is drawn whole.
    xs.append(max(xs) * 1.04)
    ys.append(max(ys) * 1.06)
    x_at = _axis_mapper(xs, left, plot_width)
    y_at = _axis_mapper(ys, top + plot_height, -plot_height)
    marks = []
    for tick, _ in _ticks(xs):
        at = f"{x_at(float(tick)):.2f}"
        marks.append(
            f'<line class="grid" x1="{at}" y1="{top}" x2="{at}" y2="{top + plot_height}"/>'
            f'<text class="tick" x="{at}" y="{top + plot_height + 20}" text-anchor="middle">{float(tick):.6g}</text>'
        )
    for tick, _ in _ticks(ys):
        at = y_at(float(tick))
        marks.append(
            f'<line class="{"axis" if tick == 0 else "grid"}" x1="{left}" y1="{at:.2f}" x2="{left + plot_width}" y2="{at:.2f}"/>'
            f'<text class="tick" x="{left - 9}" y="{float(at) + 4:.2f}" text-anchor="end">{float(tick):.6g}</text>'
        )
    for limit in (fit["lower_limit"], fit["upper_limit"]):
        at = f"{x_at(limit):.2f}"
        marks.append(
            f'<line class="limit" x1="{at}" y1="{top}" x2="{at}" y2="{top + plot_height}"><title>Reporting limit {_e(_short(limit))}</title></line>'
        )
    for name, span in (("beyond", reach), ("calibration", ends)):
        (x1, x2), (y1, y2) = zip(*((x_at(at), y_at(fitted(at))) for at in span))
        marks.append(
            f'<line class="{name}" x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}"/>'
        )
    for row, at, value in points:
        role = row["role"]
        style = {
            "standard": f'r="5" fill="{_STANDARD}"',
            "qc": f'r="5" fill="{_QC}"',
        }.get(role, f'r="5" fill="#fff" stroke="{_UNKNOWN}" stroke-width="2"')
        label = f"Item {row['ordinal']}, {role}: {_short(at)} {unit}, response {_short(value)}"
        marks.append(
            f'<circle data-role="{_e(role)}" cx="{x_at(at):.2f}" cy="{y_at(value):.2f}" {style}>'
            f"<title>{_e(label)}</title></circle>"
        )
    middle = top + plot_height / 2
    name = "Peak area" if response == "peak_area" else "Response ratio"
    y_label = name if response == "response_ratio" else _axis_label(name, result["units"]["area"])
    return (
        f'<svg role="img" viewBox="0 0 {width} {height}" aria-label="Calibration line with standards, QCs and unknowns" data-chart="calibration">'
        + "".join(marks)
        + f'<text class="label" x="{left + plot_width / 2}" y="{height - 10}" text-anchor="middle">{_e(_axis_label("Concentration in the vial", unit))}</text>'
        f'<text class="label" x="16" y="{middle}" transform="rotate(-90 16 {middle})" text-anchor="middle">{_e(y_label)}</text></svg>'
    )


def _results_table(result: Mapping[str, Any]) -> str:
    unit = result["units"]["concentration"]
    ratio = result["calibration"]["response"] == "area_ratio"
    headers = [
        "Item",
        "Role",
        "Sample",
        _axis_label("Reported", unit),
        _axis_label("Standard error", unit),
        "Check",
        "Outcome",
        _axis_label("In the vial", unit),
        "Dilution",
        _axis_label("Peak area", result["units"]["area"]),
        *(["Response ratio"] if ratio else []),
    ]
    rows = []
    for row in result["injections"]:
        reported = row.get("reported_concentration")
        outcome = OUTCOMES.get(row["outcome"], row["outcome"])
        if row.get("saturated") is True:
            outcome += " (detector saturated)"
        rows.append(
            (
                row["ordinal"],
                row["role"],
                row["sample_id"],
                _short(reported),
                # An error without the value it belongs to would read as a result.
                "—" if reported is None else _short(row.get("concentration_se")),
                row.get("acceptance") or "—",
                outcome,
                _short(row.get("injected_concentration")),
                _short(row.get("dilution_factor")),
                _short(row.get("peak_area")),
                *([_short(row.get("response_ratio"))] if ratio else []),
            )
        )
    return _table(headers, rows, "Results for each injection")


def _summary(rows: Sequence[Mapping[str, Any]]) -> tuple[bool, str]:
    unknowns = [row for row in rows if row["role"] == "unknown"]
    reported = sum(row.get("reported_concentration") is not None for row in unknowns)
    failed = [str(row["ordinal"]) for row in rows if row.get("acceptance") == "fail"]
    count = (
        f"{reported} of {len(unknowns)} unknown injections "
        f"{'has' if reported == 1 else 'have'} a reported concentration."
        if unknowns
        else "This batch has no unknown injections."
    )
    if failed:
        noun = "item" if len(failed) == 1 else "items"
        return False, f"{count} Check failed for {noun} {', '.join(failed)}."
    return True, f"{count} No standard, QC or blank failed its check."


def _html(result: Mapping[str, Any]) -> bytes:
    method, fit, unit = result["method"], result["calibration"], result["units"]["concentration"]
    passed, summary = _summary(result["injections"])
    calibration = _table(
        ["Setting", "Value"],
        [
            ("Response", f"Peak area ({result['units']['area']})")
            if fit["response"] == "peak_area"
            else ("Response", f"Peak area ratio to {fit.get('internal_standard')}"),
            ("Slope", _short(fit["slope"])),
            ("Intercept", _short(fit["intercept"])),
            ("Weighting", fit.get("weighting")),
            ("R²", "—" if fit.get("r_squared") is None else f"{fit['r_squared']:.6g}"),
            ("Residual standard error", _short(fit.get("residual_standard_error"))),
            ("Residual degrees of freedom", fit.get("residual_degrees_of_freedom")),
            (
                "Standards used",
                f"{fit.get('standards_fitted')} of {fit.get('standards_declared')}",
            ),
            (
                f"Range of standards ({unit})",
                f"{_short(fit['lowest_standard'])} to {_short(fit['highest_standard'])}",
            ),
            (
                f"Reporting limits ({unit})",
                f"{_short(fit['lower_limit'])} to {_short(fit['upper_limit'])}",
            ),
        ],
        "Calibration fit",
    )
    details = _table(
        ["Field", "Value"],
        [
            ("Batch ID", result["batch_id"]),
            ("Retention window", method.get("retention_window")),
            ("Internal standard window", method.get("internal_standard_window")),
            ("Integration settings", result["integration"]),
            ("Result SHA-256", result["result_sha256"]),
        ],
        "Input and settings",
    )
    warnings = (
        '<section class="warning"><h2>Warnings</h2><ul>'
        + "".join(f"<li>{_e(warning)}</li>" for warning in result["warnings"])
        + "</ul></section>"
        if result["warnings"]
        else ""
    )
    notes = "".join(f"<li>{_e(note)}</li>" for note in result["notes"])
    legend = "".join(
        f'<span><i class="dot" style="background:{fill};border-color:{edge}"></i>{label}</span>'
        for label, fill, edge in (
            ("Standard", _STANDARD, _STANDARD),
            ("QC", _QC, _QC),
            ("Unknown", "#fff", _UNKNOWN),
        )
    )
    links = " ".join(
        f'<a href="{name}">{name}</a>' for name in REPORT_FILENAMES if name != "report.html"
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Batch quantitation · {_e(method["analyte"])}</title>
<style>
{REPORT_STYLE}
.calibration {{ stroke:{_LINE}; stroke-width:2 }} .beyond {{ stroke:{_LINE}; stroke-dasharray:1 5; stroke-width:2; stroke-linecap:round }} .limit {{ stroke:{_LINE}; stroke-dasharray:5 5 }} thead th:nth-child(n+9) {{ min-width:8rem }} .legend .dot {{ width:.7rem; height:.7rem; border:2px solid; border-radius:50% }}
</style></head><body><main>
<header><h1>Batch quantitation</h1><p><strong>{_e(method["analyte"])}</strong>, calibration {_e(method["calibration_revision"])}</p>
<p class="status{"" if passed else " unusable"}">{_e(summary)}</p></header>
<section><h2>Results</h2>{_results_table(result)}<p>A dash means there is no value. Reported concentrations are corrected for dilution. The standard error covers the calibration fit only.</p></section>
{warnings}<section><h2>Calibration</h2><p class="legend">{legend}</p><div class="figure">{_calibration_chart(result)}</div>
<p>The line is the fit, dotted beyond the standards. Dashed lines mark the reporting limits. Standards and QCs are placed at their declared concentrations. Unknowns lie on the line because their concentrations come from it.</p>{calibration}</section>
<section><h2>Limits of this result</h2><ul>{notes}</ul></section>
<details><summary>Input, settings and provenance</summary>{details}<pre>{_e(_json(result["provenance"], pretty=True))}</pre></details>
<section><h2>Downloads</h2><p>{links}</p></section></main></body></html>""".encode("utf-8")


def render_batch_quantitation(result: Mapping[str, Any]) -> dict[str, bytes]:
    """Render a validated result as HTML, JSON and CSV files."""
    validate_batch_quantitation(result)
    units, method = result["units"], result["method"]
    shared = {
        "analyte": method["analyte"],
        "concentration_unit": units["concentration"],
        "area_unit": units["area"],
        "axis_unit": units["axis"],
        "signal_unit": units["signal"],
    }
    calibration = {
        **result["calibration"],
        **shared,
        "calibration_revision": method["calibration_revision"],
        "response_unit": _response_unit(result),
        "batch_id": result["batch_id"],
        "result_sha256": result["result_sha256"],
    }
    return {
        "report.html": _html(result),
        "evidence.json": (_json(result, pretty=True) + "\n").encode("utf-8"),
        "results.csv": _csv_bytes(
            RESULT_FIELDS, [{**row, **shared} for row in result["injections"]]
        ),
        "calibration.csv": _csv_bytes(CALIBRATION_FIELDS, [calibration]),
    }


def write_batch_quantitation(
    result: Mapping[str, Any], output_dir: str | os.PathLike[str]
) -> dict[str, dict[str, str]]:
    """Write a quantitation report into a new directory."""
    return write_report_files(render_batch_quantitation(result), output_dir)
