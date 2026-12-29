"""Versioned, owner-scoped experiment records; no optimization or instrument actuation."""

from __future__ import annotations

import json
import math
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
    model_serializer,
    model_validator,
)

from .method_registry import method_link
from .storage import canonical, now, registry_connection, registry_mutation, sha256

SCHEMA_VERSION = "1.0"
MAX_RECORD_BYTES = 64_000
MAX_REGISTRY_PAGE = 50
OutcomeStatus = Literal[
    "observed", "not_detected", "below_limit", "censored", "missing", "failed", "infeasible"
]
AttemptStatus = Literal["planned", "running", "completed", "cancelled", "failed", "unknown"]


class RecordModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    @field_validator("*")
    @classmethod
    def reject_whitespace_only(cls, value: Any) -> Any:
        if isinstance(value, str) and value and not value.strip():
            raise ValueError("Text fields must not consist only of whitespace")
        return value


def finite_number(value: Any) -> bool:
    try:
        return (
            isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        )
    except OverflowError:
        return False


class Condition(RecordModel):
    name: str = Field(min_length=1, max_length=100)
    value: StrictInt | StrictFloat | StrictStr | StrictBool
    unit: str | None = Field(default=None, min_length=1, max_length=40)

    @model_validator(mode="after")
    def validate_value(self) -> Condition:
        if isinstance(self.value, str) and (not self.value.strip() or len(self.value) > 300):
            raise ValueError("Condition text must contain 1 to 300 characters")
        if isinstance(self.value, (int, float)) and not isinstance(self.value, bool):
            if not finite_number(self.value) or self.unit is None:
                raise ValueError(
                    "Numeric conditions require a finite value and an explicit unit (1 for dimensionless)"
                )
        elif self.unit is not None:
            raise ValueError("Categorical and boolean conditions must not have a numeric unit")
        return self


class ExternalCampaignBinding(RecordModel):
    """Caller-declared external campaign, intent revision and action reference.

    A caller-supplied external binding carries no service authorization,
    planner state, or execution permission.
    """

    source_system: StrictStr = Field(min_length=1, max_length=200)
    campaign_id: StrictStr = Field(min_length=1, max_length=200)
    intent_revision: StrictInt = Field(ge=1)
    action_id: StrictStr = Field(min_length=1, max_length=200)
    review_id: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    decision_id: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    decision_revision: StrictInt | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_decision(self) -> ExternalCampaignBinding:
        if self.decision_revision is not None and self.decision_id is None:
            raise ValueError("decision_revision requires decision_id")
        return self


class ArtifactDigest(RecordModel):
    """Raw data or analysis artifact link and SHA-256 digest."""

    artifact_kind: Literal["raw_data", "acquisition", "analysis_artifact", "method_file", "other"]
    label: StrictStr = Field(min_length=1, max_length=200)
    sha256: StrictStr = Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")
    acquisition_id: StrictStr | None = Field(default=None, min_length=1, max_length=100)
    media_type: StrictStr | None = Field(default=None, min_length=1, max_length=100)
    reference: StrictStr | None = Field(default=None, min_length=1, max_length=200)


class ExecutedCondition(RecordModel):
    """Explicitly confirmed, deviated or unavailable executed setting for an attempt."""

    name: StrictStr = Field(min_length=1, max_length=100)
    status: Literal["confirmed", "deviated", "unavailable"]
    value: StrictInt | StrictFloat | StrictStr | StrictBool | None = None
    unit: StrictStr | None = Field(default=None, min_length=1, max_length=40)
    reason: StrictStr = Field(default="", max_length=2000)
    evidence_source: Literal[
        "instrument_readback", "operator_verified", "simulator", "replay", "unknown"
    ] = "operator_verified"

    @model_validator(mode="after")
    def validate_executed(self) -> ExecutedCondition:
        if self.status == "unavailable":
            if self.value is not None or self.unit is not None:
                raise ValueError(
                    "Unavailable executed settings must omit value and unit; never backfill from intended values"
                )
            if not self.reason.strip():
                raise ValueError("Unavailable executed settings require an explicit reason")
            return self
        if self.value is None:
            raise ValueError("Confirmed and deviated executed settings require an explicit value")
        if isinstance(self.value, str):
            if not self.value.strip() or len(self.value) > 300:
                raise ValueError("Condition text must contain 1 to 300 characters")
            if self.unit is not None:
                raise ValueError("Categorical and boolean conditions must not have a numeric unit")
        elif isinstance(self.value, bool):
            if self.unit is not None:
                raise ValueError("Categorical and boolean conditions must not have a numeric unit")
        else:
            if not finite_number(self.value) or self.unit is None:
                raise ValueError(
                    "Numeric conditions require a finite value and an explicit unit (1 for dimensionless)"
                )
        if self.status == "deviated" and not self.reason.strip():
            raise ValueError("Deviated executed settings require an explanation")
        return self


class ValidationErrorRecord(RecordModel):
    """Caller-declared measured validation error for a simulator or model evaluator."""

    metric: StrictStr = Field(min_length=1, max_length=100)
    value: StrictInt | StrictFloat
    unit: StrictStr = Field(min_length=1, max_length=40)
    reference: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    assumptions: StrictStr = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def validate_error_value(self) -> ValidationErrorRecord:
        if not finite_number(self.value) or self.value < 0:
            raise ValueError("Validation error value must be a finite nonnegative number")
        return self


