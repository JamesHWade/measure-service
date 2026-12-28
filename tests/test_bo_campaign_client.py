"""Exercise the upstream REST shapes locally. No planner or credentials required."""

import asyncio
import json
from uuid import UUID

import httpx
import pytest

from measure_service.bo_campaign_client import inspect_bo_campaign

CAMPAIGN, SPEC, SUGGESTION, RESULT, OTHER = [str(UUID(int=n)) for n in range(1, 6)]
BASE = "https://planner.example/api/v1/"
DETAIL = f"campaigns/{CAMPAIGN}"
CONFIG = DETAIL + "/config"
SUGGESTIONS = f"suggestions/{CAMPAIGN}"
RESULTS = f"results/{CAMPAIGN}"


@pytest.fixture
def resources():
    state = {"spec_id": SPEC, "status": "active", "iteration": 3}
    return {
        DETAIL: {"id": CAMPAIGN, **state, "updated_at": "2026-01-01T09:00:00Z"},
        CONFIG: {
            "campaign_id": CAMPAIGN,
            **state,
            "parameters": [{"name": "temperature"}],
            "objectives": [{"name": "strength"}],
            "constraints": [],
            "outcome_constraints": [],
            "backend_requested": "auto",
            "random_seed": 0,
            "backend_resolved": "botorch",
            "acquisition_method": "qLogEI",
            "batch_size": 1,
            "max_iterations": None,
            "max_observations": 10,
        },
        SUGGESTIONS: [
            {
                "campaign_id": CAMPAIGN,
                "suggestion_id": SUGGESTION,
                "status": "accepted",
                "parameter_values": {"temperature": 140},
                "provenance": {"iteration": 2, "model_version": 1},
            }
        ],
        RESULTS: [
            {
                "campaign_id": CAMPAIGN,
                "id": RESULT,
                "suggestion_id": SUGGESTION,
                "parameter_values": {"temperature": 141},
                "objective_values": {"strength": 0},
                "measurement_uncertainty": {"strength": 0.3},
                "source": "manual",
            }
        ],
    }


def inspect(handler, base=BASE, key="simulated", campaign=CAMPAIGN):
    async def run():
        async with httpx.AsyncClient(
            base_url=base,
            headers={"X-API-Key": key},
            transport=httpx.MockTransport(handler),
            follow_redirects=True,
        ) as client:
            return await inspect_bo_campaign(client, campaign)

    return asyncio.run(run())


def response(resources):
    def get(request):
        assert request.method == "GET"
        assert request.headers["X-API-Key"] == "simulated"
        assert request.url.path.startswith("/api/v1/")
        return httpx.Response(200, json=resources[request.url.path.removeprefix("/api/v1/")])

    return get


@pytest.mark.parametrize("base", [BASE, "http://127.0.0.1:8000/api/v1/", "http://[::1]/api/v1/"])
def test_inspect_preserves_different_run_settings_zero_and_unlinked_result(resources, base):
    resources[RESULTS].append(
        {
            **resources[RESULTS][0],
            "id": OTHER,
            "suggestion_id": None,
            "measurement_uncertainty": None,
        }
    )
    resources[DETAIL]["historical_decision_supported"] = True
    observed = inspect(response(resources), base=base)
    assert observed["endpoint"] == base
    assert observed["historical_decision_supported"] is False
    assert observed["config"] == resources[CONFIG]
    assert observed["results"] == resources[RESULTS]
    assert observed["suggestions"] == resources[SUGGESTIONS]
    assert "simulated" not in json.dumps(observed)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"base": "http://example.org/api/v1/"},
        {"base": "https://user@example.org/api/v1/"},
        {"base": BASE + "?x=1"},
        {"base": BASE + "extra/"},
        {"campaign": "../results"},
        {"key": ""},
    ],
)
def test_refuse_before_sending(kwargs):
    with pytest.raises(ValueError):
        inspect(lambda _: pytest.fail("unexpected request"), **kwargs)


