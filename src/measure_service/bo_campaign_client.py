"""Inspect BO-MCP campaigns, review links and historical decisions separately."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import ssl
from typing import Annotated, Any, Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from .bounded_json import preflight_json
from .decision_client import (
    MAX_DECISION_BYTES,
    DecisionMismatch,
    DecisionReceipt,
    Id,
    collect_decision_evidence,
)
from .snapshot_client import Digest
from .storage import canonical

# Both upstream list operations silently limit GET to the oldest 500 records.
# An exactly full page is indistinguishable from a truncated response.
_GET_LIMIT = 500
_MAX_BYTES = 4_000_000


class _State(BaseModel):
    spec_id: str
    status: str
    iteration: int = Field(ge=0)


class _Campaign(_State):
    id: str
    updated_at: str


class _Config(_State):
    campaign_id: str
    parameters: list[dict]
    objectives: list[dict]
    constraints: list[dict]
    outcome_constraints: list[dict]
    backend_requested: str | None = None
    random_seed: int | None = None
    initial_design_size: int | None = None
    acquisition_beta: float | None = None
    acquisition_optimization: dict | None = None
    backend_options: dict | None = None
    acknowledge_degradations: list[str] | None = None
    backend_resolved: str | None
    acquisition_method: str | None
    batch_size: int
    max_iterations: int | None
    max_observations: int | None


class _Suggestion(BaseModel):
    campaign_id: str
    suggestion_id: str
    parameter_values: dict
    status: str
    provenance: dict


class _Result(BaseModel):
    campaign_id: str
    id: str
    suggestion_id: str | None
    parameter_values: dict
    objective_values: dict[str, float]
    measurement_uncertainty: dict[str, float] | None
    source: str


class _Inspection(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    campaign: _Campaign
    config: _Config
    suggestions: list[_Suggestion] = Field(max_length=_GET_LIMIT - 1)
    results: list[_Result] = Field(max_length=_GET_LIMIT - 1)


def _identifier(value: str) -> str:
    try:
        if isinstance(value, str) and str(UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise ValueError("Expected a canonical BO-MCP UUID")


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Ambiguous JSON")
    return fields


class BOReadRefused(ValueError):
    """An unsuccessful GET. A 404 can also mean the resource is private."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"BO-MCP read refused (HTTP {status_code})")


async def _get(
    client: httpx.AsyncClient,
    path: str,
    *,
    params: dict | None = None,
    max_bytes: int = _MAX_BYTES,
) -> object:
    async with client.stream(
        "GET",
        path,
        params=params,
        headers={"Accept-Encoding": "identity"},
        follow_redirects=False,
        auth=None,
    ) as response:
        if response.status_code != 200:
            raise BOReadRefused(response.status_code)
        return await _response_json(response, max_bytes)


async def _response_json(response: httpx.Response, max_bytes: int) -> object:
    if response.headers.get("content-encoding", "identity") != "identity":
        raise ValueError("Expected an uncompressed BO-MCP response")
    data = bytearray()
    async for part in response.aiter_bytes():
        if len(data) + len(part) > max_bytes:
            raise ValueError("BO-MCP response exceeds byte limit")
        data.extend(part)
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields)
        preflight_json(value, "BO-MCP response", max_bytes=max_bytes, fail=ValueError)
        return value
    except (ValueError, RecursionError):
        raise ValueError("Invalid or ambiguous BO-MCP JSON") from None


