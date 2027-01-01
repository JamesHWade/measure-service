# MCP tool reference

Generated from the registered tools by `python scripts/render_reference.py --write`.
Do not edit the tables by hand. By default, MCP `tools/list` supplies canonical JSON schemas,
including nested record models, defaults and validation limits. Optional schema profiles
are described in [the catalog guide](tool-catalog.md). For a local JSON
export, run `python scripts/render_reference.py --json`.

All tools return structured JSON. Check `isError` before reading
`structuredContent`. Tool annotations describe effects, not scientific validity.
Registry writes use required retry keys. Dataset and analysis writes create
a new record each time. No tool executes an instrument command.

The current catalog contains 123 tools.

| Tool | Group | Required arguments | Effect | Retry behavior |
| --- | --- | --- | --- | --- |
| `measurement_abandon_campaign_suggestion_attempt` | `campaigns` | `suggestion_attempt_id`, `expected_start_sha256`, `reason`, `idempotency_key` | write | idempotent |
| `measurement_analyze_chromatogram` | `traces` | `dataset_id`, `trace_id`, `method` | write | creates new record |
| `measurement_analyze_dad` | `dad` | `acquisition_id`, `array_id`, `time_axis`, `method` | read | idempotent |
| `measurement_analyze_sec` | `sec` | `dataset_id`, `trace_id`, `method` | write | creates new record |
| `measurement_analyze_sec_mals` | `sec` | `dataset_id`, `method` | read | idempotent |
| `measurement_annotate_record` | `discovery` | `record_kind`, `record_id`, `annotations`, `idempotency_key` | write | idempotent |
| `measurement_applicable_tools` | `discovery` | `record_id` | read | idempotent |
| `measurement_cancel_chromatogram_batch` | `batches` | `batch_id`, `idempotency_key`, `expected_revision` | write | idempotent |
| `measurement_capabilities` | `discovery` | — | read | idempotent |
| `measurement_compare_sec` | `sec` | `analysis_ids` | read | idempotent |
| `measurement_consume_campaign_snapshot` | `campaigns` | `campaign_id`, `proposal_id`, `snapshot_id`, `expected_revision`, `idempotency_key` | write | idempotent |
| `measurement_correspond_peaks` | `batches` | `spec` | read | idempotent |
| `measurement_create_campaign` | `campaigns` | `protocol_id`, `task_id`, `seed`, `policy`, `idempotency_key` | write | idempotent |
| `measurement_create_chromatogram_batch` | `batches` | `batch`, `idempotency_key` | write | idempotent |
| `measurement_create_evidence_snapshot` | `experiments` | `spec`, `idempotency_key` | write | idempotent |
| `measurement_create_experiment` | `experiments` | `spec`, `idempotency_key` | write | idempotent |
| `measurement_create_observation_snapshot` | `observations` | `contract_id`, `observation_ids`, `idempotency_key` | write | idempotent |
| `measurement_evaluate_observation` | `observations` | `contract_id`, `attempt_id`, `expected_attempt_revision`, `spec`, `idempotency_key` | write | idempotent |
| `measurement_export_chromatogram_batch` | `batches` | `batch_id`, `expected_revision`, `mode` | read | returns a new capture |
| `measurement_extract_ms_trace` | `ms` | `acquisition_id`, `stream_id`, `polarity`, `ms_level`, `mz_min`, `mz_max` | write | idempotent |
| `measurement_get_acquisition` | `ms` | `acquisition_id` | read | idempotent |
| `measurement_get_analysis` | `traces` | `analysis_id` | read | idempotent |
| `measurement_get_analytical_import` | `batches` | `import_id` | read | idempotent |
| `measurement_get_attempt` | `experiments` | `attempt_id` | read | idempotent |
| `measurement_get_batch_correspondence` | `batches` | `correspondence_id` | read | idempotent |
| `measurement_get_batch_quantitation` | `batches` | `quantitation_id` | read | idempotent |
| `measurement_get_campaign` | `campaigns` | `campaign_id` | read | idempotent |
| `measurement_get_campaign_consumption` | `campaigns` | `consumption_id` | read | idempotent |
| `measurement_get_campaign_proposal` | `campaigns` | `proposal_id` | read | idempotent |
| `measurement_get_campaign_protocol` | `campaigns` | `protocol_id` | read | idempotent |
| `measurement_get_campaign_suggestion_attempt` | `campaigns` | `suggestion_attempt_id` | read | idempotent |
| `measurement_get_chromatogram_batch` | `batches` | `batch_id` | read | idempotent |
| `measurement_get_chromatogram_batch_run` | `batches` | `run_id` | read | idempotent |
| `measurement_get_chromatogram_evidence` | `evidence` | `analysis_id` | read | idempotent |
| `measurement_get_evidence_snapshot` | `experiments` | `snapshot_id` | read | idempotent |
| `measurement_get_experiment` | `experiments` | `experiment_id` | read | idempotent |
| `measurement_get_experiment_design_lineage` | `experiments` | `experiment_id` | read | idempotent |
| `measurement_get_gaussian_observation` | `observations` | `run_id` | read | idempotent |
| `measurement_get_gaussian_producer` | `observations` | `producer_id` | read | idempotent |
| `measurement_get_method` | `methods` | `method_id` | read | idempotent |
| `measurement_get_ms_trace` | `ms` | `trace_id` | read | idempotent |
| `measurement_get_observation` | `observations` | `observation_id` | read | idempotent |
| `measurement_get_observation_contract` | `observations` | `contract_id` | read | idempotent |
| `measurement_get_observation_snapshot` | `observations` | `snapshot_id` | read | idempotent |
| `measurement_get_record_annotations` | `discovery` | `record_kind`, `record_id` | read | idempotent |
| `measurement_get_result` | `experiments` | `result_id` | read | idempotent |
| `measurement_get_result_table_import` | `experiments` | `import_id` | read | idempotent |
| `measurement_get_retention_model` | `retention` | `model_id` | read | idempotent |
| `measurement_get_retention_prediction` | `retention` | `prediction_id` | read | idempotent |
| `measurement_get_specimen` | `experiments` | `specimen_id` | read | idempotent |
| `measurement_import_result_table` | `experiments` | `spec`, `idempotency_key` | write | idempotent |
| `measurement_inspect_dataset` | `traces` | `dataset_id` | read | idempotent |
| `measurement_list_attempts` | `experiments` | `experiment_id` | read | idempotent |
| `measurement_list_batch_correspondences` | `batches` | `batch_id` | read | idempotent |
| `measurement_list_batch_quantitations` | `batches` | `batch_id` | read | idempotent |
| `measurement_list_campaign_suggestion_attempts` | `campaigns` | `campaign_id` | read | idempotent |
| `measurement_list_evidence_snapshots` | `experiments` | — | read | idempotent |
| `measurement_list_experiments` | `experiments` | — | read | idempotent |
| `measurement_list_local_files` | `traces` | — | read | idempotent |
| `measurement_list_methods` | `methods` | — | read | idempotent |
| `measurement_list_results` | `experiments` | `attempt_id` | read | idempotent |
| `measurement_list_specimens` | `experiments` | — | read | idempotent |
| `measurement_lookup_by_term` | `discovery` | `vocabulary`, `term_id` | read | idempotent |
| `measurement_method_capabilities` | `discovery` | — | read | idempotent |
| `measurement_nmr_capabilities` | `nmr` | — | read | idempotent |
| `measurement_nmr_compare_isomers` | `nmr` | `request` | write | creates new record |
| `measurement_nmr_consensus_rank` | `nmr` | `request` | read | idempotent |
| `measurement_nmr_diagnose_residuals` | `nmr` | `request` | read | idempotent |
| `measurement_nmr_export_report` | `nmr` | `request` | read | idempotent |
| `measurement_nmr_get_session` | `nmr` | `session_id` | read | idempotent |
| `measurement_nmr_import_evidence_bundle` | `nmr` | `request` | write | creates new record |
| `measurement_nmr_inspect_window` | `nmr` | `request` | write | creates new record |
| `measurement_nmr_predict_2d_discriminators` | `nmr` | `request` | read | idempotent |
| `measurement_nmr_refine_candidates` | `nmr` | `request` | read | idempotent |
| `measurement_nmr_register_1d_spectrum` | `nmr` | `request` | write | creates new record |
| `measurement_nmr_register_2d_plane` | `nmr` | `request` | write | creates new record |
| `measurement_nmr_register_modality_evidence` | `nmr` | `request` | write | creates new record |
| `measurement_nmr_revise_peaks` | `nmr` | `request` | write | creates new record |
| `measurement_nmr_validate_candidates` | `nmr` | `request` | read | idempotent |
| `measurement_nmr_verify_candidates` | `nmr` | `request` | write | creates new record |
| `measurement_nmr_verify_multimodal` | `nmr` | `request` | write | creates new record |
| `measurement_predict_retention` | `retention` | `model_id`, `method_id`, `idempotency_key` | write | idempotent |
| `measurement_preview_result_table` | `experiments` | `spec` | read | idempotent |
| `measurement_process_dataset` | `traces` | `dataset_id`, `recipe` | write | creates new record |
| `measurement_quantify_chromatogram_batch` | `batches` | `batch_id`, `method` | read | idempotent |
| `measurement_quantify_peak` | `traces` | `analysis_id`, `peak_id`, `method` | write | creates new record |
| `measurement_read_analysis_data` | `evidence` | `analysis_id`, `kind` | read | idempotent |
| `measurement_read_chromatogram_batch_attempts` | `batches` | `batch_id`, `ordinal` | read | idempotent |
| `measurement_read_chromatogram_batch_control_events` | `batches` | `batch_id` | read | idempotent |
| `measurement_read_chromatogram_batch_export` | `batches` | `snapshot_sha256` | read | idempotent |
| `measurement_read_chromatogram_batch_items` | `batches` | `batch_id` | read | idempotent |
| `measurement_read_chromatogram_evidence` | `evidence` | `analysis_id`, `kind`, `evidence_sha256` | read | idempotent |
| `measurement_read_dad_plane` | `dad` | `acquisition_id`, `array_id`, `time_axis` | read | idempotent |
| `measurement_read_evidence_snapshot_members` | `experiments` | `snapshot_id` | read | idempotent |
| `measurement_read_ms_trace` | `ms` | `trace_id`, `kind`, `evidence_sha256` | read | idempotent |
| `measurement_read_result_table_rows` | `evidence` | `import_id` | read | idempotent |
| `measurement_read_result_table_source` | `evidence` | `import_id` | read | idempotent |
| `measurement_read_source` | `evidence` | `dataset_id` | read | idempotent |
| `measurement_record_attempt` | `experiments` | `experiment_id`, `spec`, `idempotency_key` | write | idempotent |
| `measurement_record_gaussian_observation` | `observations` | `producer_id`, `prediction_id`, `attempt_id`, `expected_attempt_revision`, `idempotency_key` | write | idempotent |
| `measurement_record_results` | `experiments` | `attempt_id`, `expected_attempt_revision`, `results`, `idempotency_key` | write | idempotent |
| `measurement_recover_chromatogram_batch` | `batches` | `batch_id`, `idempotency_key`, `expected_revision` | write | idempotent |
| `measurement_register_acquisition` | `ms` | `files` | write | idempotent |
| `measurement_register_campaign_protocol` | `campaigns` | `title`, `spec`, `idempotency_key` | write | idempotent |
| `measurement_register_csv` | `traces` | `title`, `csv_text`, `axis_column`, `signal_column`, `metadata` | write | creates new record |
| `measurement_register_dataset` | `traces` | `dataset` | write | creates new record |
| `measurement_register_gaussian_producer` | `observations` | `title`, `retention_model_id`, `spec`, `idempotency_key` | write | idempotent |
| `measurement_register_local_files` | `traces` | `request` | write | creates new record |
| `measurement_register_long_csv` | `traces` | `title`, `csv_text`, `axis_column`, `signal_column`, `group_columns`, `groups` | write | creates new record |
| `measurement_register_method` | `methods` | `title`, `declaration`, `idempotency_key` | write | idempotent |
| `measurement_register_observation_contract` | `observations` | `title`, `spec`, `idempotency_key` | write | idempotent |
| `measurement_register_retention_model` | `retention` | `title`, `spec`, `idempotency_key` | write | idempotent |
| `measurement_register_specimen` | `experiments` | `spec`, `idempotency_key` | write | idempotent |
| `measurement_register_wide_csv` | `traces` | `title`, `csv_text`, `axis_column`, `channels` | write | creates new record |
| `measurement_registry_capabilities` | `discovery` | — | read | idempotent |
| `measurement_retry_chromatogram_batch_items` | `batches` | `batch_id`, `ordinals`, `idempotency_key`, `expected_revision` | write | idempotent |
| `measurement_revise_attempt` | `experiments` | `attempt_id`, `expected_revision`, `spec`, `reason`, `idempotency_key` | write | idempotent |
| `measurement_run_chromatogram_batch` | `batches` | `batch_id`, `idempotency_key`, `expected_revision` | write | idempotent |
| `measurement_save_batch_correspondence` | `batches` | `batch_id`, `manifest_sha256`, `spec`, `idempotency_key` | write | idempotent |
| `measurement_save_batch_quantitation` | `batches` | `batch_id`, `method`, `idempotency_key` | write | idempotent |
| `measurement_suggest_campaign` | `campaigns` | `campaign_id`, `expected_revision`, `idempotency_key` | write | idempotent |
| `measurement_supersede_experiment` | `experiments` | `experiment_id`, `expected_input_sha256`, `spec`, `reason`, `idempotency_key` | write | idempotent |
| `measurement_validate_method` | `methods` | `declaration` | read | idempotent |

