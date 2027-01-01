"""Local instrument files: confinement, digests and end-to-end analysis."""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import zipfile
from types import SimpleNamespace

import pytest

from measure_service import batch_capture, batches, local_files, server
from measure_service.batch_models import BatchSpec
from measure_service.batch_snapshot import decode_snapshot


@pytest.fixture
def runs(tmp_path, monkeypatch):
    folder = tmp_path / "runs"
    (folder / "december").mkdir(parents=True)
    (folder / "blank.D").mkdir()
    (folder / "blank.D" / "dad1A.ch").write_bytes(b"x")
    (folder / "a.csv").write_text("time,ri\n1,0\n2,5\n3,0\n")
    (folder / "december" / "b.csv").write_text("time,ri\n1,0\n2,7\n3,0\n")
    (folder / ".hidden.csv").write_text("no")
    (tmp_path / "secret.csv").write_text("time,ri\n1,1\n2,1\n3,1\n")
    os.symlink(tmp_path / "secret.csv", folder / "link.csv")
    monkeypatch.setenv(local_files.IMPORT_DIRS_ENV, json.dumps([str(folder)]))
    return folder


def _request(**changes) -> local_files.LocalImport:
    return local_files.LocalImport.model_validate(
        {
            "title": "t",
            "files": ["runs/a.csv"],
            "separation": "SEC",
            "axis_unit": "min",
            "signal_unit": "mV",
            "text": {
                "axis_column": "time",
                "signal_columns": [{"column": "ri", "channel": "ri"}],
            },
            **changes,
        }
    )


def _curve(path, **changes) -> dict:
    return {
        "channel": "ri",
        "detector": None,
        "axis_unit": None,
        "signal_unit": None,
        "source_name": path.name,
        "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "axis": [1, 2, 3],
        "signal": [0, 5, 0],
        **changes,
    }


def test_listing_covers_approved_folders_without_links_or_hidden_files(runs):
    listed = local_files.list_files(None, None, 50)
    assert {item["file"] for item in listed["files"]} == {
        "runs/a.csv",
        "runs/blank.D",
        "runs/december/b.csv",
    }
    assert listed["complete"]
    assert str(runs) not in json.dumps(listed)
    only = local_files.list_files("runs/december", "*.CSV", 50)
    assert [item["file"] for item in only["files"]] == ["runs/december/b.csv"]


@pytest.mark.parametrize(
    "name",
    [
        "runs/../secret.csv",
        "runs/link.csv",
        "runs/missing.csv",
        "/etc/passwd",
        "other/a.csv",
        "runs",
        "a.csv",
        "runs\\a.csv",
        "runs/december",
    ],
)
def test_names_outside_approved_folders_are_refused(runs, name):
    with pytest.raises(ValueError):
        local_files.resolve(name, local_files.import_roots())
    with pytest.raises(ValueError):
        local_files.list_files(name + "/..", None, 5)


def test_feature_is_off_until_folders_are_approved(monkeypatch):
    monkeypatch.delenv(local_files.IMPORT_DIRS_ENV, raising=False)
    with pytest.raises(ValueError, match="No local folders are approved"):
        local_files.list_files(None, None, 5)
    monkeypatch.setenv(local_files.IMPORT_DIRS_ENV, '["relative"]')
    with pytest.raises(ValueError, match="not an existing folder"):
        local_files.import_roots()


def test_hosted_identities_cannot_reach_local_files(runs, monkeypatch):
    monkeypatch.setattr(server, "identity", lambda ctx: "connect:someone")
    with pytest.raises(ValueError, match="local stdio client"):
        server.measurement_list_local_files(SimpleNamespace())


