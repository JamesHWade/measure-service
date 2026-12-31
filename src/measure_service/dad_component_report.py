"""Render DAD component separation as a portable report.

The renderer draws the profiles, spectra, fits and residuals that R returned.
It checks the evidence digest and does not refit or rescale the data.
"""

from __future__ import annotations

import os
from typing import Any, Mapping, Sequence

from .dad_analysis import PROFILE
from .dad_plane import validate_range
from .dad_report import _digest, _finite, _identifier, _text, _validate_provenance
from .portable_report import _axis_mapper, _csv_bytes, _e, _json, _ticks, write_report_files
from .storage import sha256

REPORT_FILENAMES = (
    "report.html",
    "evidence.json",
    "components.csv",
    "profiles.csv",
    "spectra.csv",
    "fits.csv",
)
COMPONENT_FIELDS = (
    "component_id",
    "apex_time",
    "fwhm",
    "max_wavelength",
    "total_area",
    "relative_area",
    "model_shape",
)
STATUS = {
    "single_component": "One component explains this region.",
    "resolved": "The components have distinct spectra.",
    "unresolved_collinear": (
        "The components can't be told apart. Their spectra are too similar, or one has almost no signal."
    ),
    "failed": "The fit explains too little of the signal. Don't use these components.",
}
_TOP_FIELDS = {
    "profile",
    "acquisition_id",
    "input_sha256",
    "array_id",
    "time_axis",
    "injection_id",
    "time_unit",
    "wavelength_unit",
    "value_unit",
    "selection",
    "method",
    "status",
    "n_components",
    "r_squared",
    "rmse",
    "purity",
    "components",
    "times",
    "wavelengths",
    "profiles",
    "spectra",
    "spectral_cosine",
    "wavelength_fits",
    "residual_rms",
    "warnings",
    "caveat",
    "provenance",
    "evidence_sha256",
}
_FIT_FIELDS = ("observed", "fitted", "residual")
_COLORS = ("#257de0", "#f47230", "#00b894", "#f2a600")
_FIT, _MEASURED = "#c3cfcd", "#182e31"
_WIDTH, _LEFT, _RIGHT = 900, 86.0, 24.0


def _vector(value: Any, field: str, length: int | None = None) -> None:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{field} must be a nonempty array")
    if length is not None and len(value) != length:
        raise ValueError(f"{field} must have {length} values")
    for item in value:
        _finite(item, field)


def validate_dad_components(evidence: Mapping[str, Any]) -> None:
    """Check the shape, numbers and digest of one component separation result."""
    if set(evidence) != _TOP_FIELDS or evidence["profile"] != PROFILE:
        raise ValueError(f"DAD component evidence must use the {PROFILE} fields")
    for field in ("acquisition_id", "array_id"):
        _identifier(evidence[field], field)
    _identifier(evidence["injection_id"], "injection_id", nullable=True)
    for field in ("time_unit", "wavelength_unit", "value_unit"):
        _text(evidence[field], field, nullable=True)
    for field in ("input_sha256", "evidence_sha256"):
        _digest(evidence[field], field)
    if evidence["status"] not in STATUS:
        raise ValueError("status is not a known component separation status")
    selection = evidence["selection"]
    if not isinstance(selection, Mapping) or set(selection) != {"time_range", "wavelength_range"}:
        raise ValueError("selection must give the time and wavelength ranges")
    validate_range(selection["time_range"])
    validate_range(selection["wavelength_range"], wavelength=True)

    count = evidence["n_components"]
    if type(count) is not int or not 1 <= count <= len(_COLORS):
        raise ValueError(f"n_components must be from 1 through {len(_COLORS)}")
    times, wavelengths = evidence["times"], evidence["wavelengths"]
    _vector(times, "times")
    _vector(wavelengths, "wavelengths")
    for field, length in (
        ("profiles", len(times)),
        ("spectra", len(wavelengths)),
        ("spectral_cosine", count),
    ):
        if not isinstance(evidence[field], list) or len(evidence[field]) != count:
            raise ValueError(f"{field} must have one entry per component")
        for vector in evidence[field]:
            _vector(vector, field, length)
    components = evidence["components"]
    if not isinstance(components, list) or len(components) != count:
        raise ValueError("components must have one entry per component")
    for component in components:
        _identifier(component["component_id"], "component_id")
        for field in ("apex_time", "max_wavelength", "total_area"):
            _finite(component[field], field)
        for field in ("fwhm", "relative_area"):
            _finite(component.get(field), field, nullable=True)
    fits = evidence["wavelength_fits"]
    if not isinstance(fits, list) or not fits:
        raise ValueError("wavelength_fits must be a nonempty array")
    for fit in fits:
        if fit["wavelength"] not in wavelengths:
            raise ValueError("wavelength_fits must use the fitted wavelengths")
        for field in _FIT_FIELDS:
            _vector(fit[field], field, len(times))
    _vector(evidence["residual_rms"]["by_time"], "residual_rms.by_time", len(times))
    _vector(
        evidence["residual_rms"]["by_wavelength"], "residual_rms.by_wavelength", len(wavelengths)
    )
    purity = evidence["purity"]
    if type(purity["is_spectrally_homogeneous"]) is not bool:
        raise ValueError("purity.is_spectrally_homogeneous must be true or false")
    for field in ("purity_angle", "purity_threshold", "estimated_rank", "saturated_scans"):
        _finite(purity[field], f"purity.{field}", nullable=True)
    if not isinstance(evidence["method"], Mapping) or "baseline" not in evidence["method"]:
        raise ValueError("method must record the baseline setting")
    _finite(evidence["r_squared"], "r_squared", nullable=True)
    _finite(evidence["rmse"], "rmse")
    _text(evidence["caveat"], "caveat")
    if not isinstance(evidence["warnings"], list):
        raise ValueError("warnings must be an array")
    for warning in evidence["warnings"]:
        _text(warning, "warning")
    _validate_provenance(evidence["provenance"])
    expected = sha256({key: value for key, value in evidence.items() if key != "evidence_sha256"})
    if evidence["evidence_sha256"] != expected:
        raise ValueError("DAD component evidence does not match its SHA-256 digest")


