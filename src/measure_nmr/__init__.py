"""Pure-Python + optional RDKit/SciPy chemically grounded 1D/2D NMR verifier.

This package is intentionally independent of MCP, SQLite, HTTP, and R.
It follows the same boundary as ``measure_methods`` so it can be audited,
tested, and reused standalone or invoked through ``measure-service``'s bounded
subprocess sidecar.
"""

from __future__ import annotations

from .isolation import FORBIDDEN_MODULES, audit_no_network_or_db_imports, install_blind_file_guard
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
    "EXCHANGE_REGIMES",
    "FORBIDDEN_MODULES",
    "SOLVENT_TABLE",
    "SolventSpec",
    "StoichiometrySummary",
    "audit_no_network_or_db_imports",
    "compute_ihd",
    "format_hill_formula",
    "install_blind_file_guard",
    "list_solvents",
    "parse_formula",
    "resolve_solvent",
    "summarize_stoichiometry",
]