@pytest.mark.parametrize(
    "resource,field,bad",
    [
        (DETAIL, "id", OTHER),
        (CONFIG, "spec_id", OTHER),
        (CONFIG, "iteration", 4),
        (SUGGESTIONS, "campaign_id", OTHER),
        (RESULTS, "campaign_id", OTHER),
        (RESULTS, "suggestion_id", OTHER),
        (RESULTS, "measurement_uncertainty", {"wrong": 0.1}),
        (RESULTS, "measurement_uncertainty", {"strength": -0.1}),
    ],
)
def test_reject_mismatched_records(resources, resource, field, bad):
    data = resources[resource]
    row = data[0] if isinstance(data, list) else data
    row[field] = bad
    with pytest.raises(ValueError):
        inspect(response(resources))


@pytest.mark.parametrize("resource", [SUGGESTIONS, RESULTS])
def test_reject_duplicate_and_ambiguous_full_page(resources, resource):
    resources[resource] *= 2
    with pytest.raises(ValueError, match="Duplicate"):
        inspect(response(resources))
    resources[resource] *= 250
    with pytest.raises(ValueError, match="truncated"):
        inspect(response(resources))


@pytest.mark.parametrize("resource", [DETAIL, CONFIG, SUGGESTIONS, RESULTS])
def test_reject_change_during_read(resources, resource):
    count = 0

    def get(request):
        nonlocal count
        if request.url.path == "/api/v1/" + resource:
            count += 1
            if count == 2:
                return httpx.Response(200, json={})
        return response(resources)(request)

    with pytest.raises(ValueError, match="changed"):
        inspect(get)


@pytest.mark.parametrize("status", [302, 401, 403, 404])
def test_no_redirect_or_error_details(status):
    def fail(request):
        assert request.url.host == "planner.example"
        return httpx.Response(
            status, headers={"Location": "https://elsewhere.example/"}, text="sensitive"
        )

    with pytest.raises(ValueError, match=str(status)) as exc:
        inspect(fail)
    assert "sensitive" not in str(exc.value)


def test_transport_failure_is_sanitized():
    def fail(request):
        raise httpx.ConnectError("sensitive")

    with pytest.raises(ValueError, match="transport failed") as exc:
        inspect(fail)
    assert "sensitive" not in str(exc.value)


def test_reject_second_result_for_same_suggestion(resources):
    resources[RESULTS].append({**resources[RESULTS][0], "id": OTHER})
    with pytest.raises(ValueError, match="repeated"):
        inspect(response(resources))


def test_reject_malformed_ambiguous_and_oversized_json():
    for data in [b"bad", b'{"id":1,"id":2}', b'{"x":1e999}', b" " * 4_000_001]:
        with pytest.raises(ValueError, match="JSON|byte limit"):
            inspect(lambda _: httpx.Response(200, content=data))


