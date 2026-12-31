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
from measure_service import decision_record as record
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
def invoke(tmp_path, monkeypatch, capsysbinary, seeded):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEASURE_BO_API_ROOT", "https://planner.example/api/v1/")
    monkeypatch.setenv("MEASURE_BO_API_KEY", "example-member")
    monkeypatch.setenv("MEASURE_BO_CAMPAIGN_ID", CAMPAIGN)
    monkeypatch.delenv("MEASURE_HISTORY_RECEIPT", raising=False)
    store = tmp_path / "measure.sqlite3"
    store.write_bytes(seeded["updated"])
    client = httpx.AsyncClient

    def run(module, request, *responses):
        requests = []

        def send(req):
            requests.append(req)
            reply = responses[len(requests) - 1]
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(
            httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(send), **kw)
        )
        data = request if isinstance(request, bytes) else canonical(request).encode()
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data)))
        before = store.read_bytes()
        module.main()
        assert before == store.read_bytes()
        output = capsysbinary.readouterr().out
        assert output.count(b"\n") == 1
        assert b"example-member" not in output
        assert len(requests) == len(responses)
        assert all(req.headers["X-API-Key"] == "example-member" for req in requests)
        return json.loads(output), requests

    return run


@pytest.fixture
def exchange(invoke):
    def run(request, response=None, *, status=200, expect_request=True):
        replies = [httpx.Response(status, json=response)] if expect_request else []
        result, requests = invoke(history, request, *replies)
        if requests:
            (sent,) = requests
            assert sent.method == "GET"
            if request["op"] == "list":
                assert sent.url.path == INDEX
                assert dict(sent.url.params) == (
                    {"cursor": request["cursor"]} if request.get("cursor") else {}
                )
            else:
                assert sent.url.path == INDEX + "/review-1/revisions/1"
        return result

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
def test_no_guessing_or_partial_corrections(case, exchange, invoke, seeded, read, tmp_path):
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
    if case == "ambiguous":
        request = dict(read, op="prepare", choice="revise_method", reason="Check resolution.")
        result, (sent,) = invoke(record, request, httpx.Response(200, json=seeded["decision"]))
        assert sent.method == "GET"
        assert result == {"error": "unavailable"}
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


CURRENT = {"campaign_id": CAMPAIGN, "campaign_revision": 7, "intent": {"intent_version": 3}}


def reassessment(seeded):
    original = seeded["decision"]
    correction = seeded["correction"]
    return dict(
        original,
        scope=dict(original["scope"], campaign_revision=7, intent_revision=3, decision_revision=2),
        evidence=correction,
        inputs=[
            dict(original["inputs"][0], observation_id=correction["members"][0]["observation_id"])
        ],
        choice="revise_method",
        reason="B is at zero. C is missing – revise the method.",
        remaining_min=None,
    )


def submission(decision):
    return {
        "op": "record",
        "campaign_id": CAMPAIGN,
        "decision_json": canonical(decision),
        "decision_sha256": sha256(decision),
    }


def test_reassess_from_verified_correction_and_reopen_with_history(invoke, seeded, read):
    revised = reassessment(seeded)
    prepare = dict(read, op="prepare", choice=revised["choice"], reason=revised["reason"])
    original = httpx.Response(200, json=seeded["decision"])
    draft, requests = invoke(record, prepare, original, httpx.Response(200, json=CURRENT))
    assert [(r.method, r.url.path) for r in requests] == [
        ("GET", INDEX + "/review-1/revisions/1"),
        ("GET", f"/api/v1/campaigns/{CAMPAIGN}/intent"),
    ]
    assert draft == {
        "version": "measurement-decision-draft/1",
        "decision_json": canonical(revised),
        "decision_sha256": sha256(revised),
    }
    receipt = {"scope": revised["scope"], "decision_sha256": draft["decision_sha256"]}
    for code, status in [(201, "recorded"), (200, "already_recorded")]:
        result, (post,) = invoke(record, submission(revised), httpx.Response(code, json=receipt))
        assert post.method == "POST" and post.url.path == INDEX and not post.url.query
        assert json.loads(post.content) == {
            key: draft[key] for key in ("decision_json", "decision_sha256")
        }
        assert result == {
            "version": "measurement-decision-recorded/1",
            "status": status,
            "receipt": receipt,
        }
    view, (get,) = invoke(history, dict(read, receipt=receipt), httpx.Response(200, json=revised))
    assert get.url.path == INDEX + "/review-1/revisions/2"
    assert view["report"]["decision"] == revised
    assert view["report"]["original_resolution_b"] == 0
    assert view["original_missing_analytes"] == ["C"]
    assert view["correction_status"] == "none"
    assert invoke(record, dict(prepare, choice="other"), original)[0] == {"error": "mismatch"}
    for changed in (dict(CURRENT, campaign_id="other"), dict(CURRENT, campaign_revision=1)):
        result, _ = invoke(record, prepare, original, httpx.Response(200, json=changed))
        assert result == {"error": "mismatch"}
    assert invoke(record, dict(prepare, receipt=receipt), httpx.Response(200, json=revised))[0] == {
        "error": "unavailable"
    }
    assert invoke(history, submission(revised))[0] == {"error": "mismatch"}


