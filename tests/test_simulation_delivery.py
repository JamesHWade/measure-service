"""The external simulator has no ability to start a real acquisition."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from measure_service import simulation_delivery as service


def approval(profile="coating"):
    return dict(
        version="simulation/1",
        campaign_id="campaign",
        action_id="accepted",
        owner_id="operator",
        request_sha256="1" * 64,
        intent_revision=1,
        revision=2,
        profile=profile,
        reserved={"coating": 6, "chromatography": 9, "blocks": 12}[profile],
        settings=[dict(temperature_C=t, duration_min=60, preparations=3) for t in (140, 160)]
        if profile == "coating"
        else [],
    )


def run(tmp_path, command, a, **kw):
    return service.Journal(tmp_path / "attempts.db", "campaign", "operator").handle(
        command, a, **kw
    )


def test_restarted_attempt_and_matched_ack(tmp_path):
    a = approval()
    with ThreadPoolExecutor(2) as pool:
        simultaneous = list(pool.map(lambda _: run(tmp_path, "execute", a), range(2)))
    assert simultaneous[0]["attempt_id"] == simultaneous[1]["attempt_id"]
    d = run(tmp_path, "deliver", a)
    assert run(tmp_path, "deliver", a) == d
    assert d["status"] == "delivery_pending"
    assert d["spent"] == 6
    readings = d["snapshots"][0]["data"]["readings"]
    assert [r["preparation"] for r in readings] == [f"P{i:02d}" for i in range(1, 7)]
    assert [r["strength_MPa"] for r in readings] == [49.2, 49.5, 48.9, 57.1, 56.7, 57.4]
    with pytest.raises(ValueError):
        run(tmp_path, "execute", dict(a, revision=3))
    with pytest.raises(ValueError):
        run(tmp_path, "confirm", a, receipt={"kind": "delivery"})
    assert run(tmp_path, "inspect", a) == d


def test_correction_is_separate_from_consumed_snapshot(tmp_path):
    a = approval("chromatography")
    result = run(tmp_path, "execute", a)
    d = run(tmp_path, "deliver", a)["delivery"]
    assert d["payload_sha256"] == service.digest(d["body"])
    receipt = dict(
        action_id="accepted",
        campaign_id="campaign",
        kind="consumption",
        key=d["key"],
        payload_sha256=d["payload_sha256"],
        spent=9,
        receipt_id="receipt",
    )
    with pytest.raises(ValueError):
        run(tmp_path, "confirm", a, receipt=dict(receipt, payload_sha256="2" * 64))
    run(tmp_path, "confirm", a, receipt=receipt)
    changed = run(tmp_path, "correct", a)
    assert run(tmp_path, "correct", a) == changed
    original, correction = changed["snapshots"]
    assert original == result["snapshots"][0]
    assert original["data"]["acceptance"] == "unknown"
    assert correction["data"]["B_resolution"] == 0
    assert correction["supersedes"] == original["sha256"]
    assert correction["data"]["acceptance"] == "not_accepted"
    assert changed["receipt"] == receipt
    assert run(tmp_path, "deliver", a)["delivery"] == d
    assert changed["spent"] == 9


def test_no_repeat_after_interrupted_or_failed_attempt(tmp_path, monkeypatch):
    a = approval()

    def crash(_):
        raise RuntimeError

    monkeypatch.setattr(service, "simulate", crash)
    with pytest.raises(RuntimeError):
        run(tmp_path, "execute", a)
    assert run(tmp_path, "execute", a)["status"] == "execution_unknown"
    with pytest.raises(ValueError):
        run(tmp_path, "deliver", a)
    monkeypatch.setattr(service, "simulate", lambda _: (2, {"failure": "late failure"}))
    failed = run(tmp_path, "execute", dict(a, action_id="second"))
    assert failed["status"] == "failed" and failed["spent"] == 2
    assert not failed["snapshots"]


def test_profile_and_principal_isolation(tmp_path):
    a = approval("blocks")
    for change in [
        dict(version="simulation/2"),
        dict(campaign_id="other"),
        dict(owner_id="other"),
        dict(profile="instrument"),
        dict(reserved=10),
        dict(device="lab"),
    ]:
        with pytest.raises(ValueError):
            run(tmp_path, "execute", dict(a, **change))
    assert run(tmp_path, "execute", a)["spent"] == 10
    with pytest.raises(ValueError):
        run(tmp_path, "execute", dict(approval(), reserved=5))
