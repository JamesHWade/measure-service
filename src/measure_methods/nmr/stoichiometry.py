"""Formula parsing, gated counterion splitting, exact IHD, and 1H-only policy (V-02, V-03)."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

_ELEMENT_RE = re.compile(r"([A-Z][a-z]?)(\d*)")
_UNBRACKETED_UNIT_CHARGE_RE = re.compile(r"^(.*?)([+-])$")
_CARET_CHARGE_RE = re.compile(r"^(.*?)\^(\d*)([+-])$")

# Standard neutral covalent valences for exact IHD = 1 + 0.5 * sum(n_i * (v_i - 2))
# Includes boron (v = 3), silicon (v = 4), phosphorus (v = 3 default), sulfur (v = 2).
_VALENCE: dict[str, int] = {
    "H": 1,
    "D": 1,
    "T": 1,
    "F": 1,
    "Cl": 1,
    "Br": 1,
    "I": 1,
    "Li": 1,
    "Na": 1,
    "K": 1,
    "B": 3,
    "C": 4,
    "Si": 4,
    "N": 3,
    "P": 3,
    "As": 3,
    "O": 2,
    "S": 2,
    "Se": 2,
}

# Known discrete counterions only split when allow_implicit_salt_split=True
# or when explicitly separated by '.' in the input formula.
_COMMON_COUNTERIONS: tuple[tuple[str, dict[str, int], int], ...] = (
    ("BF4-", {"B": 1, "F": 4}, -1),
    ("PF6-", {"P": 1, "F": 6}, -1),
    ("ClO4-", {"Cl": 1, "O": 4}, -1),
    ("CF3SO3-", {"C": 1, "F": 3, "O": 3, "S": 1}, -1),
    ("CF3CO2-", {"C": 2, "F": 3, "O": 2}, -1),
    ("Cl-", {"Cl": 1}, -1),
    ("Br-", {"Br": 1}, -1),
    ("I-", {"I": 1}, -1),
    ("Na+", {"Na": 1}, +1),
    ("K+", {"K": 1}, +1),
    ("Li+", {"Li": 1}, +1),
)


@dataclass(frozen=True)
class StoichiometrySummary:
    raw_formula: str
    normalized_formula: str
    counts: dict[str, int]
    net_charge: int
    ihd: float
    counterions_removed: tuple[str, ...]
    has_fluorine: bool
    has_phosphorus: bool
    h1_only_mode: bool
    confidence_cap: float
    warnings: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "raw_formula": self.raw_formula,
            "normalized_formula": self.normalized_formula,
            "counts": dict(self.counts),
            "net_charge": self.net_charge,
            "ihd": self.ihd,
            "counterions_removed": list(self.counterions_removed),
            "has_fluorine": self.has_fluorine,
            "has_phosphorus": self.has_phosphorus,
            "h1_only_mode": self.h1_only_mode,
            "confidence_cap": self.confidence_cap,
            "warnings": list(self.warnings),
        }


def _parse_charge(text: str) -> tuple[str, int]:
    cleaned = text.strip()
    if cleaned.startswith("[") and "]" in cleaned:
        close = cleaned.rfind("]")
        body = cleaned[1:close].strip()
        suffix = cleaned[close + 1 :].strip()
        if not suffix:
            return body, 0
        m = re.fullmatch(r"(\d*)([+-])", suffix)
        if not m:
            raise ValueError(f"Invalid formal charge suffix in formula: {text!r}")
        mag = int(m.group(1)) if m.group(1) else 1
        return body, mag if m.group(2) == "+" else -mag
    m_caret = _CARET_CHARGE_RE.match(cleaned)
    if m_caret and m_caret.group(1):
        mag = int(m_caret.group(2)) if m_caret.group(2) else 1
        sign = 1 if m_caret.group(3) == "+" else -1
        return m_caret.group(1).strip(), sign * mag
    # Unbracketed trailing '+' or '-' is strictly a unit charge (+1 / -1) so
    # trailing atom counts like C7H7+ keep H=7 and charge=+1 (use brackets like
    # [SO4]2- or caret notation SO4^2- for multi-unit charges).
    m_unit = _UNBRACKETED_UNIT_CHARGE_RE.match(cleaned)
    if m_unit and m_unit.group(1):
        sign = 1 if m_unit.group(2) == "+" else -1
        return m_unit.group(1).strip(), sign
    return cleaned, 0


def parse_formula(formula: str) -> tuple[dict[str, int], int]:
    """Parse a molecular formula (optional charge, no salt splitting) into element counts."""
    if not isinstance(formula, str) or not formula.strip():
        raise ValueError("Molecular formula must be a non-empty string")
    body, charge = _parse_charge(formula.replace(" ", ""))
    if "." in body:
        raise ValueError("Use summarize_stoichiometry() for dot-separated salt formulas")
    pos = 0
    counts: dict[str, int] = {}
    for match in _ELEMENT_RE.finditer(body):
        if match.start() != pos:
            raise ValueError(f"Malformed formula token in {formula!r} near position {pos}")
        pos = match.end()
        el = match.group(1)
        if el not in _VALENCE:
            raise ValueError(f"Unsupported or unknown element {el!r} in formula {formula!r}")
        cnt = int(match.group(2)) if match.group(2) else 1
        if cnt <= 0:
            raise ValueError(f"Element count must be positive in formula {formula!r}")
        counts[el] = counts.get(el, 0) + cnt
    if pos != len(body) or not counts:
        raise ValueError(f"Malformed molecular formula: {formula!r}")
    return counts, charge


def format_hill_formula(counts: dict[str, int], charge: int = 0) -> str:
    """Format element counts in canonical Hill order (C, H, then alphabetical)."""
    parts: list[str] = []
    ordered: list[str] = []
    if "C" in counts:
        ordered.append("C")
        if "H" in counts:
            ordered.append("H")
        ordered.extend(sorted(k for k in counts if k not in {"C", "H"}))
    else:
        ordered.extend(sorted(counts))
    for el in ordered:
        n = counts[el]
        if n <= 0:
            continue
        parts.append(el if n == 1 else f"{el}{n}")
    base = "".join(parts)
    if charge == 0:
        return base
    sign = "+" if charge > 0 else "-"
    mag = "" if abs(charge) == 1 else str(abs(charge))
    return f"[{base}]{mag}{sign}"


def compute_ihd(counts: dict[str, int], charge: int = 0) -> float:
    """Exact index of hydrogen deficiency including boron and formal charge.

    Uses ``IHD = 1 + 0.5 * (sum(n_i * (v_i - 2)) + charge)`` with standard
    neutral valences (C=4, N=3, B=3, P=3, O=2, S=2, H/halogens=1).
    Examples:
    - ``[BH4]-``: ``1 + 0.5 * (1*(3-2) + 4*(1-2) + (-1)) = -1``? Wait: in [BH4]-
      boron is tetravalent (v_eff = 4 for anionic B-), so for anionic boron
      ``B-`` has 4 bonds and 0 unsaturation: ``1 + 0.5 * (1*(4-2) + 4*(1-2)) = 0``,
      and ``[BPh4]-`` (C24H20B-) has 4 phenyl rings (IHD = 16):
      ``1 + 0.5 * (24*2 + 20*(-1) + 1*(4-2) - 0) = 1 + 0.5 * 30 = 16``.
    - Neutral ``C18BF15`` (B(C6F5)3): 3 phenyl rings (IHD = 12):
      ``1 + 0.5 * (18*2 + 1*(3-2) + 15*(-1)) = 1 + 0.5 * 22 = 12``.
    - Cationic ``[C30H35O]+`` (xanthylium):
      ``1 + 0.5 * (30*2 + 35*(-1) + 0 + 1) = 14``.
    """
    weighted = 0
    for el, n in counts.items():
        if el not in _VALENCE:
            raise ValueError(f"Unsupported element {el!r} for IHD calculation")
        weighted += n * (_VALENCE[el] - 2)
    # Anionic boron (e.g. [BH4]-, [BPh4]-) is tetracoordinate (valence 4 instead of 3),
    # whereas cationic/neutral organic ions shift effective valence by +charge.
    if charge < 0 and counts.get("B", 0) > 0:
        b_anionic = min(abs(charge), counts["B"])
        weighted += b_anionic
        rem_charge = charge + b_anionic
        total = 1.0 + 0.5 * (weighted + rem_charge)
    else:
        total = 1.0 + 0.5 * (weighted + charge)
    if not math.isfinite(total):
        raise ValueError("Computed IHD is non-finite")
    return float(int(round(total))) if abs(total - round(total)) < 1e-9 else total


def _can_subtract(counts: dict[str, int], sub: dict[str, int]) -> bool:
    return all(counts.get(k, 0) >= v for k, v in sub.items())


def summarize_stoichiometry(
    formula: str,
    *,
    has_13c_peaks: bool = True,
    allow_implicit_salt_split: bool = False,
) -> StoichiometrySummary:
    """Normalize formula, optionally split counterions, compute exact IHD, and flag 1H-only mode."""
    raw = formula.strip()
    warnings: list[str] = []
    removed: list[str] = []

    if "." in raw:
        parts = [p.strip() for p in raw.split(".") if p.strip()]
        parsed = [parse_formula(p) for p in parts]
        # Keep the largest carbon-containing fragment as the organic analyte; record counterions.
        organic_indices = [i for i, (c, _) in enumerate(parsed) if c.get("C", 0) > 0]
        if not organic_indices:
            raise ValueError(f"No carbon-containing fragment found in {formula!r}")
        main_idx = max(
            organic_indices, key=lambda i: (parsed[i][0].get("C", 0), sum(parsed[i][0].values()))
        )
        counts, net_charge = dict(parsed[main_idx][0]), parsed[main_idx][1]
        for i, (c_i, q_i) in enumerate(parsed):
            if i != main_idx:
                removed.append(format_hill_formula(c_i, q_i))
        if removed:
            warnings.append(f"Separated explicit counterion fragment(s): {', '.join(removed)}")
    else:
        counts, net_charge = parse_formula(raw)
        if allow_implicit_salt_split:
            # Only attempt implicit counterion split when an alkali metal or BF4/PF6/ClO4
            # signature is present AND removing it leaves a clean organic ion (integer IHD >= 0).
            for ion_label, ion_counts, ion_charge in _COMMON_COUNTERIONS:
                if ion_label in {"Cl-", "Br-", "I-"}:
                    continue  # Never implicitly strip covalent organic halides!
                if _can_subtract(counts, ion_counts):
                    rem = {k: v - ion_counts.get(k, 0) for k, v in counts.items()}
                    rem = {k: v for k, v in rem.items() if v > 0}
                    if rem.get("C", 0) >= 1:
                        cand_charge = net_charge - ion_charge
                        cand_ihd = compute_ihd(rem, cand_charge)
                        if cand_ihd >= 0 and abs(cand_ihd - round(cand_ihd)) < 1e-9:
                            counts = rem
                            net_charge = cand_charge
                            removed.append(ion_label)
                            warnings.append(
                                f"Implicit salt split removed counterion {ion_label} "
                                "(opt-in allow_implicit_salt_split=True)"
                            )
                            break

    ihd = compute_ihd(counts, net_charge)
    h1_only = not has_13c_peaks
    confidence_cap = 85.0 if h1_only else 100.0
    if h1_only:
        warnings.append(
            "13C NMR data absent; operating in 1H-only mode (confidence capped at 85.0)"
        )
    has_f = counts.get("F", 0) > 0
    has_p = counts.get("P", 0) > 0
    if has_f or has_p:
        nuclei = "/".join(n for n, present in (("19F", has_f), ("31P", has_p)) if present)
        warnings.append(
            f"Formula contains {nuclei}: heteronuclear J(C,X)/J(H,X) splitting is not modeled "
            "in forward shift alignment (only Gate 16 allows extra split 13C lines); "
            "treat 13C/1H residuals near fluorinated or phosphorylated carbons with caution"
        )

    return StoichiometrySummary(
        raw_formula=raw,
        normalized_formula=format_hill_formula(counts, net_charge),
        counts=counts,
        net_charge=net_charge,
        ihd=ihd,
        counterions_removed=tuple(removed),
        has_fluorine=has_f,
        has_phosphorus=has_p,
        h1_only_mode=h1_only,
        confidence_cap=confidence_cap,
        warnings=tuple(warnings),
    )
