"""Read the two assessments from the installed service after restarting it."""

import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import ValidationError

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "examples" / "measurement_replay.py"
SAMPLE = ROOT / "docs" / "reference-data" / "measurement-replay.json"
EXAMPLE = runpy.run_path(str(SCRIPT))


def test_one_simulation_two_assessments(tmp_path):
    completed = subprocess.run(
        [sys.executable, str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=tmp_path,
        check=True,
    )
    check_report(json.loads(completed.stdout))


def test_portable_sample():
    check_report(json.loads(SAMPLE.read_text(encoding="utf-8")))


def check_report(report):
    assert report["origin"] == "simulator_latent"
    assert report["attempt_revision"] == 1
    assert (report["intended_min"], report["actual_min"]) == (8, 9)
    original, corrected = report["original"], report["corrected"]
    assert (original["resolution_b"], original["analytical_acceptance"]) == (1.6, "unknown")
    assert (corrected["resolution_b"], corrected["analytical_acceptance"]) == (0, "not_accepted")
    assert original["supersedes_result_id"] is None
    assert corrected["supersedes_result_id"] == original["result_id"]
    for state in (original, corrected):
        assert state["missing_analytes"] == ["C"]
        assert state["feasible"] is True
        assert state["runtime_preference_satisfied"] is False
    for key in (
        "snapshot_id",
        "observation_id",
        "result_id",
        "snapshot_sha256",
        "evidence_sha256",
        "assessment_sha256",
    ):
        assert original[key] and corrected[key] and original[key] != corrected[key]

    decision = report["decision"]
    EXAMPLE["VALIDATOR"].validate(decision)
    ref = decision["evidence"]
    assert ref["contract_id"] == report["contract_id"]
    assert ref["snapshot_id"] == original["snapshot_id"]
    assert ref["snapshot_sha256"] == original["snapshot_sha256"]
    (member,) = ref["members"]
    for key in ["observation_id", "evidence_sha256", "assessment_sha256"]:
        assert member[key] == original[key]
    assert member["attempt_id"] == report["attempt_id"]
    assert member["attempt_revision"] == report["attempt_revision"]
    assert decision["choice"] == "review_evidence"
    assert decision["remaining_min"] == 12


def test_reader_refuses_wrong_scope_or_replaced_evidence():
    report = json.loads(SAMPLE.read_text(encoding="utf-8"))
    decision = report["decision"]
    scope = EXAMPLE["SCOPE"]
    check = EXAMPLE["check_binding"]
    ref = decision["evidence"]
    snapshot = dict(ref, sha256=ref["snapshot_sha256"])
    check(decision, scope, snapshot)
    for changed in [dict(campaign_id="other"), dict(intent_revision=2), dict(action_id="later")]:
        with pytest.raises(ValueError, match="scope|campaign"):
            check(decision, scope | changed, snapshot)
    member = ref["members"][0]
    for changed in [
        dict(sha256="0" * 64),
        dict(snapshot_id=report["corrected"]["snapshot_id"]),
        dict(members=[]),
        dict(members=[dict(member, attempt_revision=2)]),
        dict(members=[dict(member, observation_id=report["corrected"]["observation_id"])]),
    ]:
        with pytest.raises(ValueError, match="snapshot"):
            check(decision, scope, snapshot | changed)
    for change in [dict(version="future"), dict(origin="instrument"), dict(authorize=True)]:
        with pytest.raises(ValidationError):
            check(decision | change, scope, snapshot)

    second = dict(member, attempt_id="second", observation_id="later")
    ordered = [member, second]
    batch = dict(decision, evidence=dict(ref, members=ordered))
    with pytest.raises(ValueError, match="snapshot"):
        check(batch, scope, dict(snapshot, members=list(reversed(ordered))))