def _short(value: Any) -> str:
    return "—" if value is None else format(value, ".4g")


def _axis_label(name: str, unit: str | None) -> str:
    return f"{name} ({unit or 'unit not declared'})"


def _chart(
    *,
    name: str,
    description: str,
    x: Sequence[float],
    series: Sequence[Mapping[str, Any]],
    x_label: str,
    y_label: str,
    height: int = 320,
) -> str:
    """Draw supplied values as points or straight lines on one pair of axes."""
    top, bottom = 22.0, 58.0
    plot_width, plot_height = _WIDTH - _LEFT - _RIGHT, height - top - bottom
    values = [0.0, *(value for item in series for value in item["values"])]
    x_at = _axis_mapper(x, _LEFT, plot_width)
    y_at = _axis_mapper(values, top + plot_height, -plot_height)
    marks: list[str] = []
    for tick, _ in _ticks(x):
        at = f"{x_at(float(tick)):.2f}"
        marks.append(
            f'<line class="grid" x1="{at}" y1="{top}" x2="{at}" y2="{top + plot_height}"/>'
            f'<text class="tick" x="{at}" y="{top + plot_height + 20}" text-anchor="middle">{float(tick):.6g}</text>'
        )
    for tick, _ in _ticks(values):
        at = y_at(float(tick))
        marks.append(
            f'<line class="{"axis" if tick == 0 else "grid"}" x1="{_LEFT}" y1="{at:.2f}" x2="{_LEFT + plot_width}" y2="{at:.2f}"/>'
            f'<text class="tick" x="{_LEFT - 9}" y="{float(at) + 4:.2f}" text-anchor="end">{float(tick):.6g}</text>'
        )
    for item in series:
        points = [
            (f"{x_at(at):.2f}", f"{y_at(value):.2f}")
            for at, value in zip(x, item["values"], strict=True)
        ]
        if item.get("points"):
            marks.extend(
                f'<circle class="observed" cx="{cx}" cy="{cy}" r="2.5"><title>{_e(f"{_short(at)}, {_short(value)}")}</title></circle>'
                for (cx, cy), at, value in zip(points, x, item["values"], strict=True)
            )
            continue
        path = "M" + "L".join(f"{cx} {cy}" for cx, cy in points)
        marks.append(
            f'<path class="{item.get("line", "component")}" d="{path}" stroke="{item["color"]}"><title>{_e(item["label"])}</title></path>'
        )
    # Name each component at its highest point, where the curves are furthest apart.
    for item in series:
        if tag := item.get("tag"):
            highest = max(range(len(x)), key=lambda index: item["values"][index])
            if item["values"][highest] > 0:
                marks.append(
                    f'<text class="tag" x="{x_at(x[highest]):.2f}" y="{float(y_at(item["values"][highest])) - 7:.2f}" text-anchor="middle">{_e(tag)}</text>'
                )
    middle = top + plot_height / 2
    return (
        f'<svg role="img" viewBox="0 0 {_WIDTH} {height}" aria-label="{_e(description)}" data-chart="{_e(name)}">'
        + "".join(marks)
        + f'<text class="label" x="{_LEFT + plot_width / 2}" y="{height - 10}" text-anchor="middle">{_e(x_label)}</text>'
        f'<text class="label" x="16" y="{middle}" transform="rotate(-90 16 {middle})" text-anchor="middle">{_e(y_label)}</text></svg>'
    )