def _validate(view: _Inspection, campaign_id: str) -> None:
    campaign, config = view.campaign, view.config
    if campaign.id != campaign_id or config.campaign_id != campaign_id:
        raise ValueError("Unexpected BO-MCP campaign")
    _identifier(campaign.spec_id)
    if (campaign.spec_id, campaign.status, campaign.iteration) != (
        config.spec_id,
        config.status,
        config.iteration,
    ):
        raise ValueError("Inconsistent BO-MCP configuration")
    if any(r.campaign_id != campaign_id for r in [*view.suggestions, *view.results]):
        raise ValueError("BO-MCP row belongs to another campaign")
    suggestions = {_identifier(s.suggestion_id) for s in view.suggestions}
    results = {_identifier(r.id) for r in view.results}
    if len(suggestions) != len(view.suggestions) or len(results) != len(view.results):
        raise ValueError("Duplicate BO-MCP row ID")
    # Repeated settings are valid, but each linked suggestion can be consumed once.
    for result in view.results:
        if result.suggestion_id is not None:
            if result.suggestion_id not in suggestions:
                raise ValueError("Unresolved or repeated BO-MCP suggestion")
            suggestions.remove(result.suggestion_id)
        for name, sd in (result.measurement_uncertainty or {}).items():
            if name not in result.objective_values or sd < 0:
                raise ValueError("Invalid BO-MCP measurement uncertainty")


def _check_client(client: httpx.AsyncClient) -> None:
    base = client.base_url
    try:
        local = ipaddress.ip_address(base.host).is_loopback
    except ValueError:
        local = base.host == "localhost"
    if (
        not base.host
        or base.userinfo
        or base.raw_path != b"/api/v1/"
        or base.fragment
        or client.params
        or not (base.scheme == "https" or (local and base.scheme == "http"))
    ):
        raise ValueError("Use an HTTPS or loopback BO-MCP /api/v1/ base URL")
    keys = client.headers.get_list("X-API-Key")
    if len(keys) != 1 or not keys[0].strip():
        raise ValueError("Configure one X-API-Key on the BO-MCP client")


def _decision_id(value: str) -> str:
    # A decision ID is a single opaque path segment, unlike a campaign UUID.
    if value in (".", "..") or not re.fullmatch(r"[A-Za-z0-9._~-]+", value):
        raise ValueError("Expected a URL-safe decision ID")
    return value


Cursor = Annotated[str, Field(min_length=1, max_length=4096, pattern=r"\S")]
_CURSOR = TypeAdapter(Cursor)