## Tool descriptions

### `measurement_abandon_campaign_suggestion_attempt`

Explicitly reconcile an unresolved owned suggestion as abandoned_unknown; this does not assert failure, kill a process or invent timing, and any late computation cannot create a proposal.

### `measurement_analyze_chromatogram`

Process one trace and detect/integrate peaks using measure; peak areas are not compound identities or concentrations.

### `measurement_analyze_dad`

Run noise-calibrated DAD spectral purity, EFA rank estimation, and 2D BEMG/MCR-ALS multi-component deconvolution on an owned native 2D array.

### `measurement_analyze_sec`

Calculate relative SEC molecular-weight moments from a baseline-corrected concentration trace and explicit standards.

### `measurement_analyze_sec_mals`

Calculate absolute SEC-MALS molecular-weight averages, multi-angle Rg (Zimm/Debye/Berry), conformation scaling, and ISO GUM uncertainty on aligned concentration and scattering traces.

### `measurement_annotate_record`

Append validated published-vocabulary annotations to an owned dataset, acquisition, analysis or result as a new immutable annotation revision. Rejects unrecognized vocabularies and malformed identifiers.

### `measurement_applicable_tools`

Report which cataloged tools structurally apply to an owned dataset or acquisition, which do not and why, which could apply with missing context or prior steps, and workflow next steps. Does not rank scientific suitability or execute any tool.

