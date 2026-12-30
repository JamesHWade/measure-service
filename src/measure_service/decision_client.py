"""Join a versioned planner read to independently authorized analytical evidence.

The planner adapter and the measurement session are chosen by the application.
Neither the routing nor the caller's permissions come from a returned record.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .bounded_json import preflight_json
from .snapshot_client import Digest, ObservationReference, collect_observation_snapshot
from .storage import sha256

MAX_DECISION_BYTES = 64_000
Id = Annotated[str, Field(min_length=1, max_length=256, pattern=r"\S")]
Revision = Annotated[int, Field(ge=1, le=2**63 - 1)]


class _Record(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, allow_inf_nan=False, hide_input_in_errors=True
    )


class DecisionScope(_Record):
    """Selection retained by the caller at decision time, independent of the reply."""

    planner: Id
    campaign_id: Id
    campaign_revision: Revision
    intent_revision: Revision
    action_id: Id
    decision_id: Id
    decision_revision: Revision


class DecisionReceipt(_Record):
    """Retain this separately from the planner response before inspecting history."""

    scope: DecisionScope
    decision_sha256: Digest


class DecisionMismatch(ValueError):
    """The returned decision differs from the independently retained receipt."""


class DecisionInput(_Record):
    """Record both sets of conditions alongside each observation in planner order."""

    observation_id: Id
    experiment_id: Id
    experiment_input_sha256: Digest
    attempt_input_sha256: Digest


class MeasurementDecision(_Record):
    """Read-only v2 profile for one published decision with one evidence origin."""

    version: Literal["measurement-decision/2"]
    scope: DecisionScope
    policy: Id
    origin: Literal[
        "simulator_latent", "processed_signal", "instrument_reported", "manual", "archived_replay"
    ]
    evidence: ObservationReference
    inputs: list[DecisionInput] = Field(min_length=1, max_length=50)
    alternatives: list[Id] = Field(min_length=1, max_length=100)
    choice: Id
    reason: Annotated[str, Field(min_length=1, max_length=2000, pattern=r"\S")]
    remaining_min: Annotated[int | float, Field(ge=0)] | None

    @model_validator(mode="after")
    def check_selection(self) -> MeasurementDecision:
        if self.choice not in self.alternatives or len(set(self.alternatives)) != len(
            self.alternatives
        ):
            raise ValueError("Expected distinct alternatives including the recorded choice")
        ids = [m.observation_id for m in self.evidence.members]
        if sorted(item.observation_id for item in self.inputs) != ids:
            raise ValueError("Use each canonical snapshot member exactly once in inputs")
        return self


async def collect_decision_evidence(
    read_decision: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
    measurements: Any,
    *,
    scope: DecisionScope,
    decision_sha256: str,
) -> dict[str, Any]:
    """Read one decision, then verify the exact records it references over MCP.

    Supply an authorized planner read function, a separately initialized
    measurement ClientSession and a digest retained independently of the read.
    The digest uses the service's canonical JSON encoding of the entire record.
    The planner's input order and the snapshot's canonical order can differ.
    """
    if not callable(read_decision):
        raise ValueError("This planner does not provide historical decisions")
    if not isinstance(scope, DecisionScope):
        raise ValueError("A validated decision scope is required")
    if (
        not isinstance(decision_sha256, str)
        or len(decision_sha256) != 64
        or any(c not in "0123456789abcdef" for c in decision_sha256)
    ):
        raise ValueError("Expected a retained decision digest")
    raw = await read_decision(scope.model_dump())
    preflight_json(raw, "planner decision", max_bytes=MAX_DECISION_BYTES, fail=ValueError)
    decision = MeasurementDecision.model_validate(raw)
    if decision.scope != scope or sha256(raw) != decision_sha256:
        raise DecisionMismatch(
            "Planner response differs from the retained scope or decision digest"
        )
    records = await collect_observation_snapshot(measurements, decision.evidence.model_dump())
    inputs = {item.observation_id: item for item in decision.inputs}
    for item, design, attempt in zip(
        records["observations"], records["experiments"], records["attempts"], strict=True
    ):
        if item["observation"]["evidence"]["observation_origin"] != decision.origin:
            raise ValueError("Decision and measurement origins differ")
        selected = inputs[item["observation_id"]]
        if (
            design["experiment_id"] != selected.experiment_id
            or design["input_sha256"] != selected.experiment_input_sha256
            or attempt["input_sha256"] != selected.attempt_input_sha256
        ):
            raise ValueError("Experiment or attempt differs from the retained decision inputs")
    return {"decision": decision.model_dump(), "decision_sha256": decision_sha256, **records}