class ResourceCost(RecordModel):
    """Actual resource expenditure reported for an attempt."""

    resource: StrictStr = Field(min_length=1, max_length=100)
    value: StrictInt | StrictFloat
    unit: StrictStr = Field(min_length=1, max_length=40)
    basis: Literal["measured", "declared", "simulated"] = "declared"

    @model_validator(mode="after")
    def validate_cost(self) -> ResourceCost:
        if not finite_number(self.value) or self.value < 0:
            raise ValueError("Resource cost value must be a finite nonnegative number")
        return self


class UncertaintySpec(RecordModel):
    """Caller-declared measurement uncertainty with units, method and assumptions, or unavailable."""

    status: Literal["reported", "unavailable"]
    standard_uncertainty: StrictInt | StrictFloat | None = None
    unit: StrictStr | None = Field(default=None, min_length=1, max_length=40)
    method: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    assumptions: StrictStr | None = Field(default=None, min_length=1, max_length=1000)
    coverage_factor: StrictInt | StrictFloat | None = None
    reason: StrictStr = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def validate_uncertainty(self) -> UncertaintySpec:
        if self.status == "unavailable":
            if any(
                field is not None
                for field in (
                    self.standard_uncertainty,
                    self.unit,
                    self.method,
                    self.assumptions,
                    self.coverage_factor,
                )
            ):
                raise ValueError(
                    "Unavailable uncertainty must omit standard_uncertainty, unit, method, assumptions and coverage_factor"
                )
            if not self.reason.strip():
                raise ValueError("Unavailable uncertainty requires an explicit reason")
            return self
        if (
            self.standard_uncertainty is None
            or not finite_number(self.standard_uncertainty)
            or self.standard_uncertainty < 0
        ):
            raise ValueError(
                "Reported uncertainty requires a finite nonnegative standard_uncertainty"
            )
        if self.unit is None or self.method is None or self.assumptions is None:
            raise ValueError("Reported uncertainty requires explicit unit, method and assumptions")
        if self.coverage_factor is not None and (
            not finite_number(self.coverage_factor) or self.coverage_factor <= 0
        ):
            raise ValueError("Uncertainty coverage_factor must be a finite positive number")
        return self


def unique_conditions(values: list[Condition]) -> list[Condition]:
    names = [v.name for v in values]
    if len(set(names)) != len(names):
        raise ValueError("Condition names must be unique within a condition set")
    return values