### `measurement_cancel_chromatogram_batch`

Cancel pending items using a revision check; preserve successes and allow already running numerical work to finish.

### `measurement_capabilities`

Report installed R backends and the experimental operations available.

### `measurement_compare_sec`

Compare stored SEC moments to the first analysis; report method and detector differences without assigning pass/fail.

### `measurement_consume_campaign_snapshot`

Consume exactly one frozen complete generated observation for the pending proposal; preserve analytical unknowns and source-profile utility separately, with atomic budget/revision updates and retry receipts.

### `measurement_correspond_peaks`

Link peaks or deconvolved components across multiple chromatographic runs with explicit retention and spectral evidence, preserving elution-order swaps and ambiguity.

### `measurement_create_campaign`

Create one owned sequential synthetic task/seed/policy arm from a frozen protocol; all initialization consumes its declared evaluation budget.

### `measurement_create_chromatogram_batch`

Freeze owned trace selections, caller roles, import identities and versioned chromatogram settings; does not start analysis or verify assignments.

### `measurement_create_evidence_snapshot`

Freeze an ordered immutable measurement evidence snapshot with logical measurement identity, predecessor digests, confirmed/deviated/unavailable setting audit, uncertainty and numeric-import eligibility.

### `measurement_create_experiment`

Record an immutable experiment design with intended conditions; does not execute it or create an optimizer campaign.