def test_reader_digest_must_match_the_file(runs):
    good = _curve(runs / "a.csv")
    dataset, source, receipts = local_files.read_dataset(
        _request(), lambda payload: {"runs": [{"curves": [good]}]}
    )
    assert dataset.traces[0].trace_id == "a/ri"
    assert dataset.traces[0].signal_unit == "mV"
    assert receipts[0]["source_sha256"] == good["source_sha256"]
    assert source["source_sha256"] == hashlib.sha256(source["content"].encode()).hexdigest()
    assert json.loads(source["content"])["traces"] == source["mapping"]["traces"]

    changed = good | {"source_sha256": "0" * 64}
    with pytest.raises(ValueError, match="changed while it was read"):
        local_files.read_dataset(_request(), lambda payload: {"runs": [{"curves": [changed]}]})
    outside = good | {"source_name": "../secret.csv"}
    with pytest.raises(ValueError, match="outside the requested run"):
        local_files.read_dataset(_request(), lambda payload: {"runs": [{"curves": [outside]}]})


def test_run_folder_with_a_link_inside_is_refused(runs, tmp_path):
    def no_worker(payload):
        raise AssertionError("R must not start")

    for target in (tmp_path / "secret.csv", tmp_path):
        link = runs / "blank.D" / "dad1B.ch"
        os.symlink(target, link)
        with pytest.raises(ValueError, match="contains a link"):
            local_files.read_dataset(_request(files=["runs/blank.D"], text=None), no_worker)
        link.unlink()


def test_link_created_while_reading_is_refused(runs, tmp_path):
    detector = runs / "blank.D" / "dad1A.ch"

    def worker(payload):
        detector.unlink()
        os.symlink(tmp_path / "secret.csv", detector)
        curve = _curve(detector, source_name="blank.D/dad1A.ch")
        return {"runs": [{"curves": [curve]}]}

    with pytest.raises(ValueError, match="outside the requested run"):
        local_files.read_dataset(_request(files=["runs/blank.D"], text=None), worker)


@pytest.mark.parametrize("mode", ["references", "self_contained"])
@pytest.mark.parametrize("axis", [[1, 2, 3], [3, 2, 1]])
def test_batches_of_imported_traces_can_be_exported(runs, tmp_path, monkeypatch, mode, axis):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "store"))
    files = ["runs/a.csv", "runs/december/b.csv"]
    paths = [runs / "a.csv", runs / "december" / "b.csv"]
    dataset, source, _ = local_files.read_dataset(
        _request(files=files, separation="LC"),
        lambda payload: {"runs": [{"curves": [_curve(path, axis=axis)]} for path in paths]},
    )
    receipt = server.register_dataset("owner", dataset, source)
    batch = batches.create_batch(
        "owner",
        BatchSpec(
            title="imported",
            method={},
            inputs=[
                {
                    "dataset_id": receipt["dataset_id"],
                    "trace_id": dataset.traces[0].trace_id,
                    "role": "unknown",
                }
            ],
        ),
        "create",
    )
    document = decode_snapshot(
        batch_capture.capture_snapshot("owner", batch["batch_id"], batch["revision"], mode)
    )
    exported = document["datasets"][0]["source"]
    assert exported["kind"] == "local_files"
    order = "reversed" if axis[0] > axis[-1] else None
    assert [entry.get("axis_order") for entry in exported["mapping"]["traces"]] == [order] * 2


def test_a_decreasing_axis_is_reversed_with_its_signal_and_recorded(runs):
    paths = [runs / "a.csv", runs / "december" / "b.csv"]
    curves = [_curve(paths[0], axis=[1800, 1750, 1640], signal=[1, 5, 2]), _curve(paths[1])]
    dataset, source, receipts = local_files.read_dataset(
        _request(files=["runs/a.csv", "runs/december/b.csv"], separation="other"),
        lambda payload: {"runs": [{"curves": [curve]} for curve in curves]},
    )
    assert dataset.traces[0].axis == [1640, 1750, 1800]
    assert dataset.traces[0].signal == [2, 5, 1]
    assert [receipt["axis_order"] for receipt in receipts] == ["reversed", "as_stored"]
    assert receipts[0]["axis_range"] == [1640, 1800]
    # An import that was not reversed keeps the record it had before.
    assert [set(entry) for entry in source["mapping"]["traces"]] == [
        {"trace_id", "file", "source_sha256", "axis_order"},
        {"trace_id", "file", "source_sha256"},
    ]
    assert json.loads(source["content"])["traces"] == source["mapping"]["traces"]


