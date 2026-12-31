"""Check installed entrypoints, worker data and documented client workflows."""

import hashlib
import json
import os
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import pytest

import measure_service

ROOT = Path(__file__).resolve().parents[1]


def test_service_distribution_contains_both_import_packages_and_worker():
    distribution = metadata.distribution("measure-service")
    files = {str(path) for path in distribution.files or ()}
    direct_url = json.loads(distribution.read_text("direct_url.json") or "{}")

    if direct_url.get("dir_info", {}).get("editable"):
        pytest.skip("An editable install cannot verify built distribution contents")

    assert "measure_methods/__init__.py" in files
    assert "measure_methods/volume.py" in files
    assert "measure_service/worker.R" in files
    assert {
        "measure_service/analysis_evidence.py",
        "measure_service/evidence_client.py",
        "measure_service/evidence_report.py",
        "measure_service/analysis_models.py",
        "measure_service/analysis_runtime.py",
        "measure_service/analysis_pages.py",
        "measure_service/capture_cache.py",
        "measure_service/connect_hosting.py",
        "measure_service/tool_server.py",
        "measure_service/tool_catalog.py",
        "measure_service/batch_models.py",
        "measure_service/batch_schema.py",
        "measure_service/batches.py",
        "measure_service/batch_execution.py",
        "measure_service/import_origins.py",
        "measure_service/batch_snapshot.py",
        "measure_service/batch_capture.py",
        "measure_service/batch_bundle.py",
        "measure_service/batch_exports.py",
        "measure_service/batch_snapshot_client.py",
        "measure_service/batch_restore.py",
        "measure_service/pilot_numerics.py",
        "measure_service/pilot_checks.py",
        "measure_service/pilot_evidence.py",
        "measure_service/pilot_transport.py",
        "measure_service/pilot_cli.py",
        "measure_service/client_cli.py",
        "measure_service/decision_history.py",
        "measure_service/decision_record.py",
        "measure_service/store_operations.py",
        "measure_service/store_cli.py",
        "measure_service/http_operations.py",
        "measure_service/http_authority.py",
        "measure_service/operational_readiness.py",
    } <= files
    assert {
        "measure_service/benchmarks/reference_data/suggestion_sequences_v1/" + name
        for name in (
            "candidate-declaration.json",
            "fixture-oracle.json",
            "initial-design.json",
            "independent_oracle.py.txt",
        )
    } <= files


def test_method_backend_imports_without_service_or_mcp(tmp_path):
    probe = """
import sys
from measure_methods import constant_solvent_use, program_solvent_use
from measure_methods.design import latin_hypercube_design, uniform_random_point
from measure_methods.gaussian_observations import GaussianAnalyte, simulate_gaussian_centroids

assert constant_solvent_use(1, 1, {"A": 1}) == {"A": 1.0}
assert len(latin_hypercube_design(bounds=[(0, 1)], size=3, dimension_seeds=[17])) == 3
assert 0 <= uniform_random_point(bounds=[(0, 1)], dimension_seeds=[17])[0] <= 1
assert program_solvent_use([0, 1], [1, 1], [{"A": 1}, {"A": 1}]) == {"A": 1.0}
assert simulate_gaussian_centroids(
    analytes=[GaussianAnalyte("A", "eluted", 1.0, 0.2), GaussianAnalyte("B", "eluted", 1.0, 0.2)],
    acquisition_duration_min=2.0,
)["pairs"][0]["resolution"] == 0.0
assert "measure_service" not in sys.modules
assert "mcp" not in sys.modules
"""
    subprocess.run([sys.executable, "-c", probe], cwd=tmp_path, check=True)


def test_installed_cli_and_worker_outside_checkout(tmp_path):
    worker = Path(measure_service.__file__).with_name("worker.R")
    assert worker.is_file()
    assert 'input$operation, "capabilities"' in worker.read_text()
    suffix = ".exe" if os.name == "nt" else ""
    command = Path(sys.executable).parent / f"measure-service{suffix}"
    completed = subprocess.run(
        [str(command)],
        input="",
        capture_output=True,
        text=True,
        timeout=15,
        cwd=tmp_path,
        check=True,
    )
    assert not completed.stdout, "Stdio startup must not print non-protocol output"