### `measurement_create_observation_snapshot`

Freeze explicitly selected observation identities and digests for one contract, retaining at most one observation per physical attempt; does not generate optimizer suggestions.

### `measurement_evaluate_observation`

Assess exact owned retention/resolution result records under the experiment's predeclared contract; retain immutable evidence, explicit unknowns and separate fidelity/origin declarations.

### `measurement_export_chromatogram_batch`

Capture owned quiescent batch evidence at a revision without R; explicitly choose metadata references or self-contained source assets, then read immutable byte pages.

### `measurement_extract_ms_trace`

Sum centroid intensities in an inclusive m/z interval for one stream, polarity and MS level. Retain the scan results and contributing source rows.

### `measurement_get_acquisition`

Read the retained acquisition summary and source digest for this owner.

### `measurement_get_analysis`

Retrieve a compact analysis record, method, diagnostics and provenance.

### `measurement_get_analytical_import`

Read the owned receipt mapping an imported evidence snapshot to new local datasets, historical analysis copies and a fresh pending batch; import is not fresh computation.

### `measurement_get_attempt`

Read the latest or a specific historical attempt revision, including sample/injection metadata from its linked traces.

### `measurement_get_batch_correspondence`

Read the exact saved peak inputs, matching settings, assignments and evidence by revision ID without running R.

