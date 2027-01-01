# measure-service

[![Checks](https://github.com/JamesHWade/measure-service/actions/workflows/checks.yml/badge.svg)](https://github.com/JamesHWade/measure-service/actions/workflows/checks.yml)
[![Docs](https://img.shields.io/badge/docs-Great%20Docs-4A90A4.svg)](https://jameshwade.github.io/measure-service/)
[![License: MIT](https://img.shields.io/badge/license-MIT%20%26%20CC--BY--4.0-4A90A4.svg)](LICENSE)

MCP server connecting AI assistants and automated workflows to reproducible analytical chemistry in [measure](https://github.com/JamesHWade/measure) and [measure.sec](https://github.com/JamesHWade/measure.sec). Process chromatograms, calculate polymer molecular weights, inspect LC–DAD spectra and LC–MS ion chromatograms, check LC gradient methods, and keep experimental results linked to the raw data and settings that produced them.

![The measure Analytical Ecosystem](assets/ecosystem-architecture.png)

Browse the documentation site at **[jameshwade.github.io/measure-service](https://jameshwade.github.io/measure-service/)** (guides, example plots, and the full tool reference).

**Status: research prototype.** Local analytical workflows and a bounded
synthetic method-optimization loop are tested. BO-MCP execution uses an optional separate
runtime. Hosted deployment and instrument control are not qualified.

## Try it

From this checkout, with Python 3.10 or later:

```sh
python -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/python examples/registry.py
```

The example starts an MCP server, records an experiment and an attempt, saves
an observed zero and a below-limit result, and retrieves both. It uses a
temporary database and needs no R installation. It prints record IDs and exits.

For an MCP client, use the installed `measure-service` command or
`python -m measure_service`. See [local setup](docs/quickstart.md) for a client
configuration and a numerical analysis example.

For a repeatable installation, build a [local alpha bundle](docs/local-alpha-install.md).
The [client guide](docs/mcp-clients.md) generates Claude Code and Codex settings
without changing their configuration, and checks an installed server in a
temporary store before you connect real measurements.

## Current scope

| Workflow | Tool group | Available behavior | Main limit |
| --- | --- | --- | --- |
| [Scalar import](docs/inputs.md) | core | JSON traces; single, wide or grouped-long CSV/TSV with explicit mappings; instrument files from folders the operator approved | One signal per trace. Vendor files need the R package chromConverter. Folder reads are unavailable over HTTP |
| [Diode-array detector](docs/dad-plane.md) | `dad`, `ms` | Select a time and wavelength to see the chromatogram, spectrum and source row | Up to 4,096 observed cells per read, across a whole array or a selected region |
| [DAD deconvolution](docs/dad-plane.md#separate-overlapping-components) | `dad`, `ms` | Resolve one to four components with fitted elution profiles, UV spectra, residual error and a spectral purity check | Tested on synthetic arrays; the result is returned, not stored |
| [Native LC–MS](docs/ms-trace-evidence.md) | `ms` | Extract a centroid XIC and follow a plotted point to its scan and contributing source rows | UTF-8 native CSV or TSV bundle, up to 4,000,000 bytes |
| Chromatograms | core | Baseline correction (`als`, `iarpls`, `aspls`), smoothing, `icoshift` alignment, peak detection with USP/EP SST metrics, cluster deconvolution (`bemg`, `fraser_suzuki`, rider skimming), and area integration | No compound identification without reference standards |
| Analytical batches | `batches` | Frozen owned inputs, bounded parallel processing, retained history, portable source/result snapshots and new-store import | Single-trace processing; historical execution authority and instrument execution are not imported |
| Peak quantitation | core | Linear response calibration from supplied standards | Caller assigns the peak; no automatic dilution, LOD or uncertainty |
| [Batch quantitation](docs/chromatogram-batches.md#quantify-the-batch) | `batches` | One analyte calibrated from a batch's standards, with blank, QC, dilution, optional ISTD response-ratio normalization, and inverse-regression `concentration_se`; stored results keep every correction as a revision | Peaks assigned by retention window; regression SE only (not full uncertainty/validated limits); storing a result does not approve it |
| [Peak correspondence](docs/peak-correspondence.md) | `batches` | Link peaks across runs from retention and optional UV spectra, keeping ambiguous and missing peaks explicit | Scores are not identification; the caller supplies the peaks and the result is not stored |
| Relative SEC | core | Calibration, molecular-weight averages and distributions | Requires corrected `measure.sec`; results are relative to supplied standards |
| [SEC-MALS](docs/analysis.md#sec-mals-concentration) | core | Absolute molecular-weight averages, radius of gyration and an uncertainty budget | Needs aligned, baseline-corrected traces and calibration constants |
| [NMR verification](docs/nmr-verification.md) | `nmr` | Chemistry and stereo checks, 1D prediction and scoring, owned 1D traces, measured 2D planes, linked MS and IR evidence, structure refinement and reports | Needs the `nmr` Python extra. Raw Bruker data is processed in R with `measure` and imported as a bundle. The neural engines need downloaded checkpoints |
| Comparison | core | SEC deltas and method/backend/unit comparability flags | No statistical equivalence claim |
| Method declarations | `methods` | Isocratic/linear gradients, explicit units, flow/solvent use, declared feasibility and immutable method identities | No optimizer-domain sampling, pressure model or acquisition |
| Experiment tracking | `experiments` | Immutable design replacements, intended/actual conditions, attempt revisions and evidence-linked corrections | Reported records; no execution or optimizer state machine |
| Mapped outcome tables | `experiments`, `evidence` | Atomic CSV ingestion across owned attempts, explicit corrections and retained source-row evidence | Caller-declared units/states; separate analytical assessment and optimizer consumption |
| Analytical acceptance | `observations` | Predeclared analyte cohorts, evidence-bound three-valued decisions and immutable observation snapshots | Assignments and producer qualifications remain separate |
| Ideal retention | `retention` | Explicit linear, quadratic and Neue–Kuss laws, constant-flow inlet programs and immutable predictions | No fitting, gradient-delay inference, widths or physical qualification |
| Latent Gaussian observations | `observations` | Predeclared synthetic FWHM widths, prediction-bound generated results and immutable producer evidence | Finite-centroid reference; no traces, physical widths or signal processing |
| Synthetic campaigns | `campaigns` | Frozen isocratic protocols, sequential proposals and exact immutable outcome consumption; optional BO-MCP GP suggestions | Single-fidelity latent reference; no general BO or physical-instrument claim |

The server starts with the core tools. Turn on the others by
[naming their groups](docs/tool-catalog.md#tool-groups). The
[tool reference](docs/tools.md) is generated from the registered tools.

Registry operations, scalar trace import and retained record reads work without R.
Validating a new native acquisition, numerical analysis and `measurement_capabilities` require R; use
`measurement_registry_capabilities` for discovery without it. The NMR tools use
Python packages instead of R.

The service does not yet implement the full MoSeS or MOCCA2 workflow. Annotating
mass spectra, GC–MS, stored peak assignments across runs, retention-model
fitting, broader BO policies and instrument adapters are
[roadmap work](docs/roadmap.md).

## Documentation

- [Local setup and examples](docs/quickstart.md)
- [Reproducible local alpha installation](docs/local-alpha-install.md)
- [MCP client setup and installed checks](docs/mcp-clients.md)
- [Inspect a diode-array signal and separate overlapping components](docs/dad-plane.md)
- [Match peaks across runs](docs/peak-correspondence.md)
- [Inspect an extracted-ion chromatogram](docs/ms-trace-evidence.md)
- [Chemically grounded NMR structure verification](docs/nmr-verification.md)
- [Input formats and limits](docs/inputs.md)
- [Scientific methods and interpretation](docs/analysis.md)
- [Choose peak thresholds and inspect ALS sampling sensitivity](docs/peak-settings.md)
- [Peak boundaries, backend compatibility and historical overlap warnings](docs/peak-boundaries.md)
- [Inspect linked chromatogram evidence and export a local report](docs/chromatogram-evidence.md)
- [Run, resume and quantify declared chromatogram batches](docs/chromatogram-batches.md)
- [Export batch evidence and import into a new local store](docs/batch-snapshots.md)
- [Reproduce the source-to-archive-to-fresh-execution workflow](docs/batch-snapshot-example.md)
- [Inspect the checked archived-to-fresh results](docs/chromatogram-snapshot-results.md)
- [Chromatography method declarations](docs/methods.md)
- [Experiment and result contracts](docs/experiments.md)
- [Specimens, executed-setting audits and immutable evidence snapshots](docs/evidence-lineage.md)
- [Immutable design replacements and exact historical bindings](docs/design-lineage.md)
- [Run the design replacement and historical-evidence workflow](docs/design-lineage-example.md)
- [Explicit outcome-table format](docs/result-table-format.md)
- [Atomic outcome tables over MCP](docs/result-tables.md)
- [Executed outcome-table correction and replay](docs/result-table-example.md)
- [Analytical observation evidence and snapshots](docs/observation-evidence.md)
- [Inspect a campaign or recover a decision](docs/planner-inspection.md)
- [Ideal retention declarations and predictions](docs/retention-predictions.md)
- [Generate synthetic Gaussian observation evidence](docs/gaussian-observation-producer.md)
- [Reproduce the independent Gaussian reference checks](docs/gaussian-reference-benchmark.md)
- [Declare matched synthetic campaign protocols](docs/synthetic-campaigns.md)
- [Declare controlled optimizer-target and noise-prior comparisons](docs/ablation-protocol.md)
- [Run the fixed five-arm target and noise-prior study](docs/synthetic-ablations.md)
- [Inspect the fixed study's results, early stops and tidy reference](docs/synthetic-ablation-results.md)
- [Run durable synthetic campaigns with optional BO-MCP](docs/campaign-runtime.md)
- [Inspect failed suggestions, retry evidence and interruption recovery](docs/suggestion-attempt-evidence.md)
- [Inspect the independently audited sequential qualification](docs/suggestion-sequence-results.md)
- [Declare duplicate rejection or separately executed replication](docs/campaign-replication.md)
- [Qualify sequential suggestions and fresh replication before another study](docs/suggestion-sequence-qualification.md)
- [Reproduce the fixed paired synthetic comparison](docs/synthetic-comparison.md)
- [Inspect the first checked synthetic comparison](docs/synthetic-reference-results.md)
- [Retention equations, units and qualification scope](docs/retention-model-qualification.md)
- [Design proposal: search over method structures](docs/inverse-measurement-design.md)
- [Offline LC method discovery results](docs/lc-method-discovery-results.md)
- [Follow-up: one more fixed gradient shape did not help](docs/lc-fixed-shape-results.md)
- [Bench protocol for the two best LC gradients (not yet run)](docs/lc-bench-protocol.md)
- [Reproduce archived retention input qualification](docs/retention-reference-benchmark.md)
- [MCP tool reference](docs/tools.md)
- [Architecture and package boundaries](docs/architecture.md)
- [HTTP deployment, identity and storage](docs/deployment.md)
- [Configure public Host and Origin admission](docs/http-authorities.md)
- [Build a bundle and host on Posit Connect](docs/connect-hosting.md)
- [Connect identity lookup cost](docs/connect-identity-cost.md)
- [Select tool groups and inspect schema profiles](docs/tool-catalog.md)
- [Vocabulary annotations and term lookup](docs/vocabulary-lookup.md)
- [Structural tool applicability](docs/tool-applicability.md)
- [Operator store backup, verification and exact restore](docs/store-recovery.md)
- [Read existing records without creating or migrating a store](docs/read-only-store.md)
- [Analysis page and backend warning limits](docs/analysis-response-limits.md)
- [Owner-isolated temporary capture retention](docs/capture-retention.md)
- [Run the installed full-store recovery demonstration](docs/store-recovery-example.md)
- [HTTP request limits and minimal health checks](docs/http-operations.md)
- [Invited pilot qualification matrix](docs/pilot-readiness.md)
- [Run two-account pilot checks and restart verification](docs/pilot-client.md)
- [Record actual host acceptance](docs/pilot-host-record.md)
- [Proposed project sharing and deletion contract](docs/project-sharing-design.md)
- [Proposed retrieval of prior reviewed interpretations](docs/reviewed-interpretations-design.md)
- [Roadmap and acceptance criteria](docs/roadmap.md)
- [Hierarchical objective scores](docs/hierarchy-scores.md)
- [MoSeS metric reconciliation](docs/moses-metric-reconciliation.md)
- [Subsequent observation contract](docs/moses-observation-contract.md)
- [Campaign success accounting](docs/moses-trajectory-sensitivity.md)
- [MoSeS archived-result reproduction](docs/moses-reproduction.md)
- [Development and checks](CONTRIBUTING.md)

Data live in a local SQLite database. Stdio uses one `local` principal. HTTP
requires a trusted authentication proxy; parsing its identity header is not
authentication. Read the [deployment limits](docs/deployment.md) before hosting.

## Origin and license

Extracted from the service and registry proposed in
[measure #83](https://github.com/JamesHWade/measure/pull/83) and
[measure #109](https://github.com/JamesHWade/measure/pull/109).
The [migration record](docs/migration.md) identifies the source revisions and
compatibility decisions. Code is licensed under [MIT](LICENSE). Packaged
[derived source-law reference data](src/measure_service/benchmarks/reference_data/README.md)
carry the author dataset's CC BY 4.0 attribution.
