# Specimens, executed-setting audits and immutable evidence snapshots

Register owned specimens and preparations, record explicitly confirmed, deviated
or unavailable executed settings, preserve result uncertainty and freeze ordered
evidence snapshots for downstream consumers. All operations run locally in
SQLite without R and without executing equipment.

Run the [evidence lineage example](../examples/evidence_lineage.py) over stdio
MCP from an installed checkout:

```sh
python examples/evidence_lineage.py
```

The example records specimens for independent preparations, a setting deviation,
a reprocessing correction, an identical retry, a repeated reading of one
specimen, an observed zero, a below-limit result and an unavailable executed
setting. It then restarts the server, verifies every snapshot digest and checks
that a numeric-only consumer accepts the measured table while declining the
below-limit and unknown-setting snapshots without altering stored records.

## Owned specimens, aliquots and preparations

Use `measurement_register_specimen`, `measurement_get_specimen` and
`measurement_list_specimens` to manage immutable specimen records scoped to the
authenticated owner.

Each specimen carries a `specimen_code`, a `preparation_id` naming the
independent physical preparation, an optional `aliquot_code`, an optional
`parent_specimen_id`, a `material_label` and a caller-declared `source`. When
`parent_specimen_id` is supplied, the parent must belong to the same owner and
have the same `preparation_id`. Aliquots and repeated readings share a
`preparation_id`; a new independent preparation gets a distinct `preparation_id`.

Attach a specimen to an attempt with `AttemptSpec.specimen_id`. The service
checks ownership and snapshots the specimen's identity and digest into the
attempt revision. If `replicate_group` is also supplied on that attempt, it must
match the specimen's `preparation_id`. Cross-owner specimen IDs and mismatched
preparation labels fail closed.

## Confirmed, deviated and unavailable executed settings

`AttemptSpec.condition_records` lets a caller classify each executed condition
explicitly against `ExperimentSpec.intended_conditions`:

| State | Requirement | Training use |
| --- | --- | --- |
| `confirmed` | Must match an intended condition's value, type and unit | Uses confirmed value |
| `deviated` | Must differ from an intended condition and include a reason | Uses actual deviated value |
| `unavailable` | Must omit `value` and `unit` and include a reason | Excluded; never filled from intended |

A condition name cannot appear in both `actual_conditions` and
`condition_records`. When an evidence snapshot audits an attempt, any intended
condition omitted from both lists is marked `unrecorded` and treated as
excluded from training with an explicit reason. `setting_audit.training_conditions`
contains actual executed values only when every intended setting is known; it is
`null` whenever any setting is `unavailable` or `unrecorded`.

Legacy attempts that only supply `actual_conditions` remain valid. Matching
reported values appear as `reported_match` (distinct from explicitly
`confirmed`) and differing values appear as `deviated`.

## Uncertainty, external bindings and simulator lineage

`ResultSpec.uncertainty` accepts either `status: "reported"` (requiring finite
nonnegative `standard_uncertainty`, `unit`, `method`, `assumptions` and an
optional positive `coverage_factor`) or `status: "unavailable"` (forbidding
numeric fields and requiring `reason`). Mapped CSV result tables also accept
optional `uncertainty_*`, `processing_reference` and `qualified_model_reference`
columns. When uncertainty is omitted on a result, evidence snapshots export an
explicit `unavailable` object.

`ExperimentSpec`, `AttemptSpec` and `EvidenceSnapshotSpec` accept an optional
`external_binding` naming `source_system`, `campaign_id`, `intent_revision`,
`action_id` and optional review or decision references. Conflicting bindings
across experiment, attempt and snapshot are rejected. Every exported binding
carries `authority: "caller_declared_reference_only"`; caller references grant
no access and create no planner state.

Attempts also accept:

- `operator_reference`, `batch_reference`, `run_order`, `acquisition_reference`
  and `reading_index`.
- `raw_artifacts`: raw data or analysis artifact digests. When `acquisition_id`
  is present, the service verifies ownership and exact digest match against the
  stored acquisition; otherwise the digest is retained as `caller_declared_digest`.
- `training_snapshot_id`: an owned immutable `observation_snapshot` or an owned
  `evidence_snapshot` whose executed settings are all training-eligible. Its
  exact ID, digest and ordered member IDs/digests are frozen onto the attempt.
  Snapshots containing `unavailable` or `unrecorded` settings are refused.
- `validation_error` and `actual_resource_costs` with explicit units and basis.

Omitting any of these optional fields keeps historical experiment, attempt and
result request digests byte-identical.

## Immutable ordered evidence snapshots

`measurement_create_evidence_snapshot` freezes 1 to 50 unique owned `result_ids`
in caller-specified order. Reordering members changes `snapshot_sha256`. A
snapshot rejects cross-owner records, unverified specimen matches when
`expected_specimen_ids` is supplied, mismatched `expected_origin` values, and
multiple processing revisions of the same logical measurement in one snapshot.

Each member retains:

- `measurement_identity`: binds `attempt_id`, specimen/aliquot/preparation,
  `acquisition_reference`, `reading_index`, `root_result_id` and root measured
  quantity into a deterministic `logical_measurement_id` that stays invariant
  across `supersedes_result_id` corrections, along with `processing_revision`,
  `predecessor_result_id` and `predecessor_result_sha256`.
- `setting_audit`: per-setting classification, exclusion reasons and
  `training_conditions` (`null` when ineligible).
- `outcome`: exact status, value or censoring bounds, original unit, uncertainty,
  supporting analysis provenance and table-source lineage.
- `numeric_import_eligibility`: machine-readable eligibility flag and decline
  reasons, plus `refit_decision_required` when `processing_revision > 1`.
- `member_sha256`: canonical SHA-256 of the frozen member body.

The snapshot `summary` counts `unique_measurement_count`,
`independent_preparation_count` (distinct `preparation_id` values across
`manual` and `instrument` attempts only), `repeated_specimen_readings` and
`non_physical_member_count` (`simulator` and `replay` attempts are never counted
as independent physical preparations).

Retrieve the compact receipt and ordered member digests with
`measurement_get_evidence_snapshot`, page full immutable members with
`measurement_read_evidence_snapshot_members` and list snapshots with
`measurement_list_evidence_snapshots`. Subsequent result corrections or attempt
revisions do not modify stored snapshots.

## Verified collection and numeric-only import refusal

`collect_evidence_snapshot(client, snapshot_id)` in
`measure_service.evidence_lineage_client` reads the receipt and every member
page over MCP, checks `snapshot_sha256` and every `member_sha256`, and verifies
linked result, predecessor, attempt revision, experiment and specimen digests.

`extract_numeric_table(collected)` turns an eligible measured snapshot into flat
numeric rows preserving valid zeros, original units, stated origin, uncertainty,
logical measurement IDs, predecessor links and actual executed conditions. It
raises `NumericImportDeclinedError` with full per-member decline details when
any member is censored, below-limit, non-detected, missing, failed, infeasible,
outside allowed origins (default `("manual", "instrument")`) or has unavailable
executed settings. Declining an import leaves stored snapshots and registry
records unchanged.

## Limits

The optional `evidence_lineage` SQLite schema is created only by a specimen or
evidence-snapshot write and validated fail-closed before unrelated DDL and
during `measure-service-store` backup/verify/restore operations. Snapshots hold
1 to 50 members, member pages hold 1 to 20 members, and every receipt or page
fits 64,000 UTF-8 bytes of canonical JSON. The registry records caller-declared
origins, uncertainties and external references; it does not fit models,
authenticate an external planner or actuate laboratory equipment.