### `measurement_get_batch_quantitation`

Read one stored batch quantitation with its calibration, every injection and the revisions before and after it; no R or recalculation.

### `measurement_get_campaign`

Inspect an owned synthetic campaign's revision, pending proposal, budget and compact immutable consumption history.

### `measurement_get_campaign_consumption`

Retrieve the owned immutable consumption record, exact source digests, raw metrics, utility, analytical acceptance and declared expenditure.

### `measurement_get_campaign_proposal`

Read an owned immutable proposal with its executable method, exact consumed training references and actual policy/backend provenance.

### `measurement_get_campaign_protocol`

Read an owned immutable matched protocol, complete task bindings, budgets, seeds and provenance.

### `measurement_get_campaign_suggestion_attempt`

Read an owned suggestion claim, immutable terminal or late evidence, exact requested training and available timing; a claim does not prove the optimizer started.

### `measurement_get_chromatogram_batch`

Read an owned batch's frozen metadata manifest, dataset references, current revision and per-state counts without R; this response omits raw arrays.

### `measurement_get_chromatogram_batch_run`

Read a retained run's fixed item membership and current durable outcomes without execution or R; claim tokens remain private.

### `measurement_get_chromatogram_evidence`

Capture owned stored chromatogram evidence and return its manifest/digest for bounded immutable paging; does not reanalyze or return large arrays.

### `measurement_get_evidence_snapshot`

Read an owned immutable evidence snapshot receipt, ordered member digests and preparation/eligibility summary; later corrections do not alter it.

### `measurement_get_experiment`

Retrieve an experiment's intended conditions and caller-declared origin.

### `measurement_get_experiment_design_lineage`

Read verified ordered design versions and a separate current pointer without moving historical evidence or creating lineage state for a standalone design.

### `measurement_get_gaussian_observation`

Read an immutable owned Gaussian producer run and its exact prediction, assumed widths and generated result identities.

### `measurement_get_gaussian_producer`

Retrieve the owned immutable latent-producer declaration, assumed FWHM widths and retention-model identity.

### `measurement_get_method`

Retrieve an owned immutable executable method and its declared limits.

### `measurement_get_ms_trace`

Read a retained XIC's selectors, units, row counts and provenance.

### `measurement_get_observation`

Retrieve an immutable analytical observation, source evidence and decision even after later corrections.

### `measurement_get_observation_contract`

Read an owned observation contract and its exact input digest; declarations do not qualify the measurement producer.

### `measurement_get_observation_snapshot`

Read immutable owned snapshot membership; later result corrections or attempt revisions cannot change its contents.

### `measurement_get_record_annotations`

Read declared vocabulary annotations, catalog identifier and append-only revision history for an owned dataset, acquisition, analysis or result.

### `measurement_get_result`

Retrieve an immutable outcome with evidence provenance, attempt revision and any later superseding result.

### `measurement_get_result_table_import`

Read an owned immutable table-import receipt and verify its source, result bindings and historical outcome evidence without R.

