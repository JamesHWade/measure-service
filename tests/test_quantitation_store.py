"""Stored batch quantitation revisions, their retries and their conflicts."""

from __future__ import annotations

import json
import sqlite3
import threading

import pytest
from test_batch_quantitation import NOMINAL, _batch, _method, _unexpected_worker, _worker
from test_dad_client import _command

from measure_service import batches, quantitation_store
from measure_service.batch_quantitation import quantify_batch
from measure_service.quantitation_store import (
    get_quantitation,
    list_quantitations,
    save_quantitation,
)
from measure_service.storage import connect, db_path, sha256

FIT = {"response": "peak_area", "slope": 2.0, "intercept": 0.1, "weighting": "none"}


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "store"))


def _save(
    batch_id, method=None, key="first", replaces=None, reason=None, worker=None, owner="owner"
):
    return save_quantitation(
        owner,
        batch_id,
        method or _method(),
        key,
        replaces,
        reason,
        worker=worker or _worker(calibration=FIT),
    )


def _corrected(**changes):
    return _method(NOMINAL | {2: 5.0}, calibration_revision="cal-2", **changes)


def test_a_correction_adds_a_revision_and_keeps_the_original():
    batch_id = _batch()
    first = _save(batch_id)
    second = _save(
        batch_id, _corrected(), "second", first["quantitation_id"], "Standard 3 was 5 mg/L"
    )
    assert (first["revision"], second["revision"]) == (1, 2)
    assert second["supersedes_quantitation_id"] == first["quantitation_id"]
    assert second["reason"] == "Standard 3 was 5 mg/L"

    original = get_quantitation("owner", first["quantitation_id"])
    assert original["result"] == first["result"]
    assert original["superseded_by_quantitation_id"] == second["quantitation_id"]
    assert original["result"]["injections"][2]["nominal_concentration"] == 4.0
    assert second["result"]["injections"][2]["nominal_concentration"] == 5.0

    current = list_quantitations("owner", batch_id)
    assert [item["quantitation_id"] for item in current["items"]] == [second["quantitation_id"]]
    assert current["items"][0]["calibration_revision"] == "cal-2"
    assert "result" not in current["items"][0]
    history = list_quantitations("owner", batch_id, include_superseded=True)
    assert [item["revision"] for item in history["items"]] == [1, 2]


def test_a_stored_result_matches_the_calculation_and_says_it_is_stored():
    batch_id = _batch()
    stored = _save(batch_id)["result"]
    returned = quantify_batch("owner", batch_id, _method(), worker=_worker(calibration=FIT))
    assert (stored["retained"], returned["retained"]) == (True, False)
    assert any("does not store this result" in note for note in returned["notes"])
    assert not any("does not store this result" in note for note in stored["notes"])
    differs = ("retained", "notes", "result_sha256")
    assert {k: v for k, v in stored.items() if k not in differs} == {
        k: v for k, v in returned.items() if k not in differs
    }


def test_a_retry_returns_the_stored_result_without_r():
    batch_id = _batch()
    first = _save(batch_id)
    assert _save(batch_id, worker=_unexpected_worker) == first
    second = _save(batch_id, _corrected(), "second", first["quantitation_id"], "Corrected")
    # A late retry of the first request still names the result it stored.
    retried = _save(batch_id, worker=_unexpected_worker)
    assert retried["quantitation_id"] == first["quantitation_id"]
    assert retried["superseded_by_quantitation_id"] == second["quantitation_id"]
    with pytest.raises(ValueError, match="already used for a different"):
        _save(batch_id, _corrected(), worker=_unexpected_worker)


def test_each_analyte_has_its_own_revisions():
    batch_id = _batch()
    first = _save(batch_id)
    other = _save(batch_id, _method(analyte="Compound B"), "other")
    assert other["revision"] == 1
    assert [x["analyte"] for x in list_quantitations("owner", batch_id)["items"]] == [
        "Compound A",
        "Compound B",
    ]
    with pytest.raises(ValueError, match="must keep the batch and analyte"):
        _save(
            batch_id,
            _method(analyte="Compound B"),
            "mixed",
            first["quantitation_id"],
            "Wrong analyte",
            _unexpected_worker,
        )


def test_conflicting_revisions_fail_before_r_starts():
    batch_id = _batch()
    first = _save(batch_id)
    with pytest.raises(ValueError, match=first["quantitation_id"]):
        _save(batch_id, _corrected(), "unnamed", worker=_unexpected_worker)
    second = _save(batch_id, _corrected(), "second", first["quantitation_id"], "Corrected")
    with pytest.raises(ValueError, match="already replaced"):
        _save(batch_id, _method(), "stale", first["quantitation_id"], "Late", _unexpected_worker)
    with pytest.raises(ValueError, match="was not found"):
        _save(batch_id, _method(), "unknown", "missing", "Unknown", _unexpected_worker)
    assert (
        list_quantitations("owner", batch_id)["items"][0]["quantitation_id"]
        == (second["quantitation_id"])
    )


