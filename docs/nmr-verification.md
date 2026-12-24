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
```

Two forward engine routes are declared explicitly with zero silent fallback:

| Engine | Dependencies | Scope and qualification limits |
| --- | --- | --- |
| `physics_fallback` (default) | `rdkit`, `numpy`, `scipy`, `nmrsim` | Zero-weight rule- and 3D-physics-grounded shift estimator for smoke testing, gate certification, and structural checks. Does not claim neural-grade isomer accuracy; open-world confidence tiers abstain honestly when residuals are wide. |
| `sota_5fold` (reserved) | Planned neural adapter for public Zenodo NMRNet checkpoints (`doi:10.5281/zenodo.19142375`) | Reserved engine name, not yet implemented in this release. `measurement_nmr_capabilities` reports `sota_5fold_available: false` and calls requesting `sota_5fold` fail closed without silent fallback. |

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

## Example workflow

Run the bundled local example using a temporary SQLite store and the `nmr` tool
group:

```sh
python examples/nmr_verification.py
```

The script calls `measurement_nmr_capabilities`, `measurement_nmr_validate_candidates`,
`measurement_nmr_verify_candidates`, `measurement_nmr_compare_isomers`,
`measurement_nmr_predict_2d_discriminators`, and `measurement_nmr_get_session`,
and writes a self-contained offline HTML comparison report with inline SVG
mirror spectra and diagonal parity plots.

## Scope limits and roadmap

- This increment verifies peak lists and candidate structures only.
- Linking verification to owned processed 1D spectra and raw FIDs with bounded
  ppm-window re-inspection is tracked in issue #146 (following upstream 1D NMR
  milestones in `measure`).
- Measured 2D correlation plane verification and specimen-linked LC-MS/IR
  multimodal constraints are tracked in issue #145.
- Public literature benchmarks such as the 20-compound set in Tavassol et al.
  (`arXiv:2612.28288v2`) are small (`n = 20`) and draw from open-access
  PubMed Central articles, so runtime isolation prevents lookup during
  verification but cannot exclude prior model pretraining exposure.
