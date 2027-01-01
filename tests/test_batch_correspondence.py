"""Synthetic peak correspondence revisions, including a real R/stdio/ZIP replay."""

import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from test_batch_quantitation import _batch, _unexpected_worker
from test_batch_quantitation_archive import _import
from test_quantitation_store import _save as save_quantitation

from measure_service import batches, import_origins
from measure_service import correspondence_store as store
from measure_service.batch_capture import capture_document, capture_snapshot
from measure_service.batch_snapshot import decode_snapshot, validate_snapshot
from measure_service.correspondence import CorrespondenceSpec, correspond_peaks
from measure_service.storage import db_path, registry_connection, sha256


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "store"))


def spec(label="original"):
    return CorrespondenceSpec(
        observations=[
            {"run_id": f"injection-{i}", "feature_id": "p", "location": 5.0, "area": area}
            for i, area in enumerate((0, 1.5))
        ],
        assignment_revision=label,
    )


def worker(request):
    """Minimal two-run response. The executable example checks the actual R tables."""
    assert request["operation"] == "correspondence"
    inputs = request["spec"]
    track = {"track_id": "t", "assignment_revision": inputs["assignment_revision"]}
    peaks = [peak | track | {"assignment_status": "matched"} for peak in inputs["observations"]]
    return {
        "assignments": peaks,
        "tracks": [track],
        "matrix": [peak | {"detection_status": "detected"} for peak in peaks],
        "reference_matches": [],
        "edges": [
            {"run_a": "injection-0", "run_b": "injection-1", "feature_a": "p", "feature_b": "p"}
        ],
        "packages": {"measure": "fixture"},
        "installed_r_code_md5": {},
        "r_version": "fixture",
    }


def save(batch, label="original", replaces=None, *, owner="owner", **kwargs):
    args = {
        "manifest_sha256": batches.get_batch(owner, batch)["manifest_sha256"],
        "spec": spec(label),
        "key": label,
        "worker": worker,
        "supersedes_correspondence_id": replaces,
        "reason": "Revised retention setting" if replaces else None,
    } | kwargs
    return store.save_correspondence(owner, batch, **args)


def test_preview_stays_ephemeral_and_late_retry_returns_the_exact_first_result():
    batch = _batch()
    preview = correspond_peaks(spec(), worker=worker)
    assert store.list_correspondences("owner", batch)["count"] == 0
    first = save(batch)
    assert first["result"] == preview
    assert (
        first["runs"][0]["dataset_sha256"]
        == batches.read_items("owner", batch)["items"][0]["input_sha256"]
    )
    corrected = spec("corrected")
    corrected.rt_sigma = 0.3
    second = save(batch, "corrected", first["correspondence_id"], spec=corrected)
    assert second["revision"] == 2
    assert save(batch, worker=_unexpected_worker) == first
    assert store.get_correspondence("owner", first["correspondence_id"]) == first
    assert batches.get_batch("owner", batch)["revision"] == 1
    with pytest.raises(ValueError, match="already used"):
        save(batch, spec=corrected, worker=_unexpected_worker)
    with pytest.raises(ValueError, match="current correspondence"):
        save(batch, "stale", first["correspondence_id"], worker=_unexpected_worker)
    with pytest.raises(ValueError, match="new assignment_revision"):
        save(batch, "original", second["correspondence_id"], key="new", worker=_unexpected_worker)
    with pytest.raises(ValueError, match="reason"):
        save(batch, "third", second["correspondence_id"], reason=" ", worker=_unexpected_worker)


def test_ownership_and_frozen_inputs_are_checked_before_calculation():
    batch = _batch()
    saved = save(batch)
    other = _batch(owner="other")
    with pytest.raises(ValueError, match="not found"):
        store.get_correspondence("other", saved["correspondence_id"])
    with pytest.raises(ValueError, match="not accessible"):
        store.list_correspondences("other", batch)
    with pytest.raises(ValueError, match="not accessible"):
        store.save_correspondence(
            "other", batch, saved["manifest_sha256"], spec(), "try", worker=_unexpected_worker
        )
    with pytest.raises(ValueError, match="not accessible"):
        capture_snapshot("other", batch, 1, "self_contained")
    with pytest.raises(ValueError, match="current correspondence"):
        save(other, "copy", saved["correspondence_id"], owner="other", worker=_unexpected_worker)
    with pytest.raises(ValueError, match="manifest"):
        save(
            other,
            owner="other",
            manifest_sha256=saved["manifest_sha256"],
            worker=_unexpected_worker,
        )
    with sqlite3.connect(db_path()) as con:
        con.execute("UPDATE datasets SET digest=? WHERE owner='other'", ("0" * 64,))
    with pytest.raises(ValueError, match="digest|frozen"):
        save(other, owner="other", worker=_unexpected_worker)


