"""A visitor can verify a saved link without sending the reviewed design."""

import asyncio
import hashlib
import json
from uuid import UUID

import httpx
import pytest

from measure_service.bo_campaign_client import HostedReviewReader

ROOT = "https://planner.example/content/example/api/v1/"
CID, PID = str(UUID(int=1)), str(UUID(int=2))
ORIGINAL = json.dumps(
    {
        "version": "reviewed-design/1",
        "campaign_id": CID,
        "review_id": "b" * 64,
        "spec_sha256": "a" * 64,
        "base_intent_version": 1,
        "reason": "Check 140 °C",
    },
    ensure_ascii=False,
).encode()
RECEIPT = {
    "version": "reviewed-design-receipt/2",
    "operation": "link_review",
    "campaign_id": CID,
    "campaign_version": 3,
    "intent_version": 1,
    "spec_sha256": "a" * 64,
    "review_id": "b" * 64,
    "receipt_id": PID,
    "review_sha256": hashlib.sha256(ORIGINAL).hexdigest(),
}
ROW = {
    "status": "committed",
    "campaign_id": CID,
    "proposal_id": PID,
    "review_sha256": RECEIPT["review_sha256"],
    "review_receipt": RECEIPT,
}


@pytest.fixture
def requests(monkeypatch):
    calls = []

    async def handle(self, request):
        calls.append(request)
        assert str(request.url) == ROOT + f"campaigns/{CID}/reviews/{PID}"
        assert request.method == "GET" and not request.content
        assert not {"cookie", "x-api-key", "x-bo-run-token"}.intersection(request.headers)
        return httpx.Response(200, json=ROW, headers={"Set-Cookie": "previous=1"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    return calls


def read(reader, key="alice", receipt=RECEIPT, review=ORIGINAL):
    return asyncio.run(reader.verify(receipt, review, visitor_key=key))


def test_fresh_per_visitor_and_no_other_read(requests):
    reader = HostedReviewReader(ROOT)
    for name in ("alice", "bob", "alice"):
        assert read(reader, name) == RECEIPT
    assert [r.headers["authorization"] for r in requests] == ["Key alice", "Key bob", "Key alice"]


@pytest.mark.parametrize(
    "root",
    [
        ROOT.replace("https:", "http:"),
        ROOT.replace("planner", "visitor@planner"),
        ROOT + "#a",
        ROOT + "?token=test",
        ROOT + "more/",
        ROOT.replace("example/", "../"),
        ROOT.replace("/content/", "//"),
        ROOT.replace("content", "%2F"),
        ROOT.replace("content", "."),
        ROOT.replace("content", "name\\other"),
        ROOT.replace("/api/", "/v2/"),
        ROOT.rstrip("/"),
        ROOT.replace("planner", "plan\nner"),
        "https://planner.example/api/v1/",
    ],
)
def test_invalid_destination_never_connects(requests, root):
    with pytest.raises(ValueError, match="HTTPS"):
        read(HostedReviewReader(root))
    assert not requests


@pytest.mark.parametrize(
    "change",
    [
        {"key": ""},
        {"key": "do-not-print\r\nmore"},
        {"key": "two keys"},
        {"review": ORIGINAL + b" "},
        {"review": ORIGINAL.decode()},
        {"receipt": dict(RECEIPT, receipt_id="../other")},
        {"receipt": dict(RECEIPT, campaign_id="//other.invalid")},
        {"receipt": dict(RECEIPT, version="reviewed-design-receipt/1")},
        {"receipt": dict(RECEIPT, endpoint="https://other.invalid/")},
        {"receipt": dict(RECEIPT, campaign_version=True)},
    ],
)
def test_bad_review_or_key_stops_locally(requests, change):
    with pytest.raises(ValueError) as exc:
        read(HostedReviewReader(ROOT), **change)
    assert "do-not-print" not in str(exc.value)
    assert not requests


@pytest.mark.parametrize("status", [301, 302, 307, 308, 401, 403, 404, 500])
def test_refusal_never_replays_or_discloses_response(monkeypatch, status):
    calls = []

    async def handle(self, request):
        calls.append(request)
        return httpx.Response(
            status, headers={"Location": "https://second.invalid/"}, text="private"
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    with pytest.raises(ValueError, match=f"^BO-MCP read refused \\(HTTP {status}\\)$"):
        read(HostedReviewReader(ROOT))
    assert len(calls) == 1


@pytest.mark.parametrize("mode", ["other", "missing", "timeout", "html"])
def test_no_fallback_on_bad_response(monkeypatch, mode):
    async def handle(self, request):
        if mode == "timeout":
            raise httpx.ReadTimeout("private")
        if mode == "html":
            return httpx.Response(200, text="<html>private</html>")
        row = dict(ROW, review_receipt=dict(RECEIPT, campaign_version=2))
        if mode == "missing":
            del row["review_receipt"]
        return httpx.Response(200, json=row)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    with pytest.raises(ValueError) as exc:
        read(HostedReviewReader(ROOT))
    assert "private" not in str(exc.value) and CID not in str(exc.value)
