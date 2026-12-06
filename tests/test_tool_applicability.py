"""Structural dataset tool applicability tests and selection evaluation (#135)."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from measure_service import (
    acquisition_models,
    acquisition_store,
    analysis_evidence,
    batch_exports,
    batches,
    server,
    storage,
    tool_catalog,
)
from measure_service.analysis_models import Dataset, Trace
from measure_service.applicability import (
    APPLICABILITY_PROFILE,
    ORDERING_POLICY,
    SCOPE_NOTICE,
    ApplicabilityContext,
    applicable_tools_for_record,
)
from measure_service.capture_cache import CaptureCache
from measure_service.vocabularies import VocabularyAnnotationSpec


def _scalar_trace(
    *,
    trace_id: str = "t1",
    separation: str = "LC",
    detector: str = "UV",
    channel: str = "uv-254",
    sample_type: str = "unknown",
    axis_unit: str = "min",
) -> Trace:
    return Trace(
        trace_id=trace_id,
        sample_id="s1",
        injection_id="inj1",
        channel=channel,
        separation=separation,
        detector=detector,
        axis_unit=axis_unit,
        signal_unit="mAU" if detector == "UV" else "mV",
        sample_type=sample_type,
        axis=[1.0, 2.0, 3.0, 4.0, 5.0],
        signal=[0.1, 0.4, 1.2, 0.5, 0.1],
    )


def _dummy_acquisition_files() -> dict[str, str]:
    files = {name: "header\n" for name in acquisition_models.CSV_MEMBER_NAMES}
    files["manifest.dcf"] = "Format: measure-acquisition/1\n"
    return files


def _register_dad_acquisition(owner: str = "local") -> dict[str, Any]:
    def stub_worker(_payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "profile": "measure-acquisition-inspection/1",
            "summary": {
                "counts": {"samples": 1, "streams": 1, "scans": 0, "arrays": 1, "curves": 0},
                "streams": [
                    {
                        "stream_id": "dad-1",
                        "injection_id": "inj-1",
                        "channel_id": "ch-dad",
                        "kind": "dad",
                        "time_unit": "min",
                        "mz_unit": None,
                        "value_name": "absorbance",
                        "value_unit": "mAU",
                    }
                ],
                "arrays": [{"array_id": "arr-1", "stream_id": "dad-1", "point_count": 64}],
                "samples": ["s-dad"],
                "injections": [{"injection_id": "inj-1", "sample_id": "s-dad"}],
                "channels": [{"channel_id": "ch-dad", "channel_name": "DAD 200-400 nm"}],
                "sources": [],
            },
        }

    return acquisition_store.register_acquisition(
        owner, _dummy_acquisition_files(), worker=stub_worker
    )


def _register_ms_acquisition(owner: str = "local") -> dict[str, Any]:
    files = _dummy_acquisition_files()
    files["streams.csv"] = "stream_id\nms1\n"

    def stub_worker(_payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "profile": "measure-acquisition-inspection/1",
            "summary": {
                "counts": {"samples": 1, "streams": 1, "scans": 12, "arrays": 0, "curves": 0},
                "streams": [
                    {
                        "stream_id": "ms-1",
                        "injection_id": "inj-ms",
                        "channel_id": "ch-ms",
                        "kind": "ms_scans",
                        "time_unit": "min",
                        "mz_unit": "m/z",
                        "value_name": "intensity",
                        "value_unit": "counts",
                    }
                ],
                "samples": ["s-ms"],
                "injections": [{"injection_id": "inj-ms", "sample_id": "s-ms"}],
                "channels": [{"channel_id": "ch-ms", "channel_name": "MS1 Centroid"}],
                "sources": [],
            },
        }

    return acquisition_store.register_acquisition(owner, files, worker=stub_worker)


def _bucket_map(entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {item["tool"]: item for item in entries}


def test_every_catalog_tool_has_applicability_metadata_and_missing_tool_fails():
    tool_catalog.validate_tool_applicability()
    assert set(tool_catalog.TOOL_APPLICABILITY_BY_NAME) == set(tool_catalog.TOOL_GROUP_BY_NAME)

    # Contract test: adding a tool to the catalog without applicability metadata must fail
    augmented = [*tool_catalog.TOOL_GROUP_BY_NAME, "measurement_unannotated_future_tool"]
    with pytest.raises(ValueError, match="does not cover every tool"):
        tool_catalog.validate_tool_applicability(augmented)


def test_applicability_for_scalar_dad_ms_and_sec_records(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")

    # 1. Scalar LC trace (with declared #133 vocabulary annotation)
    lc_rec = server.register_dataset(
        "local",
        Dataset(title="LC UV trace", traces=[_scalar_trace(separation="LC", detector="UV")]),
        annotations=[
            VocabularyAnnotationSpec(
                target_type="record",
                element="technique",
                vocabulary="chmo",
                term_id="CHMO:0001004",
                label="liquid chromatography",
                declared_by="analyst",
            )
        ],
    )
    lc = applicable_tools_for_record("local", lc_rec["dataset_id"], record_kind="dataset")
    assert lc["profile"] == APPLICABILITY_PROFILE
    assert lc["ordering_policy"] == ORDERING_POLICY
    assert "structural" in lc["scope_notice"].lower()
    assert "appropriate" in lc["scope_notice"].lower()
    assert lc["scope_notice"] == SCOPE_NOTICE
    assert lc["observed_structure"]["dimensionality"] == ["1d_trace"]
    assert lc["observed_structure"]["separations"] == ["LC"]
    assert len(lc["observed_structure"]["vocabulary_terms"]) == 1

    lc_app = _bucket_map(lc["applicable"])
    lc_could = _bucket_map(lc["could_apply"])
    lc_not = _bucket_map(lc["not_applicable"])
    assert len(lc_app) + len(lc_could) + len(lc_not) == len(tool_catalog.TOOL_GROUP_BY_NAME)

    assert "measurement_inspect_dataset" in lc_app
    assert "measurement_analyze_chromatogram" in lc_app
    assert "measurement_create_chromatogram_batch" in lc_app
    assert "measurement_quantify_peak" in lc_could
    assert set(lc_could["measurement_quantify_peak"]["missing_requirements"]) == {
        "prior_chromatogram_analysis",
        "prior_quantifiable_peak",
        "calibration",
    }
    assert "measurement_analyze_sec" in lc_not
    assert "separation" in lc_not["measurement_analyze_sec"]["unmet_requirements"]
    assert "measurement_read_dad_plane" in lc_not
    assert "record_kind" in lc_not["measurement_read_dad_plane"]["unmet_requirements"]
    assert "dimensionality" in lc_not["measurement_read_dad_plane"]["unmet_requirements"]
    assert "measurement_extract_ms_trace" in lc_not
    assert "dimensionality" in lc_not["measurement_extract_ms_trace"]["unmet_requirements"]

    # 2. DAD 2D array acquisition
    dad_rec = _register_dad_acquisition("local")
    dad = applicable_tools_for_record("local", dad_rec["acquisition_id"], record_kind="acquisition")
    assert dad["observed_structure"]["dimensionality"] == ["2d_array"]
    dad_app = _bucket_map(dad["applicable"])
    dad_not = _bucket_map(dad["not_applicable"])
    assert "measurement_get_acquisition" in dad_app
    assert "measurement_read_dad_plane" in dad_app
    assert "measurement_extract_ms_trace" in dad_not
    assert "dimensionality" in dad_not["measurement_extract_ms_trace"]["unmet_requirements"]
    assert "measurement_analyze_chromatogram" in dad_not
    assert "record_kind" in dad_not["measurement_analyze_chromatogram"]["unmet_requirements"]

    # 3. Native MS scan acquisition
    ms_rec = _register_ms_acquisition("local")
    ms = applicable_tools_for_record("local", ms_rec["acquisition_id"], record_kind="acquisition")
    assert ms["observed_structure"]["dimensionality"] == ["ms_scans"]
    ms_app = _bucket_map(ms["applicable"])
    ms_could = _bucket_map(ms["could_apply"])
    ms_not = _bucket_map(ms["not_applicable"])
    assert "measurement_get_acquisition" in ms_app
    assert "measurement_extract_ms_trace" in ms_app
    assert "measurement_get_ms_trace" in ms_could
    assert ms_could["measurement_get_ms_trace"]["missing_requirements"] == ["prior_ms_trace"]
    assert "measurement_read_dad_plane" in ms_not
    assert "dimensionality" in ms_not["measurement_read_dad_plane"]["unmet_requirements"]

    # 4. SEC trace: with vs without calibration context
    sec_rec = server.register_dataset(
        "local",
        Dataset(title="Polystyrene SEC", traces=[_scalar_trace(separation="SEC", detector="RI")]),
    )
    sec_with_cal = applicable_tools_for_record(
        "local",
        sec_rec["dataset_id"],
        record_kind="dataset",
        context=ApplicabilityContext(has_calibration=True),
    )
    sec_without_cal = applicable_tools_for_record(
        "local",
        sec_rec["dataset_id"],
        record_kind="dataset",
        context=ApplicabilityContext(has_calibration=False),
    )
    assert "measurement_analyze_sec" in _bucket_map(sec_with_cal["applicable"])
    assert "measurement_analyze_sec" not in _bucket_map(sec_without_cal["applicable"])
    sec_missing = _bucket_map(sec_without_cal["could_apply"])["measurement_analyze_sec"]
    assert sec_missing["missing_requirements"] == ["calibration"]
    assert "calibration" in sec_missing["reason"].lower()

    # Removing axis_unit context also moves 1D analyses into could_apply naming axis_unit
    sec_no_unit = applicable_tools_for_record(
        "local",
        sec_rec["dataset_id"],
        record_kind="dataset",
        context=ApplicabilityContext(has_calibration=True, has_axis_unit=False),
    )
    assert (
        "axis_unit"
        in _bucket_map(sec_no_unit["could_apply"])["measurement_analyze_sec"][
            "missing_requirements"
        ]
    )
    assert (
        "axis_unit"
        in _bucket_map(sec_no_unit["could_apply"])["measurement_analyze_chromatogram"][
            "missing_requirements"
        ]
    )

    # Unsupported SEC axis unit ("s") rejects measurement_analyze_sec even with calibration,
    # whereas "mL" is accepted.
    sec_sec_unit = server.register_dataset(
        "local",
        Dataset(
            title="SEC in seconds",
            traces=[_scalar_trace(separation="SEC", detector="RI", axis_unit="s")],
        ),
    )
    sec_bad_unit = applicable_tools_for_record(
        "local",
        sec_sec_unit["dataset_id"],
        record_kind="dataset",
        context=ApplicabilityContext(has_calibration=True),
    )
    assert "measurement_analyze_sec" not in _bucket_map(sec_bad_unit["applicable"])
    sec_unit_not = _bucket_map(sec_bad_unit["not_applicable"])["measurement_analyze_sec"]
    assert "axis_unit" in sec_unit_not["unmet_requirements"]
    assert "min" in sec_unit_not["reason"] and "mL" in sec_unit_not["reason"]

    sec_ml_unit = server.register_dataset(
        "local",
        Dataset(
            title="SEC in mL",
            traces=[_scalar_trace(separation="SEC", detector="RI", axis_unit="mL")],
        ),
    )
    sec_good_ml = applicable_tools_for_record(
        "local",
        sec_ml_unit["dataset_id"],
        record_kind="dataset",
        context=ApplicabilityContext(has_calibration=True),
    )
    assert "measurement_analyze_sec" in _bucket_map(sec_good_ml["applicable"])


def test_sec_comparison_allows_cross_dataset_owned_analyses(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")

    sec_a = server.register_dataset(
        "local",
        Dataset(title="SEC sample A", traces=[_scalar_trace(separation="SEC", detector="RI")]),
    )
    sec_b = server.register_dataset(
        "local",
        Dataset(title="SEC sample B", traces=[_scalar_trace(separation="SEC", detector="RI")]),
    )
    with storage.connect() as con:
        con.execute(
            "INSERT INTO analyses VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "sec-an-a",
                "local",
                sec_a["dataset_id"],
                "t1",
                "sec",
                "{}",
                "{}",
                "{}",
                "2026-12-05T00:00:00Z",
            ),
        )

    # With only one SEC analysis total, comparison still needs another SEC analysis
    only_one = applicable_tools_for_record("local", sec_a["dataset_id"], record_kind="dataset")
    assert "measurement_compare_sec" in _bucket_map(only_one["could_apply"])

    # Once a second owned SEC dataset also has a completed SEC analysis, both datasets become
    # ready for cross-dataset comparison.
    with storage.connect() as con:
        con.execute(
            "INSERT INTO analyses VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "sec-an-b",
                "local",
                sec_b["dataset_id"],
                "t1",
                "sec",
                "{}",
                "{}",
                "{}",
                "2026-12-05T00:01:00Z",
            ),
        )

    for ds_id in (sec_a["dataset_id"], sec_b["dataset_id"]):
        report = applicable_tools_for_record("local", ds_id, record_kind="dataset")
        assert "measurement_compare_sec" in _bucket_map(report["applicable"])
        ready_next = {
            step["tool"] for step in report["next_in_workflow"] if step["status"] == "ready"
        }
        assert "measurement_compare_sec" in ready_next


def test_sec_progress_and_quantifiable_peak_gates(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")

    sec_ds = server.register_dataset(
        "local",
        Dataset(
            title="SEC with chrom run", traces=[_scalar_trace(separation="SEC", detector="RI")]
        ),
    )
    lc_empty = server.register_dataset(
        "local",
        Dataset(title="LC empty peaks", traces=[_scalar_trace(separation="LC", detector="UV")]),
    )
    lc_peaks = server.register_dataset(
        "local",
        Dataset(
            title="LC with integrated peak", traces=[_scalar_trace(separation="LC", detector="UV")]
        ),
    )
    with storage.connect() as con:
        # Completed chromatogram analysis on SEC dataset, zero SEC analyses, empty peaks
        con.execute(
            "INSERT INTO analyses VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "chrom-on-sec",
                "local",
                sec_ds["dataset_id"],
                "t1",
                "chromatogram",
                "{}",
                json.dumps({"peaks": []}),
                "{}",
                "2026-12-05T00:00:00Z",
            ),
        )
        # Chromatogram analysis on LC with empty peaks
        con.execute(
            "INSERT INTO analyses VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "chrom-empty",
                "local",
                lc_empty["dataset_id"],
                "t1",
                "chromatogram",
                "{}",
                json.dumps({"peaks": []}),
                "{}",
                "2026-12-05T00:01:00Z",
            ),
        )
        # Chromatogram analysis on LC with a valid integrated peak
        con.execute(
            "INSERT INTO analyses VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "chrom-valid",
                "local",
                lc_peaks["dataset_id"],
                "t1",
                "chromatogram",
                "{}",
                json.dumps({"peaks": [{"peak_id": 1, "area": 12.5}]}),
                "{}",
                "2026-12-05T00:02:00Z",
            ),
        )

    sec_report = applicable_tools_for_record(
        "local",
        sec_ds["dataset_id"],
        record_kind="dataset",
        context=ApplicabilityContext(has_calibration=True, task_focus="sec"),
    )
    sec_next = [step["tool"] for step in sec_report["next_in_workflow"]]
    assert "measurement_analyze_sec" in sec_next

    empty_report = applicable_tools_for_record(
        "local",
        lc_empty["dataset_id"],
        record_kind="dataset",
        context=ApplicabilityContext(has_calibration=True),
    )
    assert "measurement_quantify_peak" in _bucket_map(empty_report["could_apply"])
    assert _bucket_map(empty_report["could_apply"])["measurement_quantify_peak"][
        "missing_requirements"
    ] == ["prior_quantifiable_peak"]
    assert "measurement_quantify_peak" not in [
        step["tool"] for step in empty_report["next_in_workflow"]
    ]

    valid_report = applicable_tools_for_record(
        "local",
        lc_peaks["dataset_id"],
        record_kind="dataset",
        context=ApplicabilityContext(has_calibration=True),
    )
    assert "measurement_quantify_peak" in _bucket_map(valid_report["applicable"])
    assert "measurement_quantify_peak" in [
        step["tool"] for step in valid_report["next_in_workflow"]
    ]


def test_tool_groups_deployment_filter_marks_disabled_applicable_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")
    monkeypatch.setattr(server.mcp, "_selected_groups", frozenset({"discovery", "traces"}))

    sec_rec = server.register_dataset(
        "local",
        Dataset(title="SEC trace", traces=[_scalar_trace(separation="SEC", detector="RI")]),
    )

    async def exercise():
        async with create_connected_server_and_client_session(server.mcp) as session:
            result = await session.call_tool(
                "measurement_applicable_tools",
                {
                    "record_kind": "dataset",
                    "record_id": sec_rec["dataset_id"],
                    "context": {"has_calibration": True, "task_focus": "sec"},
                },
            )
            assert not result.isError
            data = result.structuredContent
            assert data["determinism"]["enabled_tool_groups"] == ["discovery", "traces"]
            assert data["determinism"]["catalog_version"] == tool_catalog.TOOL_CATALOG_VERSION
            app_map = _bucket_map(data["applicable"])
            assert "measurement_analyze_sec" in app_map
            assert app_map["measurement_analyze_sec"]["tool_group"] == "sec"
            assert app_map["measurement_analyze_sec"]["enabled_in_deployment"] is False
            assert app_map["measurement_analyze_chromatogram"]["enabled_in_deployment"] is True
            assert data["deployment_filter"]["applicable_disabled_count"] >= 1
            # Deterministic across repeated identical calls
            second = await session.call_tool(
                "measurement_applicable_tools",
                {
                    "record_kind": "dataset",
                    "record_id": sec_rec["dataset_id"],
                    "context": {"has_calibration": True, "task_focus": "sec"},
                },
            )
            assert second.structuredContent == data

    asyncio.run(exercise())


def test_deterministic_model_client_selection_evaluation(tmp_path, monkeypatch):
    """Fixed dataset+task evaluation comparing first-tool applicability with vs without the tool.

    Baseline simulates a model client choosing its first tool by matching task
    keywords against the full 86-tool catalog prose descriptions alone.
    Structure-guided simulates a client consulting measurement_applicable_tools
    and picking the first ready workflow/applicable tool matching the task.
    """
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")
    storage.connect().close()

    lc_rec = server.register_dataset(
        "local",
        Dataset(title="LC chromatogram", traces=[_scalar_trace(separation="LC", detector="UV")]),
    )
    sec_rec = server.register_dataset(
        "local",
        Dataset(title="Polymer SEC", traces=[_scalar_trace(separation="SEC", detector="RI")]),
    )
    dad_rec = _register_dad_acquisition("local")
    ms_rec = _register_ms_acquisition("local")

    # Fetch real advertised tool descriptions from the MCP server
    tools = asyncio.run(server.mcp.registered_tools())
    descriptions = {tool.name: f"{tool.name} {tool.description or ''}".lower() for tool in tools}

    def prose_only_first_tool(prompt: str) -> str:
        tokens = set(re.findall(r"[a-z0-9]+", prompt.lower()))
        best_name = ""
        best_score = -1
        for name, text in descriptions.items():
            if name in {
                "measurement_applicable_tools",
                "measurement_capabilities",
                "measurement_registry_capabilities",
                "measurement_method_capabilities",
            }:
                continue
            words = set(re.findall(r"[a-z0-9]+", text))
            score = len(tokens & words)
            if score > best_score:
                best_score = score
                best_name = name
        return best_name

    def structure_guided_first_tool(report: dict[str, Any]) -> str:
        ready = [step["tool"] for step in report["next_in_workflow"] if step["status"] == "ready"]
        if ready:
            return ready[0]
        focused = [
            item["tool"]
            for item in report["applicable"]
            if item["matches_task_focus"] and item["workflow_stage"] in {"analyze", "inspect"}
        ]
        if focused:
            return focused[0]
        return report["applicable"][0]["tool"]

    cases = [
        (
            "LC peak integration",
            "dataset",
            lc_rec["dataset_id"],
            ApplicabilityContext(task_focus="chromatogram"),
            "integrate chromatogram peaks and export batch evidence",
        ),
        (
            "SEC molecular weight with calibration",
            "dataset",
            sec_rec["dataset_id"],
            ApplicabilityContext(has_calibration=True, task_focus="sec"),
            "compare molecular weight distribution from SEC run",
        ),
        (
            "SEC molecular weight without calibration",
            "dataset",
            sec_rec["dataset_id"],
            ApplicabilityContext(has_calibration=False, task_focus="sec"),
            "calculate SEC molecular weight averages with standards",
        ),
        (
            "DAD spectrum plane slice",
            "acquisition",
            dad_rec["acquisition_id"],
            ApplicabilityContext(task_focus="dad"),
            "inspect trace chromatogram spectrum wavelength absorbance",
        ),
        (
            "Native MS extracted ion chromatogram",
            "acquisition",
            ms_rec["acquisition_id"],
            ApplicabilityContext(task_focus="ms"),
            "read centroid ms trace points and source rows",
        ),
        (
            "Peak quantitation before chromatogram analysis",
            "dataset",
            lc_rec["dataset_id"],
            ApplicabilityContext(has_calibration=True, task_focus="quantitation"),
            "quantify peak concentration from calibration standards",
        ),
    ]

    baseline_hits = 0
    guided_hits = 0
    evaluation_rows = []
    for label, kind, rec_id, ctx, prompt in cases:
        report = applicable_tools_for_record("local", rec_id, record_kind=kind, context=ctx)
        valid_applicable = {item["tool"] for item in report["applicable"]}
        baseline_choice = prose_only_first_tool(prompt)
        guided_choice = structure_guided_first_tool(report)
        baseline_ok = baseline_choice in valid_applicable
        guided_ok = guided_choice in valid_applicable
        baseline_hits += int(baseline_ok)
        guided_hits += int(guided_ok)
        evaluation_rows.append(
            {
                "case": label,
                "baseline_tool": baseline_choice,
                "baseline_applicable": baseline_ok,
                "guided_tool": guided_choice,
                "guided_applicable": guided_ok,
            }
        )

    assert len(evaluation_rows) == 6
    assert guided_hits == len(cases), json.dumps(evaluation_rows, indent=2)
    assert guided_hits > baseline_hits, json.dumps(evaluation_rows, indent=2)


def test_chromatogram_workflow_progress_independent_of_sec(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")

    sec_ds = server.register_dataset(
        "local",
        Dataset(
            title="SEC with completed SEC run",
            traces=[_scalar_trace(separation="SEC", detector="RI")],
        ),
    )
    with storage.connect() as con:
        con.execute(
            "INSERT INTO analyses VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "sec-only",
                "local",
                sec_ds["dataset_id"],
                "t1",
                "sec",
                "{}",
                "{}",
                "{}",
                "2026-12-05T00:00:00Z",
            ),
        )

    chrom_report = applicable_tools_for_record(
        "local",
        sec_ds["dataset_id"],
        record_kind="dataset",
        context=ApplicabilityContext(task_focus="chromatogram"),
    )
    chrom_next = [step["tool"] for step in chrom_report["next_in_workflow"]]
    assert "measurement_analyze_chromatogram" in chrom_next


def test_captured_export_and_evidence_gates(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")
    monkeypatch.setattr(
        batch_exports, "_CAPTURE_CACHE", CaptureCache(max_bytes=batch_exports.MAX_EXPORT_BYTES)
    )
    monkeypatch.setattr(
        server, "_EVIDENCE_CAPTURE_CACHE", CaptureCache(max_bytes=server.MAX_EVIDENCE_CACHE_BYTES)
    )

    lc_rec = server.register_dataset(
        "local",
        Dataset(title="LC snapshot gate", traces=[_scalar_trace(separation="LC", detector="UV")]),
    )
    batch = batches.create_batch(
        "local",
        {
            "title": "Exportable batch",
            "method": {},
            "inputs": [{"dataset_id": lc_rec["dataset_id"], "trace_id": "t1", "role": "reference"}],
        },
        "batch-create-1",
    )
    chrom_result = {
        "kind": "chromatogram",
        "peak_count": 1,
        "peaks": [
            {
                "peak_id": 1,
                "location": 3.0,
                "height": 1.2,
                "left_base": 1.0,
                "right_base": 5.0,
                "prominence": 1.1,
                "area": 4.0,
            }
        ],
        "processed_trace": {"axis": [1.0, 2.0, 3.0, 4.0, 5.0], "signal": [0.1, 0.4, 1.2, 0.5, 0.1]},
        "warnings": [],
        "notes": [],
    }
    _, digest = server.dataset_for("local", lc_rec["dataset_id"])
    saved = server.save_analysis(
        "local",
        lc_rec["dataset_id"],
        "t1",
        "chromatogram",
        server.ChromatogramMethod().model_dump(mode="json"),
        chrom_result,
        digest,
    )

    before_capture = applicable_tools_for_record(
        "local", lc_rec["dataset_id"], record_kind="dataset"
    )
    before_could = _bucket_map(before_capture["could_apply"])
    assert before_could["measurement_read_chromatogram_batch_export"]["missing_requirements"] == [
        "captured_batch_export"
    ]
    assert before_could["measurement_read_chromatogram_evidence"]["missing_requirements"] == [
        "captured_chromatogram_evidence"
    ]

    batch_exports.export_batch("local", batch["batch_id"], batch["revision"], "references")
    store_identity = server._evidence_store_identity()
    snapshot = analysis_evidence.capture_evidence(
        server._owned_chromatogram_evidence("local", saved["analysis_id"])
    )
    manifest = analysis_evidence.manifest_for(snapshot)
    server._cache_evidence_snapshot(
        "local", saved["analysis_id"], manifest["evidence_sha256"], snapshot, store_identity
    )

    after_capture = applicable_tools_for_record(
        "local", lc_rec["dataset_id"], record_kind="dataset"
    )
    after_app = _bucket_map(after_capture["applicable"])
    assert "measurement_read_chromatogram_batch_export" in after_app
    assert "measurement_read_chromatogram_evidence" in after_app


def test_batch_run_gate_and_existing_batch_workflow_steps(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_MCP_IDENTITY", "local")

    lc_rec = server.register_dataset(
        "local",
        Dataset(title="LC batch workflow", traces=[_scalar_trace(separation="LC", detector="UV")]),
    )
    batch = batches.create_batch(
        "local",
        {
            "title": "Pending batch",
            "method": {},
            "inputs": [{"dataset_id": lc_rec["dataset_id"], "trace_id": "t1", "role": "reference"}],
        },
        "batch-pending-1",
    )

    before_run = applicable_tools_for_record(
        "local",
        lc_rec["dataset_id"],
        record_kind="dataset",
        context=ApplicabilityContext(task_focus="batch"),
    )
    before_could = _bucket_map(before_run["could_apply"])
    assert before_could["measurement_get_chromatogram_batch_run"]["missing_requirements"] == [
        "prior_chromatogram_batch_run"
    ]
    before_next = [step["tool"] for step in before_run["next_in_workflow"]]
    assert "measurement_get_chromatogram_batch" in before_next
    assert "measurement_run_chromatogram_batch" in before_next
    assert "measurement_export_chromatogram_batch" in before_next
    assert "measurement_get_chromatogram_batch_run" not in before_next

    with storage.connect() as con:
        con.execute(
            "INSERT INTO analysis_batch_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "run-1",
                "local",
                batch["batch_id"],
                "run-key-1",
                "digest-1",
                1,
                1,
                1,
                "2026-12-06T00:00:00Z",
            ),
        )

    after_run = applicable_tools_for_record(
        "local",
        lc_rec["dataset_id"],
        record_kind="dataset",
        context=ApplicabilityContext(task_focus="batch"),
    )
    assert "measurement_get_chromatogram_batch_run" in _bucket_map(after_run["applicable"])
    after_next = [step["tool"] for step in after_run["next_in_workflow"]]
    assert "measurement_get_chromatogram_batch_run" in after_next
    assert "measurement_run_chromatogram_batch" not in after_next