@pytest.mark.parametrize("change", ["unknown", "one_run", "repeated", "units"])
def test_run_id_must_identify_one_batch_injection_in_common_units(change):
    changes = {
        "repeated": {
            2: {"injection_id": "injection-0", "sample_id": "sample-0", "channel": "UV 280 nm"}
        },
        "units": {1: {"axis_unit": "s"}},
    }
    batch = _batch(changes=changes.get(change))
    request = spec()
    if change == "unknown":
        request.observations[1].run_id = "unknown"
    if change == "one_run":
        request.observations[1].run_id = "injection-0"
        request.observations[1].feature_id = "another"
    with pytest.raises(ValueError, match="injection|axis unit"):
        save(batch, spec=request, worker=_unexpected_worker)


def test_competing_corrections_cannot_fork_the_history():
    batch = _batch()
    first = save(batch)
    barrier = Barrier(2, timeout=10)

    def waiting(request):
        barrier.wait()
        return worker(request)

    def correct(label):
        try:
            return save(batch, label, first["correspondence_id"], worker=waiting)
        except ValueError as exc:
            assert "current correspondence" in str(exc)
            return None

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(correct, ("a", "b")))
    assert results.count(None) == 1
    assert store.list_correspondences("owner", batch)["count"] == 2


def test_old_store_reads_do_not_create_tables_and_writes_add_storage():
    batch = _batch()
    with sqlite3.connect(db_path()) as con:
        con.execute("DROP TABLE batch_correspondences")
    assert store.list_correspondences("owner", batch)["items"] == []
    assert (
        decode_snapshot(capture_snapshot("owner", batch, 1, "self_contained"))["schema_version"]
        == "1.0"
    )
    with registry_connection() as con:
        assert not store._available(con)
    save_quantitation(batch)
    with sqlite3.connect(db_path()) as con:
        con.execute("DROP TABLE batch_correspondences")
    assert (
        decode_snapshot(capture_snapshot("owner", batch, 1, "self_contained"))["schema_version"]
        == "1.1"
    )
    assert save(batch)["revision"] == 1


@pytest.mark.parametrize("quantified", [False, True])
def test_restore_rebinds_only_local_ids_and_can_be_corrected_and_exported_again(
    tmp_path, monkeypatch, quantified
):
    batch = _batch()
    if quantified:
        quant = save_quantitation(batch)
    first = save(batch)
    second = save(batch, "second", first["correspondence_id"])
    references = decode_snapshot(capture_snapshot("owner", batch, 1, "references"))
    assert references["schema_version"] == "1.2"
    assert references["availability"]["component_correspondences"] == "included"
    for entry, original in zip(references["correspondences"], (first, second), strict=True):
        assert entry == original | {"spec": None, "result": None}
    snapshot = capture_snapshot("owner", batch, 1, "self_contained")
    receipt = _import(tmp_path, monkeypatch, snapshot)
    assert receipt["schema_version"] == "1.2"
    assert ("quantitation_map" in receipt) == quantified
    if quantified:
        assert quant["quantitation_id"] in receipt["quantitation_map"]
    local, ids = receipt["new_batch_id"], receipt["correspondence_map"]
    assert not set(ids) & set(ids.values())
    with registry_connection() as con:
        assert import_origins.get_import_receipt(con, "local", receipt["import_id"]) == receipt
    for original in (first, second):
        source = original["correspondence_id"]
        record = store.get_correspondence("local", ids[source])
        assert record["batch_id"] == local
        assert record["manifest_sha256"] == batches.get_batch("local", local)["manifest_sha256"]
        assert record["import_origin"]["source_correspondence_id"] == source
        assert record["import_origin"]["source_batch_id"] == batch
        assert record["supersedes_correspondence_id"] == ids.get(
            original["supersedes_correspondence_id"]
        )
        assert (
            record["runs"][0]["dataset_id"]
            == receipt["dataset_map"][original["runs"][0]["dataset_id"]]
        )
        for field in (
            "spec",
            "result",
            "method",
            "reason",
            "created_at",
            "revision",
            "assignment_revision",
        ):
            assert original[field] == record[field]
    third = save(local, "third", ids[second["correspondence_id"]], owner="local")
    assert third["revision"] == 3
    again = _import(
        tmp_path, monkeypatch, capture_snapshot("local", local, 1, "self_contained"), "again"
    )
    items = store.list_correspondences("local", again["new_batch_id"])["items"]
    assert [i["assignment_revision"] for i in items] == ["original", "second", "third"]
    assert (
        store.get_correspondence("local", items[0]["correspondence_id"])["result"]
        == first["result"]
    )
    with sqlite3.connect(db_path()) as con:
        con.execute("DELETE FROM batch_correspondences WHERE revision=3")
    with registry_connection() as con, pytest.raises(ValueError, match="missing from their batch"):
        import_origins.get_import_receipt(con, "local", again["import_id"])


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.update(batch_id="another"),
        lambda r: r.update(manifest_sha256="0" * 64),
        lambda r: r["method"].update(min_prominence=7),
        lambda r: r["runs"][0].update(dataset_id="another"),
        lambda r: r["runs"][0].update(ordinal=1),
        lambda r: r["runs"][0].update(dataset_sha256="0" * 64),
        lambda r: r["spec"].update(rt_sigma=0.1),
        lambda r: r.update(assignment_revision="different"),
        lambda r: r.update(revision=2),
        lambda r: r.update(reason="invented"),
        lambda r: r.update(result=None),
        lambda r: r["result"]["assignments"][0].update(area=2),
        lambda r: r.update(extra=1),
    ],
)
def test_invalid_snapshot_is_refused(change):
    batch = _batch()
    save(batch)
    document = capture_document("owner", batch, 1, "self_contained")
    change(document["correspondences"][0])
    with pytest.raises(ValueError):
        validate_snapshot(document)


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r["assignments"].pop(),
        lambda r: r["assignments"][0].update(assignment_revision="different"),
        lambda r: r["assignments"][0].update(area=None),
        lambda r: r["matrix"][0].update(area=None),
        lambda r: r["matrix"].pop(),
        lambda r: r["tracks"][0].update(track_id="other"),
        lambda r: r["edges"][0].update(run_a="other"),
    ],
)
def test_rehashed_evidence_still_has_to_match_the_supplied_peaks(change):
    batch = _batch()
    save(batch)
    document = capture_document("owner", batch, 1, "self_contained")
    entry = document["correspondences"][0]
    result = entry["result"]
    change(result)
    del result["evidence_sha256"]
    entry["evidence_sha256"] = result["evidence_sha256"] = sha256(result)
    entry["revision_sha256"] = store.revision_digest(entry)
    with pytest.raises(ValueError):
        validate_snapshot(document)


