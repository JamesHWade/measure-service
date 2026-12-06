# Structural tool applicability

`measurement_applicable_tools` is a read-only tool in the `discovery` group that
inspects a stored `dataset` or `acquisition` (owned by the authenticated
principal) and reports:

1. **Observed structure**: record kind, dimensionality (`1d_trace`, `2d_array`,
   `ms_scans`), separations, detectors, channels, axes and declared units,
   sample roles, declared [vocabulary annotations](vocabulary-lookup.md), and
   current record state (retained source, prior analyses, prior MS traces,
   batches).
2. **Applicable tools**: every cataloged tool whose declared structural and
   contextual requirements are met, with the exact declaration that matched.
3. **Could apply**: tools whose structural requirements match, paired with the
   specific missing context (`calibration`, `axis_unit`, `signal_unit`) or
   missing prior step (`prior_chromatogram_analysis`, `prior_analysis`,
   `prior_sec_analyses`, `prior_ms_trace`, `retained_source`,
   `chromatogram_batch`, `prior_chromatogram_batch_run`,
   `captured_batch_export`, `captured_chromatogram_evidence`).
4. **Not applicable**: tools excluded by structure or scope, naming each unmet
   requirement (`record_kind`, `dimensionality`, `separation`).
5. **Next in workflow**: deterministic next-step suggestions derived from the
   record's current state and the catalog's stage progression
   (`inspect` -> `analyze` -> `evidence` -> `compare`).

> **Scope notice**: Applicability is strictly structural. The response never
> asserts that a tool or analytical method is scientifically appropriate for
> the user's question, and it never executes a tool automatically.

## Design decisions

1. **Where requirements are declared**: Every tool in the versioned catalog
   declares a `ToolApplicability` record directly in
   [`tool_catalog.py`](../src/measure_service/tool_catalog.py) alongside its
   tool group. Service-only tools without a single backend step (discovery,
   batches, evidence, methods, experiments, observations, retention, campaigns)
   follow the same schema as R-backed analytical tools. `validate_tool_registry`
   and `validate_tool_applicability` fail if any registered tool lacks
   applicability metadata.
2. **Interaction with `MEASURE_MCP_TOOL_GROUPS`**: Deployment filtering does
   not hide structurally applicable tools. Every entry carries
   `enabled_in_deployment` and `tool_group`, and `deployment_filter` summarizes
   how many applicable tools are enabled versus disabled in the current process.
   Operators and clients can therefore distinguish "structurally inapplicable to
   this dataset" from "applicable in principle, but disabled in this
   deployment."
3. **Structured optional context without free-text matching**: Callers may
   supply an optional typed `context` object (`has_calibration`, `has_blank`,
   `has_axis_unit`, `has_signal_unit`, closed-enum `sample_roles`, and
   closed-enum `task_focus`). Arbitrary free-text prompts are rejected by the
   schema; `task_focus` highlights matching tools via `matches_task_focus` and
   focuses `next_in_workflow` without omitting tools from the catalog partition.
4. **Deterministic unranked ordering**: Entries in `applicable`, `could_apply`,
   and `not_applicable` preserve exact `tool_catalog.py` catalog order
   (`ordering_policy: "catalog_order_unranked"`). Scientific suitability
   ranking is intentionally omitted because ranking requires method-specific
   evidence beyond record structure.

## Determinism and backend provenance

Every response includes a `determinism` block recording:

- `record_kind`, `record_id`, `catalog_id`, and `input_sha256`
- `catalog_version` (`1.0`)
- `enabled_tool_groups`
- `backend_capabilities` (reporting which applicable tools require the R
  backend and whether `MEASURE_MCP_R` is configured)

When the R backend is inspected via `measurement_capabilities`, the worker also
reports `step_applicability_support` reflecting whether the installed `measure`
package exports `measure_step_applicability()` and `measure_applicable_steps()`.

## Example request

```json
{
  "record_kind": "dataset",
  "record_id": "00000000-0000-4000-8000-000000000001",
  "context": {
    "has_calibration": true,
    "task_focus": "sec"
  }
}
```

## Limits and out of scope

- Operates only on caller-owned registered `dataset` and `acquisition` records;
  unowned or missing records return a generic not-found error.
- Never executes recommended tools and never recommends tools or external
  parsers outside the registered MCP catalog.
