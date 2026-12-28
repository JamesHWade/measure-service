"""The example reads the registry as its owner and preserves earlier evidence."""

import json
import runpy
from pathlib import Path

import pytest

demo = runpy.run_path(str(Path(__file__).parents[1] / "examples" / "coating_evidence.py"))


@pytest.fixture
def deliveries(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path))
    review = dict.fromkeys(demo["SCOPE"], "demo")
    review.update(choice="low-6", outcome_unit="MPa", claim_revision=1)
    return list(demo["replay"](review).values())


def test_delivery_identity_and_history(deliveries):
    first, retry, correction, repeat, fresh, mixed = deliveries
    assert first == retry
    rows = [json.loads(item["members"][0]["json"]) for item in deliveries]
    original, _, revised, again, independent, _ = rows
    assert revised["supersedes"] == original["result_id"]
    assert revised["measurement_id"] == original["measurement_id"]
    assert revised["raw_sha256"] == original["raw_sha256"]
    assert len({s["snapshot_id"] for s in deliveries}) == 5
    assert len({r["observation_id"] for r in rows}) == 4
    assert again["measurement_id"] != original["measurement_id"]
    assert again["preparation"] == original["preparation"] != independent["preparation"]
    assert [r["value"] for r in rows[:5]] == [50000, 50000, 49200, 49300, 50100]
    assert mixed["members"][0] == fresh["members"][0]
    bound = json.loads(mixed["members"][1]["json"])
    assert (bound["status"], bound["value"], bound["upper_bound"]) == ("below_limit", None, 5000)
    assert demo["snapshot"]([independent, bound]) == mixed
    assert demo["snapshot"]([bound, independent]) != mixed


def test_foreign_or_unverified_links_stop(deliveries):
    row = json.loads(deliveries[0]["members"][0]["json"])
    args = (row["scope"], row["result_id"])
    with pytest.raises(ValueError):
        demo["export_reading"]("another-owner", *args, {"S01": "P01"})
    with pytest.raises(ValueError, match="specimen"):
        demo["export_reading"]("local-example", *args, {"S01": "P99"})
    with pytest.raises(ValueError, match="review"):
        demo["export_reading"]("local-example", {"review_id": "wrong"}, args[1], {"S01": "P01"})
