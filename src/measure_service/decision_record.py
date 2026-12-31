"""Prepare a verified reassessment or record the exact draft confirmed by a host."""

from __future__ import annotations

from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .bo_campaign_client import _decision_id, _get, _read_bo_decision, _response_json
from .bounded_json import preflight_json
from .decision_client import (
    MAX_DECISION_BYTES,
    DecisionMismatch,
    DecisionReceipt,
    Id,
    MeasurementDecision,
    Revision,
)
from .decision_history import (
    _check_receipt,
    _decode,
    _exchange,
    _read_local,
    _Request,
    _session,
)
from .snapshot_client import Digest
from .storage import canonical, sha256


class _Prepare(_Request):
    op: Literal["prepare"]
    receipt: DecisionReceipt
    choice: Id
    reason: Annotated[str, Field(min_length=1, max_length=2000, pattern=r"\S")]


class _Record(_Request):
    op: Literal["record"]
    decision_json: str
    decision_sha256: Digest


class _Intent(BaseModel):
    model_config = ConfigDict(strict=True)
    intent_version: Revision


class _Current(BaseModel):
    model_config = ConfigDict(strict=True)
    campaign_id: str
    campaign_revision: Revision
    intent: _Intent


async def _prepare(client, request, directory):
    history = await _read_local(client, request, directory)
    if "error" in history:
        return history
    if history["correction_status"] != "verified":
        return {"error": "unavailable"}
    report = history["report"]
    original = report["decision"]
    if request.choice not in original["alternatives"]:
        raise DecisionMismatch("Unexpected choice")

    current = _Current.model_validate(await _get(client, f"campaigns/{request.campaign_id}/intent"))
    previous = request.receipt.scope
    if (
        current.campaign_id != previous.campaign_id
        or current.campaign_revision < previous.campaign_revision
        or current.intent.intent_version < previous.intent_revision
    ):
        raise DecisionMismatch("Different campaign or older revisions")
    scope = dict(
        original["scope"],
        campaign_revision=current.campaign_revision,
        intent_revision=current.intent.intent_version,
        decision_revision=previous.decision_revision + 1,
    )
    # History verifies a single observation and unchanged experiment and attempt
    # digests. Only the observation ID in the ordered inputs changes.
    (member,) = report["correction"]["members"]
    (prior,) = original["inputs"]
    draft = dict(
        original,
        scope=scope,
        evidence=report["correction"],
        inputs=[dict(prior, observation_id=member["observation_id"])],
        choice=request.choice,
        reason=request.reason,
        remaining_min=None,
    )
    MeasurementDecision.model_validate(draft)
    preflight_json(draft, "decision", max_bytes=MAX_DECISION_BYTES, fail=DecisionMismatch)
    return {
        "version": "measurement-decision-draft/1",
        "decision_json": canonical(draft),
        "decision_sha256": sha256(draft),
    }


def _verified_receipt(request, retained):
    try:
        raw = _decode(request.decision_json.encode(), MAX_DECISION_BYTES)
        decision = MeasurementDecision.model_validate(raw)
        _decision_id(decision.scope.decision_id)
    except ValueError as error:
        raise DecisionMismatch("Invalid decision") from error
    if (
        canonical(raw) != request.decision_json
        or sha256(raw) != request.decision_sha256
        or decision.scope.decision_revision < 2
        or decision.remaining_min is not None
        or len(decision.inputs) != 1
    ):
        raise DecisionMismatch("Expected an unchanged reassessment")
    receipt = DecisionReceipt(scope=decision.scope, decision_sha256=request.decision_sha256)
    _check_receipt(receipt, request.campaign_id, retained)
    return receipt


def _outcome(status, receipt=None):
    return {
        "version": "measurement-decision-recorded/1",
        "status": status,
        "receipt": receipt.model_dump() if receipt else None,
    }


async def _reconcile(client, expected):
    """An interrupted write may have committed. Only the exact GET can settle it."""
    try:
        raw = await _read_bo_decision(client, expected.scope.model_dump())
        decision = MeasurementDecision.model_validate(raw)
    except (ValueError, httpx.HTTPError):
        return _outcome("unknown")
    if decision.scope != expected.scope:
        return _outcome("unknown")
    if sha256(raw) != expected.decision_sha256:
        return _outcome("conflict")
    return _outcome("already_recorded", expected)


async def _record(client, request, retained):
    expected = _verified_receipt(request, retained)
    path = f"campaigns/{request.campaign_id}/measurement-decisions"
    payload = request.model_dump(include={"decision_json", "decision_sha256"})
    try:
        async with client.stream(
            "POST",
            path,
            json=payload,
            headers={"Accept-Encoding": "identity"},
            follow_redirects=False,
            auth=None,
        ) as response:
            code = response.status_code
            if code == 409:
                return _outcome("conflict")
            if code == 422:
                return {"error": "mismatch"}
            if code in (200, 201):
                receipt = DecisionReceipt.model_validate(await _response_json(response, 16_384))
                if receipt != expected:
                    return {"error": "mismatch"}
                return _outcome("recorded" if code == 201 else "already_recorded", receipt)
            if code < 500 and code != 408:
                return {"error": "unavailable"}
    except (httpx.HTTPError, ValueError):
        # A missing or truncated success response is also ambiguous.
        pass
    return await _reconcile(client, expected)


async def _run(raw):
    request = (_Prepare if raw.get("op") == "prepare" else _Record).model_validate(raw)
    async with _session(request.campaign_id) as (client, directory, retained):
        if isinstance(request, _Prepare):
            _check_receipt(request.receipt, request.campaign_id, retained)
            return await _prepare(client, request, directory)
        return await _record(client, request, retained)


def main():
    # The bounded canonical decision is nested as a JSON string in the envelope.
    _exchange(_run, max_bytes=6 * MAX_DECISION_BYTES + 4096)


if __name__ == "__main__":
    main()