def _legend(entries: Sequence[tuple[str, str]]) -> str:
    return (
        '<p class="legend">'
        + "".join(
            f'<span><i style="background:{color}"></i>{_e(label)}</span>'
            for label, color in entries
        )
        + "</p>"
    )


def _table(headers: Sequence[str], rows: Sequence[Sequence[Any]], label: str) -> str:
    head = "".join(f'<th scope="col">{_e(header)}</th>' for header in headers)
    body = "".join(
        f'<tr><th scope="row">{_e(row[0])}</th>'
        + "".join(f"<td>{_e(cell)}</td>" for cell in row[1:])
        + "</tr>"
        for row in rows
    )
    return (
        f'<div class="table-scroll" tabindex="0" role="region" aria-label="{_e(label)}">'
        f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"
    )


def _fit_section(evidence: Mapping[str, Any]) -> str:
    times, unit = evidence["times"], evidence["value_unit"]
    names = [component["component_id"] for component in evidence["components"]]
    colors = dict(zip(names, _COLORS, strict=False))
    time_label = _axis_label("Time", evidence["time_unit"])
    figures = []
    for fit in evidence["wavelength_fits"]:
        position = evidence["wavelengths"].index(fit["wavelength"])
        place = f"{_short(fit['wavelength'])} {evidence['wavelength_unit'] or ''}".strip()
        parts = [
            {
                "label": name,
                "tag": name,
                "color": colors[name],
                "values": [value * spectrum[position] for value in profile],
            }
            for name, profile, spectrum in zip(
                names, evidence["profiles"], evidence["spectra"], strict=True
            )
        ]
        signal = _chart(
            name="fit",
            description=f"Measured signal, fit and components at {place}",
            x=times,
            # The wide fit line goes underneath, so it cannot hide a component.
            series=[
                {"label": "Fit", "line": "fit", "color": _FIT, "values": fit["fitted"]},
                *parts,
                {"label": "Measured", "points": True, "values": fit["observed"]},
            ],
            x_label=time_label,
            y_label=_axis_label("Signal", unit),
        )
        residual = _chart(
            name="residual",
            description=f"Measured signal minus fit at {place}",
            x=times,
            series=[{"label": "Measured minus fit", "points": True, "values": fit["residual"]}],
            x_label=time_label,
            y_label=_axis_label("Residual", unit),
            height=200,
        )
        figures.append(f'<h3>At {_e(place)}</h3><div class="figure">{signal}{residual}</div>')
    legend = _legend([("Measured", _MEASURED), ("Fit", _FIT), *colors.items()])
    baseline = "" if evidence["method"]["baseline"] == "none" else " after baseline correction"
    return (
        "<section><h2>Fit and residuals</h2>"
        f"<p>Dots are the measured signal{baseline}. The wide gray line is the fit, which is the sum of the components. "
        "Each residual chart has its own scale. The wavelengths are those where a component is "
        "strongest, plus the one the fit describes worst.</p>"
        f"{legend}{''.join(figures)}</section>"
    )


