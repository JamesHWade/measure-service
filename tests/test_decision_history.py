"""Mock only the planner for the default tests. Read the installed registry over stdio."""

import asyncio
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from measure_service import decision_history as history
from measure_service.observations import create_observation_snapshot
from measure_service.storage import canonical, registry_connection, sha256

ROOT = Path(__file__).resolve().parents[1]
CAMPAIGN = "00000000-0000-4000-8000-000000000001"
INDEX = f"/api/v1/campaigns/{CAMPAIGN}/measurement-decisions"
LIST = {"op": "list", "campaign_id": CAMPAIGN, "cursor": None}


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    directory = tmp_path_factory.mktemp("history")
    store = directory / "measure.sqlite3"
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(ROOT / "examples"))
        from decision_history import prepare_history

    copies = {}

    def publish(decision):
        decision["scope"]["campaign_id"] = CAMPAIGN
        copies["original"] = store.read_bytes()
        copies["decision"] = decision
        return {"scope": decision["scope"], "decision_sha256": sha256(decision)}

    copies["correction"] = asyncio.run(prepare_history(directory, publish))
    copies["updated"] = store.read_bytes()
    copies["receipt"] = json.loads((directory / "receipt.json").read_bytes())
    return copies


@pytest.fixture
def page(seeded):
    return {
        "version": "measurement-decision-index/1",
        "campaign_id": CAMPAIGN,
        "items": [{"receipt": seeded["receipt"], "choice": "preview", "reason": "preview only"}],
        "next_cursor": None,
    }


@pytest.fixture
def exchange(tmp_path, monkeypatch, capsysbinary, seeded):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_BO_API_ROOT", "https://planner.example/api/v1/")
    monkeypatch.setenv("MEASURE_BO_API_KEY", "example-member")
    monkeypatch.setenv("MEASURE_BO_CAMPAIGN_ID", CAMPAIGN)
    monkeypatch.delenv("MEASURE_HISTORY_RECEIPT", raising=False)
    store = tmp_path / "measure.sqlite3"
    store.write_bytes(seeded["updated"])
    client = httpx.AsyncClient

    def run(request, response=None, *, status=200, expect_request=True):
        requests = []

        def get(req):
            requests.append(req)
            return httpx.Response(status, json=response)

        monkeypatch.setattr(
            httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(get), **kw)
        )
        data = request if isinstance(request, bytes) else canonical(request).encode()
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data)))
        before = store.read_bytes()
        history.main()
        assert before == store.read_bytes()
        output = capsysbinary.readouterr().out
        assert output.count(b"\n") == 1
        assert b"example-member" not in output
        assert len(requests) == int(expect_request)
        if requests:
            (sent,) = requests
            assert sent.method == "GET"
            assert sent.headers["X-API-Key"] == "example-member"
            if request["op"] == "list":
                assert sent.url.path == INDEX
                assert dict(sent.url.params) == (
                    {"cursor": request["cursor"]} if request.get("cursor") else {}
                )
            else:
                assert sent.url.path == INDEX + "/review-1/revisions/1"
        return json.loads(output)

    return run


@pytest.fixture
def read(seeded):
    return {"op": "read", "campaign_id": CAMPAIGN, "receipt": seeded["receipt"]}


def test_index_previews_do_not_supply_the_report(exchange, page, seeded):
    page["next_cursor"] = "opaque/+=?&"
    item = exchange(LIST, page)["items"][0]
    last = dict(page, items=[], next_cursor=None)
    assert exchange(dict(LIST, cursor=page["next_cursor"]), last) == last
    result = exchange(
        {"op": "read", "campaign_id": CAMPAIGN, "receipt": item["receipt"]}, seeded["decision"]
    )
    assert result["version"] == "measurement-history/1"
    assert result["correction_status"] == "verified"
    assert result["original_missing_analytes"] == result["corrected_missing_analytes"] == ["C"]
    report = result["report"]
    assert report["decision"] == seeded["decision"]
    assert report["correction"] == seeded["correction"]
    assert report["original_result"] == report["supersedes_result"] != report["corrected_result"]
    assert report["original_resolution_b"] == 1.6
    assert report["corrected_resolution_b"] == 0


