"""Portable quantitation reports, their tables and the installed client commands."""

from __future__ import annotations

import csv
import io
import json
import math
import random
import subprocess
from html.parser import HTMLParser

import pytest
from test_batch_quantitation import _batch, _method, _worker
from test_dad_client import _command, _r_runtime

from measure_service import batch_quantitation_report as report
from measure_service.batch_quantitation import quantify_batch
from measure_service.storage import sha256

# Role, concentration in the vial and dilution factor. The last two unknowns have
# no peak and two peaks.
VIALS = (
    ("standard", 1.0, 1),
    ("standard", 2.0, 1),
    ("standard", 5.0, 1),
    ("standard", 10.0, 1),
    ("blank", 0.0, 1),
    ("qc", 4.0, 1),
    ("qc", 6.0, 1),
    ("unknown", 3.0, 1),
    ("unknown", 6.0, 20),
    ("unknown", 0.4, 1),
    ("unknown", 14.0, 1),
    ("unknown", 0.0, 1),
    ("unknown", 5.0, 1),
)
AXIS = [round(4 + 0.01 * i, 2) for i in range(201)]


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "store"))


def _signal(ordinal: int, concentration: float) -> list[float]:
    noise = random.Random(ordinal)

    def peak(x: float, center: float, height: float) -> float:
        return height * math.exp(-0.5 * ((x - center) / 0.06) ** 2)

    second = 60 if ordinal == 12 else 0
    return [
        peak(x, 5, 20 * concentration) + peak(x, 5.25, second) + noise.gauss(0, 0.05) for x in AXIS
    ]


def _simulated_batch(owner: str) -> str:
    return _batch(
        roles=[role for role, _, _ in VIALS],
        method={"min_prominence": 2},
        changes={
            i: {"axis": AXIS, "signal": _signal(i, concentration)}
            for i, (_, concentration, _) in enumerate(VIALS)
        },
        owner=owner,
    )


def _declared() -> dict:
    # Item 6 holds 6 mg/L but is declared as 4.5, so its check fails.
    nominal = {i: c for i, (role, c, _) in enumerate(VIALS) if role in ("standard", "qc")}
    dilution = {i: factor for i, (_, _, factor) in enumerate(VIALS) if factor != 1}
    return _method(nominal | {6: 4.5}, dilution, retention_window=[4.7, 5.4]).model_dump(
        mode="json"
    )


def _result(**changes) -> dict:
    """Return a stubbed result with the calibration fields that R supplies."""
    fit = {"response": "peak_area", "slope": 2.0, "intercept": 0.1, "weighting": "none"}
    result = quantify_batch("owner", _batch(), _method(), worker=_worker(calibration=fit))
    return _signed(result | changes)


def _signed(result: dict) -> dict:
    body = {name: value for name, value in result.items() if name != "result_sha256"}
    return body | {"result_sha256": sha256(body)}


def _rows(content: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(content.decode("utf-8"))))


class _Page(HTMLParser):
    def __init__(self, content: bytes):
        super().__init__()
        self.words, self.roles, self.external = [], [], []
        self.feed(content.decode("utf-8"))

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if "data-role" in values:
            self.roles.append(values["data-role"])
        link = values.get("src") or values.get("href")
        if link and link not in report.REPORT_FILENAMES:
            self.external.append(link)

    def handle_data(self, data):
        self.words.append(data)

    @property
    def text(self) -> str:
        return " ".join(" ".join(self.words).split())


def test_tables_keep_units_and_leave_missing_values_empty():
    result = _result()
    files = report.render_batch_quantitation(result)
    assert tuple(files) == report.REPORT_FILENAMES
    assert json.loads(files["evidence.json"]) == result
    rows = _rows(files["results.csv"])
    assert [int(row["ordinal"]) for row in rows] == list(range(6))
    assert {row["concentration_unit"] for row in rows} == {"mg/L"}
    assert {row["area_unit"] for row in rows} == {"mAU * min"}
    # The stub supplies no concentration, which is not the same as zero.
    assert {row["reported_concentration"] for row in rows} == {""}
    (fit,) = _rows(files["calibration.csv"])
    assert (fit["slope"], fit["response_unit"]) == ("2.0", "mAU * min")
    assert fit["result_sha256"] == result["result_sha256"]


def test_page_flags_a_saturated_peak():
    result = _result()
    assert "detector saturated" not in _Page(report._html(result)).text
    result["injections"][5]["saturated"] = True
    page = _Page(report.render_batch_quantitation(_signed(result))["report.html"])
    assert "Reported (detector saturated)" in page.text


