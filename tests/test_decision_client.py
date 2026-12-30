"""A retained decision selects evidence independently of subsequent reprocessing."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from measure_service import decision_client
from measure_service.bo_campaign_client import BOReadRefused, collect_bo_decision_evidence
from measure_service.decision_client import (
    DecisionMismatch,
    DecisionScope,
    MeasurementDecision,
    collect_decision_evidence,
)
from measure_service.storage import sha256

ROOT = Path(__file__).resolve().parents[1]
CAMPAIGN = "00000000-0000-4000-8000-000000000001"
BASE = "https://planner.example/api/v1/"


@pytest.fixture
def decision():
    path = ROOT / "docs" / "reference-data" / "decision-history.json"
    return json.loads(path.read_text(encoding="utf-8"))["decision"]


def check_history(report, *, decision_revision=1):
    sample = ROOT / "docs" / "reference-data" / "decision-history.json"
    assert report.keys() == json.loads(sample.read_text(encoding="utf-8")).keys()
    data = report["decision"]
    assert MeasurementDecision.model_validate(data).model_dump() == data
    assert report["decision_sha256"] == sha256(data)
    assert data["scope"]["decision_revision"] == decision_revision
    assert data["choice"] == "review_evidence"
    assert data["reason"] == "C has no assignment. Analytical acceptance is unknown."
    assert data["remaining_min"] == 12
    assert data["origin"] == "simulator_latent"
    old, new = data["evidence"], report["correction"]
    assert old["snapshot_id"] != new["snapshot_id"]
    assert old["snapshot_sha256"] != new["snapshot_sha256"]
    assert old["contract_id"] == new["contract_id"]
    for key in ("attempt_id", "attempt_revision"):
        assert old["members"][0][key] == new["members"][0][key]
    assert report["original_result"] == report["supersedes_result"] != report["corrected_result"]
    assert report["original_resolution_b"] == 1.6
    assert report["corrected_resolution_b"] == 0
    assert report["original_acceptance"] == "unknown"
    assert report["corrected_acceptance"] == "not_accepted"
    for key, value in (("intended", 8), ("actual", 9)):
        assert report[key] == [{"name": "acquisition_duration", "unit": "min", "value": value}]


def test_portable_history():
    path = ROOT / "docs" / "reference-data" / "decision-history.json"
    check_history(json.loads(path.read_text(encoding="utf-8")))


def test_history_reopens_two_processes_and_preserves_original_decision(tmp_path):
    result = subprocess.run(
        [sys.executable, str(ROOT / "examples" / "decision_history.py")],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
        timeout=90,
    )
    check_history(json.loads(result.stdout))


def test_ordered_decision_inputs_and_canonical_members_are_distinct(decision):
    members = decision["evidence"]["members"]
    members.insert(0, dict(members[0], observation_id="000", attempt_id="other"))
    decision["inputs"].append(dict(decision["inputs"][0], observation_id="000"))
    decision["remaining_min"] = None
    assert MeasurementDecision.model_validate(decision).model_dump() == decision
    members.reverse()
    with pytest.raises(ValueError, match="canonical"):
        MeasurementDecision.model_validate(decision)


@pytest.mark.parametrize(
    "change",
    [
        {"version": "measurement-decision/1"},
        {"version": "bo-campaign-inspection/v1"},
        {"inputs": []},
        {"inputs": ["unknown"]},
        {"choice": "dispatch"},
        {"alternatives": ["review_evidence", "review_evidence"]},
        {"remaining_min": -1},
        {"remaining_min": True},
        {"endpoint": "untrusted"},
    ],
)
def test_unknown_or_malformed_decisions_fail_before_measurement_reads(decision, change):
    scope = DecisionScope.model_validate(decision["scope"])
    decision.update(change)
    client = AsyncMock()
    with pytest.raises(ValueError):
        asyncio.run(
            collect_decision_evidence(
                AsyncMock(return_value=decision),
                client,
                scope=scope,
                decision_sha256=sha256(decision),
            )
        )
    client.call_tool.assert_not_awaited()


@pytest.mark.parametrize("field", list(DecisionScope.model_fields))
def test_reply_must_match_every_retained_selector(decision, field):
    scope = DecisionScope.model_validate(decision["scope"])
    decision["scope"][field] = 4 if field.endswith("revision") else "other"
    planner, client = AsyncMock(return_value=decision), AsyncMock()
    with pytest.raises(ValueError, match="scope"):
        asyncio.run(
            collect_decision_evidence(
                planner, client, scope=scope, decision_sha256=sha256(decision)
            )
        )
    planner.assert_awaited_once_with(scope.model_dump())
    client.call_tool.assert_not_awaited()


def test_no_fallback_on_unsupported_denied_or_changed_history(decision):
    scope = DecisionScope.model_validate(decision["scope"])
    client = AsyncMock()
    digest = sha256(decision)
    decision["remaining_min"] = 0
    for reader, error in [
        (None, ValueError),
        (AsyncMock(side_effect=PermissionError), PermissionError),
        (AsyncMock(return_value=decision), ValueError),
    ]:
        with pytest.raises(error):
            asyncio.run(
                collect_decision_evidence(reader, client, scope=scope, decision_sha256=digest)
            )
    client.call_tool.assert_not_awaited()


def test_malformed_receipt_cannot_select_history(decision):
    scope = DecisionScope.model_validate(decision["scope"])
    planner = AsyncMock()
    with pytest.raises(ValueError, match="digest"):
        asyncio.run(
            collect_decision_evidence(planner, AsyncMock(), scope=scope, decision_sha256="")
        )
    planner.assert_not_awaited()
    with pytest.raises(ValueError):
        DecisionScope.model_validate(dict(decision["scope"], decision_revision=True))


def test_analytical_origin_must_agree_with_planner(decision, monkeypatch):
    other = {"observation": {"evidence": {"observation_origin": "manual"}}}
    collect = AsyncMock(
        return_value={"observations": [other], "experiments": [{}], "attempts": [{}]}
    )
    monkeypatch.setattr(decision_client, "collect_observation_snapshot", collect)
    client = AsyncMock()
    with pytest.raises(ValueError, match="origins"):
        asyncio.run(
            collect_decision_evidence(
                AsyncMock(return_value=decision),
                client,
                scope=DecisionScope.model_validate(decision["scope"]),
                decision_sha256=sha256(decision),
            )
        )
    collect.assert_awaited_once_with(client, decision["evidence"])


@pytest.mark.parametrize("replacement", ["experiment", "attempt"])
def test_internally_consistent_replacement_cannot_change_decision_inputs(
    decision, monkeypatch, replacement
):
    selected = decision["inputs"][0]
    observation = {
        "observation_id": selected["observation_id"],
        "observation": {"evidence": {"observation_origin": decision["origin"]}},
    }
    design = {
        "experiment_id": selected["experiment_id"],
        "input_sha256": selected["experiment_input_sha256"],
    }
    attempt = {"input_sha256": selected["attempt_input_sha256"], "latest_revision": 2}
    records = {"observations": [observation], "experiments": [design], "attempts": [attempt]}
    collect = AsyncMock(return_value=records)
    monkeypatch.setattr(decision_client, "collect_observation_snapshot", collect)

    def read():
        return asyncio.run(
            collect_decision_evidence(
                AsyncMock(return_value=decision),
                AsyncMock(),
                scope=DecisionScope.model_validate(decision["scope"]),
                decision_sha256=sha256(decision),
            )
        )

    assert read()["decision"] == decision
    records[replacement + "s"][0]["input_sha256"] = sha256({"duration_min": 11})
    with pytest.raises(ValueError, match="retained decision inputs"):
        read()


def test_member_get_joins_mock_planner_to_reopened_measurements(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "examples"))
    from decision_history import history_report, prepare_history
    from measurement_replay import client_session

    saved = {}
    requests = []

    def publish(decision):
        decision["scope"].update(
            campaign_id=CAMPAIGN, planner="local & test", action_id="é/1?x=y", decision_revision=2
        )
        saved.update(decision)
        return {"scope": saved["scope"], "decision_sha256": sha256(saved)}

    def get(request):
        requests.append(request)
        assert request.method == "GET" and not request.content
        assert request.headers.get_list("X-API-Key") == ["member"]
        assert request.headers["Accept-Encoding"] == "identity"
        assert request.url.copy_with(query=None) == (
            BASE + f"campaigns/{CAMPAIGN}/measurement-decisions/review-1/revisions/2"
        )
        assert sorted(request.url.params.multi_items()) == [
            ("action_id", "é/1?x=y"),
            ("campaign_revision", "3"),
            ("intent_revision", "1"),
            ("planner", "local & test"),
        ]
        return httpx.Response(200, json=saved)

    async def run():
        correction = await prepare_history(tmp_path, publish)
        receipt = json.loads((tmp_path / "receipt.json").read_text())
        async with (
            httpx.AsyncClient(
                base_url=BASE, headers={"X-API-Key": "member"}, transport=httpx.MockTransport(get)
            ) as planner,
            client_session(
                str(tmp_path), ["methods", "experiments", "observations"]
            ) as measurements,
        ):
            original = await collect_bo_decision_evidence(planner, measurements, receipt)
            return await history_report(measurements, original, correction)

    report = asyncio.run(run())
    assert len(requests) == 1
    assert report["decision"] == saved
    check_history(report, decision_revision=2)


@pytest.fixture
def bo_receipt(decision):
    decision["scope"]["campaign_id"] = CAMPAIGN
    return {"scope": decision["scope"].copy(), "decision_sha256": sha256(decision)}


def failed_read(receipt, reply, *, key="member"):
    """Expect at most one GET and no attempt to use the measurement session."""
    requests = []
    measurements = AsyncMock()

    def get(request):
        requests.append(request)
        if isinstance(reply, Exception):
            raise reply
        return reply

    async def run():
        async with httpx.AsyncClient(
            base_url=BASE,
            headers={"X-API-Key": key},
            transport=httpx.MockTransport(get),
            follow_redirects=True,
        ) as client:
            await collect_bo_decision_evidence(client, measurements, receipt)

    with pytest.raises(ValueError) as exc:
        asyncio.run(run())
    assert "sensitive" not in str(exc.value)
    if reply is None:
        assert not requests
    else:
        (request,) = requests
        assert request.method == "GET"
        assert (
            request.url.path
            == f"/api/v1/campaigns/{CAMPAIGN}/measurement-decisions/review-1/revisions/1"
        )
    measurements.call_tool.assert_not_awaited()
    return exc.value


@pytest.mark.parametrize("status", [302, 401, 403, 404, 405, 501])
def test_history_refusal_has_no_redirect_or_fallback(bo_receipt, status):
    reply = httpx.Response(status, headers={"Location": BASE}, text="sensitive")
    error = failed_read(bo_receipt, reply)
    assert isinstance(error, BOReadRefused)
    assert error.status_code == status


@pytest.mark.parametrize(
    "response",
    [
        {"version": "measurement-decision/1"},
        {"version": "bo-campaign-inspection/v1"},
        {"version": "reviewed-design-receipt/2"},
    ],
)
def test_other_records_do_not_supply_history(bo_receipt, response):
    assert "Unsupported" in str(failed_read(bo_receipt, httpx.Response(200, json=response)))


def test_member_read_checks_bare_decision_scope_and_digest(bo_receipt, decision):
    wrapped = httpx.Response(200, json={"decision": decision})
    assert "Unsupported" in str(failed_read(bo_receipt, wrapped))
    changed = dict(decision, scope=dict(decision["scope"], intent_revision=2))
    # Even a matching digest cannot select a different revision.
    wrong = dict(bo_receipt, decision_sha256=sha256(changed))
    assert isinstance(failed_read(wrong, httpx.Response(200, json=changed)), DecisionMismatch)
    changed = dict(decision, remaining_min=0)
    assert isinstance(failed_read(bo_receipt, httpx.Response(200, json=changed)), DecisionMismatch)


def test_bad_decision_response_stops_before_measurement_reads(bo_receipt):
    assert "transport failed" in str(failed_read(bo_receipt, httpx.ConnectError("sensitive")))
    ambiguous = httpx.Response(200, content=b'{"id":1,"id":1}')
    assert "ambiguous" in str(failed_read(bo_receipt, ambiguous))
    oversized = httpx.Response(200, content=b" " * 64_001)
    assert "byte limit" in str(failed_read(bo_receipt, oversized))


def test_invalid_receipt_or_key_never_leaves_client(bo_receipt):
    failed_read(bo_receipt, None, key="")
    failed_read(dict(bo_receipt, endpoint=BASE), None)
    failed_read(dict(bo_receipt, decision_sha256="invalid"), None)
    failed_read(dict(bo_receipt, scope=dict(bo_receipt["scope"], campaign_id="../intent")), None)
    for decision_id in ("..", "../intent", "review/1", "%2f", "x?y", "a#b"):
        bo_receipt["scope"]["decision_id"] = decision_id
        assert "decision ID" in str(failed_read(bo_receipt, None))


def test_disposable_planner_decision_history(tmp_path):
    if not os.environ.get("MEASURE_BO_HISTORY_ROOT"):
        pytest.skip("set MEASURE_BO_HISTORY_ROOT to a planner checkout with decision history")
    output = tmp_path / "export"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "examples" / "qualify_bo_decision.py"),
            "--output-dir",
            str(output),
        ],
        check=True,
        text=True,
        capture_output=True,
        cwd=tmp_path,
        timeout=300,
    )
    check = json.loads(result.stdout)
    assert len(check["foreign_read_statuses"]) == 2
    assert set(check["foreign_read_statuses"]) <= {403, 404}
    assert check["unchanged_after_restart"] is True
    assert check["pending_suggestions"] == check["pending_drafts"] == 1
    assert check["unused_evaluations"] == 6
    report = check["report"]
    check_history(report)
    assert {p.name for p in output.iterdir()} == {"receipt.json", "decision-history.json"}
    assert json.loads((output / "decision-history.json").read_text()) == report
    assert json.loads((output / "receipt.json").read_text()) == {
        "scope": report["decision"]["scope"],
        "decision_sha256": report["decision_sha256"],
    }