@pytest.mark.parametrize(
    "case", ["none", "ambiguous", "missing", "damaged", "wrong_metric", "foreign"]
)
def test_no_guessing_or_partial_corrections(case, exchange, seeded, read, tmp_path):
    snapshot = seeded["correction"]
    if case == "none":
        (tmp_path / "measure.sqlite3").write_bytes(seeded["original"])
    elif case == "ambiguous":
        create_observation_snapshot(
            "local", snapshot["contract_id"], [snapshot["members"][0]["observation_id"]], "another"
        )
    else:
        with registry_connection(write=True) as con:
            if case == "missing":
                con.execute(
                    "DELETE FROM observation_snapshot_members WHERE snapshot_id=?",
                    (snapshot["snapshot_id"],),
                )
            elif case == "damaged":
                con.execute(
                    "UPDATE observation_snapshots SET digest='changed' WHERE id=?",
                    (snapshot["snapshot_id"],),
                )
            elif case == "wrong_metric":
                con.execute(
                    "UPDATE experiment_results SET metric='other' WHERE supersedes_id IS NOT NULL"
                )
            else:
                con.execute(
                    "UPDATE observation_snapshots SET owner='other' WHERE id=?",
                    (snapshot["snapshot_id"],),
                )
    response = exchange(read, seeded["decision"])
    assert response["correction_status"] == ("none" if case == "none" else "unavailable")
    assert "corrected_missing_analytes" not in response
    assert response["original_missing_analytes"] == ["C"]
    report = response["report"]
    assert report["decision"] == seeded["decision"]
    assert report["original_acceptance"] == "unknown"
    assert report["original_resolution_b"] == 1.6
    assert set(report) == {
        "decision",
        "decision_sha256",
        "original_result",
        "original_acceptance",
        "original_resolution_b",
        "intended",
        "actual",
    }


def test_conflicts_denials_and_unsupported_history_never_fall_back(
    exchange, seeded, read, page, monkeypatch
):
    mismatch = {"error": "mismatch"}
    unavailable = {"error": "unavailable"}
    receipt = read["receipt"]
    assert exchange(read, dict(seeded["decision"], reason="changed")) == mismatch
    assert exchange(read, page) == unavailable
    for request in [LIST, read]:
        assert exchange(request, {"private": "denial"}, status=403) == unavailable
    assert exchange(LIST, dict(page, version="future")) == mismatch
    assert exchange(LIST, dict(page, items=page["items"] * 2)) == mismatch
    assert exchange(LIST, dict(page, campaign_id="another")) == mismatch
    assert exchange(dict(LIST, cursor="x"), dict(page, next_cursor="x")) == mismatch
    foreign = dict(receipt, scope=dict(receipt["scope"], campaign_id="another"))
    assert exchange(dict(read, receipt=foreign), expect_request=False) == mismatch
    assert exchange(LIST, dict(page, items=[dict(page["items"][0], receipt=foreign)])) == mismatch
    monkeypatch.setenv("MEASURE_HISTORY_RECEIPT", canonical(receipt))
    assert exchange(LIST, page) == page
    for changed in (
        dict(receipt, decision_sha256="0" * 64),
        dict(receipt, scope=dict(receipt["scope"], intent_revision=9)),
    ):
        assert exchange(dict(read, receipt=changed), expect_request=False) == mismatch
        wrong = dict(page["items"][0], receipt=changed)
        assert exchange(LIST, dict(page, items=[wrong])) == mismatch


def test_missing_original_cannot_be_replaced_by_a_valid_correction(exchange, seeded, read):
    with registry_connection(write=True) as con:
        con.execute(
            "DELETE FROM observation_snapshot_members WHERE snapshot_id=?",
            (seeded["decision"]["evidence"]["snapshot_id"],),
        )
    assert exchange(read, seeded["decision"]) == {"error": "unavailable"}


def test_only_the_host_can_configure_the_session(exchange, tmp_path):
    for field in ["path", "api_key", "endpoint", "data_dir", "python"]:
        assert exchange(dict(LIST, **{field: "untrusted"}), expect_request=False) == {
            "error": "mismatch"
        }
    for raw in (b'{"op":"read","op":"list"}', b" " * 16385, b"[]"):
        assert exchange(raw, expect_request=False) == {"error": "unavailable"}
    assert not (tmp_path / "untrusted").exists()


def test_disposable_history_host(tmp_path):
    if not os.environ.get("MEASURE_BO_HISTORY_ROOT"):
        pytest.skip(
            "set MEASURE_BO_HISTORY_ROOT to a planner checkout with the index and revoke helper"
        )
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "examples" / "qualify_bo_decision.py"),
            "--client",
            sys.executable,
            "-I",
            str(ROOT / "tests/fixtures/decision_history_host.py"),
        ],
        check=True,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.stdout.strip() == "Reopened and verified. Access revoked."
