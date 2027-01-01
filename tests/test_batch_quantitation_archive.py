"""Stored quantitation revisions in batch archives and in the stores imported from them."""

from __future__ import annotations

import os
import sqlite3

import pytest
from test_batch_quantitation import _batch, _unexpected_worker
from test_batch_quantitation_report import _declared, _simulated_batch
from test_quantitation_store import _corrected, _save

from measure_service import batches, import_origins
from measure_service.batch_bundle import pack_bundle, unpack_bundle
from measure_service.batch_capture import capture_document, capture_snapshot
from measure_service.batch_quantitation import BatchQuantitationMethod
from measure_service.batch_restore import restore_bundle
from measure_service.batch_snapshot import decode_snapshot, validate_snapshot
from measure_service.quantitation_store import (
    get_quantitation,
    list_quantitations,
    save_quantitation,
)
from measure_service.storage import registry_connection, sha256


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "store"))


def _two_revisions() -> tuple[str, dict, dict]:
    batch_id = _batch()
    first = _save(batch_id)
    second = _save(batch_id, _corrected(), "second", first["quantitation_id"], "Standard 3 was 5")
    return batch_id, get_quantitation("owner", first["quantitation_id"]), second


def _import(tmp_path, monkeypatch, snapshot: bytes, name: str = "imported") -> dict:
    archive = tmp_path / f"{name}.zip"
    archive.write_bytes(pack_bundle(snapshot))
    receipt = restore_bundle(archive, tmp_path / name)
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / name))
    return receipt


def _signed(result: dict, **changes) -> dict:
    body = {k: v for k, v in (result | changes).items() if k != "result_sha256"}
    return body | {"result_sha256": sha256(body)}


def test_a_batch_without_stored_results_keeps_the_original_format():
    snapshot = decode_snapshot(capture_snapshot("owner", _batch(), 1, "self_contained"))
    assert snapshot["schema_version"] == "1.0"
    assert "quantitations" not in snapshot
    assert snapshot["availability"]["calibration_revisions"] == "not_linked"


def test_an_archive_carries_every_revision():
    batch_id, first, second = _two_revisions()
    full = decode_snapshot(capture_snapshot("owner", batch_id, 1, "self_contained"))
    assert full["schema_version"] == "1.1"
    assert full["availability"]["calibration_revisions"] == "included"
    assert [x["result"] for x in full["quantitations"]] == [first["result"], second["result"]]
    assert [x["reason"] for x in full["quantitations"]] == [None, "Standard 3 was 5"]

    references = decode_snapshot(capture_snapshot("owner", batch_id, 1, "references"))
    assert [x["result"] for x in references["quantitations"]] == [None, None]
    assert [x["result_sha256"] for x in references["quantitations"]] == [
        x["result_sha256"] for x in full["quantitations"]
    ]


def test_an_imported_batch_keeps_its_history_and_can_be_corrected(tmp_path, monkeypatch):
    batch_id, first, second = _two_revisions()
    snapshot = capture_snapshot("owner", batch_id, 1, "self_contained")
    receipt = _import(tmp_path, monkeypatch, unpack_bundle(pack_bundle(snapshot)))
    new_batch, ids = receipt["new_batch_id"], receipt["quantitation_map"]
    assert receipt["schema_version"] == "1.1"
    assert set(ids) == {first["quantitation_id"], second["quantitation_id"]}
    assert not set(ids) & set(ids.values())

    current = get_quantitation("local", ids[second["quantitation_id"]])
    assert current["result"] == second["result"]
    assert current["batch_id"] == new_batch and current["result"]["batch_id"] == batch_id
    assert current["supersedes_quantitation_id"] == ids[first["quantitation_id"]]
    assert (current["reason"], current["created_at"]) == (second["reason"], second["created_at"])
    assert current["import_origin"] == {
        "import_id": receipt["import_id"],
        "snapshot_sha256": receipt["snapshot_sha256"],
        "source_batch_id": batch_id,
        "source_quantitation_id": second["quantitation_id"],
        "imported_at": receipt["restored_at"],
    }
    with registry_connection() as con:
        stored = import_origins.get_import_receipt(con, "local", receipt["import_id"])
    assert stored == receipt

    # The imported result is current, so a fresh one has to replace it by name.
    with pytest.raises(ValueError, match="already has a stored result"):
        _save(new_batch, worker=_unexpected_worker, owner="local")
    fresh = _save(
        new_batch, _corrected(), "fresh", current["quantitation_id"], "Recalculated", owner="local"
    )
    assert (fresh["revision"], fresh["import_origin"]) == (3, None)
    assert fresh["result"]["batch_id"] == new_batch
    assert (
        fresh["result"]["injections"][0]["dataset_sha256"]
        == (current["result"]["injections"][0]["dataset_sha256"])
    )