@pytest.mark.parametrize("axis", [[3, 1, 2], [3, 2, 2], [1, 3, 2]])
def test_an_axis_in_neither_direction_is_still_refused(runs, axis):
    with pytest.raises(ValueError, match="strictly increasing"):
        local_files.read_dataset(
            _request(), lambda payload: {"runs": [{"curves": [_curve(runs / "a.csv", axis=axis)]}]}
        )


def test_injection_ids_stay_unique():
    unique = local_files._unique_stems
    assert unique(["r/a.csv", "r/b.csv"]) == ["a", "b"]
    assert unique(["r/x/a.csv", "r/y/a.csv"]) == ["r:x:a", "r:y:a"]
    assert unique(["r/a.csv", "r/a.txt"]) == ["r:a.csv", "r:a.txt"]


def test_units_are_never_guessed(runs):
    curve = _curve(runs / "a.csv")
    with pytest.raises(ValueError, match="does not state a unit"):
        local_files.read_dataset(
            _request(signal_unit=None), lambda payload: {"runs": [{"curves": [curve]}]}
        )
    stated = curve | {"axis_unit": "mL"}
    with pytest.raises(ValueError, match="states the axis unit"):
        local_files.read_dataset(_request(), lambda payload: {"runs": [{"curves": [stated]}]})


@pytest.mark.r_backend
def test_text_exports_reach_sec_analysis_without_retyping(tmp_path, monkeypatch):
    binary = os.environ.get("MEASURE_MCP_TEST_R")
    if not binary:
        pytest.skip("Set MEASURE_MCP_TEST_R to the qualified R executable")
    monkeypatch.setenv("MEASURE_MCP_R", binary)
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "store"))
    monkeypatch.setattr(server, "identity", lambda ctx: "local")
    folder = tmp_path / "gpc"
    folder.mkdir()
    monkeypatch.setenv(local_files.IMPORT_DIRS_ENV, json.dumps([str(folder)]))
    lines = ["Sample\tPS", "Volume\tRI", "mL\tmV"]
    for index in range(201):
        volume = 10 + index * 0.025
        lines.append(f"{volume:.3f}\t{math.exp(-0.5 * ((volume - 12.5) / 0.4) ** 2):.8f}")
    (folder / "ps-1.txt").write_text("\n".join(lines))

    if not server.run_worker({"operation": "capabilities"}).get("local_file_support"):
        pytest.skip("The installed measure has no instrument file readers")

    import asyncio

    request = _request(
        files=["gpc/ps-1.txt"],
        axis_unit="mL",
        text={
            "axis_column": "Volume",
            "signal_columns": [{"column": "RI", "channel": "ri", "signal_unit": "mV"}],
        },
        signal_unit=None,
    )
    receipt = asyncio.run(server.measurement_register_local_files(request, SimpleNamespace()))
    assert receipt["traces"][0]["point_count"] == 201
    assert (
        receipt["traces"][0]["source_sha256"]
        == hashlib.sha256((folder / "ps-1.txt").read_bytes()).hexdigest()
    )
    method = server.SECMethod.model_validate(
        {
            "standards": [
                {"location": 10 + step, "molecular_weight_g_mol": 10 ** (6 - 0.5 * step)}
                for step in range(6)
            ],
            "integration_range": [11, 14],
            "standard_description": "synthetic",
            "baseline_corrected": True,
            "signal_proportional_to_weight_concentration": True,
        }
    )
    analysis = asyncio.run(
        server.measurement_analyze_sec(receipt["dataset_id"], "ps-1/ri", method, SimpleNamespace())
    )
    assert analysis["summary"]["mp_g_mol"] == pytest.approx(10**4.75, rel=0.01)
    assert analysis["provenance"]["source_sha256"] == receipt["source_sha256"]