def test_live_disposable_campaign():
    """Use a separate API installation, independent of engine-only CI."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    if not os.environ.get("MEASURE_BO_API_PYTHON"):
        pytest.skip("set MEASURE_BO_API_PYTHON to the optional BO-MCP API interpreter")
    script = Path(__file__).resolve().parents[1] / "examples" / "qualify_bo_campaign.py"
    output = subprocess.check_output([sys.executable, str(script)], text=True, timeout=240)
    result = json.loads(output)
    assert result["unchanged_after_restart"] is True
    assert len(result["foreign_read_statuses"]) == 8
    assert set(result["foreign_read_statuses"]) <= {403, 404}
    assert result["reported_sd"] == 0.3
    assert result["pending"] == result["results"] == 1
    assert result["historical_decision_supported"] is False
    assert set(result["packages"]) == {"bo-engine", "bo-mcp-api", "bo-mcp-server"}


@pytest.fixture
def review_history():
    link = {
        "operation": "link_review",
        "version": "reviewed-design-receipt/1",
        "campaign_id": CAMPAIGN,
        "spec_sha256": "a" * 64,
        "intent_version": 2,
        "campaign_version": 3,
        "receipt_id": RESULT,
        "review_id": "b" * 64,
        "review_sha256": "c" * 64,
    }
    return link, {
        "campaign_id": CAMPAIGN,
        "spec": {"sha256": link["spec_sha256"]},
        "versions": [
            {"intent_version": 1, "stored": False, "receipt_id": None},
            {
                "intent_version": 2,
                "stored": True,
                "receipt_id": RESULT,
                "review_receipt": link.copy(),
            },
            {"intent_version": 3, "stored": True, "receipt_id": OTHER},
        ],
    }


def read_link(receipt, history, status=200):
    from measure_service.bo_campaign_client import inspect_bo_review

    def get(request):
        assert request.method == "GET"
        path = f"/reviews/{RESULT}" if receipt["version"].endswith("/2") else "/intent"
        assert request.url == BASE + DETAIL + path
        assert not request.content
        return httpx.Response(status, json=history)

    async def run():
        async with httpx.AsyncClient(
            base_url=BASE, headers={"X-API-Key": "test"}, transport=httpx.MockTransport(get)
        ) as client:
            return await inspect_bo_review(client, receipt)

    return asyncio.run(run())


def test_review_link_survives_later_versions_without_disclosing_the_history(review_history):
    receipt, history = review_history
    assert read_link(receipt, history) == receipt
    for status in (302, 401, 403, 404):
        with pytest.raises(ValueError, match=str(status)):
            read_link(receipt, history, status)


@pytest.mark.parametrize(
    "field,value",
    [
        ("intent_version", 3),
        ("campaign_version", True),
        ("campaign_version", 4),
        ("receipt_id", OTHER),
        ("spec_sha256", "0" * 64),
        ("review_id", "0" * 64),
        ("review_sha256", "d" * 64),
        ("operation", "consume"),
        ("version", "other"),
        ("extra", 1),
    ],
)
def test_reject_substituted_review_links(review_history, field, value):
    receipt, history = review_history
    history["versions"][1]["review_receipt"][field] = value
    with pytest.raises(ValueError):
        read_link(receipt, history)


@pytest.mark.parametrize(
    "change", ["duplicate", "missing", "foreign", "spec", "inferred", "reused"]
)
def test_review_requires_one_stored_version_under_the_expected_scope(review_history, change):
    receipt, history = review_history
    versions = history["versions"]
    if change == "duplicate":
        versions.append(versions[1])
    elif change == "missing":
        del versions[1]
    elif change == "foreign":
        history["campaign_id"] = OTHER
    elif change == "spec":
        history["spec"]["sha256"] = "f" * 64
    elif change == "inferred":
        versions[1]["stored"] = False
    else:
        versions[-1]["receipt_id"] = RESULT
    with pytest.raises(ValueError):
        read_link(receipt, history)


def test_review_at_unchanged_intent_is_recovered_by_its_own_id(review_history):
    original, _ = review_history
    link = {**original, "version": "reviewed-design-receipt/2", "intent_version": 1}
    saved = {
        "proposal_id": RESULT,
        "campaign_id": CAMPAIGN,
        "status": "committed",
        "review_sha256": link["review_sha256"],
        "review_receipt": link.copy(),
    }
    assert read_link(link, saved) == link
    for status in (302, 401, 403, 404):
        with pytest.raises(ValueError, match=str(status)):
            read_link(link, saved, status)
    for changed in (
        {"status": "pending"},
        {"status": "declined"},
        {"proposal_id": OTHER},
        {"campaign_id": OTHER},
        {"review_sha256": "0" * 64},
        {"review_receipt": original},
        {"review_receipt": {**link, "review_sha256": "0" * 64}},
        {"review_receipt": {**link, "review_id": "0" * 64}},
        {"review_receipt": {**link, "campaign_version": True}},
        {"review_receipt": {**link, "intent_version": 2}},
    ):
        with pytest.raises(ValueError):
            read_link(link, {**saved, **changed})
    with pytest.raises(ValueError, match="UUID"):
        read_link({**link, "receipt_id": "../intent"}, saved)