def test_record_rejects_unreviewed_bytes_or_foreign_scope_before_post(invoke, seeded):
    decision = reassessment(seeded)
    request = submission(decision)
    for invalid in [
        dict(request, decision_sha256="0" * 64),
        dict(request, decision_json=" " + request["decision_json"]),
        dict(request, endpoint="https://example.test/"),
        submission(dict(decision, scope=dict(decision["scope"], campaign_id="other"))),
        submission(dict(decision, remaining_min=12)),
        submission(dict(decision, choice="dispatch")),
    ]:
        assert invoke(record, invalid)[0] == {"error": "mismatch"}


def test_refusals_and_conflicts_do_not_retry(invoke, seeded):
    request = submission(reassessment(seeded))
    for code in [401, 403, 404, 307, 422]:
        response = httpx.Response(
            code, text="private detail", headers={"location": "https://example.test/"}
        )
        result, (sent,) = invoke(record, request, response)
        assert sent.method == "POST"
        assert result == {"error": "mismatch" if code == 422 else "unavailable"}
    result, _ = invoke(record, request, httpx.Response(409))
    assert result == {
        "version": "measurement-decision-recorded/1",
        "status": "conflict",
        "receipt": None,
    }


def test_lost_reply_reconciles_the_exact_revision_only(invoke, seeded):
    decision = reassessment(seeded)
    request = submission(decision)
    receipt = {"scope": decision["scope"], "decision_sha256": request["decision_sha256"]}
    for get_reply, status in [
        (httpx.Response(200, json=decision), "already_recorded"),
        (httpx.Response(200, json=dict(decision, reason="Different decision")), "conflict"),
        (httpx.Response(404), "unknown"),
        (httpx.ReadTimeout("private detail"), "unknown"),
    ]:
        result, (post, get) = invoke(record, request, httpx.ReadTimeout("reply lost"), get_reply)
        assert post.method == "POST" and get.method == "GET"
        assert get.url.path == INDEX + "/review-1/revisions/2"
        assert dict(get.url.params) == {
            key: str(decision["scope"][key])
            for key in ("planner", "campaign_revision", "intent_revision", "action_id")
        }
        assert result == {
            "version": "measurement-decision-recorded/1",
            "status": status,
            "receipt": receipt if status == "already_recorded" else None,
        }
    assert invoke(
        record, request, httpx.Response(201, json=dict(receipt, decision_sha256="0" * 64))
    )[0] == {"error": "mismatch"}


def test_disposable_owner_records_exact_preview_and_reopens_revisions(tmp_path):
    if not os.environ.get("MEASURE_BO_HISTORY_ROOT"):
        pytest.skip("set MEASURE_BO_HISTORY_ROOT to a planner checkout with owner support")
    result = subprocess.run(
        [sys.executable, str(ROOT / "examples" / "qualify_bo_decision.py"), "--with-owner"],
        check=True,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert json.loads(result.stdout) == {
        "revisions": [1, 2],
        "unchanged_original": True,
        "corrected_resolution_b": 0,
        "identical_retry": "already_recorded",
        "competing_preview": "conflict",
        "viewer_write": "refused",
    }