def test_an_imported_batch_can_be_archived_and_imported_again(tmp_path, monkeypatch):
    batch_id, _, second = _two_revisions()
    snapshot = capture_snapshot("owner", batch_id, 1, "self_contained")
    once = _import(tmp_path, monkeypatch, snapshot, "once")
    imported = once["quantitation_map"][second["quantitation_id"]]
    _save(once["new_batch_id"], _corrected(), "3", imported, "Recalculated", owner="local")
    again = capture_snapshot("local", once["new_batch_id"], 1, "self_contained")
    assert [x["import_origin"] is None for x in decode_snapshot(again)["quantitations"]] == [
        False,
        False,
        True,
    ]
    twice = _import(tmp_path, monkeypatch, again, "twice")
    history = list_quantitations("local", twice["new_batch_id"], include_superseded=True)
    assert [x["revision"] for x in history["items"]] == [1, 2, 3]
    assert {x["import_origin"]["import_id"] for x in history["items"]} == {twice["import_id"]}
    oldest = get_quantitation("local", history["items"][0]["quantitation_id"])
    assert oldest["result"]["batch_id"] == batch_id


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda q: q.pop(0), "must be complete"),
        (lambda q: q.clear(), "exceed their bound"),
        (lambda q: q.append(q[0]), "must be unique"),
        (lambda q: q[1].update(reason=None), "reason must be text"),
        (lambda q: q[0].update(reason="Why"), "cannot give a correction reason"),
        (lambda q: q[1].update(supersedes_quantitation_id=None), "does not follow"),
        (lambda q: q[0].update(analyte="Compound B"), "does not match its record"),
        (lambda q: q[0].update(result=None), "must include quantitation results"),
        (lambda q: q[0].update(result_sha256="0" * 64), "does not match its record"),
        (lambda q: q[0]["result"]["calibration"].update(slope=9.0), "SHA-256 digest"),
        (lambda q: q[0]["result"].update(injections=["row"]), "integer ordinal"),
        (lambda q: q[0].update(extra=1), "unexpected fields"),
    ],
)
def test_a_changed_archive_is_refused(change, message):
    batch_id, _, _ = _two_revisions()
    document = capture_document("owner", batch_id, 1, "self_contained")
    validate_snapshot(document)
    change(document["quantitations"])
    with pytest.raises(ValueError, match=message):
        validate_snapshot(document)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda r: _signed(r, batch_id="another"), "belongs to another batch"),
        (lambda r: _signed(r, retained=False), "does not match its record"),
        (lambda r: _signed(r, integration={}), "integration does not match"),
        (lambda r: _signed(r, injections=r["injections"][1:]), "do not cover"),
        (
            lambda r: _signed(
                r, injections=[r["injections"][0] | {"sample_id": "x"}, *r["injections"][1:]]
            ),
            "does not match its batch item",
        ),
        (
            lambda r: _signed(
                r, injections=[r["injections"][0] | {"analysis_id": "x"}, *r["injections"][1:]]
            ),
            "names another analysis",
        ),
    ],
)
def test_a_resigned_result_must_still_match_the_batch(change, message):
    batch_id, _, _ = _two_revisions()
    document = capture_document("owner", batch_id, 1, "self_contained")
    entry = document["quantitations"][0]
    entry["result"] = change(entry["result"])
    entry["result_sha256"] = entry["result"]["result_sha256"]
    with pytest.raises(ValueError, match=message):
        validate_snapshot(document)


def test_a_local_result_cannot_be_passed_off_as_imported():
    batch_id, _, _ = _two_revisions()
    document = capture_document("owner", batch_id, 1, "self_contained")
    document["quantitations"][0]["import_origin"] = {
        "import_id": "import",
        "snapshot_sha256": "0" * 64,
        "source_batch_id": "source",
        "source_quantitation_id": "quantitation",
        "imported_at": document["captured_at"],
    }
    with pytest.raises(ValueError, match="not bound to its batch import"):
        validate_snapshot(document)


def test_a_missing_imported_result_is_reported(tmp_path, monkeypatch):
    batch_id, _, second = _two_revisions()
    receipt = _import(
        tmp_path, monkeypatch, capture_snapshot("owner", batch_id, 1, "self_contained")
    )
    with sqlite3.connect(tmp_path / "imported" / "measure.sqlite3") as con:
        con.execute(
            "DELETE FROM batch_quantitations WHERE id=?",
            (receipt["quantitation_map"][second["quantitation_id"]],),
        )
    with registry_connection() as con, pytest.raises(ValueError, match="missing from their batch"):
        import_origins.get_import_receipt(con, "local", receipt["import_id"])


@pytest.mark.r_backend
def test_an_imported_result_is_reproduced_in_the_new_store(tmp_path, monkeypatch):
    r_command = os.environ.get("MEASURE_MCP_TEST_R")
    if not r_command:
        pytest.skip("set MEASURE_MCP_TEST_R to run the R-backed import")
    monkeypatch.setenv("MEASURE_MCP_R", r_command)
    batch_id = _simulated_batch("owner")
    method = BatchQuantitationMethod.model_validate(_declared())
    try:
        original = save_quantitation("owner", batch_id, method, "save")
    except ValueError as exc:
        if "measure_quantify_batch" in str(exc):
            pytest.skip("The installed measure has no measure_quantify_batch()")
        raise
    revision = batches.get_batch("owner", batch_id)["revision"]
    receipt = _import(
        tmp_path, monkeypatch, capture_snapshot("owner", batch_id, revision, "self_contained")
    )
    imported = receipt["quantitation_map"][original["quantitation_id"]]
    fresh = save_quantitation(
        "local", receipt["new_batch_id"], method, "fresh", imported, "Recalculated after import"
    )
    assert fresh["result"]["calibration"] == original["result"]["calibration"]
    # Only the local IDs may differ.
    ids = ("dataset_id", "analysis_id")
    assert [
        {k: v for k, v in row.items() if k not in ids} for row in fresh["result"]["injections"]
    ] == [
        {k: v for k, v in row.items() if k not in ids} for row in original["result"]["injections"]
    ]