### `measurement_get_retention_model`

Read an owned immutable retention model declaration, input checks, warnings and source evidence.

### `measurement_get_retention_prediction`

Retrieve an immutable ideal prediction and its exact model, method, solver and backend evidence.

### `measurement_get_specimen`

Retrieve an owned immutable specimen or aliquot record and its verified parent preparation link.

### `measurement_import_result_table`

Atomically import mapped outcomes across owned exact attempt revisions with retained source-row provenance and explicit corrections; no observation is evaluated or consumed automatically.

### `measurement_inspect_dataset`

Inspect available traces, sample/injection identities, axes and units without returning raw arrays.

### `measurement_list_attempts`

List a bounded page of attempts and latest reported statuses for an owned experiment.

### `measurement_list_batch_correspondences`

List all saved assignment revisions for this batch, oldest first, without peak tables.

### `measurement_list_batch_quantitations`

List a batch's stored quantitations by analyte and revision, without injection rows; set include_superseded to see replaced revisions.

### `measurement_list_campaign_suggestion_attempts`

List bounded owned suggestion-attempt summaries in stable order; after is a suggestion-attempt ID from the same campaign, and historical missing telemetry stays absent.

### `measurement_list_evidence_snapshots`

List a bounded owner-scoped page of immutable measurement evidence snapshots.

### `measurement_list_experiments`

List a bounded page of the current owner's experiments.

### `measurement_list_local_files`

List instrument files in folders the operator approved, most recent first. Vendor run folders count as one entry.

### `measurement_list_methods`

List compact method identities in a bounded owner-scoped page.

### `measurement_list_results`

List compact current outcome heads or the full result history for an owned attempt; no missing outcome is converted to zero.

### `measurement_list_specimens`

List a bounded owner-scoped page of registered specimens and preparation identities.

### `measurement_lookup_by_term`

Find caller-owned records carrying an exact declared vocabulary term. Returns a bounded page with identical empty results for unknown terms and terms with no visible matches.

### `measurement_method_capabilities`

Describe executable LC method validation and storage without an R backend.

### `measurement_nmr_capabilities`

Report the optional isolated NMR verification sidecar runtime, supported forward engines, blind isolation audit and 17-solvent registry without R.

### `measurement_nmr_compare_isomers`