def test_text_from_the_batch_is_escaped_in_the_page_and_the_tables():
    result = _result()
    result["injections"][5]["sample_id"] = '=HYPERLINK("x")<script>alert(1)</script>'
    files = report.render_batch_quantitation(_signed(result))
    assert b"<script>" not in files["report.html"]
    assert _rows(files["results.csv"])[5]["sample_id"].startswith("'=HYPERLINK")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda r: r.pop("units"), "fields"),
        (lambda r: r.update(profile="measure-batch-quantitation/2"), "fields"),
        (lambda r: r["calibration"].update(slope=None), "slope"),
        (lambda r: r["calibration"].update(response="height"), "response"),
        (lambda r: r["injections"][0].update(peak_area=math.inf), "peak_area"),
        (lambda r: r["injections"][0].update(ordinal=1), "only once"),
        (lambda r: r.update(injections=[]), "1 to 32 rows"),
        (lambda r: r.update(injections=["row"]), "integer ordinal"),
    ],
)
def test_malformed_results_are_refused(change, message):
    result = _result()
    change(result)
    with pytest.raises(ValueError, match=message):
        report.validate_batch_quantitation(result)


def test_an_edited_result_fails_its_digest(tmp_path):
    result = _result()
    result["injections"][5]["reported_concentration"] = 99.0
    with pytest.raises(ValueError, match="does not match its SHA-256 digest"):
        report.write_batch_quantitation(result, tmp_path / "report")
    assert not (tmp_path / "report").exists()


def test_saved_result_is_exported_without_a_store_or_r(tmp_path):
    saved = tmp_path / "result.json"
    saved.write_text(json.dumps(_result()), encoding="utf-8")
    receipt = _command(tmp_path, "quantitation-report", saved, "--output", tmp_path / "report")
    assert receipt["result_sha256"] == json.loads(saved.read_text())["result_sha256"]
    again = _command(
        tmp_path, "quantitation-report", tmp_path / "report", "--output", tmp_path / "again"
    )
    assert again["result_sha256"] == receipt["result_sha256"]
    for name in report.REPORT_FILENAMES:
        assert (tmp_path / "again" / name).read_bytes() == (tmp_path / "report" / name).read_bytes()
    refused = _command(
        tmp_path, "quantitation-report", saved, "--output", tmp_path / "report", check=False
    )
    assert refused.returncode == 1 and "already exists" in refused.stderr


def test_quantify_batch_does_not_create_a_missing_store(tmp_path):
    method = tmp_path / "method.json"
    method.write_text(json.dumps(_declared()), encoding="utf-8")
    missing = tmp_path / "no-store"
    refused = _command(
        tmp_path,
        *("quantify-batch", "batch-1", method),
        *("--store", missing, "--output", tmp_path / "report"),
        check=False,
    )
    assert refused.returncode == 1 and "not a service data directory" in refused.stderr
    assert not missing.exists()


@pytest.mark.r_backend
def test_installed_client_exports_every_outcome_of_a_simulated_batch(tmp_path):
    r, library = _r_runtime()
    exported = subprocess.check_output(
        [r, "--vanilla", "--slave", "-e"]
        + [
            f'cat("measure_quantify_batch" %in% getNamespaceExports(loadNamespace("measure", "{library}")))'
        ],
        text=True,
    )
    if exported != "TRUE":
        pytest.skip("The installed measure has no measure_quantify_batch()")
    batch_id = _simulated_batch("local")
    method = tmp_path / "method.json"
    method.write_text(json.dumps(_declared()), encoding="utf-8")
    receipt = _command(
        tmp_path,
        *("quantify-batch", batch_id, method),
        *("--store", tmp_path / "store", "--output", tmp_path / "report"),
        *("--r", r, "--r-library", library),
    )
    assert receipt["batch_id"] == batch_id
    rows = _rows((tmp_path / "report" / "results.csv").read_bytes())
    assert [row["outcome"] for row in rows] == [
        *["calibrated"] * 4,
        *("blank_ok", "qc_pass", "qc_fail"),
        *("ok", "ok", "below_lloq", "above_uloq", "missing_peak", "interfered_peak"),
    ]
    assert float(rows[7]["reported_concentration"]) == pytest.approx(3, rel=0.02)
    assert float(rows[8]["reported_concentration"]) == pytest.approx(120, rel=0.02)
    assert [row["reported_concentration"] for row in rows[9:]] == [""] * 4

    page = _Page((tmp_path / "report" / "report.html").read_bytes())
    assert page.external == []
    assert (
        "2 of 6 unknown injections have a reported concentration. Check failed for item 6."
        in page.text
    )
    assert "No peak in the window, which is not zero" in page.text
    assert "Several peaks in the window, none chosen" in page.text
    # Items without a usable peak have no place on the calibration line.
    assert page.roles == ["standard"] * 4 + ["qc"] * 2 + ["unknown"] * 4