@pytest.mark.r_backend
def test_agilent_run_folders_are_read_with_their_detector_digests(tmp_path, monkeypatch):
    binary = os.environ.get("MEASURE_MCP_TEST_R")
    if not binary:
        pytest.skip("Set MEASURE_MCP_TEST_R to the qualified R executable")
    monkeypatch.setenv("MEASURE_MCP_R", binary)
    if not server.run_worker({"operation": "capabilities"}).get("vendor_file_support"):
        pytest.skip("Vendor files need measure readers and chromConverter")
    folder = subprocess.run(
        [
            binary,
            "--vanilla",
            "--slave",
            "-e",
            'cat(system.file("extdata/benzoxazinoid_standards", package="chromConverter"))',
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    monkeypatch.setenv(local_files.IMPORT_DIRS_ENV, json.dumps([folder]))
    listed = local_files.list_files(None, "*.D", 50)
    assert listed["count"] == 10
    request = local_files.LocalImport(
        title="standards",
        files=sorted(item["file"] for item in listed["files"]),
        separation="LC",
        channels=["dad1A"],
    )
    dataset, _, receipts = local_files.read_dataset(request, server.run_worker)
    assert len(dataset.traces) == 10
    assert {trace.signal_unit for trace in dataset.traces} == {"mAU"}
    assert all(receipt["file"].endswith("dad1A.ch") for receipt in receipts)


@pytest.mark.parametrize("folder", [False, True])
def test_replacement_between_conversion_and_digest_aborts_import(runs, folder):
    path = runs / ("blank.D/dad1A.ch" if folder else "a.csv")
    request = _request(files=["runs/blank.D"], text=None) if folder else _request()

    def worker(payload):
        curve = _curve(path, source_name=str(path.relative_to(runs)))
        path.write_text("time,ri\n1,0\n2,7\n3,0\n")
        curve["source_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        return {"runs": [{"curves": [curve]}]}

    with pytest.raises(ValueError, match="changed while it was read"):
        local_files.read_dataset(request, worker)


def test_detector_manifest_checks_all_members_once_per_phase(runs, monkeypatch):
    folder = runs / "blank.D"
    a, b = folder / "dad1A.ch", folder / "dad1B.ch"
    b.write_bytes(b"second")
    curves = [
        _curve(p, channel=ch, source_name=str(p.relative_to(runs)))
        for p, ch in [(a, "uv210"), (a, "uv254"), (b, "ri")]
    ]
    request = _request(files=["runs/blank.D"], text=None)
    hashes = []
    real_hash = local_files._sha256

    def digest(path):
        hashes.append(path)
        return real_hash(path)

    monkeypatch.setattr(local_files, "_sha256", digest)
    _, _, receipts = local_files.read_dataset(request, lambda _: {"runs": [{"curves": curves}]})
    assert hashes.count(a) == hashes.count(b) == 2
    assert [r["source_sha256"] for r in receipts] == [c["source_sha256"] for c in curves]

    def worker(payload):
        (folder / "new.ch").write_bytes(b"late")
        return {"runs": [{"curves": curves}]}

    with pytest.raises(ValueError, match="changed while it was read"):
        local_files.read_dataset(request, worker)

    monkeypatch.setattr(local_files, "MAX_FILE_BYTES", 2)
    with pytest.raises(ValueError, match="byte limit"):
        local_files.read_dataset(request, lambda _: pytest.fail("oversized member reached R"))


# Two bands on an ascending axis, as JCAMP-DX infrared text.
JCAMP = """##TITLE=Synthetic film
##JCAMP-DX=4.24
##DATA TYPE=INFRARED SPECTRUM
##ORIGIN=synthetic
##OWNER=synthetic
##XUNITS=1/CM
##YUNITS=ABSORBANCE
##XFACTOR=1
##YFACTOR=0.001
##FIRSTX=1640
##LASTX=1672
##FIRSTY=25
##NPOINTS=9
##XYDATA=(X++(Y..Y))
1640 25 140 900 310 60
1660 45 480 120 25
##END=
"""


def _r(script: str, *arguments: str) -> str:
    return subprocess.run(
        [os.environ["MEASURE_MCP_R"], "--vanilla", "--slave", "-e", script, "--args", *arguments],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


@pytest.fixture
def spectra(tmp_path, monkeypatch):
    binary = os.environ.get("MEASURE_MCP_TEST_R")
    if not binary:
        pytest.skip("Set MEASURE_MCP_TEST_R to the qualified R executable")
    monkeypatch.setenv("MEASURE_MCP_R", binary)
    folder = tmp_path / "spectra"
    folder.mkdir()
    monkeypatch.setenv(local_files.IMPORT_DIRS_ENV, json.dumps([str(folder)]))
    return folder


def _needs_shared_format_check():
    exported = _r('cat("measure_file_format" %in% getNamespaceExports("measure"))')
    if exported != "TRUE":
        pytest.skip("The installed measure has no measure_file_format()")


def _read_spectrum(name: str):
    request = local_files.LocalImport(title="film", files=[f"spectra/{name}"], separation="other")
    return local_files.read_dataset(request, server.run_worker)


@pytest.mark.r_backend
@pytest.mark.parametrize("name", ["film.jdx", "film.jcamp", "film.dx", "FILM.DX"])
def test_jcamp_text_matches_the_folder_reader_under_every_suffix(spectra, name):
    if name.lower().endswith(".dx"):
        _needs_shared_format_check()
    (spectra / name).write_text(JCAMP)
    dataset, _, receipts = _read_spectrum(name)
    folder = json.loads(
        _r(
            "record <- measure::measure_read_folder(commandArgs(TRUE)[[1]]);"
            "curve <- record$curves;"
            "cat(jsonlite::toJSON(list("
            "axis = curve$.measures[[1]]$location, signal = curve$.measures[[1]]$value,"
            "axis_unit = curve$axis_unit, signal_unit = curve$value_unit,"
            "source_sha256 = record$sources$source_sha256), digits = NA))",
            str(spectra),
        )
    )
    (trace,) = dataset.traces
    assert trace.axis == folder["axis"] == [1640 + 4 * step for step in range(9)]
    assert trace.signal == pytest.approx(folder["signal"], abs=1e-15)
    assert max(trace.signal) == pytest.approx(0.9)
    assert [trace.axis_unit] == folder["axis_unit"] == ["1/CM"]
    assert [trace.signal_unit] == folder["signal_unit"] == ["ABSORBANCE"]
    digest = hashlib.sha256((spectra / name).read_bytes()).hexdigest()
    assert [receipts[0]["source_sha256"]] == folder["source_sha256"] == [digest]


@pytest.mark.r_backend
def test_a_spectrum_stored_from_high_to_low_wavenumber_matches_its_reverse(spectra):
    (spectra / "up.jdx").write_text(JCAMP)
    down = JCAMP.replace("FIRSTX=1640", "FIRSTX=1672").replace("LASTX=1672", "LASTX=1640")
    down = down.replace(
        "1640 25 140 900 310 60\n1660 45 480 120 25", "1672 25 120 480 45 60\n1652 310 900 140 25"
    )
    (spectra / "down.jdx").write_text(down)
    rising, _, up = _read_spectrum("up.jdx")
    falling, _, back = _read_spectrum("down.jdx")
    assert falling.traces[0].axis == rising.traces[0].axis
    assert falling.traces[0].signal == rising.traces[0].signal
    assert (up[0]["axis_order"], back[0]["axis_order"]) == ("as_stored", "reversed")


@pytest.mark.r_backend
def test_zip_dx_still_goes_to_the_vendor_reader(spectra):
    with zipfile.ZipFile(spectra / "run.dx", "w") as archive:
        archive.writestr("injection.acmd", "<x/>")
    # Either the package is missing or it rejects this stub. Both name it.
    with pytest.raises(ValueError, match=r"run\.dx: .*chromConverter"):
        _read_spectrum("run.dx")


@pytest.mark.r_backend
@pytest.mark.parametrize("content", [b"", b"\x01\x00\x02\x00rest"])
def test_dx_that_is_neither_text_nor_an_agilent_run_says_so(spectra, content):
    _needs_shared_format_check()
    (spectra / "bad.dx").write_bytes(content)
    with pytest.raises(ValueError, match="neither JCAMP-DX text nor an Agilent run"):
        _read_spectrum("bad.dx")
