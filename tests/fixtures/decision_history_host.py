"""Trusted test host for the opt-in local planner check."""

import json
import os
import subprocess

campaign = os.environ["MEASURE_BO_CAMPAIGN_ID"]
retained = json.loads(os.environ["MEASURE_HISTORY_RECEIPT"])
environment = {
    name: os.environ[name]
    for name in ("MEASURE_MCP_DATA_DIR", "MEASURE_BO_API_ROOT", "MEASURE_BO_API_KEY")
}


def request(op, **fields):
    data = {"op": op, "campaign_id": campaign, **fields}
    output = subprocess.check_output(
        [os.environ["MEASURE_HISTORY_PYTHON"], "-I", "-m", "measure_service.decision_history"],
        env=environment,
        input=json.dumps(data),
        text=True,
        timeout=30,
    )
    assert os.environ["MEASURE_BO_API_KEY"] not in output
    return json.loads(output)


def reopen():
    page = request("list", cursor=None)
    assert page["version"] == "measurement-decision-index/1"
    assert page["campaign_id"] == campaign and page["next_cursor"] is None
    (item,) = page["items"]
    assert item["receipt"] == retained
    result = request("read", receipt=item["receipt"])
    assert result["correction_status"] == "verified"
    assert result["original_missing_analytes"] == result["corrected_missing_analytes"] == ["C"]
    report = result["report"]
    assert report["decision_sha256"] == retained["decision_sha256"]
    assert report["decision"]["choice"] == "review_evidence"
    assert report["decision"]["reason"] == "C has no assignment. Analytical acceptance is unknown."
    assert report["original_resolution_b"] == 1.6 and report["corrected_resolution_b"] == 0
    assert report["original_acceptance"] == "unknown"
    assert report["corrected_acceptance"] == "not_accepted"
    assert report["intended"][0]["value"] == 8 and report["actual"][0]["value"] == 9
    return result


assert reopen() == reopen()
print("REVOKE", flush=True)
assert input() == "REVOKED"
assert request("list") == request("read", receipt=retained) == {"error": "unavailable"}
print("Reopened and verified. Access revoked.")
