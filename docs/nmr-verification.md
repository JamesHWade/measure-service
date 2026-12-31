# Chemically grounded NMR structure verification

`measure-service` exposes an optional, opt-in `nmr` MCP tool group backed by
the isolated `measure_methods.nmr` engine and `measure_service.nmr_worker`
sidecar. Any MCP client or multi-agent workflow can submit candidate molecular
structures alongside a molecular formula, solvent, and 1D 1H/13C peak lists to
run deterministic chemistry gates, zero-offset forward NMR simulation,
localized isomer parity audits, and prospective 2D correlation predictions
while persisting immutable provenance in SQLite.

## Pairing owned spectra

Use the same specimen ID and solvent for linked 1H and 13C spectra. A
conflicting ID or a pair with just one ID stops the request before scoring
or recording an evaluation. Original 1D verification still accepts a legacy
pair when both IDs are absent. Both remain unknown in provenance. Multimodal
verification, diagnosis, refinement and consensus require identified pairs.
Existing evaluations remain readable with their recorded revisions and links.

## Architecture and package boundary

The NMR verifier follows the same isolation boundary as the optional BO-MCP
adapter (`optimizer_backend.py`) and the bundled `measure_methods` package:

- **`measure_methods.nmr`** (`src/measure_methods/nmr/`): independent of MCP,
  SQLite, HTTP, and R. Owns stoichiometry and exact boron-aware IHD, the
  17-solvent parameter table and five-regime H/D exchange policy, 25
  deterministic RDKit gates (19 constitutional and 6 stereochemical), guarded
  explicit-H and Mislow-Raban carbon/proton diastereotopic topicity perception,
  Boltzmann-weighted 3D conformers with 90-degree aromatic rotor resets, forward
  1D shift simulation, coordinate-locked 2D correlation synthesis (`COSY`,
  edited `HSQC`, `HMBC`, and Boltzmann `<r^-6>^(-1/6)` `NOESY`), stoichiometry-bounded
  Hungarian peak alignment, `rdFMCS` localized divergence parity, and open-world
  Student-t confidence tiers.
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