Run pairwise rdFMCS localized divergence-locus parity analysis (Guardrails #1-#3) and six-part spectroscopic evidence summary between two candidate isomers.

### `measurement_nmr_consensus_rank`

Rank a multi-agent NMR candidate pool by combining Layer-2 verification, six-axis spectroscopic pattern scoring (E_pat), 13C OOD epistemic calibration, Stage-1 consensus voting (SP1 + Psi), and Deeper Search escalation triggers.

### `measurement_nmr_diagnose_residuals`

Diagnose atom-localized 1H/13C, multiplicity, 2D phase, HRMS and FTIR/Raman residuals for a candidate structure and propose targeted chemical refinement hypotheses.

### `measurement_nmr_export_report`

Render a self-contained zero-dependency offline HTML verification audit report (mirror spectra, parity plots, measured 1D windows, 2D maps, and SHA-256 provenance) from an owned evaluation.

### `measurement_nmr_get_session`

Retrieve an owner-scoped persisted NMR verification session, ranked evaluations, pairwise isomer comparisons and provenance digests.

### `measurement_nmr_import_evidence_bundle`

Atomically ingest a digest-pinned measure-nmr-evidence/1 JSON bundle from R measure, registering all nested 1D spectra and 2D planes under one validated specimen_id.

### `measurement_nmr_inspect_window`

Inspect a bounded ppm window on an owned 1D NMR spectrum with Lorentzian deconvolution, residual audit, saturation checks and excluded-interval masking.

### `measurement_nmr_predict_2d_discriminators`

Predict coordinate-locked 2D COSY, edited HSQC, HMBC and NOESY correlations and discriminating cross-peak windows separating two candidate isomers.

### `measurement_nmr_refine_candidates`

Run multi-round blind residual-guided structural refinement (verify, diagnose localized mismatches, propose formula-preserving constitutional and stereochemical neighbors, and re-verify).

### `measurement_nmr_register_1d_spectrum`

Register an owned 1D NMR spectrum with referencing, excluded solvent intervals, SHA-256 lineage and an initial immutable peak-list revision.

### `measurement_nmr_register_2d_plane`

Register an owned measured 2D NMR correlation plane (COSY, edited HSQC, HMBC, NOESY) with explicit specimen_id linkage, sign convention and SHA-256 digests.

### `measurement_nmr_register_modality_evidence`

Register specimen-linked MS/HRMS or FTIR/Raman evidence (including explicit missing or failed acquisition status) for multimodal NMR structure verification.

### `measurement_nmr_revise_peaks`

Record an append-only peak-list revision linked to an owned 1D NMR spectrum and inspected ppm window while preserving prior revisions and evaluations.

### `measurement_nmr_validate_candidates`

Run deterministic 25-gate RDKit constitutional/stereochemical checks, topicity perception and structure standardization via the isolated NMR sidecar.

### `measurement_nmr_verify_candidates`

Run zero-offset forward NMR simulation, Hungarian peak alignment and open-world Student-t ranking via the isolated sidecar and persist simulated evidence in SQLite.

### `measurement_nmr_verify_multimodal`

Verify candidate molecular structures combining 1D NMR, owned measured 2D correlation planes and specimen-linked MS/IR constraints with strict specimen_id checks.

### `measurement_predict_retention`

Calculate and retain ideal retention times for an owned constant-flow binary inlet program; missing within-window events remain censored, with no peak-width, resolution or instrument claim.

### `measurement_preview_result_table`

Parse explicitly mapped CSV outcomes without writing or resolving target records; preview does not reserve current attempt revisions. No values or statuses are inferred.

### `measurement_process_dataset`

Apply baseline, smoothing, derivative, normalization or grid steps to stored traces and save the result as a new dataset for any analysis tool. The original stays unchanged; the new source record keeps the steps, the parent digest and equivalent R code.

### `measurement_quantify_chromatogram_batch`

Calibrate one analyte from a batch's standards and calculate its unknowns, blanks and QCs; assigns peaks by retention window only and does not store the result.

### `measurement_quantify_peak`

Quantify an explicitly assigned chromatogram peak with supplied linear response standards; does not establish peak identity.

### `measurement_read_analysis_data`

Read up to 1,000 rows and 48,000 compact UTF-8 JSON bytes of stored analysis data; continue from the returned next_offset.

### `measurement_read_chromatogram_batch_attempts`

Read one owned item's attempt history with failures, interruption and observed or unavailable runtime evidence; ordinals start at zero.

### `measurement_read_chromatogram_batch_control_events`

Read owned immutable cancellation, recovery and selected-retry outcomes, including controls that affected no items; history survives later retries.

### `measurement_read_chromatogram_batch_export`

Read an owner/store-bound immutable export byte page as base64; restart or eviction requires a new capture, without silently changing the snapshot.

### `measurement_read_chromatogram_batch_items`

Read bounded owned batch-item metadata, states and retained analysis links; does not return raw arrays or execution tokens.

### `measurement_read_chromatogram_evidence`

Read a bounded page from an owned immutable capture selected by its manifest digest; request a new manifest after cache eviction or server restart.

### `measurement_read_dad_plane`

Read the observed time–wavelength cells of one owned native array. Declare which of its two axes holds time. Optional inclusive time_range and wavelength_range bounds select up to 4,096 observed cells in the declared axis units. Each point retains its native index, value, saturation flag and source row.

### `measurement_read_evidence_snapshot_members`

Page complete immutable member evidence records for an owned evidence snapshot within bounded UTF-8 JSON pages.

### `measurement_read_ms_trace`

Read a page of retained scan results or their contributing centroid rows.

### `measurement_read_result_table_rows`

Page immutable source-record coordinates and exact result identities; later corrections do not replace these import members.

### `measurement_read_result_table_source`

Page exact retained UTF8 source bytes as base64 using byte offsets, including original quoting, line endings and unmapped columns; no filesystem path is read.

### `measurement_read_source`

Read a bounded character page of the retained source and its import mapping: the original CSV/TSV text, or for local files a manifest of file names and digests.

### `measurement_record_attempt`

Record one attempted experiment, its reported status/actual conditions and owned dataset/trace links; no instrument action occurs.

### `measurement_record_gaussian_observation`

Atomically retain latent Gaussian results for a prebound completed simulator attempt and its exact actual-method prediction; returns result IDs for separate analytical assessment and snapshot selection.

### `measurement_record_results`

Atomically record outcomes against an exact attempt revision; copy numeric analysis-summary values or record explicit caller-reported outcomes. Units are caller-declared.

### `measurement_recover_chromatogram_batch`

Mark expired owned claims interrupted and fence late results; does not kill a process, repeat analysis or automatically retry.

### `measurement_register_acquisition`

Validate and retain the UTF-8 members of a native measure acquisition bundle. Repeating identical content returns the same owned acquisition.

### `measurement_register_campaign_protocol`

Freeze a bounded matched synthetic isocratic protocol and owned model, Gaussian producer and observation-contract identities before campaign execution; initialization counts against each arm's budget.

### `measurement_register_csv`

Register one explicitly mapped numeric trace from bounded CSV/TSV text; metadata are the same as for a Trace, excluding axis and signal.

### `measurement_register_dataset`

Register bounded one-dimensional traces and their sample, injection, detector and unit metadata.

### `measurement_register_gaussian_producer`

Declare immutable synthetic Gaussian widths for an owned synthetic retention model before an experiment; does not fit physical peak widths or identify chemicals.

### `measurement_register_local_files`

Register traces straight from instrument files or text exports, without passing their numbers through the conversation. Retains the SHA-256 digest of each file. Prefer this over pasting data.

### `measurement_register_long_csv`

Register row-oriented traces grouped by explicit column values, with a separate axis and metadata for each group.

### `measurement_register_method`

Retain an immutable method that meets its declared constraints, with original units, canonical program and digests; does not run an instrument.

### `measurement_register_observation_contract`

Declare an immutable required analyte cohort, analytical acceptance and separate feasibility/runtime preferences before creating experiments.

### `measurement_register_retention_model`

Retain a declared ideal retention reference with natural-log coefficients, explicit geometry/clock/units and optional immutable training lineage; does not fit or physically validate parameters.

### `measurement_register_specimen`

Register an immutable owner-scoped specimen or aliquot linked to an independent preparation; repeated reads or aliquots share preparation_id.

### `measurement_register_wide_csv`

Register multiple explicitly mapped detector columns that share one numeric axis; retain the source text and mapping.

### `measurement_registry_capabilities`

Describe the local experiment registry without requiring an R backend.

### `measurement_retry_chromatogram_batch_items`

Reset explicitly selected failed, interrupted or cancelled items to pending with a revision check; preserve attempt history and never reset completed items.

### `measurement_revise_attempt`

Append a corrected or updated reported attempt snapshot with an explanation and optimistic version check; earlier revisions remain available.

### `measurement_run_chromatogram_batch`

Run at most two pending items with shared bounded R capacity and atomic result retention; replaying the same request key never executes more items.

### `measurement_save_batch_correspondence`

Match caller-supplied peaks and save an assignment revision with the batch. Each run_id must name one unique injection in the frozen manifest. A correction needs the current correspondence ID, a new assignment_revision and a reason.

### `measurement_save_batch_quantitation`

Quantify a batch and store the result with its calibration as revision 1 for the analyte. To correct a stored result, name the current one it replaces and give a reason; earlier revisions are kept.

### `measurement_suggest_campaign`

Durably claim and finalize one synthetic suggestion with exact training evidence and failure timing; same-key retries never rerun a claimed computation, and no fallback replaces a failed candidate.

### `measurement_supersede_experiment`

Replace only a current owned design with a complete new immutable experiment and exact expected digest; historical attempts, observations, snapshots and campaign evidence keep their original IDs.

### `measurement_validate_method`

Normalize a declared LC method, calculate time and solvent use, and report feasibility; performs no execution or storage.

## Related contracts

- [Input layouts and limits](inputs.md)
- [Numerical methods](analysis.md)
- [Registry semantics](experiments.md)
- [HTTP identity and storage](deployment.md)
- [Tool groups and schema profiles](tool-catalog.md)
