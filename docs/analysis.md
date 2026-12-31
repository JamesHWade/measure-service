# Analysis methods

All numerical tools invoke the packaged R worker with bounded JSON input.
Results are stored with the method, input digest, backend versions, warnings
and code fingerprints. The initial checks use synthetic traces with known
expectations. They do not establish performance on every instrument or matrix.

## Preprocess any stored traces

`measurement_process_dataset` applies up to ten steps in order and saves the
result as a new dataset. The original does not change. Use the new dataset ID
with any analysis tool.

| Step | What it does |
| --- | --- |
| `trim`, `resample` | Keep an axis range; interpolate onto an even grid |
| `despike` | Replace isolated spikes |
| `baseline` | Subtract `ends`, `als`, `airpls`, `arpls`, `snip` or `polynomial` |
| `smooth` | Savitzky–Golay (needs the R package prospectr), moving average or median |
| `derivative` | First or second derivative by the axis |
| `normalize` | `area`, `sum`, `max`, `vector`, `snv` or `msc` |

For example, this corrects a drifting SEC baseline before
`measurement_analyze_sec`:

```text
{"title": "PS-100k, baseline corrected",
 "steps": [{"kind": "trim", "range": [8, 20]},
           {"kind": "baseline", "method": "ends"}]}
```

Each step is one `measure` recipe step. The response and the source record
include the equivalent R code, which reproduces the result in an R session. The
record also keeps the parent dataset ID and digest. Read it with
`measurement_read_source`. Signal units follow the steps: a derivative of `mV`
over `min` becomes `mV/min`, and an area-normalized trace becomes `1/min`.

Windows are in points and `spacing` is in axis units. `msc` compares traces, so
it needs at least two traces of one channel on one grid. No step chooses its own
settings; plot or inspect the result before relying on it.

## Chromatogram processing

`measurement_analyze_chromatogram` supports no baseline correction or asymmetric
least squares (ALS), followed by no smoothing or Gaussian smoothing. Peak
selection uses height, prominence and minimum distance. Observed areas use
trapezoidal integration with the selected local, global or no-baseline rule.
The stored result contains peaks and the processed trace.

The [chromatogram evidence workflow](chromatogram-evidence.md) links that result
to its raw trace, recorded processed grid, peak boundaries, settings and
provenance. Two read-only tools expose a manifest and bounded exact pages.
The local client verifies the complete document and can export HTML/SVG plus
JSON/CSV without repeating an analysis. Unavailable assignment, calibration and
deconvolution evidence stays explicit.

ALS and Gaussian smoothing use sample indices. `smoothing_sigma` is in sample
points; `min_distance` is in the declared axis unit. On irregular grids, the
physical width of index-based preprocessing varies and the service returns a
warning. Integration uses the elution axis. Inspect the trace, peak boundaries
and baseline assumptions before interpreting areas. A fit cannot establish
chemical identity.

## Peak quantitation

`measurement_quantify_peak` takes a stored chromatogram analysis, one of its
peak IDs and caller-supplied response standards. The fit is linear with an
optional zero intercept and weighting of none, `1/x` or `1/x2`. At least three
distinct concentration levels are required. Inverse-concentration weights
require strictly positive concentrations. The fitted slope must be positive
and finite.

The caller declares the analyte identity and that standards and the unknown
use comparable integration, response units and detector conditions. Output
includes concentration, slope, intercept, fit diagnostics and the standard
range. Extrapolation produces a warning. Internal-standard correction,
dilution factors, LOD/LOQ calculations and uncertainty intervals are not
applied by this tool, even where an R backend has other validation functions.

