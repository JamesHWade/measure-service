"""A retained decision selects evidence independently of subsequent reprocessing."""

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from measure_service import decision_client
from measure_service.decision_client import (
    DecisionScope,
    MeasurementDecision,
    collect_decision_evidence,
)
from measure_service.storage import sha256

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def decision():
    path = ROOT / "docs" / "reference-data" / "decision-history.json"
    return json.loads(path.read_text(encoding="utf-8"))["decision"]


def check_history(report):
    data = report["decision"]
    assert MeasurementDecision.model_validate(data).model_dump() == data
    assert report["decision_sha256"] == sha256(data)
    assert data["scope"]["decision_revision"] == 1
    assert data["choice"] == "review_evidence"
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