def test_two_corrections_made_at_once_leave_one_current_result():
    batch_id = _batch()
    first = _save(batch_id)
    together = threading.Barrier(2, timeout=30)
    outcomes = []

    def worker(payload):
        together.wait()
        return _worker(calibration=FIT)(payload)

    def correct(key):
        try:
            outcomes.append(
                _save(batch_id, _corrected(), key, first["quantitation_id"], key, worker)[
                    "revision"
                ]
            )
        except ValueError as exc:
            outcomes.append(str(exc))

    threads = [threading.Thread(target=correct, args=(key,)) for key in ("left", "right")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert 2 in outcomes and any("already replaced" in str(x) for x in outcomes)
    assert list_quantitations("owner", batch_id, include_superseded=True)["count"] == 2


@pytest.mark.parametrize(
    ("replaces", "reason", "message"),
    [
        (None, "A reason", "applies only to a result that replaces"),
        ("some-id", None, "Say why"),
        ("some-id", " ", "Say why"),
    ],
)
def test_a_reason_belongs_to_a_correction(replaces, reason, message):
    with pytest.raises(ValueError, match=message):
        _save(_batch(), replaces=replaces, reason=reason, worker=_unexpected_worker)


def test_a_failed_calculation_stores_nothing_and_the_key_can_be_used_again():
    batch_id = _batch()
    with pytest.raises(ValueError, match="unexpected set of injections"):
        _save(batch_id, worker=_worker(drop=1))
    assert list_quantitations("owner", batch_id)["count"] == 0
    assert _save(batch_id)["revision"] == 1


def test_another_owner_cannot_read_list_or_replace_a_result():
    batch_id = _batch()
    stored = _save(batch_id)["quantitation_id"]
    with pytest.raises(ValueError, match="was not found"):
        get_quantitation("other", stored)
    with pytest.raises(ValueError, match="not found or is not accessible"):
        list_quantitations("other", batch_id)
    with pytest.raises(ValueError, match="not found or is not accessible"):
        _save(batch_id, _method(), "take", stored, "Mine", _unexpected_worker, owner="other")


def test_an_edited_record_is_refused():
    stored = _save(_batch())["quantitation_id"]
    with connect() as con:
        text = con.execute("SELECT result FROM batch_quantitations").fetchone()[0]
        con.execute("UPDATE batch_quantitations SET result=?", (text.replace("cal-1", "cal-9"),))
    with pytest.raises(ValueError, match="does not match its digest"):
        get_quantitation("owner", stored)


def test_a_batch_has_a_bounded_number_of_revisions(monkeypatch):
    monkeypatch.setattr(quantitation_store, "MAX_REVISIONS", 1)
    batch_id = _batch()
    first = _save(batch_id)
    with pytest.raises(ValueError, match="at most 1 quantitation revisions"):
        _save(batch_id, _corrected(), "2", first["quantitation_id"], "More", _unexpected_worker)


def test_pages_cover_every_revision_once():
    batch_id = _batch()
    names = [f"Compound {letter}" for letter in "ABC"]
    for name in names:
        _save(batch_id, _method(analyte=name), name)
    page = list_quantitations("owner", batch_id, limit=2)
    rest = list_quantitations("owner", batch_id, offset=page["next_offset"], limit=2)
    assert [x["analyte"] for x in page["items"] + rest["items"]] == names
    assert (page["count"], rest["next_offset"]) == (3, None)


def test_a_store_from_an_older_version_reads_as_empty_and_then_accepts_a_result():
    batch_id = _batch()
    with sqlite3.connect(db_path()) as con:
        con.execute("DROP TABLE batch_quantitations")
    assert list_quantitations("owner", batch_id)["items"] == []
    with pytest.raises(ValueError, match="was not found"):
        get_quantitation("owner", "missing")
    assert _save(batch_id)["revision"] == 1


def test_saving_leaves_the_batch_and_its_analyses_alone():
    batch_id = _batch()
    before = batches.get_batch("owner", batch_id)
    _save(batch_id)
    assert batches.get_batch("owner", batch_id) == before
    with connect() as con:
        assert con.execute("SELECT COUNT(*) FROM analyses").fetchone()[0] == 0


def test_installed_client_exports_a_stored_revision(tmp_path):
    batch_id = _batch(owner="local")
    first = _save(batch_id, owner="local")
    second = _save(
        batch_id, _corrected(), "second", first["quantitation_id"], "Corrected", owner="local"
    )
    receipt = _command(
        tmp_path,
        *("quantitation-report", first["quantitation_id"]),
        *("--store", tmp_path / "store", "--output", tmp_path / "report"),
    )
    assert receipt["revision"] == 1
    assert receipt["superseded_by_quantitation_id"] == second["quantitation_id"]
    evidence = json.loads((tmp_path / "report" / "evidence.json").read_text(encoding="utf-8"))
    assert evidence == first["result"]
    digest = evidence.pop("result_sha256")
    assert digest == sha256(evidence)
    refused = _command(
        tmp_path,
        *("quantitation-report", "missing"),
        *("--store", tmp_path / "store", "--output", tmp_path / "other"),
        check=False,
    )
    assert refused.returncode == 1 and "was not found" in refused.stderr
