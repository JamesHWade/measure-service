# Roadmap

The [scope table](../README.md#current-scope) lists what ships today. This page
covers what remains. The service does not claim feature parity with MoSeS or
MOCCA2. The detailed
[capability audit in measure #105](https://github.com/JamesHWade/measure/issues/105)
maps the manuscript, supplement and source findings to the existing issues.
Those scientific findings remain the reference. Service work is tracked here;
backend and scientific-audit issues remain in the R repositories.

## Planning the next measurement

The [measurement planning proposal](measurement-planning.md) starts with a
read-only replay of the evidence behind a decision. In an externally planned
study the planner owns the campaign, proposals, resource limits and stopping
rule. This service retains attempts, actual conditions, analytical results and
their uncertainty. The local synthetic benchmark remains independent.

## Next service increments

| Increment | Deliverable | Acceptance evidence | Existing planning |
| --- | --- | --- | --- |
| Independent package | Installed MCP service, packaged worker, executable examples and explicit deployment limits | Wheel installation outside the checkout; contract and R integration tests; Air/Jarl checks | [#1](https://github.com/JamesHWade/measure-service/issues/1), [#2](https://github.com/JamesHWade/measure-service/issues/2) |
| BO adapter | Negotiate planner capabilities and inspect an exact campaign revision and evidence snapshot without writing | Preserve origin, failures and censoring while leaving campaign state and budget unchanged | [#3](https://github.com/JamesHWade/measure-service/issues/3), [#93](https://github.com/JamesHWade/measure/issues/93), [#6](https://github.com/JamesHWade/measure-service/issues/6) |
| Durable campaign loop | Bind an external action to an owned design, attempt, analysis, snapshot and planner receipt | Reconcile a lost acknowledgement once and distinguish a corrected analysis from a new attempt | [#4](https://github.com/JamesHWade/measure-service/issues/4), [#7](https://github.com/JamesHWade/measure-service/issues/7) |
| Data and batch infrastructure | Authenticated asset ingestion, bounded jobs and campaign snapshots | Ownership checks on every artifact link; stable snapshot contents; restart/cancellation behavior documented and tested | [#87](https://github.com/JamesHWade/measure/issues/87), [#11](https://github.com/JamesHWade/measure-service/issues/11), [#107](https://github.com/JamesHWade/measure/issues/107) |
| Evidence views | Inspectable methods, traces, assignments, warnings and exportable lineage | Trace an exported objective back to exact input, analysis and outcome revisions | [#10](https://github.com/JamesHWade/measure-service/issues/10) |
| NMR experiment choice | Return predicted observables, detectability and limitations for each hypothesis and action | Check calibration on hidden planes and compare with a fixed order and stopping | [#175](https://github.com/JamesHWade/measure-service/issues/175) |
| Sparse acquisition replay | Reveal feasible blocks under a shared time limit | Compare decision quality and time with fixed schedules on held-out data | [#176](https://github.com/JamesHWade/measure-service/issues/176) |
| Optional execution adapters | Device-specific command/observation adapters kept separate from scientific methods | Simulator/fake-device tests followed by named instrument qualification; no claim based only on a mock | [#9](https://github.com/JamesHWade/measure-service/issues/9) |
| Cross-technique decisions | After paired validation, test when to add Raman to FTIR | Compare with both fixed strategies at matched coverage and account for failed acquisitions | [#136](https://github.com/JamesHWade/measure-service/issues/136) |

The [bounded synthetic campaign loop](campaign-runtime.md) now records exactly
which immutable outcomes produced each suggestion. Its optional BO-MCP adapter
fits the optimizer from the ordered consumed evidence on each call; the service
retains proposals, consumption IDs and retry receipts. It supports a declared
two-coordinate isocratic domain, shared initialization, random and scalar-GP
policies, one pending evaluation and full-budget accounting. Generic parameter
spaces, asynchronous batches and richer BO strategies remain roadmap work.

The [observation boundary](observation-evidence.md) now supplies predeclared
analyte requirements, evidence-bound analytical acceptance and immutable
snapshot membership. Its three-valued decisions preserve missing measurements
and keep source fidelity separate from physical origin. The synthetic loop can
propose methods and consume exact producer-bound snapshots; it does not fit a
physical retention model or qualify instrument observations.

The [ideal retention reference](retention-predictions.md) now evaluates explicit
coefficient/geometry declarations against constant-flow inlet programs. Its
source/unit audit and independent numerical checks qualify this bounded
reference. They do not fit model parameters, reconstruct source peak widths,
establish measured clock delays, qualify signals/instruments or complete a
fresh optimizer comparison.

The [Gaussian latent producer](gaussian-observation-producer.md) adds a bounded
reference path from declared synthetic widths and retained ideal predictions to
generated result records. It preserves censored cohorts and unavailable
singleton resolution and binds analytical evidence to the exact stored producer
run. Its numerical qualification does not fit physical widths or qualify a
processed-signal producer. A declared matched protocol and exact
optimizer-consumption loop now support bounded synthetic campaign comparisons;
the broader noisy-signal and physical paths remain separate.

The [MoSeS archive replay](moses-reproduction.md) supplies the first real-data
benchmark layer: verified source records, recomputed raw metrics, complete
cohort accounting and stored-score trajectories. The separate scalar-score
qualification evaluates versioned hierarchy rules and exposes source-input
discrepancies and hard-threshold disagreements. It does not supply a fresh
optimizer comparison or qualify the signal-processing and instrument paths.

A broader adapter still needs caller-provided numeric/categorical spaces,
objective directions and units, general constraints and additional supported
backend routes. The first synthetic profile only consumes complete generated
observations, preserving censoring and analytical unknowns separately from its
declared source utility. Multi-fidelity policies, scheduling and richer
diagnostics need their own replay/recovery evidence.

## Separations coverage

This table assigns work to the layer that should own it. Names such as LC and
MS packs describe proposed boundaries; no new technique package is implied to
exist merely because it appears here.

| Area | Backend responsibility | Service responsibility | Existing planning |
| --- | --- | --- | --- |
| Scalar LC, GC and CE | Peak/batch methods, response calibration and method-specific QC | Import mappings, bounded operations and complete evidence | [#84](https://github.com/JamesHWade/measure/issues/84) |
| SEC/GPC | Correct calibration, integration, relative/absolute models and detector assumptions | Shipped: relative SEC and [SEC-MALS averages](analysis.md#sec-mals-concentration). Remaining: comparison across the two methods | [measure.sec #61](https://github.com/JamesHWade/measure.sec/pull/61) |
| DAD and MOCCA2 | Baseline/peak processing, spectral deconvolution, purity and concentration methods with reference cases | Shipped: [array reads, deconvolution and purity checks](dad-plane.md). Remaining: stored results with fitted components beside the raw plane, and qualification on real samples | [#88](https://github.com/JamesHWade/measure/issues/88) |
| LC-MS and GC-MS | Spectral data, extraction, annotation and detector alignment | Shipped: [centroid XIC with source rows](ms-trace-evidence.md). Remaining: annotation, GC-MS and larger acquisitions | [#85](https://github.com/JamesHWade/measure/issues/85), [#99](https://github.com/JamesHWade/measure/issues/99) |
| Cross-run identity | UV/MS/rank/area matching, correspondence graphs and ambiguous assignments | Shipped: [matching by retention and UV spectra](peak-correspondence.md). Remaining: MS evidence, stored assignments and correction history | [#98](https://github.com/JamesHWade/measure/issues/98) |
| Retention models | LSS/QSS/Neue–Kuss, transport/width models, fitting and identifiability checks | Named model profiles, training snapshots and simulator provenance | [#100](https://github.com/JamesHWade/measure/issues/100), [#108](https://github.com/JamesHWade/measure/issues/108) |
| Chromatography objectives | Resolution, analyte count, runtime, feasibility and method constraints | Versioned extraction rules and objective-to-evidence links | [#92](https://github.com/JamesHWade/measure/issues/92), [#93](https://github.com/JamesHWade/measure/issues/93) |
| Cost-aware multi-fidelity BO | Qualified simulation and discrepancy diagnostics | Report actual costs and simulator lineage for planner decisions and physical-data refits | [#13](https://github.com/JamesHWade/measure-service/issues/13) |
| Exchange and native inputs | Explicit readers/writers and unit-aware gradient models | Authenticated ingestion and round-trip provenance | [#107](https://github.com/JamesHWade/measure/issues/107) |
| Knowledge-guided diagnostics | Scientific failure modes and interpretable model diagnostics | Evidence-backed suggestions with stated assumptions | [#8](https://github.com/JamesHWade/measure-service/issues/8) |
| Benchmarks and demonstrations | Ground truth, representative mixtures and reference tolerances | Replayable campaign records, baselines and complete failures | [#5](https://github.com/JamesHWade/measure-service/issues/5), [#12](https://github.com/JamesHWade/measure-service/issues/12) |

An [offline study](lc-method-discovery-results.md) tested whether searching over
gradient structures beats tuning fixed ones. It did not meet its declared limit,
so no structure search is planned for the service. A
[follow-up](lc-fixed-shape-results.md) found that adding the shape it used most
to the fixed families did not help either. The
[design proposal](inverse-measurement-design.md) records what would reopen it.

Native NPZ persistence, mzML exchange and a usable mzML reader are separate
capabilities. Analytical target-method development and preparative fraction
collection are also separate claims. The source audit records paper/code
protocol and unit discrepancies in
[#108](https://github.com/JamesHWade/measure/issues/108); named benchmark
profiles must resolve those discrepancies before claiming reproduction.

## Completion criteria

A roadmap item is complete when its public contract, executable example,
reference data/tolerances, provenance and failure behavior are documented and
tested. Local synthetic tests establish only the behavior they exercise.
Real-instrument and manuscript-reproduction claims need named datasets,
protocol versions, baselines and reported limitations. A merged adapter or
matching function name is not evidence of scientific equivalence.

The source references are the
[MoSeS manuscript](https://chemrxiv.org/doi/pdf/10.26434/chemrxiv.15008042/v1?redirectToLatest=false),
[its supplement](https://chemrxiv.org/action/downloadSupplement?doi=10.26434%2Fchemrxiv.15008042%2Fv1&file=lcbo_si_aug26.pdf),
[MoSeS repository](https://gitlab.com/aspuru-guzik-group/self-driving-lab/instruments/moses),
[lcbo code](https://github.com/fsk-lab/lcbo) and
[MOCCA2 code](https://github.com/bayer-group/MOCCA).
The full audit identifies the reviewed versions; this document does not claim
that unreviewed upstream revisions have identical behavior.