class _Preview(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    receipt: DecisionReceipt
    choice: Id
    reason: str = Field(min_length=1, max_length=2000, pattern=r"\S")


class _DecisionIndex(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    version: Literal["measurement-decision-index/1"]
    campaign_id: str
    items: list[_Preview] = Field(max_length=20)
    next_cursor: Cursor | None


async def list_bo_decisions(
    client: httpx.AsyncClient, campaign_id: str, cursor: str | None = None
) -> dict:
    """Fetch one member-authorized page. Choice and reason are previews only."""
    _check_client(client)
    path = f"campaigns/{_identifier(campaign_id)}/measurement-decisions"
    if cursor is not None:
        _CURSOR.validate_python(cursor, strict=True)
    try:
        raw = await _get(
            client, path, params=None if cursor is None else {"cursor": cursor}, max_bytes=512_000
        )
    except (httpx.HTTPError, httpx.InvalidURL):
        raise ValueError("BO-MCP transport failed") from None
    page = _DecisionIndex.model_validate(raw)
    if page.campaign_id != campaign_id or (
        page.next_cursor is not None and (not page.items or page.next_cursor == cursor)
    ):
        raise DecisionMismatch("Unexpected campaign or repeated cursor")
    seen = set()
    for item in page.items:
        scope = item.receipt.scope
        key = (_decision_id(scope.decision_id), scope.decision_revision)
        if scope.campaign_id != campaign_id or key in seen:
            raise DecisionMismatch("Foreign or duplicate decision revision")
        seen.add(key)
    return page.model_dump()


async def _read_bo_decision(client: httpx.AsyncClient, scope: dict) -> dict:
    campaign = _identifier(scope["campaign_id"])
    decision = _decision_id(scope["decision_id"])
    path = (
        f"campaigns/{campaign}/measurement-decisions/{decision}"
        f"/revisions/{scope['decision_revision']}"
    )
    query = ("planner", "campaign_revision", "intent_revision", "action_id")
    try:
        raw = await _get(
            client, path, params={k: scope[k] for k in query}, max_bytes=MAX_DECISION_BYTES
        )
    except (httpx.HTTPError, httpx.InvalidURL):
        raise ValueError("BO-MCP transport failed") from None
    if not isinstance(raw, dict) or raw.get("version") != "measurement-decision/2":
        raise ValueError("Unsupported BO-MCP decision history")
    return raw


async def collect_bo_decision_evidence(
    client: httpx.AsyncClient, measurements: Any, receipt: dict
) -> dict:
    """Resolve one retained receipt through a member GET and an independent MCP session.

    Configure the API root and key on a trusted client. A planner without
    decision history cannot supply this record through campaign or review reads.
    """
    _check_client(client)
    expected = DecisionReceipt.model_validate(receipt)

    async def read_decision(scope: dict) -> dict:
        return await _read_bo_decision(client, scope)

    return await collect_decision_evidence(
        read_decision,
        measurements,
        scope=expected.scope,
        decision_sha256=expected.decision_sha256,
    )


async def inspect_bo_campaign(client: httpx.AsyncClient, campaign_id: str) -> dict:
    """Read one small current campaign. The trusted REST server checks ownership.

    Two matching reads detect visible changes but cannot establish an atomic or
    historical snapshot. No result is a measurement-service evidence binding.
    """
    _check_client(client)
    base = client.base_url
    campaign = f"campaigns/{_identifier(campaign_id)}"
    routes = {
        "campaign": campaign,
        "config": f"{campaign}/config",
        "suggestions": f"suggestions/{campaign_id}",
        "results": f"results/{campaign_id}",
    }
    try:
        rows = {name: await _get(client, path) for name, path in routes.items()}
        view = _Inspection.model_validate(rows, strict=True)
        _validate(view, campaign_id)
        for name, path in routes.items():
            if canonical(rows[name]) != canonical(await _get(client, path)):
                raise ValueError("BO-MCP campaign changed during inspection")
    except (httpx.HTTPError, httpx.InvalidURL):
        raise ValueError("BO-MCP transport failed") from None
    except (RecursionError, ValidationError):
        raise ValueError("Invalid or potentially truncated BO-MCP response") from None
    return {
        "version": "bo-campaign-inspection/v1",
        "historical_decision_supported": False,
        "endpoint": str(base),
        **view.model_dump(exclude_unset=True),
    }


class _ReceiptFields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    operation: Literal["link_review"]
    campaign_id: str
    spec_sha256: Digest
    campaign_version: int = Field(ge=1, le=2**53 - 1)
    receipt_id: str = Field(min_length=1, max_length=256, pattern=r"\S")
    review_id: Digest
    review_sha256: Digest


class _ReviewReceipt(_ReceiptFields):
    version: Literal["reviewed-design-receipt/1"]
    intent_version: int = Field(ge=2, le=2**31 - 1)


class _LinkedReview(_ReceiptFields):
    version: Literal["reviewed-design-receipt/2"]
    intent_version: int = Field(ge=1, le=2**31 - 1)


class _CommittedReview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    status: Literal["committed"]
    campaign_id: str
    proposal_id: str
    review_sha256: Digest
    review_receipt: _LinkedReview


class _Version(BaseModel):
    intent_version: int = Field(ge=1)
    stored: bool
    receipt_id: str | None
    review_receipt: _ReviewReceipt | None = None


class _SpecIdentity(BaseModel):
    sha256: Digest


class _History(BaseModel):
    campaign_id: str
    spec: _SpecIdentity
    versions: list[_Version]


async def inspect_bo_review(client: httpx.AsyncClient, receipt: dict) -> dict:
    """Recover an approved link by receipt ID or read a legacy intent receipt.

    Configure the trusted endpoint and principal independently. Supply the receipt
    retained at approval, never one selected from the response. A review link
    proves neither an accepted action nor an evidence consumption.
    """
    _check_client(client)
    try:
        if isinstance(receipt, dict) and receipt.get("version") == "reviewed-design-receipt/2":
            link = _LinkedReview.model_validate(receipt)
            return await _read_link(client, link)
        expected = _ReviewReceipt.model_validate(receipt)
        campaign_id = _identifier(expected.campaign_id)
        raw = await _get(client, f"campaigns/{campaign_id}/intent")
        history = _History.model_validate(raw, strict=True)
    except (httpx.HTTPError, httpx.InvalidURL):
        raise ValueError("BO-MCP transport failed") from None
    except (RecursionError, ValidationError):
        raise ValueError("Invalid review receipt or unsupported planner history") from None
    matches = [row for row in history.versions if row.intent_version == expected.intent_version]
    if (
        history.campaign_id != campaign_id
        or history.spec.sha256 != expected.spec_sha256
        or len(matches) != 1
        or not matches[0].stored
        or matches[0].receipt_id != expected.receipt_id
        or matches[0].review_receipt != expected
        or sum(row.receipt_id == expected.receipt_id for row in history.versions) != 1
    ):
        raise ValueError("Planner history differs from the retained review receipt")
    return matches[0].review_receipt.model_dump()


async def _read_link(client: httpx.AsyncClient, link: _LinkedReview) -> dict:
    cid, pid = _identifier(link.campaign_id), _identifier(link.receipt_id)
    raw = await _get(client, f"campaigns/{cid}/reviews/{pid}")
    try:
        row = _CommittedReview.model_validate(raw)
    except ValidationError:
        row = None
    if (
        row is None
        or row.campaign_id != cid
        or row.proposal_id != pid
        or row.review_sha256 != link.review_sha256
        or row.review_receipt != link
    ):
        raise ValueError("Planner review is not committed or differs from the supplied receipt")
    return row.review_receipt.model_dump()


class HostedReviewReader:
    """Verify a saved v2 link at an operator-configured HTTPS mount.

    The operator sets the API root and optional CA bundle independently of
    any record. Pass the current visitor's key on each call. No client,
    cookies, credentials or access decisions are shared between requests.
    """

    def __init__(self, api_root: str, *, ca_file: str | None = None) -> None:
        # Validate the supplied text before URL parsing can fold dot segments,
        # remove control characters or reinterpret a prefix as an authority.
        if not isinstance(api_root, str) or not re.fullmatch(
            r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?/(?:[A-Za-z0-9_-][A-Za-z0-9_.~-]*/)+api/v1/",
            api_root,
        ):
            raise ValueError("Expected a trusted mounted HTTPS root ending in /api/v1/")
        try:
            self._root = httpx.URL(api_root)
            if self._root.port is not None and not 1 <= self._root.port <= 65535:
                raise ValueError
        except (httpx.InvalidURL, ValueError):
            raise ValueError("Invalid hosted HTTPS root") from None
        self._tls = ssl.create_default_context(cafile=ca_file)

    async def verify(self, receipt: dict, review_bytes: bytes, *, visitor_key: str) -> dict:
        """Match exact original bytes and a committed receipt with one authenticated GET."""
        if not isinstance(visitor_key, str) or not re.fullmatch(r"[!-~]+", visitor_key):
            raise ValueError("A single visitor key is required")
        try:
            link = _LinkedReview.model_validate(receipt)
            if (
                not isinstance(review_bytes, bytes)
                or hashlib.sha256(review_bytes).hexdigest() != link.review_sha256
            ):
                raise ValueError("The saved review differs from its receipt")
            async with httpx.AsyncClient(
                base_url=self._root,
                verify=self._tls,
                trust_env=False,
                timeout=10,
                headers={"Authorization": "Key " + visitor_key, "Cache-Control": "no-store"},
            ) as client:
                return await _read_link(client, link)
        except (httpx.HTTPError, httpx.InvalidURL):
            raise ValueError("BO-MCP transport failed") from None
        except (RecursionError, ValidationError):
            raise ValueError("Invalid saved receipt or planner response") from None
