"""Pure-Python + optional RDKit/SciPy chemically grounded 1D/2D NMR verifier.

Lives under ``measure_methods.nmr`` so numerical NMR calculations stay
independent of MCP, SQLite, HTTP, and R while being audited, tested, and
reused standalone or invoked through ``measure_service.nmr_worker``.
"""

from __future__ import annotations

from .consensus import (
    compute_13c_epistemic_diagnostics,
    compute_psi_and_sp1,
    compute_spectroscopic_pattern_score,
    evaluate_escalation_triggers,
    rank_consensus_elucidation_pool,
)
from .dft_calibration import (
    CHESHIRE_SCALING_PRESETS,
    boltzmann_average_dft_conformers,
    export_dft_giao_inputs,
    parse_gaussian_giao_shieldings,
    parse_orca_giao_shieldings,
    recalibrate_simulation_with_dft_shieldings,
    scale_giao_shielding_to_shift,
)
from .elucidator import (
    diagnose_candidate_residuals,
    elucidate_closed_loop,
    propose_structural_refinements,
)
from .forward import synthesize_2d_from_predicted_1d
from .gates import detect_intramolecular_hbond_rings, has_rotamer_prone_motif
from .isolation import FORBIDDEN_MODULES, audit_no_network_or_db_imports, install_blind_file_guard
from .nmrnet import (
    NMRNET_MANIFEST_SCHEMA,
    CheckpointStatus,
    inspect_sota_5fold_checkpoints,
    inspect_sota_10fold_checkpoints,
    predict_mol_shifts_sota_5fold,
    predict_mol_shifts_sota_10fold,
)
from .scoring import summarize_2d_followup_discriminators
from .solvents import (
    EXCHANGE_REGIMES,
    SOLVENT_TABLE,
    SolventSpec,
    list_solvents,
    resolve_solvent,
)
from .stoichiometry import (
    StoichiometrySummary,
    compute_ihd,
    format_hill_formula,
    parse_formula,
    summarize_stoichiometry,
)

__all__ = [
    "CHESHIRE_SCALING_PRESETS",
    "CheckpointStatus",
    "EXCHANGE_REGIMES",
    "FORBIDDEN_MODULES",
    "NMRNET_MANIFEST_SCHEMA",
    "SOLVENT_TABLE",
    "SolventSpec",
    "StoichiometrySummary",
    "audit_no_network_or_db_imports",
    "boltzmann_average_dft_conformers",
    "compute_13c_epistemic_diagnostics",
    "compute_ihd",
    "compute_psi_and_sp1",
    "compute_spectroscopic_pattern_score",
    "detect_intramolecular_hbond_rings",
    "diagnose_candidate_residuals",
    "elucidate_closed_loop",
    "evaluate_escalation_triggers",
    "export_dft_giao_inputs",
    "format_hill_formula",
    "has_rotamer_prone_motif",
    "inspect_sota_5fold_checkpoints",
    "inspect_sota_10fold_checkpoints",
    "install_blind_file_guard",
    "list_solvents",
    "parse_formula",
    "parse_gaussian_giao_shieldings",
    "parse_orca_giao_shieldings",
    "predict_mol_shifts_sota_5fold",
    "predict_mol_shifts_sota_10fold",
    "propose_structural_refinements",
    "rank_consensus_elucidation_pool",
    "recalibrate_simulation_with_dft_shieldings",
    "resolve_solvent",
    "scale_giao_shielding_to_shift",
    "summarize_2d_followup_discriminators",
    "summarize_stoichiometry",
    "synthesize_2d_from_predicted_1d",
]
