"""Exercise the campaign inspection CLI without credentials or a network."""

import json
import runpy
from pathlib import Path

import httpx
import pytest

CLI = runpy.run_path(str(Path(__file__).parents[1] / "examples" / "inspect_bo_campaign.py"))["main"]
CAMPAIGN = "10000000-0000-4000-8000-000000000001"
ARGS = ["--base-url", "https://planner.invalid/api/v1/", "--campaign-id", CAMPAIGN]


@pytest.fixture
def requests(monkeypatch):
    calls = []
    real_client = httpx.AsyncClient
    monkeypatch.setenv("MEASURE_BO_API_KEY", "synthetic-example")

    def handle(request):
        calls.append(request)
        assert request.headers["X-API-Key"] == "synthetic-example"
        assert request.method == "GET"
        if request.url.host == "redirect.invalid":
            return httpx.Response(302, headers={"Location": "https://other.invalid/sensitive"})
        state = dict(spec_id="10000000-0000-4000-8000-000000000002", status="active", iteration=3)
        rows = {
            f"campaigns/{CAMPAIGN}": dict(state, id=CAMPAIGN, updated_at="2026-01-01T00:00:00Z"),
            f"campaigns/{CAMPAIGN}/config": dict(
                state,
                campaign_id=CAMPAIGN,
                parameters=[{"name": "sensitive"}],
                objectives=[{}],
                constraints=[],
                outcome_constraints=[],
                backend_resolved=None,
                acquisition_method=None,
                batch_size=2,
                max_iterations=None,
                max_observations=None,
            ),
            f"suggestions/{CAMPAIGN}": [],
            f"results/{CAMPAIGN}": [],
        }
        return httpx.Response(200, json=rows[request.url.path.removeprefix("/api/v1/")])

    def mock_client(**kwargs):
        assert kwargs["trust_env"] is kwargs["follow_redirects"] is False
        return real_client(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", mock_client)
    return calls


def test_summary_excludes_parameters_and_credentials(requests, capsys):
    CLI(ARGS)
    output = capsys.readouterr()
    assert json.loads(output.out) == {
        "iteration": 3,
        "parameters": 1,
        "objectives": 1,
        "batch_size": 2,
        "suggestions": 0,
        "results": 0,
        "historical_decision_supported": False,
    }
    assert not output.err
    assert len(requests) == 8


@pytest.mark.parametrize(
    "url",
    [
        "http://planner.invalid/api/v1/",
        "https://sensitive@planner.invalid/api/v1/",
        "https://planner.invalid/api/v1/?key=sensitive",
        "https://planner.invalid/other/",
    ],
)
def test_reject_untrusted_target_before_request(url, requests, capsys):
    with pytest.raises(SystemExit) as exc:
        CLI(["--base-url", url, "--campaign-id", CAMPAIGN])
    assert not requests
    assert "sensitive" not in str(exc.value) + capsys.readouterr().err


def test_no_implicit_connection_or_key_argument(requests, monkeypatch, capsys):
    monkeypatch.delenv("MEASURE_BO_API_KEY")
    for args in [[], ARGS[2:], ARGS[:2], ARGS, ARGS + ["--api-key", "sensitive"]]:
        with pytest.raises(SystemExit) as exc:
            CLI(args)
        assert "sensitive" not in str(exc.value) + capsys.readouterr().err
    assert not requests


def test_redirect_never_forwards_key(requests):
    with pytest.raises(SystemExit, match="Inspection failed"):
        CLI(["--base-url", "https://redirect.invalid/api/v1/", "--campaign-id", CAMPAIGN])
    assert [r.url.host for r in requests] == ["redirect.invalid"]
