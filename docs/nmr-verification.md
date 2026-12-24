# Chemically grounded NMR structure verification

`measure-service` exposes an optional, opt-in `nmr` MCP tool group backed by
the isolated `measure_methods.nmr` engine and `measure_service.nmr_worker`
sidecar. Any MCP client or multi-agent workflow can submit candidate molecular
structures alongside a molecular formula, solvent, and 1D 1H/13C peak lists to
run deterministic chemistry gates, zero-offset forward NMR simulation,
localized isomer parity audits, and prospective 2D correlation predictions
while persisting immutable provenance in SQLite.

## Architecture and package boundary

The NMR verifier follows the same isolation boundary as the optional BO-MCP
adapter (`optimizer_backend.py`) and the bundled `measure_methods` package:

- **`measure_methods.nmr`** (`src/measure_methods/nmr/`): independent of MCP,
  SQLite, HTTP, and R. Owns stoichiometry and exact boron-aware IHD, the
  17-solvent parameter table and five-regime H/D exchange policy, 25
  deterministic RDKit gates (19 constitutional and 6 stereochemical), guarded
  explicit-H topicity perception, boltzmann-weighted 3D conformers with
  90-degree aromatic rotor resets, forward 1D shift simulation,
  coordinate-locked 2D correlation synthesis (`COSY`, edited `HSQC`, `HMBC`,
  `NOESY`), stoichiometry-bounded Hungarian peak alignment, `rdFMCS` localized
  divergence parity, and open-world Student-t confidence tiers.
- **`measure-service`**: installs cleanly with only `mcp` and `httpx`. Calls
  `python -m measure_service.nmr_worker` in an isolated subprocess
  (`MEASURE_NMR_PYTHON`, or the active interpreter when optional dependencies
  are installed) with single-threaded BLAS/OpenMP flags, strict byte and
  timeout bounds, SHA-256 request/response/source digests, and structured
  failure diagnostics.
- **MCP clients**: own candidate generation and multi-agent critique.
  `measure-service` runs no internal LLM orchestrator and performs no web or
  spectral-database lookup.

## Optional dependencies and forward engines

Install the optional RDKit/SciPy extra into the service or dedicated sidecar
environment:

```sh
pip install 'measure-service[nmr]'
# Optional pure-PyTorch 3D SE(3)-equivariant NMRNet forward engine (MPS/CUDA/CPU)
pip install 'measure-service[nmr,nmr-neural]'
python scripts/download_nmrnet_weights.py --nuclei H C
export MEASURE_NMR_CHECKPOINT_DIR="$HOME/.cache/measure-nmr/nmrnet"
```

Two forward engine routes are declared explicitly with zero silent fallback:

| Engine | Dependencies | Scope and qualification limits |
| --- | --- | --- |
| `physics_fallback` (default) | `rdkit`, `numpy`, `scipy`, `nmrsim` | Zero-weight rule- and 3D-physics-grounded shift estimator for smoke testing, gate certification, and structural checks. Does not claim neural-grade isomer accuracy. Open-world confidence tiers abstain honestly when residuals are wide. |
| `sota_5fold` | `torch` (`[nmr-neural]`) plus local stripped `weights_only=True` liquid-state NMRNet checkpoints (`doi:10.5281/zenodo.19142375`) | Pure-PyTorch 15-layer 3D SE(3)-equivariant pair-bias transformer (`UniMat` architecture, MIT code, CC-BY-4.0 weights) with zero `unicore`, `sklearn`, or CUDA dependencies. Runs on Apple Silicon MPS, CUDA, and CPU, exposing Boltzmann-averaged shifts and per-resonance 5-fold epistemic uncertainty (`epistemic_std_ppm`). Fails closed without silent fallback when `torch` or checkpoints are absent. |

## Observed evidence versus simulated predictions

Every `nmr` verification response explicitly declares
`"observed_measurement": false` and persists into dedicated `nmr_sessions`,
`nmr_evaluations`, and `nmr_comparisons` tables separate from owned raw
`datasets`, `acquisitions`, and `observations`.

Key scientific guardrails:

1. **Zero per-candidate rescaling (Guardrail 1)**: inverse verification and
   isomer comparisons strictly run with `apply_calibration = false`.
2. **Localized divergence auditing (Guardrail 2)**: `measurement_nmr_compare_isomers`
   strips the `rdFMCS` conserved core plus a 1-bond shell and reports
   `mae_diagnostic_ppm`, `mae_global_ppm`, and `dilution_ratio` so local
   regioisomer errors are not diluted across large shared scaffolds.
3. **Symmetry, overlap, and exchange reconciliation (Guardrail 3)**: accidental
   13C overlap and protic H/D exchange in `CD3OD`, `D2O`, or `TFA-d` are
   handled explicitly without naive peak-count rejection.
