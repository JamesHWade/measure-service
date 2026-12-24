"""17-solvent empirical parameter table and five-regime H/D exchange policy (V-09).

Parameters follow Table S4 of Tavassol et al. (arXiv:2612.28288v2, CC BY 4.0).
Solvents outside the four core empirically benchmarked heuristics (CDCl3,
DMSO-d6, CD3OD, D2O) are explicitly flagged in metadata so callers know when
table heuristics are extrapolated.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

EXCHANGE_REGIMES: frozenset[str] = frozenset(
    {
        "aprotic_inert",
        "aprotic_hbond_acceptor",
        "protic_exchange",
        "aromatic_anisotropic",
        "acidic_protic",
    }
)

# The four solvents covered by the core evaluated empirical heuristics in arXiv:2612.28288v2.
CORE_HEURISTIC_SOLVENTS: frozenset[str] = frozenset({"CDCl3", "DMSO-d6", "CD3OD", "D2O"})


@dataclass(frozen=True)
class SolventSpec:
    canonical_name: str
    dielectric: float
    alpha: float
    beta: float
    pi_star: float
    a_ring: float
    protic_exchange: bool
    delta_h_labile_ppm: float
    delta_c_carbonyl_ppm: float
    exchange_regime: str
    residual_1h_ppm: float | None
    residual_13c_ppm: float | None
    in_core_heuristics: bool
    aliases: tuple[str, ...] = ()

    @property
    def suppresses_non_chelated_labiles(self) -> bool:
        return self.protic_exchange

    @property
    def activates_hcoh_coupling(self) -> bool:
        return self.canonical_name in {"DMSO-d6", "Acetone-d6", "DMF-d7"}

    def as_dict(self) -> dict[str, Any]:
        return {
            "canonical_name": self.canonical_name,
            "dielectric": self.dielectric,
            "alpha": self.alpha,
            "beta": self.beta,
            "pi_star": self.pi_star,
            "a_ring": self.a_ring,
            "protic_exchange": self.protic_exchange,
            "delta_h_labile_ppm": self.delta_h_labile_ppm,
            "delta_c_carbonyl_ppm": self.delta_c_carbonyl_ppm,
            "exchange_regime": self.exchange_regime,
            "residual_1h_ppm": self.residual_1h_ppm,
            "residual_13c_ppm": self.residual_13c_ppm,
            "in_core_heuristics": self.in_core_heuristics,
            "suppresses_non_chelated_labiles": self.suppresses_non_chelated_labiles,
            "activates_hcoh_coupling": self.activates_hcoh_coupling,
        }


SOLVENT_TABLE: dict[str, SolventSpec] = {
    "CDCl3": SolventSpec(
        canonical_name="CDCl3",
        dielectric=4.81,
        alpha=0.20,
        beta=0.10,
        pi_star=0.58,
        a_ring=0.00,
        protic_exchange=False,
        delta_h_labile_ppm=0.00,
        delta_c_carbonyl_ppm=0.00,
        exchange_regime="aprotic_inert",
        residual_1h_ppm=7.26,
        residual_13c_ppm=77.16,
        in_core_heuristics=True,
        aliases=("CHCl3", "chloroform", "chloroform-d", "chloroform-d1", "CDCl3"),
    ),
    "DMSO-d6": SolventSpec(
        canonical_name="DMSO-d6",
        dielectric=46.7,
        alpha=0.00,
        beta=0.76,
        pi_star=1.00,
        a_ring=0.00,
        protic_exchange=False,
        delta_h_labile_ppm=2.65,
        delta_c_carbonyl_ppm=-1.35,
        exchange_regime="aprotic_hbond_acceptor",
        residual_1h_ppm=2.50,
        residual_13c_ppm=39.52,
        in_core_heuristics=True,
        aliases=("DMSO", "(CD3)2SO", "dimethylsulfoxide-d6", "d6-dmso"),
    ),
    "CD3OD": SolventSpec(
        canonical_name="CD3OD",
        dielectric=32.7,
        alpha=0.98,
        beta=0.66,
        pi_star=0.60,
        a_ring=0.00,
        protic_exchange=True,
        delta_h_labile_ppm=0.00,
        delta_c_carbonyl_ppm=1.45,
        exchange_regime="protic_exchange",
        residual_1h_ppm=3.31,
        residual_13c_ppm=49.00,
        in_core_heuristics=True,
        aliases=("MeOD", "MeOD-d4", "CD3OH", "methanol-d4", "methanol"),
    ),
    "D2O": SolventSpec(
        canonical_name="D2O",
        dielectric=78.4,
        alpha=1.17,
        beta=0.47,
        pi_star=1.09,
        a_ring=0.00,
        protic_exchange=True,
        delta_h_labile_ppm=0.00,
        delta_c_carbonyl_ppm=2.60,
        exchange_regime="protic_exchange",
        residual_1h_ppm=4.79,
        residual_13c_ppm=None,
        in_core_heuristics=True,
        aliases=("H2O", "HDO", "water-d2", "deuterium oxide"),
    ),
    "Acetone-d6": SolventSpec(
        canonical_name="Acetone-d6",
        dielectric=20.7,
        alpha=0.08,
        beta=0.48,
        pi_star=0.71,
        a_ring=-0.10,
        protic_exchange=False,
        delta_h_labile_ppm=1.75,
        delta_c_carbonyl_ppm=-0.85,
        exchange_regime="aprotic_hbond_acceptor",
        residual_1h_ppm=2.05,
        residual_13c_ppm=29.84,
        in_core_heuristics=False,
        aliases=("acetone", "(CD3)2CO", "d6-acetone"),
    ),
    "CD3CN": SolventSpec(
        canonical_name="CD3CN",
        dielectric=37.5,
        alpha=0.19,
        beta=0.40,
        pi_star=0.75,
        a_ring=-0.15,
        protic_exchange=False,
        delta_h_labile_ppm=1.05,
        delta_c_carbonyl_ppm=-0.45,
        exchange_regime="aprotic_hbond_acceptor",
        residual_1h_ppm=1.94,
        residual_13c_ppm=1.32,
        in_core_heuristics=False,
        aliases=("MeCN", "MeCN-d3", "acetonitrile-d3", "acetonitrile"),
    ),
    "C6D6": SolventSpec(
        canonical_name="C6D6",
        dielectric=2.28,
        alpha=0.00,
        beta=0.10,
        pi_star=0.59,
        a_ring=-0.65,
        protic_exchange=False,
        delta_h_labile_ppm=-0.75,
        delta_c_carbonyl_ppm=-1.05,
        exchange_regime="aromatic_anisotropic",
        residual_1h_ppm=7.16,
        residual_13c_ppm=128.06,
        in_core_heuristics=False,
        aliases=("benzene-d6", "benzene", "C6H6"),
    ),
    "Toluene-d8": SolventSpec(
        canonical_name="Toluene-d8",
        dielectric=2.38,
        alpha=0.00,
        beta=0.11,
        pi_star=0.54,
        a_ring=-0.58,
        protic_exchange=False,
        delta_h_labile_ppm=-0.65,
        delta_c_carbonyl_ppm=-0.90,
        exchange_regime="aromatic_anisotropic",
        residual_1h_ppm=2.08,
        residual_13c_ppm=20.43,
        in_core_heuristics=False,
        aliases=("toluene", "C7D8", "d8-toluene"),
    ),
    "Pyridine-d5": SolventSpec(
        canonical_name="Pyridine-d5",
        dielectric=12.4,
        alpha=0.00,
        beta=0.64,
        pi_star=0.87,
        a_ring=-0.45,
        protic_exchange=False,
        delta_h_labile_ppm=3.35,
        delta_c_carbonyl_ppm=-0.75,
        exchange_regime="aromatic_anisotropic",
        residual_1h_ppm=8.74,
        residual_13c_ppm=150.35,
        in_core_heuristics=False,
        aliases=("C5D5N", "pyridine", "d5-pyridine"),
    ),
    "THF-d8": SolventSpec(
        canonical_name="THF-d8",
        dielectric=7.58,
        alpha=0.00,
        beta=0.55,
        pi_star=0.58,
        a_ring=0.00,
        protic_exchange=False,
        delta_h_labile_ppm=1.50,
        delta_c_carbonyl_ppm=-0.95,
        exchange_regime="aprotic_hbond_acceptor",
        residual_1h_ppm=3.58,
        residual_13c_ppm=67.21,
        in_core_heuristics=False,
        aliases=("THF", "tetrahydrofuran-d8", "C4D8O"),
    ),
    "CD2Cl2": SolventSpec(
        canonical_name="CD2Cl2",
        dielectric=8.93,
        alpha=0.13,
        beta=0.10,
        pi_star=0.82,
        a_ring=0.00,
        protic_exchange=False,
        delta_h_labile_ppm=0.12,
        delta_c_carbonyl_ppm=0.05,
        exchange_regime="aprotic_inert",
        residual_1h_ppm=5.32,
        residual_13c_ppm=53.84,
        in_core_heuristics=False,
        aliases=("DCM", "DCM-d2", "CH2Cl2", "dichloromethane-d2"),
    ),
    "1,4-Dioxane-d8": SolventSpec(
        canonical_name="1,4-Dioxane-d8",
        dielectric=2.25,
        alpha=0.00,
        beta=0.37,
        pi_star=0.55,
        a_ring=0.00,
        protic_exchange=False,
        delta_h_labile_ppm=1.25,
        delta_c_carbonyl_ppm=-0.80,
        exchange_regime="aprotic_hbond_acceptor",
        residual_1h_ppm=3.53,
        residual_13c_ppm=66.66,
        in_core_heuristics=False,
        aliases=("dioxane", "dioxane-d8", "1,4-dioxane"),
    ),
    "TFA-d": SolventSpec(
        canonical_name="TFA-d",
        dielectric=8.55,
        alpha=1.80,
        beta=0.00,
        pi_star=0.50,
        a_ring=0.00,
        protic_exchange=True,
        delta_h_labile_ppm=4.50,
        delta_c_carbonyl_ppm=5.75,
        exchange_regime="acidic_protic",
        residual_1h_ppm=11.50,
        residual_13c_ppm=164.20,
        in_core_heuristics=False,
        aliases=("TFA", "CF3COOD", "CF3CO2D", "trifluoroacetic acid-d"),
    ),
    "CCl4": SolventSpec(
        canonical_name="CCl4",
        dielectric=2.24,
        alpha=0.00,
        beta=0.00,
        pi_star=0.28,
        a_ring=0.00,
        protic_exchange=False,
        delta_h_labile_ppm=-0.55,
        delta_c_carbonyl_ppm=-0.85,
        exchange_regime="aprotic_inert",
        residual_1h_ppm=None,
        residual_13c_ppm=96.10,
        in_core_heuristics=False,
        aliases=("carbon tetrachloride",),
    ),
    "CS2": SolventSpec(
        canonical_name="CS2",
        dielectric=2.64,
        alpha=0.00,
        beta=0.07,
        pi_star=0.61,
        a_ring=-0.20,
        protic_exchange=False,
        delta_h_labile_ppm=-0.48,
        delta_c_carbonyl_ppm=-0.70,
        exchange_regime="aprotic_inert",
        residual_1h_ppm=None,
        residual_13c_ppm=192.80,
        in_core_heuristics=False,
        aliases=("carbon disulfide",),
    ),
    "CD3NO2": SolventSpec(
        canonical_name="CD3NO2",
        dielectric=35.9,
        alpha=0.22,
        beta=0.06,
        pi_star=0.85,
        a_ring=-0.10,
        protic_exchange=False,
        delta_h_labile_ppm=0.45,
        delta_c_carbonyl_ppm=0.30,
        exchange_regime="aprotic_inert",
        residual_1h_ppm=4.33,
        residual_13c_ppm=62.80,
        in_core_heuristics=False,
        aliases=("nitromethane", "nitromethane-d3", "CH3NO2"),
    ),
    "DMF-d7": SolventSpec(
        canonical_name="DMF-d7",
        dielectric=36.7,
        alpha=0.00,
        beta=0.69,
        pi_star=0.88,
        a_ring=-0.05,
        protic_exchange=False,
        delta_h_labile_ppm=2.40,
        delta_c_carbonyl_ppm=-1.15,
        exchange_regime="aprotic_hbond_acceptor",
        residual_1h_ppm=8.03,
        residual_13c_ppm=163.15,
        in_core_heuristics=False,
        aliases=("DMF", "dimethylformamide-d7", "d7-dmf"),
    ),
}


def _norm_key(name: str) -> str:
    return re.sub(r"[\s_\-]+", "", name.strip()).lower()


_ALIAS_INDEX: dict[str, str] = {}
for _canonical, _spec in SOLVENT_TABLE.items():
    _ALIAS_INDEX[_norm_key(_canonical)] = _canonical
    for _alias in _spec.aliases:
        _ALIAS_INDEX[_norm_key(_alias)] = _canonical


def resolve_solvent(name: str) -> tuple[SolventSpec | None, tuple[str, ...]]:
    """Resolve a solvent string against the 17-solvent registry without silent coercion."""
    if not isinstance(name, str) or not name.strip():
        return None, ("Solvent declaration is missing or blank",)
    key = _norm_key(name)
    canonical = _ALIAS_INDEX.get(key)
    if canonical is None:
        return (
            None,
            (
                f"Solvent {name!r} is not in the 17-solvent parameter table; "
                "no silent CDCl3 coercion applied",
            ),
        )
    spec = SOLVENT_TABLE[canonical]
    warnings: list[str] = []
    if not spec.in_core_heuristics:
        warnings.append(
            f"Solvent {spec.canonical_name} uses Table S4 empirical parameters "
            "outside the four core benchmarked solvents (CDCl3, DMSO-d6, CD3OD, D2O)"
        )
    return spec, tuple(warnings)


def list_solvents() -> list[dict[str, Any]]:
    """Return the complete 17-solvent parameter registry as JSON-safe dicts."""
    return [spec.as_dict() for spec in SOLVENT_TABLE.values()]