class ExperimentSpec(RecordModel):
    title: str = Field(min_length=1, max_length=200)
    source: str = Field(
        min_length=1,
        max_length=200,
        description="Caller-declared origin, for example manual entry or an instrument system.",
    )
    external_reference: str | None = Field(default=None, min_length=1, max_length=200)
    proposal_reference: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description="Optional external proposal ID; not a service-validated optimizer campaign.",
    )
    executable_method_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Owned immutable executable method for the intended design; validation does not imply instrument execution.",
    )
    observation_contract_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Owned immutable analytical observation contract declared before attempts; not an optimizer campaign.",
    )
    observation_producer_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Optional owned immutable observation producer bound before attempts.",
    )
    external_binding: ExternalCampaignBinding | None = Field(
        default=None,
        description="Optional caller-declared external campaign, intent revision and action; carries no authority.",
    )
    intended_conditions: list[Condition] = Field(default_factory=list, max_length=64)
    description: str = Field(default="", max_length=2000)

    _unique = field_validator("intended_conditions")(unique_conditions)

    @model_serializer(mode="wrap")
    def omit_default_extensions(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Keep stored form, digests and retry identity of designs written before extensions."""
        data = handler(self)
        if data.get("external_binding") is None:
            data.pop("external_binding", None)
        return data


class MeasurementLink(RecordModel):
    dataset_id: str = Field(min_length=1, max_length=100)
    trace_id: str = Field(min_length=1, max_length=100)


class AttemptSpec(RecordModel):
    status: AttemptStatus
    evaluator_kind: Literal["manual", "instrument", "simulator", "replay"] = "manual"
    evaluator_reference: str | None = Field(default=None, min_length=1, max_length=200)
    evaluator_revision: str | None = Field(default=None, min_length=1, max_length=200)
    training_snapshot_reference: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description="Optional caller-declared model training snapshot reference; not validated as a registry snapshot.",
    )
    training_snapshot_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Optional owned immutable observation or evidence snapshot ID verified and snapshotted onto this attempt.",
    )
    fidelity: StrictFloat | None = Field(
        default=None,
        ge=0,
        le=1,
        description="Caller-declared fidelity coordinate, not measured accuracy or uncertainty.",
    )
    validation_error: ValidationErrorRecord | None = Field(
        default=None,
        description="Optional caller-declared measured validation error for a simulator or model evaluator.",
    )
    actual_resource_costs: list[ResourceCost] = Field(
        default_factory=list,
        max_length=16,
        description="Optional actual resource expenditures with explicit units and basis.",
    )
    actual_conditions: list[Condition] = Field(default_factory=list, max_length=64)
    condition_records: list[ExecutedCondition] = Field(
        default_factory=list,
        max_length=64,
        description="Optional explicitly confirmed, deviated or unavailable executed settings checked against intended conditions.",
    )
    measurements: list[MeasurementLink] = Field(default_factory=list, max_length=32)
    raw_artifacts: list[ArtifactDigest] = Field(
        default_factory=list,
        max_length=32,
        description="Optional raw data or analysis artifact digests; acquisition_id links are verified against owned acquisitions.",
    )
    started_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None
    external_reference: str | None = Field(default=None, min_length=1, max_length=200)
    external_binding: ExternalCampaignBinding | None = Field(
        default=None,
        description="Optional caller-declared external campaign, intent revision and action; carries no authority.",
    )
    operator_reference: str | None = Field(default=None, min_length=1, max_length=200)
    batch_reference: str | None = Field(default=None, min_length=1, max_length=200)
    run_order: StrictInt | None = Field(default=None, ge=1)
    specimen_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Optional owned immutable specimen or aliquot ID bound to this physical attempt.",
    )
    acquisition_reference: str | None = Field(default=None, min_length=1, max_length=200)
    reading_index: StrictInt | None = Field(default=None, ge=1)
    instrument_reference: str | None = Field(default=None, min_length=1, max_length=200)
    executable_method_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Owned immutable executable method reported for this attempt; actual instrument settings remain separately reported.",
    )
    method_reference: str | None = Field(default=None, min_length=1, max_length=200)
    replicate_group: str | None = Field(default=None, min_length=1, max_length=100)
    replicate_kind: Literal["technical", "biological", "independent", "unspecified"] | None = None
    replicate_index: StrictInt | None = Field(default=None, ge=1)
    explanation: str = Field(default="", max_length=2000)

    _unique = field_validator("actual_conditions")(unique_conditions)

    @field_validator("started_at", "ended_at")
    @classmethod
    def utc_times(cls, value: datetime | None) -> datetime | None:
        return None if value is None else value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def validate_attempt(self) -> AttemptSpec:
        keys = [(v.dataset_id, v.trace_id) for v in self.measurements]
        if len(set(keys)) != len(keys):
            raise ValueError("Measurement links must be unique")
        artifact_keys = [
            (v.artifact_kind, v.label, v.sha256, v.acquisition_id) for v in self.raw_artifacts
        ]
        if len(set(artifact_keys)) != len(artifact_keys):
            raise ValueError("Raw artifact entries must be unique")
        recorded_names = [v.name for v in self.condition_records]
        if len(set(recorded_names)) != len(recorded_names):
            raise ValueError("Executed condition names must be unique")
        actual_names = {v.name for v in self.actual_conditions}
        if actual_names & set(recorded_names):
            raise ValueError(
                "Condition names must not appear in both actual_conditions and condition_records"
            )
        cost_names = [v.resource for v in self.actual_resource_costs]
        if len(set(cost_names)) != len(cost_names):
            raise ValueError("Actual resource cost names must be unique")
        if self.started_at and self.ended_at and self.ended_at < self.started_at:
            raise ValueError("ended_at must not precede started_at")
        if self.status == "planned" and (self.started_at or self.ended_at):
            raise ValueError("A planned attempt cannot have actual start/end timestamps")
        if self.status == "running" and self.ended_at:
            raise ValueError("A running attempt cannot have an end timestamp")
        if self.status in ("failed", "cancelled", "unknown") and not self.explanation.strip():
            raise ValueError("Failed, cancelled and unknown attempts require an explanation")
        if (
            self.replicate_kind is not None or self.replicate_index is not None
        ) and self.replicate_group is None:
            raise ValueError("Replicate kind/index require an explicit replicate group")
        return self

    @model_serializer(mode="wrap")
    def omit_default_extensions(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Keep stored form, digests and retry identity of attempts written before extensions."""
        data = handler(self)
        for field in (
            "external_binding",
            "specimen_id",
            "acquisition_reference",
            "reading_index",
            "batch_reference",
            "run_order",
            "operator_reference",
            "training_snapshot_id",
            "validation_error",
        ):
            if data.get(field) is None:
                data.pop(field, None)
        for field in ("raw_artifacts", "condition_records", "actual_resource_costs"):
            if data.get(field) == []:
                data.pop(field, None)
        return data


class ResultSpec(RecordModel):
    metric: str = Field(min_length=1, max_length=100)
    analyte_reference: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description="Caller-declared analyte label, not a verified chemical identity.",
    )
    status: OutcomeStatus
    unit: str = Field(
        min_length=1,
        max_length=40,
        description="Caller-declared unit; use 1 for dimensionless. This registry does not verify or convert units.",
    )
    value: StrictInt | StrictFloat | None = None
    lower_bound: StrictInt | StrictFloat | None = None
    upper_bound: StrictInt | StrictFloat | None = None
    analysis_id: str | None = Field(default=None, min_length=1, max_length=100)
    summary_field: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="For an observed analysis result, a numeric key directly in the stored analysis summary; value is copied by the server.",
    )
    supersedes_result_id: str | None = Field(default=None, min_length=1, max_length=100)
    uncertainty: UncertaintySpec | None = Field(
        default=None,
        description="Optional caller-declared uncertainty with units, method and assumptions, or explicit unavailability.",
    )
    processing_reference: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description="Optional caller-declared processing method or software revision.",
    )
    qualified_model_reference: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description="Optional caller-declared observation model reference; carries no service qualification.",
    )
    explanation: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def validate_result(self) -> ResultSpec:
        if any(
            v is not None and not finite_number(v)
            for v in (self.value, self.lower_bound, self.upper_bound)
        ):
            raise ValueError(
                "Result values/bounds must be finite numeric values within floating-point range"
            )
        if self.status == "observed":
            if self.analysis_id is not None:
                if self.value is not None or self.summary_field is None:
                    raise ValueError(
                        "An analysis-derived observation requires summary_field and omits value"
                    )
            elif self.value is None or self.summary_field is not None:
                raise ValueError(
                    "A caller-reported observation requires value and no summary_field"
                )
            if self.lower_bound is not None or self.upper_bound is not None:
                raise ValueError("Observed values do not use censoring bounds")
        else:
            if (
                self.value is not None
                or self.summary_field is not None
                or not self.explanation.strip()
            ):
                raise ValueError(
                    "Non-observed outcomes omit value/summary_field and require an explanation"
                )
            if self.status == "below_limit":
                if self.upper_bound is None or self.lower_bound is not None:
                    raise ValueError("below_limit requires an upper bound only")
            elif self.status == "censored":
                if self.lower_bound is None and self.upper_bound is None:
                    raise ValueError("A censored outcome requires at least one bound")
            elif self.lower_bound is not None or self.upper_bound is not None:
                raise ValueError("Bounds apply only to censored or below_limit outcomes")
        if (
            self.lower_bound is not None
            and self.upper_bound is not None
            and self.lower_bound >= self.upper_bound
        ):
            raise ValueError("Censoring bounds must be increasing")
        if self.supersedes_result_id and not self.explanation.strip():
            raise ValueError("Superseding a result requires an explanation")
        return self

    @model_serializer(mode="wrap")
    def omit_default_extensions(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Keep stored form, digests and retry identity of results written before extensions."""
        data = handler(self)
        for field in ("uncertainty", "processing_reference", "qualified_model_reference"):
            if data.get(field) is None:
                data.pop(field, None)
        return data


def bounded(value: Any) -> Any:
    if len(canonical(value).encode("utf-8")) > MAX_RECORD_BYTES:
        raise ValueError("Registry record or result batch exceeds the byte limit")
    return value


def _owned(con: sqlite3.Connection, table: str, owner: str, record_id: str) -> sqlite3.Row:
    if table not in ("experiments", "experiment_attempts", "experiment_results"):
        raise ValueError("Invalid registry record type")
    row = con.execute(
        f"SELECT * FROM {table} WHERE id=? AND owner=?", (record_id, owner)
    ).fetchone()
    if row is None:
        raise ValueError("Registry record was not found or is not accessible")
    return row


def _experiment(row: sqlite3.Row) -> dict[str, Any]:
    payload = json.loads(row["payload"])
    method = payload.pop("executable_method", None)
    contract = payload.pop("observation_contract", None)
    producer = payload.pop("observation_producer", None)
    return {
        "schema_version": SCHEMA_VERSION,
        "experiment_id": row["id"],
        "spec": payload,
        "executable_method": method,
        "observation_contract": contract,
        "observation_producer": producer,
        "input_sha256": row["digest"],
        "created_at": row["created_at"],
    }


_OMIT_WHEN_NONE_SPEC_FIELDS = (
    "executable_method_id",
    "observation_contract_id",
    "observation_producer_id",
    "external_binding",
    "specimen_id",
    "acquisition_reference",
    "reading_index",
    "batch_reference",
    "run_order",
    "operator_reference",
    "training_snapshot_id",
    "validation_error",
)
_OMIT_WHEN_EMPTY_SPEC_FIELDS = (
    "raw_artifacts",
    "condition_records",
    "actual_resource_costs",
)
_OMIT_WHEN_NONE_RESULT_FIELDS = (
    "uncertainty",
    "processing_reference",
    "qualified_model_reference",
)


def _requested_spec(spec: ExperimentSpec | AttemptSpec) -> dict:
    # Omit optional extension fields when absent to preserve historical retry hashes.
    payload = spec.model_dump(mode="json")
    for field in _OMIT_WHEN_NONE_SPEC_FIELDS:
        if payload.get(field) is None:
            payload.pop(field, None)
    for field in _OMIT_WHEN_EMPTY_SPEC_FIELDS:
        if payload.get(field) == []:
            payload.pop(field, None)
    return bounded(payload)


def _requested_result_spec(spec: ResultSpec) -> dict[str, Any]:
    """Serialize ResultSpec while omitting absent optional extension fields."""
    payload = spec.model_dump(mode="json")
    for field in _OMIT_WHEN_NONE_RESULT_FIELDS:
        if payload.get(field) is None:
            payload.pop(field, None)
    return payload


def _condition_matches_intended(executed: dict[str, Any], intended: dict[str, Any]) -> bool:
    exec_val, exp_val = executed.get("value"), intended.get("value")
    if isinstance(exec_val, bool) or isinstance(exp_val, bool):
        return (
            type(exec_val) is bool
            and type(exp_val) is bool
            and exec_val == exp_val
            and executed.get("unit") == intended.get("unit")
        )
    if isinstance(exec_val, str) or isinstance(exp_val, str):
        return (
            type(exec_val) is str
            and type(exp_val) is str
            and exec_val == exp_val
            and executed.get("unit") == intended.get("unit")
        )
    if isinstance(exec_val, (int, float)) and isinstance(exp_val, (int, float)):
        return float(exec_val) == float(exp_val) and executed.get("unit") == intended.get("unit")
    return False


def _insert_experiment_record(
    con: sqlite3.Connection, owner: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """Resolve immutable links and insert a design within the caller transaction."""
    retained = dict(payload)
    if payload.get("executable_method_id") is not None:
        retained["executable_method"] = method_link(con, owner, payload["executable_method_id"])
    if payload.get("observation_contract_id") is not None:
        from .observations import observation_contract_link

        retained["observation_contract"] = observation_contract_link(
            con, owner, payload["observation_contract_id"]
        )
    if payload.get("observation_producer_id") is not None:
        if payload.get("observation_contract_id") is None:
            raise ValueError("An observation producer requires a declared observation contract")
        from .gaussian_producer import gaussian_producer_link

        retained["observation_producer"] = gaussian_producer_link(
            con,
            owner,
            payload["observation_producer_id"],
            payload["observation_contract_id"],
        )
    bounded(retained)
    record_id = str(uuid.uuid4())
    con.execute(
        "INSERT INTO experiments VALUES (?, ?, ?, ?, ?)",
        (record_id, owner, canonical(retained), sha256(retained), now()),
    )
    return _experiment(_owned(con, "experiments", owner, record_id))


def create_experiment(owner: str, spec: ExperimentSpec, key: str) -> dict[str, Any]:
    payload = _requested_spec(spec)

    def write(con: sqlite3.Connection) -> dict:
        return _insert_experiment_record(con, owner, payload)

    return registry_mutation(owner, key, {"operation": "create_experiment", "spec": payload}, write)


def get_experiment(owner: str, experiment_id: str) -> dict[str, Any]:
    with registry_connection() as con:
        row = _owned(con, "experiments", owner, experiment_id)
        return _experiment(row)


def _page(offset: int, limit: int) -> None:
    if offset < 0 or not 1 <= limit <= MAX_REGISTRY_PAGE:
        raise ValueError("Invalid registry page; limit must be between 1 and 50")


def _paged(items: list[dict], count: int, offset: int, limit: int) -> dict[str, Any]:
    return {
        "items": items,
        "count": count,
        "offset": offset,
        "next_offset": offset + limit if offset + limit < count else None,
    }


def list_experiments(owner: str, offset: int = 0, limit: int = 20) -> dict[str, Any]:
    _page(offset, limit)
    with registry_connection() as con:
        count = con.execute("SELECT COUNT(*) FROM experiments WHERE owner=?", (owner,)).fetchone()[
            0
        ]
        rows = con.execute(
            "SELECT * FROM experiments WHERE owner=? ORDER BY created_at, id LIMIT ? OFFSET ?",
            (owner, limit, offset),
        ).fetchall()
        items = [
            {
                "experiment_id": r["id"],
                "title": json.loads(r["payload"])["title"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]
        return _paged(items, count, offset, limit)


def _measurement(con: sqlite3.Connection, owner: str, link: dict) -> dict:
    row = con.execute(
        "SELECT payload, digest FROM datasets WHERE id=? AND owner=?", (link["dataset_id"], owner)
    ).fetchone()
    if row is None:
        raise ValueError("Measurement dataset was not found or is not accessible")
    traces = json.loads(row["payload"])["traces"]
    trace = next((v for v in traces if v["trace_id"] == link["trace_id"]), None)
    if trace is None:
        raise ValueError("Measurement trace was not found in its dataset")
    return {
        **link,
        "input_sha256": row["digest"],
        "metadata": {k: v for k, v in trace.items() if k not in ("axis", "signal")},
    }


def _attempt(
    con: sqlite3.Connection, owner: str, attempt_id: str, revision: int | None = None
) -> dict[str, Any]:
    attempt = _owned(con, "experiment_attempts", owner, attempt_id)
    selected = attempt["latest_revision"] if revision is None else revision
    row = con.execute(
        "SELECT * FROM attempt_revisions WHERE attempt_id=? AND revision=?", (attempt_id, selected)
    ).fetchone()
    if row is None:
        raise ValueError("Attempt revision was not found")
    payload = json.loads(row["payload"])
    method = payload.pop("executable_method", None)
    specimen = payload.pop("specimen", None)
    training_snapshot = payload.pop("training_snapshot", None)
    record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "attempt_id": attempt_id,
        "experiment_id": attempt["experiment_id"],
        "revision": row["revision"],
        "latest_revision": attempt["latest_revision"],
        "spec": payload,
        "executable_method": method,
        "input_sha256": row["digest"],
        "reason": row["reason"],
        "created_at": row["created_at"],
    }
    if specimen is not None:
        record["specimen"] = specimen
    if training_snapshot is not None:
        record["training_snapshot"] = training_snapshot
    return record


def _verify_raw_artifacts(con: sqlite3.Connection, owner: str, artifacts: list[dict]) -> None:
    for artifact in artifacts:
        acquisition_id = artifact.get("acquisition_id")
        if acquisition_id is None:
            continue
        row = con.execute(
            "SELECT digest FROM acquisitions WHERE id=? AND owner=?",
            (acquisition_id, owner),
        ).fetchone()
        if row is None:
            raise ValueError("Raw artifact acquisition was not found or is not accessible")
        if row["digest"] != artifact["sha256"]:
            raise ValueError("Raw artifact digest does not match the stored acquisition digest")


def _verify_condition_records(experiment_payload: dict[str, Any], spec: dict[str, Any]) -> None:
    records = spec.get("condition_records")
    if not records:
        return
    intended_by_name = {
        item["name"]: item for item in experiment_payload.get("intended_conditions", [])
    }
    for record in records:
        status = record["status"]
        intended = intended_by_name.get(record["name"])
        if status == "confirmed":
            if intended is None:
                raise ValueError(
                    "Confirmed executed setting must reference a declared intended condition"
                )
            if not _condition_matches_intended(record, intended):
                raise ValueError(
                    "Confirmed setting does not match the intended condition; record it as deviated"
                )
        elif status == "deviated":
            if intended is None:
                raise ValueError(
                    "Deviated executed setting must reference a declared intended condition"
                )
            if _condition_matches_intended(record, intended):
                raise ValueError(
                    "Deviated setting matches the intended condition; record it as confirmed"
                )


def _verify_external_binding(experiment_payload: dict[str, Any], spec: dict[str, Any]) -> None:
    exp_binding = experiment_payload.get("external_binding")
    att_binding = spec.get("external_binding")
    if exp_binding is None or att_binding is None:
        return
    for key in ("source_system", "campaign_id", "intent_revision", "action_id"):
        if exp_binding.get(key) != att_binding.get(key):
            raise ValueError(
                f"Attempt external {key} conflicts with the experiment external binding"
            )
    for key in ("review_id", "decision_id", "decision_revision"):
        if (
            exp_binding.get(key) is not None
            and att_binding.get(key) is not None
            and exp_binding.get(key) != att_binding.get(key)
        ):
            raise ValueError(
                f"Attempt external {key} conflicts with the experiment external binding"
            )


def _attempt_payload(
    con: sqlite3.Connection, owner: str, spec: dict, experiment_payload: dict[str, Any]
) -> dict:
    _verify_external_binding(experiment_payload, spec)
    _verify_condition_records(experiment_payload, spec)
    if spec.get("raw_artifacts"):
        _verify_raw_artifacts(con, owner, spec["raw_artifacts"])
    payload = {
        **spec,
        "measurements": [_measurement(con, owner, link) for link in spec["measurements"]],
    }
    if spec.get("executable_method_id") is not None:
        payload["executable_method"] = method_link(con, owner, spec["executable_method_id"])
    if spec.get("specimen_id") is not None:
        from .evidence_lineage import specimen_link

        specimen = specimen_link(con, owner, spec["specimen_id"])
        if (
            spec.get("replicate_group") is not None
            and spec["replicate_group"] != specimen["preparation_id"]
        ):
            raise ValueError(
                "Attempt replicate_group does not match the linked specimen preparation_id"
            )
        payload["specimen"] = specimen
    if spec.get("training_snapshot_id") is not None:
        from .evidence_lineage import training_snapshot_link

        payload["training_snapshot"] = training_snapshot_link(
            con, owner, spec["training_snapshot_id"]
        )
    return bounded(payload)


def record_attempt(owner: str, experiment_id: str, spec: AttemptSpec, key: str) -> dict[str, Any]:
    requested = _requested_spec(spec)

    def write(con: sqlite3.Connection) -> dict:
        exp_row = _owned(con, "experiments", owner, experiment_id)
        payload = _attempt_payload(con, owner, requested, json.loads(exp_row["payload"]))
        attempt_id, created = str(uuid.uuid4()), now()
        con.execute(
            "INSERT INTO experiment_attempts VALUES (?, ?, ?, ?, ?)",
            (attempt_id, owner, experiment_id, 1, created),
        )
        con.execute(
            "INSERT INTO attempt_revisions VALUES (?, ?, ?, ?, ?, ?)",
            (attempt_id, 1, canonical(payload), sha256(payload), "Initial record", created),
        )
        return _attempt(con, owner, attempt_id)

    return registry_mutation(
        owner,
        key,
        {"operation": "record_attempt", "experiment_id": experiment_id, "spec": requested},
        write,
    )


def revise_attempt(
    owner: str, attempt_id: str, expected_revision: int, spec: AttemptSpec, reason: str, key: str
) -> dict[str, Any]:
    if type(expected_revision) is not int or expected_revision < 1:
        raise ValueError("Expected attempt revision must be a positive integer")
    if not reason.strip() or len(reason) > 2000:
        raise ValueError("A revision explanation of 1 to 2000 characters is required")
    requested = _requested_spec(spec)

    def write(con: sqlite3.Connection) -> dict:
        current = _owned(con, "experiment_attempts", owner, attempt_id)
        if current["latest_revision"] != expected_revision:
            raise ValueError(
                "Attempt revision conflict; retrieve the current revision before retrying"
            )
        exp_row = _owned(con, "experiments", owner, current["experiment_id"])
        payload = _attempt_payload(con, owner, requested, json.loads(exp_row["payload"]))
        revision = expected_revision + 1
        con.execute(
            "INSERT INTO attempt_revisions VALUES (?, ?, ?, ?, ?, ?)",
            (attempt_id, revision, canonical(payload), sha256(payload), reason, now()),
        )
        con.execute(
            "UPDATE experiment_attempts SET latest_revision=? WHERE id=? AND owner=?",
            (revision, attempt_id, owner),
        )
        return _attempt(con, owner, attempt_id)

    return registry_mutation(
        owner,
        key,
        {
            "operation": "revise_attempt",
            "attempt_id": attempt_id,
            "expected_revision": expected_revision,
            "spec": requested,
            "reason": reason,
        },
        write,
    )


def get_attempt(owner: str, attempt_id: str, revision: int | None = None) -> dict[str, Any]:
    with registry_connection() as con:
        return _attempt(con, owner, attempt_id, revision)


def list_attempts(
    owner: str, experiment_id: str, offset: int = 0, limit: int = 20
) -> dict[str, Any]:
    _page(offset, limit)
    with registry_connection() as con:
        _owned(con, "experiments", owner, experiment_id)
        count = con.execute(
            "SELECT COUNT(*) FROM experiment_attempts WHERE experiment_id=? AND owner=?",
            (experiment_id, owner),
        ).fetchone()[0]
        rows = con.execute(
            """SELECT a.id, a.latest_revision, a.created_at, r.payload FROM experiment_attempts a
            JOIN attempt_revisions r ON r.attempt_id=a.id AND r.revision=a.latest_revision
            WHERE a.experiment_id=? AND a.owner=? ORDER BY a.created_at, a.id LIMIT ? OFFSET ?""",
            (experiment_id, owner, limit, offset),
        ).fetchall()
        items = [
            {
                "attempt_id": r["id"],
                "revision": r["latest_revision"],
                "status": json.loads(r["payload"])["status"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]
        return _paged(items, count, offset, limit)


def _result(con: sqlite3.Connection, owner: str, result_id: str) -> dict[str, Any]:
    row = _owned(con, "experiment_results", owner, result_id)
    successor = con.execute(
        "SELECT id FROM experiment_results WHERE supersedes_id=? AND owner=?", (result_id, owner)
    ).fetchone()
    return {
        "schema_version": SCHEMA_VERSION,
        "result_id": result_id,
        "attempt_id": row["attempt_id"],
        "attempt_revision": row["attempt_revision"],
        "outcome": json.loads(row["payload"]),
        "superseded_by_result_id": None if successor is None else successor[0],
        "input_sha256": row["digest"],
        "created_at": row["created_at"],
    }


def _outcome(con: sqlite3.Connection, owner: str, attempt: dict, spec: ResultSpec) -> dict:
    payload = _requested_result_spec(spec)
    evaluator: dict[str, Any] = {
        k: attempt["spec"][k]
        for k in (
            "evaluator_kind",
            "evaluator_reference",
            "evaluator_revision",
            "training_snapshot_reference",
            "fidelity",
        )
    }
    if attempt.get("training_snapshot") is not None:
        evaluator["training_snapshot"] = attempt["training_snapshot"]
    if attempt["spec"].get("validation_error") is not None:
        evaluator["validation_error"] = attempt["spec"]["validation_error"]
    provenance: dict[str, Any] = {
        "value_origin": "caller_reported",
        "unit_origin": "caller_declared",
        "attempt_sha256": attempt["input_sha256"],
        "evaluator": evaluator,
    }
    if attempt.get("specimen") is not None:
        provenance["specimen"] = attempt["specimen"]
    if spec.analysis_id is not None:
        row = con.execute(
            "SELECT * FROM analyses WHERE id=? AND owner=?", (spec.analysis_id, owner)
        ).fetchone()
        if row is None:
            raise ValueError("Result analysis was not found or is not accessible")
        links = {(m["dataset_id"], m["trace_id"]) for m in attempt["spec"]["measurements"]}
        if (row["dataset_id"], row["trace_id"]) not in links:
            raise ValueError(
                "Result analysis must belong to a measurement linked to this attempt revision"
            )
        analysis_result = json.loads(row["result"])
        provenance.update(
            {
                "analysis_id": spec.analysis_id,
                "dataset_id": row["dataset_id"],
                "trace_id": row["trace_id"],
                "analysis_kind": row["kind"],
                "analysis_created_at": row["created_at"],
                "analysis_provenance": json.loads(row["provenance"]),
                "analysis_warnings": analysis_result.get("warnings", []),
            }
        )
        if spec.status == "observed":
            summary = analysis_result.get(
                "summary", {"peak_count": analysis_result.get("peak_count")}
            )
            value = summary.get(spec.summary_field) if isinstance(summary, dict) else None
            if not finite_number(value):
                raise ValueError(
                    "The selected analysis summary field is not a finite numeric value"
                )
            payload["value"] = value
            provenance["value_origin"] = "stored_analysis_summary"
            provenance["summary_field"] = spec.summary_field
    return bounded({**payload, "provenance": provenance})


def _insert_result_records(
    con: sqlite3.Connection,
    owner: str,
    attempt_id: str,
    expected_attempt_revision: int,
    specs: list[ResultSpec],
    *,
    trusted_provenance: dict[str, Any] | None = None,
    result_ids: list[str] | None = None,
    table_sources: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Insert a result batch inside an existing transaction.

    Public caller-reported results and trusted service-generated results share
    the same revision, current-result and supersession checks. Only service
    adapters call this function with ``trusted_provenance``, preallocated
    result IDs or service-built ``table_sources``. The public
    ``record_results`` API never accepts provenance. Table lineage does not
    change whether a value was caller-reported or copied from an analysis.
    """
    if type(expected_attempt_revision) is not int or expected_attempt_revision < 1:
        raise ValueError("Expected attempt revision must be a positive integer")
    attempt = _attempt(con, owner, attempt_id)
    if attempt["revision"] != expected_attempt_revision:
        raise ValueError(
            "Attempt revision conflict; retrieve the current revision before recording outcomes"
        )
    if result_ids is not None and len(result_ids) != len(specs):
        raise ValueError("The internal result ID batch must match its result specs")
    if table_sources is not None:
        if len(table_sources) != len(specs):
            raise ValueError("The internal table-source batch must match its result specs")
        if trusted_provenance is not None:
            raise ValueError("A table source cannot claim generated producer provenance")
    ids = result_ids or [str(uuid.uuid4()) for _ in specs]
    results = []
    for index, spec in enumerate(specs):
        current = con.execute(
            """SELECT r.id FROM experiment_results r WHERE r.owner=? AND r.attempt_id=?
            AND r.metric=? AND r.analyte_reference IS ?
            AND NOT EXISTS(SELECT 1 FROM experiment_results next WHERE next.supersedes_id=r.id)""",
            (owner, attempt_id, spec.metric, spec.analyte_reference),
        ).fetchone()
        if spec.supersedes_result_id is not None:
            previous = _owned(con, "experiment_results", owner, spec.supersedes_result_id)
            successor = con.execute(
                "SELECT id FROM experiment_results WHERE supersedes_id=?", (previous["id"],)
            ).fetchone()
            if previous["attempt_id"] != attempt_id or successor is not None:
                raise ValueError(
                    "Result supersession conflict; specify a current result from the same attempt"
                )
            if current is not None and current["id"] != previous["id"]:
                raise ValueError(
                    "Result supersession would collide with another current metric/analyte result"
                )
        elif current is not None:
            raise ValueError(
                "A current result already exists; explicitly supersede it to record a correction"
            )
        payload = _outcome(con, owner, attempt, spec)
        if trusted_provenance is not None:
            payload["provenance"] = {
                "value_origin": "stored_ideal_gaussian_producer",
                **trusted_provenance,
            }
            bounded(payload)
        if table_sources is not None:
            payload["provenance"]["table_source"] = table_sources[index]
            bounded(payload)
        result_id = ids[index]
        con.execute(
            "INSERT INTO experiment_results VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                result_id,
                owner,
                attempt_id,
                expected_attempt_revision,
                spec.metric,
                spec.analyte_reference,
                spec.supersedes_result_id,
                canonical(payload),
                sha256(payload),
                now(),
            ),
        )
        results.append(_result(con, owner, result_id))
    return results


