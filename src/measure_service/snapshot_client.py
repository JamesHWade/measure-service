"""Resolve an external decision's exact analytical evidence via a read-only MCP client."""

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .bounded_json import preflight_json
from .evidence_client import _call
from .storage import canonical, sha256

_Id = Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]
Digest = Annotated[str, Field(min_length=64, max_length=64, pattern="^[a-f0-9]+$")]


class _Member(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)

    observation_id: _Id
    attempt_id: _Id
    attempt_revision: int = Field(ge=1, le=2**63 - 1)
    input_sha256: Digest
    evidence_sha256: Digest
    assessment_sha256: Digest


class ObservationReference(BaseModel):
    """An exact canonical observation snapshot reference retained by a decision."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)

    snapshot_id: _Id
    snapshot_sha256: Digest
    contract_id: _Id
    members: list[_Member] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def check_members(self) -> "ObservationReference":
        ids = [m.observation_id for m in self.members]
        if ids != sorted(set(ids)) or len({m.attempt_id for m in self.members}) != len(ids):
            raise ValueError("Expected canonical snapshot order and one observation per attempt")
        return self


def _match(label, record, **expected):
    # Compare typed JSON so a boolean cannot stand in for a revision or a zero.
    if canonical({k: record[k] for k in expected}) != canonical(expected):
        raise ValueError(f"Observation snapshot {label} mismatch")


async def _read(client, kind, **arguments):
    record = await _call(client, f"measurement_get_{kind}", arguments)
    preflight_json(record, kind, max_bytes=65_536, fail=ValueError)
    _match(kind, record, schema_version="1.0", **arguments)
    return record


async def _member_records(client, member, contract):
    record = await _read(client, "observation", observation_id=member.observation_id)
    contract_id = contract["contract_id"]
    _match("member", record, contract_id=contract_id, **member.model_dump())
    data = record["observation"]
    evidence = data["evidence"]
    request = {
        "operation": "evaluate_observation",
        "contract_id": contract_id,
        "attempt_id": member.attempt_id,
        "expected_attempt_revision": member.attempt_revision,
        "spec": data["input_spec"],
    }
    _match(
        "observation digests",
        record,
        input_sha256=sha256(request),
        evidence_sha256=sha256(evidence),
        assessment_sha256=sha256(data["assessment"]),
    )
    link = {"contract_id": contract_id, "input_sha256": contract["input_sha256"]}
    metadata = ("profile", "resolution_definition", "utility_profile", "utility_input_definition")
    _match("contract link", data["contract"], **link, **{k: contract["spec"][k] for k in metadata})
    _match("origin", evidence, observation_origin=request["spec"]["observation_origin"])

    # Select the historical revision even if the attempt has since changed.
    attempt = await _read(
        client, "attempt", attempt_id=member.attempt_id, revision=member.attempt_revision
    )
    method_link = attempt["executable_method"]
    attempt_retained = dict(attempt["spec"], executable_method=method_link)
    for extra in ("specimen", "training_snapshot"):
        if extra in attempt and attempt[extra] is not None:
            attempt_retained[extra] = attempt[extra]
    attempt_digest = sha256(attempt_retained)
    _match("attempt", attempt, input_sha256=attempt_digest, experiment_id=record["experiment_id"])
    _match(
        "attempt link",
        data["attempt"],
        attempt_id=member.attempt_id,
        revision=member.attempt_revision,
        experiment_id=attempt["experiment_id"],
        input_sha256=attempt_digest,
        spec=attempt["spec"],
        executable_method_link=method_link,
    )
    _match(
        "evaluator",
        evidence,
        attempt_evaluator_kind=attempt["spec"]["evaluator_kind"],
        attempt_fidelity_coordinate=attempt["spec"].get("fidelity"),
        fidelity_role=request["spec"]["fidelity_role"],
    )
    method = await _read(client, "method", method_id=attempt["spec"]["executable_method_id"])
    _match(
        "method link",
        method_link,
        method_id=method["method_id"],
        schema_version="1.0",
        input_sha256=method["input_sha256"],
        canonical_program_sha256=method["canonical_program_sha256"],
    )
    declaration = {
        "title": method["title"],
        "declaration": method["evaluation"]["declaration"],
        "constraints": method["constraints"],
    }
    program = method["evaluation"]["canonical"]
    _match(
        "program digest",
        method,
        input_sha256=sha256(declaration),
        canonical_program_sha256=sha256(program),
    )
    _match(
        "method",
        data["executable_method"],
        method_id=method["method_id"],
        input_sha256=method["input_sha256"],
        canonical_program_sha256=method["canonical_program_sha256"],
        acquisition_duration_min=program["acquisition_duration_min"],
    )

    design = await _read(client, "experiment", experiment_id=attempt["experiment_id"])
    _match("design link", design, observation_contract=link)
    _match("design spec", design["spec"], observation_contract_id=contract_id)
    fields = ("observation_contract", "observation_producer", "executable_method")
    retained = design["spec"] | {k: design[k] for k in fields if design[k] is not None}
    _match("design digest", design, input_sha256=sha256(retained))
    _match("observation", data, schema_version="1.0", experiment_id=design["experiment_id"])
    return record, attempt, design


async def collect_observation_snapshot(client: Any, reference: dict) -> dict:
    """Verify a snapshot reference using a separately initialized measurement session.

    The service controls read access. The caller supplies the reference recorded
    at decision time. Output lists follow the service's canonical snapshot order,
    independent of any training order. Intended and actual conditions stay distinct
    in each experiment and attempt spec. No inference, execution or writes occur.
    """
    preflight_json(reference, "snapshot reference", max_bytes=64_000, fail=ValueError)
    ref = ObservationReference.model_validate(reference)
    try:
        snapshot = await _read(client, "observation_snapshot", snapshot_id=ref.snapshot_id)
        _match(
            "reference",
            snapshot,
            contract_id=ref.contract_id,
            sha256=ref.snapshot_sha256,
            members=[m.model_dump() for m in ref.members],
        )
        contract = await _read(client, "observation_contract", contract_id=ref.contract_id)
        digest = sha256({"title": contract["title"], "spec": contract["spec"]})
        _match("contract digest", contract, input_sha256=digest)
        payload = {
            "schema_version": snapshot["schema_version"],
            "contract_id": ref.contract_id,
            "contract_input_sha256": digest,
            "members": snapshot["members"],
        }
        _match("digest", snapshot, sha256=sha256(payload))
        observations, attempts, experiments = [], [], []
        for member in ref.members:
            observation, attempt, experiment = await _member_records(client, member, contract)
            observations.append(observation)
            attempts.append(attempt)
            experiments.append(experiment)
    except (KeyError, TypeError, IndexError) as error:
        raise ValueError("Incomplete or malformed observation snapshot response") from error
    return {
        "snapshot": snapshot,
        "contract": contract,
        "observations": observations,
        "attempts": attempts,
        "experiments": experiments,
    }