4. **Honest abstention and stereochemical disclosure**: single-stereocenter
   enantiomeric pairs in achiral solvents are explicitly labeled
   `ENANTIOMERIC_PAIR` (identical shifts in achiral solvents). Unsupported
   solvents outside the 17-solvent registry are flagged without coercing to
   `CDCl3`. Absence of 13C peaks activates `1H`-only mode with confidence
   capped at `85.0`.

## Owned 1D spectra and bounded ppm-window re-inspection

Verification sessions can link directly to owned 1D spectra stored in
`nmr_1d_spectra`, `nmr_peak_revisions`, and `nmr_window_inspections` (kept
distinct from simulated verification runs in `nmr_evaluations`):

1. `measurement_nmr_register_1d_spectrum`: persists an owned 1D 1H or 13C trace
   (`observed_measurement: true`), spectrometer frequency, solvent, processing
   settings, optional parser declaration, excluded solvent intervals, SHA-256
   digests, and an initial peak-list revision.
2. `measurement_nmr_inspect_window`: slices a bounded ppm interval from the
   owned trace, masks excluded solvent intervals as `null` without silent
   bridging, flags flat-top saturation, and fits a multi-component Lorentzian
   deconvolution with residuals.
3. `measurement_nmr_revise_peaks`: records an append-only peak-list revision
   linked to the parent revision and inspected window while preserving every
   prior revision and failed verification attempt in SQLite history.
4. **Mixture and unexplained-resonance warnings**: extra high-SNR resonances
   outside declared excluded intervals surface as explicit mixture or impurity
   warnings rather than being silently dropped.

## Measured 2D correlation planes and specimen-linked MS/IR constraints

Single-modality 1D NMR elucidation requires a known molecular formula and stops
at suggesting a follow-up 2D experiment. Three additional `nmr` tools connect
owned measured 2D correlation planes and specimen-linked orthogonal analytical
modalities:

1. `measurement_nmr_register_2d_plane`: persists an owned measured 2D NMR plane
   (`COSY`, multiplicity-edited `HSQC`, `HMBC`, or `NOESY`) linked to an
   explicit `specimen_id` (and optional `aliquot_id`), preserving sign
   conventions (`edited_ch_pos_ch2_neg`, `edited_ch_neg_ch2_pos`,
   `phase_sensitive`, `unsigned`) and SHA-256 digests.
2. `measurement_nmr_register_modality_evidence`: persists specimen-linked
   HRMS (`ms_hrms`: exact adduct m/z, `M+1`/`M+2` isotope ratios, co-eluting
   impurity ions) or vibrational (`ftir`/`raman`: diagnostic functional-group
   bands) evidence, keeping explicit `missing` or `failed` acquisition states
   distinct from measured absence.
3. `measurement_nmr_verify_multimodal`: scores candidates jointly across 1D
   NMR, measured 2D cross-peaks (including edited-HSQC `CH/CH3` versus `CH2`
   phase sign), exact-mass formula constraints, and FTIR/Raman functional-group
   gates. Strict `specimen_id` linkage is enforced across every artifact:
   sharing a `material_label` across two distinct specimens never auto-pairs
   them, cross-owner links are rejected, and missing or failed acquisitions
   remain neutral.

## Example workflows and frozen benchmark

Run the bundled local examples and frozen blind multimodal evaluation:

```sh
python examples/nmr_verification.py
python examples/nmr_1d_closed_loop.py
python examples/nmr_multimodal_elucidation.py
python scripts/evaluate_nmr_multimodal.py
```

`examples/nmr_verification.py` exercises candidate validation, verification,
pairwise `rdFMCS` isomer comparison, and prospective 2D discriminators.
`examples/nmr_1d_closed_loop.py` demonstrates registering an owned 1D 1H
spectrum, catching a peak-picking overlap artifact via bounded ppm-window
Lorentzian deconvolution, recording an append-only peak revision, re-verifying
with preserved history, and writing an offline HTML report that embeds the
measured 1D window and Lorentzian fit SVG.
`examples/nmr_multimodal_elucidation.py` links synthetic textbook-shift
Ibuprofen edited-HSQC cross-peaks, HRMS `[M-H]-` exact mass, and FTIR
functional-group bands to resolve formula and isomer structure without assuming
a prior formula.
`scripts/evaluate_nmr_multimodal.py` runs the frozen blind comparison of
1D-only versus 1D plus measured 2D versus specimen-linked NMR plus MS/IR with
paired Wilson 95% confidence intervals and negative controls.

## Scope limits

- Public literature benchmarks such as the 20-compound set in Tavassol et al.
  (`arXiv:2612.28288v2`) are small (`n = 20`) and draw from open-access
  PubMed Central articles, so runtime isolation prevents lookup during
  verification but cannot exclude prior model pretraining exposure.