To calibrate from a whole batch, with its blanks, QCs and dilution factors,
[quantify the batch](chromatogram-batches.md#quantify-the-batch).

## Touching peaks

By default the area between two touching peaks is cut at the valley, which
moves area from the smaller peak to its neighbour. For two Gaussian peaks with
areas 1.0 and 0.3 at resolution 1.0, the cut gives the small peak less than 0.2.

Set `overlap` to `gaussian`, or to `emg` for tailing peaks, to fit detected
peaks together. Correct the baseline first. For a joint fit,
`diagnostics.overlap_fit_r_squared` describes the fit to the whole trace.
A good fit cannot establish that the peak count is right.

Set `cluster_deconvolution` to `true` to fit groups of peaks independently.
Check each row's `cluster_id`, `fit_model_name`, `fit_r_squared` and
`area_basis`. Peaks in the same cluster share its fit quality. There is no
single trace fit in this mode, so `diagnostics.overlap_fit_r_squared` is null.
`diagnostics.fitted_peak_count` counts individual fitted peaks.

For example, a three-sample cluster can be too sparse to fit beside a
well-sampled peak. The first peak keeps its `observed_signal` area within
its bounds, a warning and null fit quality. The second keeps its
`fitted_component` area over the measured axis, including tails beyond
its bounds. Both areas have units of signal times axis, such as mAU·min.
Check that the area bases are comparable before calibration.

## Relative SEC

`measurement_analyze_sec` requires a trace marked `SEC` with time in `min` or
volume in `mL`. The caller supplies standards in g/mol, their locations and a
standard description, and explicitly asserts that the input is baseline
corrected and proportional to weight concentration.

The backend fits log10 molecular weight against elution location using a
linear, quadratic or cubic calibration. Those choices require at least two,
three or four distinct locations, respectively. Integration range boundaries
select existing sampled points; boundary values are not interpolated. At least
two usable positive-weight points are needed.

Leave `integration_range` null to integrate where the signal rises above
detector noise. This needs a `measure.sec` with a noise-aware
`step_sec_integration_window()`; an older one uses the whole trace. The result
states the limits in `diagnostics.integration_range` and how they were chosen in
`diagnostics.integration_range_source`: `declared`, `automatic` or
`whole_trace`. A solvent peak above noise counts as signal, so declare limits
that leave it out.

The default `extrapolation` of `none` refuses signal outside the standards.
`linear` and `warn` extend the calibration. A small area far beyond the largest
standard can then multiply Mz many times over. Prefer more standards or
narrower limits, and read the warnings, which give the extrapolated share.

`diagnostics.uncertainty` holds standard uncertainties from the calibration fit
and white detector noise when the installed `measure.sec` supplies them. It
leaves out baseline placement, integration limits, band broadening and polymer
mismatch.

Output includes relative Mn, Mw, Mz, peak molecular weight, dispersity,
calibration diagnostics and a distribution. These depend on the supplied
standards, detector response and integration domain. They are not absolute
molecular weights, a universal calibration or a light-scattering fit.

`measurement_compare_sec` compares two to eight distinct stored SEC analyses
against the first. It reports numeric deltas, warnings and equality checks for
method digests, installed R-code fingerprints, and detector/channel/unit
metadata. Matching flags do not prove equivalent samples or instrument
conditions, and deltas do not establish statistical significance.

## Provenance and interpretation

Each saved analysis records SHA-256 digests of normalized input, method and
worker code, plus the original text digest when available. Backend metadata
include the R version, selected package versions (`measure`, `measure.sec`,
`recipes` and `Matrix`), and MD5 fingerprints of the installed `measure` and
`measure.sec` code, including compiled libraries. Matrix supplied the sparse ALS
solve before `measure` compiled its own; fresh capability responses and analyses record its installed
version when available. An unavailable package
is recorded as `null`; this metadata does not require a particular version or
make Matrix an additional service admission check for older backends.
Historical records retain their original metadata, including absent Matrix
entries. Optional operator-declared source revisions are recorded separately.

These fingerprints help distinguish builds; they are not a complete dependency
lock, software bill of materials, authentication proof or validation record.
Warnings and assumptions remain part of the scientific result. The
`qualification: experimental` field describes implementation status. The
`artifact: true` field is a client display hint; it does not upload a file or
create a managed asset.

## SEC-MALS concentration

Supply a baseline-corrected mass concentration trace with `signal_unit` of
`mg/mL` or `g/mL` and separate, aligned scattering traces. Convert raw
detector responses to concentration before calling `measurement_analyze_sec_mals`.
The method takes its concentration unit from the trace. If you also supply
`concentration_unit`, it must agree. The returned method records the effective
unit. An absent or unsupported trace unit stops the analysis before fitting.

For calibrated traces, the R pack propagates systematic errors and random
detector and angular noise through the fitted slices. The combined relative
Mw budget equals the standard uncertainty divided by Mw. A calibration error
cancels in dispersity only when it scales Mn and Mw equally. With an older
pack that lacks this breakdown the budget is null and the notes say so.
Supply calibration constants to calculate absolute averages and uncertainty.
The service rejects uncalibrated traces before calling R.