From a source checkout, install the optional RDKit/SciPy extra into the service
or dedicated sidecar environment. The tools are in the opt-in `nmr`
[tool group](tool-catalog.md#tool-groups):

```sh
python -m pip install '.[nmr]'
# Optional pure-PyTorch 3D SE(3)-equivariant NMRNet forward engine (MPS/CUDA/CPU)
python -m pip install '.[nmr,nmr-neural]'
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
4. `measurement_nmr_import_evidence_bundle`: atomically ingests a digest-pinned
   `measure-nmr-evidence/1` JSON handoff bundle emitted by R
   `measure::measure_export_nmr_evidence()`, validating strict `specimen_id`
   consistency across every nested 1D spectrum and 2D plane before writing all
   records inside a single SQLite transaction while preserving upstream
   `source_bundle_sha256` and `source_sha256` digests.
5. `measurement_nmr_export_report`: renders a self-contained zero-dependency
   offline HTML verification audit report (mirror spectra, diagonal parity
   plots, measured 1D window Lorentzian SVGs, 2D verification maps, neural
   checkpoint SHA-256 provenance, and linked evidence digests) directly from an
   owned 1D (`nmr_eval_*`) or multimodal (`nmr_mm_*`) evaluation, enforcing
   owner isolation and spectrum/specimen linkage on any attached comparison or
   window inspections.

## Atom-localized residual critique and closed-loop structural refinement

Two additional `nmr` tools turn verification residuals into actionable
chemistry-guided structural refinement without an internal LLM or any web
lookup:

1. `measurement_nmr_diagnose_residuals`: computes atom-localized 1H/13C
   residuals (carrying 5-fold `epistemic_std_ppm` plus molecule-level
   `ood_diagnostics` under `sota_5fold`), multiplicity conflicts, edited-HSQC
   `CH/CH3` versus `CH2` phase conflicts, unmatched 2D HSQC/HMBC/NOESY
   cross-peaks, HRMS mass/isotope conflicts, and FTIR/Raman band conflicts,
   emitting prioritized refinement hypotheses.
2. `measurement_nmr_refine_candidates`: runs a deterministic multi-round beam
   search (verify, diagnose localized mismatches, enumerate formula-preserving
   constitutional and stereochemical neighbors—aromatic/heterocyclic ring
   positional swaps, pairwise ring-substituent exchanges, cross-ring substituent
   migrations, aza-heteroarene nitrogen walks, 5-membered azole/benzazole
   heteroatom walks, aromatic and alicyclic fused-bicycle attachment walks,
   linear/angular fused-ring annulation shifts, heterocyclic N-alkyl shifts,
   ring carbonyl/heteroatom rearrangements, multi-ring linker flips covering
   sulfonamides/sulfonates/carbamates/methylene-heteroatoms/chalcones,
   ester/amide/hydrazone/imine orientation flips, alkyl branching rearrangements,
   carbonyl/heteroatom slides, and `(R)/(S)`/`(E)/(Z)` stereoisomers—and
   re-verify) while preserving round-by-round lineage and strict `specimen_id`
   linkage. Unmatched 2D HSQC/HMBC and NOESY cross-peaks directly prioritize
   the corresponding multi-ring and stereochemical operators.
3. `measurement_nmr_consensus_rank`: aggregates multi-agent elucidation pools at
   the canonical Level-1 connectivity (`inchikey_14`) level, pairing Layer-2
   verification (`sota_5fold` or `physics_fallback`) with six-axis spectroscopic
   pattern scoring (`E_pat`: symmetry, hybridization, spin/J, polarization,
   general graph-topological `S(5)`/`S(6)` intramolecular H-bond and labile
   proton consistency, and 2D/stoichiometry parity), 13C epistemic
   out-of-distribution (`OOD`) inverse-variance calibration, motif-gated
   rotamer-aware 13C sp2 doublet handling (enabled only for candidates bearing
   a slow-rotation amide/carbamate/urea/hydrazone/enaminone motif), guarded
   Stage-1 consensus voting (`SP1` + `Psi`), and automatic Deeper Search
   escalation diagnostics. Hard constitutional gates remain strictly
   non-overridable by consensus votes.
4. **Automatic qualitative 2D follow-up recommendations**: whenever
   `measurement_nmr_verify_candidates`, `measurement_nmr_verify_multimodal`, or
   `measurement_nmr_consensus_rank` flags an `ambiguous`/`underdetermined` tier
   or escalation with two or more valid contenders, it attaches a compact
   `prospective_2d_followup` payload (synthesized directly from the already-predicted
   1D shifts with zero redundant neural inference, excluding any 2D experiments
   already acquired). These discriminators are explicitly marked
   `observed_measurement: false` and `qualitative_only: true` — they highlight
   predicted `HMBC`/`HSQC`/`NOESY`/`COSY` cross-peaks, tolerances, solvent,
   engine, and warnings without fabricating calibrated detection probabilities
   or posteriors, and explain the limitation without inventing a preferred
   experiment when the leading candidates have no distinguishing 2D predictions
   within tolerance (including enantiomeric pairs in achiral solvents).
5. **Conformer parity and prochiral alignment**: 3D Boltzmann conformer
   generation canonicalizes SMILES atom order and enantiomer parity (`L == D` in
   achiral solvents via exact `z -> -z` reflection) and aligns prochiral
   `CH2`/`NH2` and geminal `-CH(CH3)2`/`-C(CH3)2-` tetrahedral parity across
   conformers so `pro-R` and `pro-S` environments are never scrambled during
   Boltzmann averaging.
6. **Expanded 10-fold multi-task ensemble (`sota_10fold`) and first-principles
   DFT GIAO OOD recalibration**: in addition to `physics_fallback` and
   `sota_5fold` (dedicated 5-fold `H`/`C` NMRNet checkpoints), downloading the
   open-license Zenodo `19142375` multi-task `All` ensemble
   (`scripts/download_nmrnet_weights.py --nuclei H C All`) unlocks
   `engine="sota_10fold"`, which pools the 5 dedicated single-nucleus folds with
   the 5 joint multi-task `All` folds so per-atom `epistemic_std_ppm` captures
   both within-ensemble variance and cross-task disagreement on OOD heterocycles
   (strict fail-closed when `All` is absent). For high-epistemic-std OOD
   candidates (e.g., cyclic guanidines/imines or sterically shielded protecting
   groups), `measure_methods.nmr.dft_calibration` provides verified CHESHIRE
   linear-scaling presets (`mPW1PW91/6-311+G(2d,p) SMD(CHCl3)`), Boltzmann
   multi-conformer shielding averaging, ORCA/Gaussian GIAO input deck export and
   shielding table parsers, and `recalibrate_simulation_with_dft_shieldings()`
   for targeted `ood_only` or `full` recalibration with coordinate-locked 2D
   updates (`observed_measurement: false`).

### Tiered automation: deterministic-first, single-agent default, selective escalation

Running a five-agent LLM ensemble on every spectrum is token-heavy and
unnecessary for routine analytical work. The workflow is intentionally designed
in three progressively heavier tiers so day-to-day NMR analysis stays fast,
reproducible, and useful without heavy agent orchestration:

1. **Tier 0 (zero-agent deterministic pipeline)**: raw Bruker FID / 2D HSQC
   processing in R `measure` (`exact_phase`, `arpls`, rigid scalar referencing),
   digest-pinned bundle import (`measurement_nmr_import_evidence_bundle`),
   bounded Lorentzian deconvolution (`measurement_nmr_inspect_window`), 25 RDKit
   gates, `sota_5fold` / `sota_10fold` 1D/2D/MS/IR verification, atom-localized
   residual critique (`measurement_nmr_diagnose_residuals`), deterministic
   closed-loop refinement (`measurement_nmr_refine_candidates`), and offline
   HTML audit reports. Handles routine confirmation, regioisomer/diastereomer
   resolution, and multimodal elucidation (`30/30` 1D-only, `30/30` multimodal,
   `30/30` de novo seed recovery, and `0/3` false-assignment negative controls
   under `sota_10fold`; `29/30` across 1D/multimodal/critic under `sota_5fold`)
   with zero LLM calls.
2. **Tier 1 (single-agent + deterministic verifier, default for unknown de novo
   1D-only elucidation)**: one chemist agent iterates against the offline
   verifier, residual critic, and formula-preserving mutator. Because the
   deterministic verifier and mutator absorb most of the search burden, a single
   agent already resolves the large majority of hard open-literature 1D-only
   unknowns (and 2D HSQC/HMBC or HRMS/IR eliminates ambiguity far more cheaply
   than multiplying LLM calls).
3. **Tier 2 (selective multi-agent escalation, opt-in)**: only when
   `measurement_nmr_consensus_rank` flags concrete blind escalation triggers
   (low Layer-2 score, unmatched 13C resonances, or high 13C OOD epistemic
   variance with a tight runner-up margin) does an external orchestrator need to
   invoke additional independent proposers and pool votes via `SP1` + `Psi`.

When `sota_5fold` supplies per-resonance 5-fold epistemic uncertainty
(`epistemic_std_ppm`), both 1H and 13C candidate diagnostics expose
heteroscedastic inverse-variance weighting (`weighted_mae_ppm`) combining
ensemble epistemic variance with textbook solvent/exchange variance on labile
`-OH`/`-NH`/`-COOH` protons (1H) and base chemical-shift variance (13C) while
continuing to report raw unweighted `mae_ppm`, `rmse_ppm`, and
`max_abs_error_ppm`.

## Example workflows and frozen benchmarks

Run the bundled local examples and frozen blind evaluations:

```sh
python examples/nmr_verification.py
python examples/nmr_1d_closed_loop.py
python examples/nmr_multimodal_elucidation.py
python examples/nmr_raw_fid_to_structure.py
python scripts/evaluate_nmr_multimodal.py
python scripts/evaluate_nmr_20compound_benchmark.py --suite 30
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
`examples/nmr_raw_fid_to_structure.py` runs end-to-end from a
`measure-nmr-evidence/1` bundle (either standalone synthetic Lorentzian trace
or live via `--measure-repo` invoking R `measure::measure_read_bruker_fid()`,
`measure::measure_process_nmr_fid()`, `measure::measure_read_bruker_2d()`, and
`measure::measure_export_nmr_evidence()`) through 1D window deconvolution,
append-only peak revision, and closed-loop structural refinement starting only
from a wrong regioisomer seed.
`scripts/evaluate_nmr_multimodal.py` runs the frozen blind comparison of
1D-only versus 1D plus measured 2D versus specimen-linked NMR plus MS/IR with
paired Wilson 95% confidence intervals and negative controls.
`scripts/evaluate_nmr_20compound_benchmark.py` runs the 20-compound
constitutional suite (`--suite 20`), the 10-compound 3D stereochemical /
diastereomer / terpene suite (`--suite stereo`), or the combined 30-compound
unique blind benchmark (`--suite 30`) plus 3 hard negative controls comparing
`physics_fallback` against `sota_5fold` across forward shift MAE, 1D-only
ranking, multimodal 1D+2D+MS+IR elucidation, and de novo closed-loop critic
recovery from wrong isomer seeds.

## Choosing an experiment blind

[One synthetic example](blind-measurement-step.md) states how often each 2D experiment
would point to each structure, checks that another program's choice was approved and
opens that plane only.

## Number of carbon lines

A 13C spectrum shows one line for each distinct carbon, so its line count is
evidence about symmetry. A 1,4-disubstituted benzene ring gives four ring lines
and its 1,2 and 1,3 isomers give six. Each line of disagreement costs a
candidate 4 points, up to 20. Predicted lines inside `excluded_13c_intervals`
are not counted, and each F or P atom allows four extra lines for coupling.

The shift error alone does not capture this. It averages only the matched lines,
so a candidate with too many distinct carbons can drop its worst ones.

`scripts/evaluate_nmr_carbon_count.py` ranks measured nmrshiftdb2 spectra against
positional isomers, using 13C shifts and the `physics_fallback` engine:

| Spectra | Count | Chance | Without line count | With it |
| --- | --- | --- | --- | --- |
| 6–22 heavy atoms | 681 | 27% | 39% | 52% |
| 23–40 heavy atoms, not used in tuning | 133 | 24% | 22% | 43% |
| 23–40, one line removed from each | 133 | 24% | 23% | 41% |
| 23–40, one impurity line added to each | 100 | 25% | 27% | 41% |

The penalty was chosen on half of the first row. More than half of the positional
isomers are still ranked wrongly, so treat a first place from 13C shifts alone as
a lead. The spectra come from assigned shifts, which are tidier than a raw peak list.

## Scope limits

- Public literature benchmarks such as the 20-compound set in Tavassol et al.
  (`arXiv:2612.28288v2`) are small (`n = 20`) and draw from open-access
  PubMed Central articles, so runtime isolation prevents lookup during
  verification but cannot exclude prior model pretraining exposure.

## Conformer coverage

Boltzmann weights use only converged conformers with finite energies from the
selected force field (MMFF94s, or UFF when MMFF parameters are unavailable).
The embedding path records reduced coverage and counts of exceptions,
nonconverged minimizations and nonfinite energies. If none qualify, conformer
generation fails before weighting. A smaller ensemble may miss relevant states.