def test_installed_client_configuration_entrypoint_outside_checkout(tmp_path):
    distribution = metadata.distribution("measure-service")
    entry = next(
        item for item in distribution.entry_points if item.name == "measure-service-client"
    )
    assert entry.value == "measure_service.client_cli:main"
    suffix = ".exe" if os.name == "nt" else ""
    command = Path(sys.executable).parent / f"measure-service-client{suffix}"
    completed = subprocess.run(
        [str(command), "config", "claude", "--data-dir", str(tmp_path / "private-store")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    configuration = json.loads(completed.stdout)["mcpServers"]["measure-service"]
    assert configuration["command"] == sys.executable
    assert configuration["args"] == ["-m", "measure_service"]
    assert not list(tmp_path.iterdir())


def test_installed_store_operator_entrypoint_outside_checkout(tmp_path):
    distribution = metadata.distribution("measure-service")
    operator = next(
        entry for entry in distribution.entry_points if entry.name == "measure-service-store"
    )
    assert operator.value == "measure_service.store_cli:main"
    suffix = ".exe" if os.name == "nt" else ""
    command = Path(sys.executable).parent / f"measure-service-store{suffix}"
    completed = subprocess.run(
        [str(command), "--help"],
        capture_output=True,
        text=True,
        timeout=15,
        cwd=tmp_path,
        check=True,
    )
    assert {"initialize", "inspect", "backup", "verify", "restore"} <= set(
        completed.stdout.replace(",", " ").replace("{", " ").replace("}", " ").split()
    )
    assert not list(tmp_path.iterdir()), "Operator help must not initialize a store"


def test_registry_example_outside_checkout(tmp_path):
    completed = subprocess.run(
        [sys.executable, str(ROOT / "examples" / "registry.py")],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=tmp_path,
        check=True,
    )
    result = json.loads(completed.stdout)
    assert result["observed_zero"] == 0
    assert result["below_limit"] == 0.05
    assert len(result["result_ids"]) == 2


@pytest.mark.r_backend
def test_analysis_example_outside_checkout(tmp_path):
    completed = subprocess.run(
        [sys.executable, str(ROOT / "examples" / "analyze_trace.py")],
        capture_output=True,
        text=True,
        timeout=90,
        cwd=tmp_path,
        check=True,
        env=dict(os.environ, MEASURE_MCP_R=os.environ.get("MEASURE_MCP_TEST_R", "R")),
    )
    result = json.loads(completed.stdout)
    assert result["peak_count"] == 1
    assert len(result["input_sha256"]) == 64


def test_observation_example_outside_checkout_preserves_three_valued_evidence(tmp_path):
    completed = subprocess.run(
        [sys.executable, str(ROOT / "examples" / "observations.py")],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=tmp_path,
        check=True,
    )
    evidence = json.loads(completed.stdout)
    assert evidence["analytical_acceptance"] == "accepted"
    assert evidence["feasible"] is True
    assert evidence["runtime_preference_satisfied"] is False
    assert evidence["corrected_acceptance"] == "not_accepted"
    assert evidence["ambiguous_acceptance"] == "unknown"
    assert evidence["historical_observation_unchanged"] is True
    assert evidence["origin"] == "simulator_latent"
    assert len(evidence["snapshot_sha256"]) == 64


def test_retention_example_outside_checkout_keeps_censoring_and_qualification_limits(tmp_path):
    completed = subprocess.run(
        [sys.executable, str(ROOT / "examples" / "retention.py")],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=tmp_path,
        check=True,
    )
    evidence = json.loads(completed.stdout)
    assert evidence["profile"] == "ideal-lc-retention-zeta/1"
    assert evidence["eluted_retention_time_min"] == pytest.approx(2.2, abs=1e-12, rel=0)
    assert evidence["geometry_dead_time_min"] == pytest.approx(0.5, abs=1e-12, rel=0)
    assert evidence["post_column_transit_min"] == 0.2
    assert evidence["censored_status"] == "not_eluted"
    assert evidence["censored_retention_time_min"] is None
    assert evidence["right_censor_bound_min"] == 10
    assert evidence["qualification_scope"]["physical_retention_qualification_established"] is False
    assert evidence["qualification_scope"]["utility_score_calculated"] is False


def test_installed_numerical_references_match_the_reviewed_data_digests():
    from measure_service.benchmarks import gaussian_qualification as gaussian
    from measure_service.benchmarks import retention_qualification as qualification

    for path, expected in [
        (qualification.DEFAULT_LAW_ORACLE, qualification.EXPECTED_LAW_ORACLE_SHA256),
        (qualification.DEFAULT_TRAJECTORY_ORACLE, qualification.EXPECTED_TRAJECTORY_ORACLE_SHA256),
        (gaussian.DEFAULT_REFERENCE_ORACLE, gaussian.EXPECTED_REFERENCE_SHA256),
    ]:
        assert path.is_file()
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected


def test_generated_observation_example_outside_checkout(tmp_path):
    completed = subprocess.run(
        [sys.executable, str(ROOT / "examples" / "gaussian_observations.py")],
        capture_output=True,
        text=True,
        timeout=45,
        cwd=tmp_path,
        check=True,
    )
    evidence = json.loads(completed.stdout)
    assert evidence["profile"] == "ideal-gaussian-centroid/1"
    assert evidence["campaign_protocol_profile"] == "synthetic-isocratic-paired/1"
    assert evidence["campaign_protocol_roundtrip"] is True
    assert evidence["fwhm_per_sigma"] == 2.3548
    assert evidence["complete_analytical_acceptance"] == "accepted"
    assert evidence["complete_runtime_preference"] is False
    assert evidence["short_analytical_acceptance"] == "unknown"
    assert evidence["short_censored_analytes"] == 2
    assert evidence["short_has_no_fabricated_event_times"] is True
    assert evidence["caller_replacement_rejected"] is True
    assert evidence["original_run_and_snapshot_unchanged"] is True
    assert evidence["observation_origin"] == "simulator_latent"
    assert evidence["fresh_optimizer_run"] is False


@pytest.mark.r_backend
def test_chromatogram_report_example_outside_checkout(tmp_path):
    environment = dict(os.environ, MEASURE_MCP_R=os.environ.get("MEASURE_MCP_TEST_R", "R"))
    environment.pop("PYTHONPATH", None)
    output = tmp_path / "report"
    completed = subprocess.run(
        [
            sys.executable,
            str(ROOT / "examples" / "chromatogram_report.py"),
            "--output-dir",
            str(output),
        ],
        capture_output=True,
        text=True,
        timeout=45,
        cwd=tmp_path,
        env=environment,
        check=True,
    )
    report = json.loads(completed.stdout)
    assert report["profile"] == "measure-chromatogram-report-example/1"
    assert report["point_count"] == 501
    assert report["peak_count"] == 2
    assert report["availability"]["calibration"] == "not_linked"
    assert set(report["publication"]) == {
        "report.html",
        "chromatogram.svg",
        "evidence.json",
        "trace.csv",
        "peaks.csv",
    }
    import hashlib

    for name, entry in report["publication"].items():
        assert Path(entry["path"]).resolve() == (output / name).resolve()
        assert hashlib.sha256((output / name).read_bytes()).hexdigest() == entry["sha256"]