def record_results(
    owner: str, attempt_id: str, expected_attempt_revision: int, specs: list[ResultSpec], key: str
) -> dict[str, Any]:
    if type(expected_attempt_revision) is not int or expected_attempt_revision < 1:
        raise ValueError("Expected attempt revision must be a positive integer")
    if not 1 <= len(specs) <= 50:
        raise ValueError("A result batch must contain between 1 and 50 outcomes")
    requested = bounded([_requested_result_spec(v) for v in specs])

    def write(con: sqlite3.Connection) -> dict:
        results = _insert_result_records(con, owner, attempt_id, expected_attempt_revision, specs)
        return bounded(
            {
                "schema_version": SCHEMA_VERSION,
                "attempt_id": attempt_id,
                "attempt_revision": expected_attempt_revision,
                "results": results,
            }
        )

    return registry_mutation(
        owner,
        key,
        {
            "operation": "record_results",
            "attempt_id": attempt_id,
            "expected_attempt_revision": expected_attempt_revision,
            "results": requested,
        },
        write,
    )


def get_result(owner: str, result_id: str) -> dict[str, Any]:
    with registry_connection() as con:
        return _result(con, owner, result_id)


def list_results(
    owner: str, attempt_id: str, include_superseded: bool = False, offset: int = 0, limit: int = 20
) -> dict[str, Any]:
    _page(offset, limit)
    predicate = (
        ""
        if include_superseded
        else " AND NOT EXISTS(SELECT 1 FROM experiment_results next WHERE next.supersedes_id=r.id)"
    )
    with registry_connection() as con:
        _owned(con, "experiment_attempts", owner, attempt_id)
        where = " FROM experiment_results r WHERE r.owner=? AND r.attempt_id=?" + predicate
        count = con.execute("SELECT COUNT(*)" + where, (owner, attempt_id)).fetchone()[0]
        rows = con.execute(
            "SELECT r.id" + where + " ORDER BY r.created_at, r.id LIMIT ? OFFSET ?",
            (owner, attempt_id, limit, offset),
        ).fetchall()
        items = []
        for row in rows:
            record = _result(con, owner, row["id"])
            outcome = record["outcome"]
            items.append(
                {
                    k: record[k]
                    for k in (
                        "result_id",
                        "attempt_revision",
                        "superseded_by_result_id",
                        "created_at",
                    )
                }
                | {
                    k: outcome[k]
                    for k in ("metric", "analyte_reference", "status", "value", "unit")
                }
            )
        return _paged(items, count, offset, limit)
