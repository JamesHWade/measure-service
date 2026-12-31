"""Disposable owner client launched by qualify_bo_decision.py --with-owner."""

import json
import os
import subprocess
import sys

from measure_service.storage import canonical, sha256


def run():
    campaign = os.environ["MEASURE_BO_CAMPAIGN_ID"]
    original = json.loads(os.environ["MEASURE_HISTORY_RECEIPT"])
    env = {
        k: os.environ[k]
        for k in ("MEASURE_MCP_DATA_DIR", "MEASURE_BO_API_ROOT", "MEASURE_BO_API_KEY")
    }

    def call(op, *, viewer=False, **fields):
        module = "decision_history" if op in ("list", "read") else "decision_record"
        session = env.copy()
        if viewer:
            session["MEASURE_BO_API_KEY"] = os.environ["MEASURE_BO_VIEWER_KEY"]
        data = canonical(dict(op=op, campaign_id=campaign, **fields))
        output = subprocess.check_output(
            [sys.executable, "-I", "-m", f"measure_service.{module}"],
            input=data.encode(),
            env=session,
            timeout=45,
        )
        return json.loads(output)

    def preview(reason):
        draft = call("prepare", receipt=original, choice="revise_method", reason=reason)
        assert draft.pop("version") == "measurement-decision-draft/1"
        decision = json.loads(draft["decision_json"])
        assert (
            canonical(decision) == draft["decision_json"]
            and sha256(decision) == draft["decision_sha256"]
        )
        assert decision["choice"] == "revise_method" and decision["reason"] == reason
        assert decision["remaining_min"] is None and decision["scope"]["decision_revision"] == 2
        return draft

    def restart():
        print("RESTART", flush=True)
        status, root = input().split()
        assert status == "RESTARTED" and root.startswith("http://127.0.0.1:")
        env["MEASURE_BO_API_ROOT"] = root

    assert env["MEASURE_BO_API_ROOT"].startswith("http://127.0.0.1:")
    first = call("read", receipt=original)
    assert first["correction_status"] == "verified"
    report = first["report"]
    assert report["original_resolution_b"] == 1.6 and report["corrected_resolution_b"] == 0
    draft = preview("B’s corrected resolution is zero. C still has no assignment.")
    alternative = preview("The corrected separation fails the resolution threshold.")
    assert call("record", viewer=True, **draft) == {"error": "unavailable"}
    assert [item["receipt"] for item in call("list")["items"]] == [original]
    saved = call("record", **draft)
    assert saved["status"] == "recorded"
    receipt = saved["receipt"]
    assert receipt["decision_sha256"] == draft["decision_sha256"]
    assert call("record", **alternative)["status"] == "conflict"
    restart()
    assert call("record", **draft) == dict(saved, status="already_recorded")
    assert [item["receipt"] for item in call("list", viewer=True)["items"]] == [receipt, original]
    assert call("read", receipt=original, viewer=True) == first
    second = call("read", receipt=receipt, viewer=True)
    assert second["correction_status"] == "none"
    assert second["original_missing_analytes"] == first["corrected_missing_analytes"] == ["C"]
    revised = second["report"]
    assert canonical(revised["decision"]) == draft["decision_json"]
    assert revised["decision"]["evidence"] == report["correction"]
    assert revised["original_result"] == report["corrected_result"]
    assert (
        revised["original_resolution_b"] == 0 and revised["original_acceptance"] == "not_accepted"
    )
    print(
        json.dumps(
            {
                "revisions": [1, 2],
                "unchanged_original": True,
                "corrected_resolution_b": 0,
                "identical_retry": "already_recorded",
                "competing_preview": "conflict",
                "viewer_write": "refused",
            }
        )
    )


if __name__ == "__main__":
    run()