def test_reference_digests_and_revision_chain_must_survive_together():
    batch = _batch()
    first = save(batch)
    save(batch, "next", first["correspondence_id"])
    document = capture_document("owner", batch, 1, "references")
    entries = document["correspondences"]
    entries[1]["evidence_sha256"] = entries[0]["evidence_sha256"]
    with pytest.raises(ValueError, match="revision digest"):
        validate_snapshot(document)
    entries.pop(0)
    with pytest.raises(ValueError, match="complete ordered history"):
        validate_snapshot(document)


def test_failed_calculation_or_invalid_assignment_cannot_consume_a_revision_or_key():
    batch = _batch()

    def malformed(request):
        result = worker(request)
        result["assignments"][0]["run_id"] = "different"
        return result

    with pytest.raises(ValueError, match="peak assignment"):
        save(batch, worker=malformed)
    assert save(batch)["revision"] == 1


def test_damaged_or_excessive_records_are_not_served_or_truncated(monkeypatch):
    batch = _batch()
    with monkeypatch.context() as patch:
        patch.setattr(store, "MAX_BYTES", 1500)
        with pytest.raises(ValueError, match="byte limit"):
            save(batch)
    assert store.list_correspondences("owner", batch)["count"] == 0
    first = save(batch)
    with sqlite3.connect(db_path()) as con:
        con.execute("UPDATE batch_correspondences SET digest=?", ("0" * 64,))
    with pytest.raises(ValueError, match="digest"):
        store.get_correspondence("owner", first["correspondence_id"])
    with pytest.raises(ValueError, match="digest"):
        capture_snapshot("owner", batch, 1, "self_contained")


@pytest.mark.r_backend
def test_restart_and_fresh_store_example_with_real_r(tmp_path):
    command = os.environ.get("MEASURE_MCP_TEST_R")
    if not command:
        pytest.skip("Set MEASURE_MCP_TEST_R to run the assignment archive example")
    script = Path(__file__).resolve().parents[1] / "examples" / "archive_correspondence.py"
    output = subprocess.check_output(
        [sys.executable, str(script)],
        cwd=tmp_path,
        env=dict(os.environ, MEASURE_MCP_R=command),
        text=True,
        timeout=120,
    )
    report = json.loads(output)
    assert report["revisions"] == ["original", "corrected"]
    assert report["original_area"] == 0 and report["missing"] is None
    assert report["peak_x"] == ["unresolved_ambiguous", "matched"]
    assert len(set(report["evidence_sha256"])) == 2