def _spectra_section(evidence: Mapping[str, Any]) -> str:
    names = [component["component_id"] for component in evidence["components"]]
    chart = _chart(
        name="spectra",
        description="UV spectrum of each component",
        x=evidence["wavelengths"],
        series=[
            {"label": name, "tag": name, "color": color, "values": spectrum}
            for name, color, spectrum in zip(names, _COLORS, evidence["spectra"], strict=False)
        ],
        x_label=_axis_label("Wavelength", evidence["wavelength_unit"]),
        y_label="Relative response",
    )
    similarity = (
        "<h3>Similarity between spectra</h3><p>1 means the spectra have the same shape.</p>"
        + _table(
            ["", *names],
            [
                (name, *map(_short, row))
                for name, row in zip(names, evidence["spectral_cosine"], strict=True)
            ],
            "Cosine similarity between component spectra",
        )
        if len(names) > 1
        else ""
    )
    return (
        "<section><h2>Component spectra</h2><p>Each spectrum is scaled so that its squared "
        "values add up to 1. Compare shapes, not heights.</p>"
        f'{_legend(list(zip(names, _COLORS, strict=False)))}<div class="figure">{chart}</div>{similarity}</section>'
    )


def _html(evidence: Mapping[str, Any]) -> bytes:
    unit, time_unit = evidence["value_unit"], evidence["time_unit"]
    status, purity = evidence["status"], evidence["purity"]
    usable = status in ("single_component", "resolved")
    homogeneous = purity["is_spectrally_homogeneous"]
    components = _table(
        [
            "Component",
            _axis_label("Apex", time_unit),
            _axis_label("Width at half height", time_unit),
            _axis_label("Strongest wavelength", evidence["wavelength_unit"]),
            "Area, summed over wavelengths",
            "Share of area",
        ],
        [
            (
                component["component_id"],
                *(
                    _short(component.get(field))
                    for field in ("apex_time", "fwhm", "max_wavelength", "total_area")
                ),
                "—"
                if component.get("relative_area") is None
                else f"{100 * component['relative_area']:.3g}%",
            )
            for component in evidence["components"]
        ],
        "Separated components",
    )
    quality = _table(
        ["Check", "Value"],
        [
            ("Variance explained (R²)", _short(evidence["r_squared"])),
            (
                f"Root mean square residual ({unit or 'unit not declared'})",
                _short(evidence["rmse"]),
            ),
            ("One spectrum explains the region", "Yes" if homogeneous else "No"),
            ("Estimated number of distinct spectra", purity["estimated_rank"]),
            ("Largest spectral angle (degrees)", _short(purity["purity_angle"])),
            ("Angle expected from noise (degrees)", _short(purity["purity_threshold"])),
            ("Saturated scans", purity["saturated_scans"]),
        ],
        "Fit and spectral checks",
    )
    warnings = (
        '<section class="warning"><h2>Warnings</h2><ul>'
        + "".join(f"<li>{_e(warning)}</li>" for warning in evidence["warnings"])
        + "</ul></section>"
        if evidence["warnings"]
        else ""
    )
    details = _table(
        ["Field", "Value"],
        [
            ("Acquisition ID", evidence["acquisition_id"]),
            ("Injection ID", evidence["injection_id"]),
            ("Array ID", evidence["array_id"]),
            ("Selected time range", evidence["selection"]["time_range"]),
            ("Selected wavelength range", evidence["selection"]["wavelength_range"]),
            ("Settings", evidence["method"]),
            ("Input SHA-256", evidence["input_sha256"]),
            ("Evidence SHA-256", evidence["evidence_sha256"]),
        ],
        "Input and settings",
    )
    links = " ".join(
        f'<a href="{name}">{name}</a>' for name in REPORT_FILENAMES if name != "report.html"
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>DAD components · {_e(evidence["array_id"])}</title>
<style>
* {{ box-sizing:border-box }} body {{ margin:0; background:#faf9f6; color:#182e31; font:16px/1.5 system-ui,sans-serif }}
main {{ max-width:62rem; margin:auto; padding:clamp(1rem,4vw,3.25rem) }} h1,h2 {{ font-family:Georgia,serif; font-weight:normal; line-height:1.15 }}
h1 {{ font-size:clamp(2rem,5vw,3.2rem); margin:.2em 0 }} h2 {{ font-size:1.65rem; margin:0 0 .55em }} h3 {{ margin:1.2rem 0 .4rem }}
section,details {{ padding:1.3rem 0; border-top:1px solid #b5c6c3 }} a {{ color:#005951; margin-right:.7rem }} :focus-visible {{ outline:3px solid #bd5c14; outline-offset:2px }}
.status {{ border:1px solid #b5c6c3; border-radius:6px; padding:.8rem 1rem; background:#eef5f1 }} .status.unusable,.warning {{ background:#fff5df; border:1px solid #d19a46; border-radius:6px; padding:1rem }}
.figure {{ background:#fff; border:1px solid #b5c6c3; border-radius:6px; padding:.5rem }} svg {{ width:100%; height:auto; display:block }}
svg text {{ font:13px system-ui,sans-serif; fill:#425557 }} svg .tag {{ font-weight:600; fill:#182e31; paint-order:stroke; stroke:#fff; stroke-width:4px }}
.grid {{ stroke:#e3eae8 }} .axis {{ stroke:#8a9a9b }} .component,.fit {{ fill:none; stroke-width:2; stroke-linejoin:round }} .fit {{ stroke-width:7 }} .observed {{ fill:{_MEASURED} }}
.legend {{ display:flex; flex-wrap:wrap; gap:.4rem 1.2rem }} .legend i {{ display:inline-block; width:1rem; height:.3rem; margin-right:.4rem; vertical-align:middle; border-radius:2px }}
.table-scroll {{ overflow:auto }} table {{ border-collapse:collapse; min-width:100%; font-variant-numeric:tabular-nums }} th,td {{ text-align:left; vertical-align:top; padding:.45rem .7rem; border-bottom:1px solid #ced9d5 }} tbody th {{ font-weight:600 }} td {{ white-space:nowrap }} details td {{ white-space:normal; overflow-wrap:anywhere }} pre {{ white-space:pre-wrap; overflow-wrap:anywhere }}
</style></head><body><main>
<header><h1>Separated DAD components</h1><p>Array <strong>{_e(evidence["array_id"])}</strong>, {len(evidence["times"])} times and {len(evidence["wavelengths"])} wavelengths</p>
<p class="status{"" if usable else " unusable"}"><strong>{_e(status)}</strong>: {_e(STATUS[status])}</p></header>
<section><h2>Components</h2>{components}<p>The share of area is not a mass or mole fraction, and it is not purity.</p></section>
{warnings}{_fit_section(evidence)}{_spectra_section(evidence)}
<section><h2>Fit and spectral checks</h2>{quality}<p>{_e(evidence["caveat"])}</p></section>
<details><summary>Input, settings and provenance</summary>{details}<pre>{_e(_json(evidence["provenance"], pretty=True))}</pre></details>
<section><h2>Downloads</h2><p>{links}</p></section></main></body></html>""".encode("utf-8")


def render_dad_components(evidence: Mapping[str, Any]) -> dict[str, bytes]:
    """Render validated component evidence as HTML, JSON and CSV files."""
    validate_dad_components(evidence)
    names = [component["component_id"] for component in evidence["components"]]
    rms = evidence["residual_rms"]
    profiles = [
        {"time": time, **dict(zip(names, row, strict=True)), "residual_rms": error}
        for time, row, error in zip(
            evidence["times"], zip(*evidence["profiles"], strict=True), rms["by_time"], strict=True
        )
    ]
    spectra = [
        {"wavelength": wavelength, **dict(zip(names, row, strict=True)), "residual_rms": error}
        for wavelength, row, error in zip(
            evidence["wavelengths"],
            zip(*evidence["spectra"], strict=True),
            rms["by_wavelength"],
            strict=True,
        )
    ]
    fits = [
        {"wavelength": fit["wavelength"], "time": time, **dict(zip(_FIT_FIELDS, row, strict=True))}
        for fit in evidence["wavelength_fits"]
        for time, row in zip(
            evidence["times"], zip(*(fit[field] for field in _FIT_FIELDS), strict=True), strict=True
        )
    ]
    return {
        "report.html": _html(evidence),
        "evidence.json": (_json(evidence, pretty=True) + "\n").encode("utf-8"),
        "components.csv": _csv_bytes(COMPONENT_FIELDS, evidence["components"]),
        "profiles.csv": _csv_bytes(("time", *names, "residual_rms"), profiles),
        "spectra.csv": _csv_bytes(("wavelength", *names, "residual_rms"), spectra),
        "fits.csv": _csv_bytes(("wavelength", "time", *_FIT_FIELDS), fits),
    }


def write_dad_components(
    evidence: Mapping[str, Any], output_dir: str | os.PathLike[str]
) -> dict[str, dict[str, str]]:
    """Write a component report into a new directory."""
    return write_report_files(render_dad_components(evidence), output_dir)
