"""Measured 2D NMR verification, specimen-linked HRMS/IR constraint gates, and Wilson intervals (#145).

Pure-Python + optional RDKit numerical module inside ``measure_methods.nmr``.
Zero MCP, SQLite, network, or HTTP imports so the blind-isolation AST audit
remains strictly clean.
"""

from __future__ import annotations

import math
import re
from typing import Any

from .forward import simulate_nmr_1d_2d
from .gates import (
    _require_rdkit,
    evaluate_25_gates,
    has_rotamer_prone_motif,
    parse_structure_input,
)
from .scoring import (
    SPLIT_LINES_PER_HETERONUCLEUS,
    _apply_pairwise_mcs_refinement,
    _candidate_score,
    _merge_neural_metadata,
    _require_scipy,
    align_1h_hungarian,
    align_13c_hungarian,
    compute_open_world_confidence,
    split_nuclei,
    summarize_2d_followup_discriminators,
)
from .solvents import resolve_solvent
from .spectra_1d import (
    detect_unexplained_resonances,
    filter_1h_peaks_by_exclusions,
    filter_13c_peaks_by_exclusions,
)
from .stoichiometry import parse_formula, summarize_stoichiometry

# Exact IUPAC monoisotopic atomic masses (Da) for common organic / main-group elements
MONOISOTOPIC_MASS: dict[str, float] = {
    "H": 1.00782503223,
    "D": 2.01410177812,
    "Li": 7.016003437,
    "B": 11.00930536,
    "C": 12.0,
    "N": 14.00307400443,
    "O": 15.99491461957,
    "F": 18.99840316273,
    "Na": 22.9897692820,
    "Mg": 23.985041697,
    "Si": 27.97692653465,
    "P": 30.97376199842,
    "S": 31.9720711744,
    "Cl": 34.968852682,
    "K": 38.9637064864,
    "Ca": 39.962590863,
    "As": 74.92159457,
    "Se": 79.9165213,
    "Br": 78.9183376,
    "I": 126.9044719,
}

PROTON_MASS = 1.007276466621
ELECTRON_MASS = 0.000548579909

ADDUCT_MASS_DELTA: dict[str, tuple[float, int]] = {
    "[M+H]+": (+PROTON_MASS, +1),
    "[M-H]-": (-PROTON_MASS, -1),
    "[M+Na]+": (MONOISOTOPIC_MASS["Na"] - ELECTRON_MASS, +1),
    "[M+K]+": (MONOISOTOPIC_MASS["K"] - ELECTRON_MASS, +1),
    "[M+NH4]+": (MONOISOTOPIC_MASS["N"] + 4.0 * MONOISOTOPIC_MASS["H"] - ELECTRON_MASS, +1),
    "[M]+": (-ELECTRON_MASS, +1),
    "[M]-": (+ELECTRON_MASS, -1),
}

# Diagnostic FTIR / Raman functional-group band definitions (wavenumber in cm^-1)
IR_BAND_RULES: tuple[dict[str, Any], ...] = (
    {
        "group_id": "carbonyl_co",
        "label": "Carbonyl C=O stretch",
        "range_cm1": (1640.0, 1830.0),
        "smarts": "[CX3]=[OX1]",
        "strong_expected": True,
    },
    {
        "group_id": "hydroxyl_or_nh",
        "label": "O-H / N-H stretch",
        "range_cm1": (3150.0, 3660.0),
        "smarts": "[OX2H1,NX3H1,NX3H2]",
        "strong_expected": False,
    },
    {
        "group_id": "carboxylic_acid_oh",
        "label": "Broad carboxylic acid O-H stretch",
        "range_cm1": (2500.0, 3300.0),
        "smarts": "[CX3](=O)[OX2H1]",
        "strong_expected": False,
    },
    {
        "group_id": "nitrile_or_alkyne",
        "label": "Nitrile C#N / alkyne C#C triple-bond stretch",
        "range_cm1": (2100.0, 2290.0),
        "smarts": "[CX2]#[NX1,CX2]",
        "strong_expected": False,
    },
    {
        "group_id": "nitro_no2",
        "label": "Nitro NO2 asymmetric stretch",
        "range_cm1": (1500.0, 1575.0),
        "smarts": "[$([NX3](=O)=O),$([NX3+](=O)[O-])]",
        "strong_expected": True,
    },
    {
        "group_id": "ester_co_single",
        "label": "Ester / acyl C-O stretch",
        "range_cm1": (1150.0, 1300.0),
        "smarts": "[CX3](=O)[OX2][#6]",
        "strong_expected": True,
    },
)


def wilson_interval(
    successes: int, total: int, z: float = 1.959963984540054
) -> tuple[float, float]:
    """Compute the Wilson 95% binomial confidence interval for k/n."""
    if total <= 0:
        return (0.0, 1.0)
    p = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)) / denom
    return (round(max(0.0, center - half), 4), round(min(1.0, center + half), 4))


def exact_monoisotopic_mass(counts: dict[str, int]) -> float:
    """Compute exact neutral monoisotopic molecular mass (Da) from element counts."""
    total = 0.0
    for el, n in counts.items():
        if el not in MONOISOTOPIC_MASS:
            raise ValueError(f"Monoisotopic mass unavailable for element {el!r}")
        total += float(n) * MONOISOTOPIC_MASS[el]
    return total


def expected_isotope_ratios(counts: dict[str, int]) -> dict[str, float]:
    """Approximate monoisotopic M+1/M and M+2/M intensity ratios from natural abundances."""
    n_c = counts.get("C", 0)
    n_h = counts.get("H", 0)
    n_n = counts.get("N", 0)
    n_o = counts.get("O", 0)
    n_si = counts.get("Si", 0)
    n_s = counts.get("S", 0)
    n_cl = counts.get("Cl", 0)
    n_se = counts.get("Se", 0)
    n_br = counts.get("Br", 0)
    # Natural abundance ratios relative to most abundant / monoisotopic peak M (NIST)
    m1 = (
        0.010816 * n_c
        + 0.000115 * n_h
        + 0.00369 * n_n
        + 0.00038 * n_o
        + 0.05080 * n_si
        + 0.0079 * n_s
    )
    m2 = (
        0.0000585 * n_c * max(0, n_c - 1)
        + 0.00205 * n_o
        + 0.03353 * n_si
        + 0.04474 * n_s
        + 0.31996 * n_cl
        + 0.17597 * n_se
        + 0.97278 * n_br
    )
    return {"m_plus_1_ratio": round(m1, 4), "m_plus_2_ratio": round(m2, 4)}


def score_hrms_constraints(
    counts: dict[str, int],
    ms_evidence: dict[str, Any] | None,
    *,
    exact_neutral_mass: float | None = None,
    has_explicit_isotopes: bool = False,
    formal_charge: int = 0,
) -> dict[str, Any]:
    """Evaluate exact-mass adduct match, isotope ratios, and co-eluting impurity flags.

    Missing or failed MS acquisitions remain strictly neutral (never treated as
    zero score or contradictory measured evidence). When ``exact_neutral_mass``
    is supplied (for example via RDKit ``Descriptors.ExactMolWt``), explicit
    isotopic labels, formal-charge electron corrections, and all periodic-table
    elements are preserved exactly.
    """
    if ms_evidence is None:
        return {
            "status": "missing",
            "applied": False,
            "score_delta": 0.0,
            "consistent": None,
            "message": "No linked MS acquisition supplied (neutral; not treated as contradiction)",
        }
    status = str(ms_evidence.get("status", "acquired")).lower()
    if status != "acquired":
        return {
            "status": status,
            "applied": False,
            "score_delta": 0.0,
            "consistent": None,
            "message": f"Linked MS acquisition status is {status!r} (neutral; never penalized)",
        }

    # Co-eluting impurity ion detection (acquisition-level property evaluated before
    # candidate-specific early returns so incompatible charges or unsupported masses
    # never suppress an explicitly reported >=15% co-eluting impurity ion).
    coeluting_ions = [
        ion
        for ion in ms_evidence.get("coeluting_ions", [])
        if float(ion.get("rel_intensity", 0.0)) >= 0.15
    ]
    coeluting_warning = len(coeluting_ions) > 0

    obs_mz = float(ms_evidence["observed_mz"])
    adduct = str(ms_evidence.get("adduct", "[M+H]+"))
    tol_ppm = float(ms_evidence.get("mass_tolerance_ppm", 10.0))
    if adduct not in ADDUCT_MASS_DELTA:
        raise ValueError(
            f"Unsupported MS adduct {adduct!r}; choose from {sorted(ADDUCT_MASS_DELTA)}"
        )

    if exact_neutral_mass is not None:
        base_mass = float(exact_neutral_mass)
    else:
        try:
            base_mass = exact_monoisotopic_mass(counts)
        except ValueError as exc:
            return {
                "status": "unsupported_element_mass",
                "applied": False,
                "score_delta": 0.0,
                "consistent": None,
                "coeluting_impurity_warning": coeluting_warning,
                "coeluting_ions": coeluting_ions,
                "message": str(exc),
            }
    delta_mass, adduct_charge = ADDUCT_MASS_DELTA[adduct]
    if formal_charge == 0:
        theo_mz = base_mass + delta_mass
    elif (adduct == "[M]+" and formal_charge == 1) or (adduct == "[M]-" and formal_charge == -1):
        # RDKit ExactMolWt already includes -formal_charge * ELECTRON_MASS; raw atom
        # sums do not. Avoid double-counting the electron mass correction.
        theo_mz = (
            base_mass
            if exact_neutral_mass is not None
            else base_mass - formal_charge * ELECTRON_MASS
        )
    else:
        return {
            "status": "incompatible_charge_adduct",
            "applied": False,
            "score_delta": 0.0,
            "consistent": None,
            "coeluting_impurity_warning": coeluting_warning,
            "coeluting_ions": coeluting_ions,
            "message": (
                f"Candidate formal charge {formal_charge:+d} is incompatible with "
                f"adduct {adduct!r} (expected charge {adduct_charge:+d} from a neutral molecule)"
            ),
        }
    err_da = obs_mz - theo_mz
    err_ppm = (err_da / max(theo_mz, 1e-6)) * 1e6
    mass_ok = abs(err_ppm) <= tol_ppm

    iso_penalty = 0.0
    if has_explicit_isotopes:
        iso_checks: dict[str, Any] = {
            "skipped": True,
            "reason": "Explicit isotopic labels present; natural-abundance M+1/M+2 model not applied",
        }
    else:
        iso_expected = expected_isotope_ratios(counts)
        iso_checks = {"expected": iso_expected}
        obs_m1 = ms_evidence.get("observed_m_plus_1_ratio")
        obs_m2 = ms_evidence.get("observed_m_plus_2_ratio")
        if obs_m1 is not None:
            diff_m1 = abs(float(obs_m1) - iso_expected["m_plus_1_ratio"])
            m1_ok = diff_m1 <= max(0.05, 0.35 * iso_expected["m_plus_1_ratio"])
            iso_checks["m_plus_1_ok"] = m1_ok
            iso_checks["m_plus_1_diff"] = round(diff_m1, 4)
            if not m1_ok:
                iso_penalty += 6.0
        if obs_m2 is not None:
            diff_m2 = abs(float(obs_m2) - iso_expected["m_plus_2_ratio"])
            m2_ok = diff_m2 <= max(0.08, 0.35 * max(iso_expected["m_plus_2_ratio"], 0.05))
            iso_checks["m_plus_2_ok"] = m2_ok
            iso_checks["m_plus_2_diff"] = round(diff_m2, 4)
            if not m2_ok:
                iso_penalty += 10.0

    if mass_ok:
        score_delta = 5.0 - iso_penalty
    else:
        # Exact mass discrepancy beyond tolerance strongly disfavors candidate formula
        score_delta = -min(35.0, 15.0 + 0.5 * abs(err_ppm)) - iso_penalty

    return {
        "status": "acquired",
        "applied": True,
        "adduct": adduct,
        "observed_mz": round(obs_mz, 5),
        "theoretical_mz": round(theo_mz, 5),
        "mass_error_da": round(err_da, 6),
        "mass_error_ppm": round(err_ppm, 3),
        "tolerance_ppm": tol_ppm,
        "mass_match": mass_ok,
        "isotope_checks": iso_checks,
        "coeluting_impurity_warning": coeluting_warning,
        "coeluting_ions": coeluting_ions,
        "consistent": bool(mass_ok and iso_penalty == 0.0),
        "score_delta": round(score_delta, 4),
    }


def score_vibrational_constraints(
    mol: Any,
    ir_evidence: dict[str, Any] | None,
) -> dict[str, Any]:
    """Evaluate FTIR/Raman functional-group consistency gates on an RDKit Mol.

    Missing or failed vibrational acquisitions remain strictly neutral.
    """
    Chem, _, _ = _require_rdkit()

    if ir_evidence is None:
        return {
            "status": "missing",
            "applied": False,
            "score_delta": 0.0,
            "consistent": None,
            "checks": [],
            "message": "No linked FTIR/Raman acquisition supplied (neutral; not treated as absence)",
        }
    status = str(ir_evidence.get("status", "acquired")).lower()
    if status != "acquired":
        return {
            "status": status,
            "applied": False,
            "score_delta": 0.0,
            "consistent": None,
            "checks": [],
            "message": f"Linked vibrational acquisition status is {status!r} (neutral; never treated as measured absence)",
        }

    obs_bands = list(ir_evidence.get("bands", []))
    band_wavenumbers = [float(b["wavenumber_cm1"]) for b in obs_bands]
    explicit_absent = set(ir_evidence.get("confirmed_absent_groups", []))
    complete_band_list = bool(ir_evidence.get("complete_band_list", False))
    spectral_min = float(ir_evidence.get("range_min_cm1", 400.0))
    spectral_max = float(ir_evidence.get("range_max_cm1", 4000.0))

    checks: list[dict[str, Any]] = []
    score_delta = 0.0
    all_ok = True

    for rule in IR_BAND_RULES:
        lo_cm, hi_cm = rule["range_cm1"]
        overlap_lo = max(lo_cm, spectral_min)
        overlap_hi = min(hi_cm, spectral_max)
        window_has_overlap = overlap_lo <= overlap_hi
        window_fully_covered = lo_cm >= spectral_min and hi_cm <= spectral_max

        # Skip rules that do not overlap the acquired spectrometer scan window at all.
        if not window_has_overlap:
            continue
        pat = Chem.MolFromSmarts(rule["smarts"])
        has_group = bool(pat is not None and mol.HasSubstructMatch(pat))
        # Retain explicitly observed bands within the acquired overlap even when the scan
        # only partially covers the diagnostic interval.
        matched_bands = [w for w in band_wavenumbers if overlap_lo <= w <= overlap_hi]
        observed_present = len(matched_bands) > 0
        # Never convert omitted bands from a partial band list (or a partial scan window)
        # into confirmed negative evidence unless the caller explicitly declared
        # confirmed_absent_groups or supplied a validated complete_band_list covering the
        # entire diagnostic window.
        confirmed_absent = rule["group_id"] in explicit_absent or (
            complete_band_list
            and window_fully_covered
            and not observed_present
            and rule["strong_expected"]
        )

        if has_group and observed_present:
            verdict = "supported"
            score_delta += 3.0
        elif has_group and confirmed_absent:
            verdict = "contradicted_missing_band"
            score_delta -= 18.0
            all_ok = False
        elif (
            (not has_group)
            and observed_present
            and rule["group_id"]
            in {
                "carbonyl_co",
                "nitrile_or_alkyne",
                "nitro_no2",
                "hydroxyl_or_nh",
            }
        ):
            verdict = "contradicted_unexpected_band"
            score_delta -= 16.0
            all_ok = False
        else:
            verdict = "neutral"

        checks.append(
            {
                "group_id": rule["group_id"],
                "label": rule["label"],
                "candidate_has_group": has_group,
                "observed_bands_cm1": [round(w, 1) for w in matched_bands],
                "verdict": verdict,
            }
        )

    return {
        "status": "acquired",
        "applied": True,
        "modality": str(ir_evidence.get("modality", "ftir")),
        "consistent": all_ok,
        "score_delta": round(max(-35.0, min(15.0, score_delta)), 4),
        "checks": checks,
    }


def _normalize_edited_hsqc_sign(raw_sign: int | None, sign_convention: str) -> int | None:
    """Normalize observed 2D edited-HSQC peak sign to canonical (+1 = CH/CH3, -1 = CH2)."""
    if raw_sign is None:
        return None
    s = 1 if int(raw_sign) > 0 else (-1 if int(raw_sign) < 0 else 0)
    if s == 0:
        return None
    if sign_convention == "edited_ch_pos_ch2_neg":
        return s
    if sign_convention == "edited_ch_neg_ch2_pos":
        return -s
    return None


def _extract_acquired_2d_experiments(
    measured_2d_planes: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None,
) -> set[str]:
    """Return lowercase experiment names for usable acquired 2D planes, matching score_measured_2d_planes()."""
    exps: set[str] = set()
    for pl in measured_2d_planes or ():
        if str(pl.get("status", "acquired")).strip().lower() != "acquired":
            continue
        if not any(not pk.get("flag_t1_noise", False) for pk in pl.get("cross_peaks") or ()):
            continue
        exp = str(pl.get("experiment") or "HSQC").strip().lower()
        if exp:
            exps.add(exp)
    return exps


def score_measured_2d_planes(
    predicted_2d: dict[str, list[dict[str, Any]]],
    measured_planes: list[dict[str, Any]],
    *,
    tol_1h_ppm: float = 0.35,
    tol_13c_ppm: float = 4.5,
) -> dict[str, Any]:
    """Score measured 2D NMR cross-peaks (COSY, edited HSQC, HMBC, NOESY) against predictions."""
    if not measured_planes:
        return {
            "applied": False,
            "n_planes": 0,
            "score_delta": 0.0,
            "planes": [],
        }

    plane_reports: list[dict[str, Any]] = []
    seen_plane_ids: set[str] = set()
    total_delta = 0.0
    n_active = 0

    for plane in measured_planes:
        pid = plane.get("plane_id")
        if pid is not None:
            pid_str = str(pid)
            if pid_str in seen_plane_ids:
                raise ValueError(f"Duplicate 2D plane_id {pid_str!r} in measured_planes")
            seen_plane_ids.add(pid_str)
        status = str(plane.get("status", "acquired")).lower()
        exp_raw = str(plane.get("experiment", "HSQC")).upper()
        exp_key = exp_raw.lower()
        if status != "acquired":
            plane_reports.append(
                {
                    "plane_id": plane.get("plane_id"),
                    "experiment": exp_raw,
                    "status": status,
                    "applied": False,
                    "score_delta": 0.0,
                    "message": f"2D plane status is {status!r} (neutral; never penalized)",
                }
            )
            continue

        obs_peaks = [
            pk for pk in plane.get("cross_peaks", []) if not pk.get("flag_t1_noise", False)
        ]
        if not obs_peaks or exp_key not in predicted_2d:
            plane_reports.append(
                {
                    "plane_id": plane.get("plane_id"),
                    "experiment": exp_raw,
                    "status": "acquired",
                    "applied": False,
                    "score_delta": 0.0,
                    "message": "No non-artifact observed 2D cross-peaks in plane",
                }
            )
            continue

        n_active += 1
        preds = predicted_2d[exp_key]
        is_homonuclear = exp_key in {"cosy", "noesy"}
        expected_axes = ("1H", "1H") if is_homonuclear else ("1H", "13C")
        f2_nuc = str(plane.get("f2_nucleus", expected_axes[0])).upper()
        f1_nuc = str(plane.get("f1_nucleus", expected_axes[1])).upper()
        if (f2_nuc, f1_nuc) != expected_axes:
            raise ValueError(
                f"{exp_raw} planes require f2_nucleus={expected_axes[0]!r} and "
                f"f1_nucleus={expected_axes[1]!r} (got {f2_nuc!r}/{f1_nuc!r})"
            )
        f1_key = "f1_1h_ppm" if is_homonuclear else "f1_13c_ppm"
        t_f1 = tol_1h_ppm if is_homonuclear else tol_13c_ppm
        sign_conv = str(plane.get("sign_convention", "unsigned"))

        # Global capacity-bounded bipartite assignment (Hungarian / linear_sum_assignment):
        # uses a smooth C^1 Wendland kernel up to d_norm <= 1.85 so peaks sitting right
        # near the tolerance boundary never suffer a discontinuous binary drop-off, while
        # exact coordinate matches (d_norm -> 0) receive full weight and poor matches
        # decay smoothly to zero. Strictly bounds heteronuclear predictions to 1 slot
        # and canonical homonuclear pairs to 2 directional slots.
        slots: list[tuple[int, int]] = []
        for p_idx, pred in enumerate(preds):
            slots.append((p_idx, 0))
            if is_homonuclear and abs(float(pred["f2_1h_ppm"]) - float(pred[f1_key])) > 1e-6:
                slots.append((p_idx, 1))

        d_hard_max = 1.45
        d_soft_max = 2.00

        def _soft_kernel(d_val: float) -> float:
            if d_val >= d_soft_max:
                return 0.0
            u = d_val / d_soft_max
            return max(0.0, 1.0 - u * u)

        assigned_obs: dict[int, tuple[int, int, float, bool | None]] = {}
        if slots:
            np, linear_sum_assignment = _require_scipy()
            n_obs = len(obs_peaks)
            n_slots = len(slots)
            unmatched_cost = max(1000.0, 10.0 * (n_obs + n_slots))
            cost_mat = np.full((n_obs, n_slots), unmatched_cost, dtype=float)
            d_norm_mat = np.full((n_obs, n_slots), unmatched_cost, dtype=float)
            sign_ok_mat: list[list[bool | None]] = [[None] * n_slots for _ in range(n_obs)]

            for o_idx, pk in enumerate(obs_peaks):
                of2 = float(pk["f2_ppm"])
                of1 = float(pk["f1_ppm"])
                obs_norm_sign = (
                    _normalize_edited_hsqc_sign(pk.get("sign"), sign_conv)
                    if exp_key == "hsqc"
                    else None
                )
                for s_idx, (p_idx, direction) in enumerate(slots):
                    pred = preds[p_idx]
                    pf2 = float(pred["f2_1h_ppm"])
                    pf1 = float(pred[f1_key])
                    if direction == 0:
                        d_norm = math.hypot((of2 - pf2) / tol_1h_ppm, (of1 - pf1) / t_f1)
                    else:
                        d_norm = math.hypot((of2 - pf1) / tol_1h_ppm, (of1 - pf2) / t_f1)
                    if d_norm <= d_soft_max:
                        p_sign = pred.get("phase") if exp_key == "hsqc" else None
                        sign_ok = (
                            (obs_norm_sign == p_sign)
                            if (obs_norm_sign is not None and p_sign is not None)
                            else None
                        )
                        sign_pen = 0.9 if sign_ok is False else 0.0
                        cost_mat[o_idx, s_idx] = d_norm + sign_pen
                        d_norm_mat[o_idx, s_idx] = d_norm
                        sign_ok_mat[o_idx][s_idx] = sign_ok

            row_ind, col_ind = linear_sum_assignment(cost_mat)
            for r_i, c_i in zip(row_ind, col_ind):
                o_idx = int(r_i)
                s_idx = int(c_i)
                c_val = float(cost_mat[o_idx, s_idx])
                if c_val < unmatched_cost * 0.5:
                    p_idx, direction = slots[s_idx]
                    assigned_obs[o_idx] = (
                        p_idx,
                        direction,
                        float(d_norm_mat[o_idx, s_idx]),
                        sign_ok_mat[o_idx][s_idx],
                    )

        matched_obs = 0
        sign_matches = 0
        sign_mismatches = 0
        soft_sign_matches = 0.0
        soft_sign_mismatches = 0.0
        soft_obs_sum = 0.0
        matched_pred_indices: set[int] = set()
        pred_best_weight: dict[int, float] = {}
        peak_details: list[dict[str, Any]] = []

        for o_idx, pk in enumerate(obs_peaks):
            of2 = float(pk["f2_ppm"])
            of1 = float(pk["f1_ppm"])
            hit = assigned_obs.get(o_idx)
            if hit is not None:
                best_idx, best_dir, best_dist, best_sign_ok = hit
                w_soft = _soft_kernel(best_dist)
                is_hard_match = best_dist <= d_hard_max
                soft_obs_sum += w_soft
                prev_w = pred_best_weight.get(best_idx, 0.0)
                if w_soft > prev_w:
                    pred_best_weight[best_idx] = w_soft
                if is_hard_match:
                    matched_obs += 1
                    matched_pred_indices.add(best_idx)
                if best_sign_ok is True:
                    if is_hard_match:
                        sign_matches += 1
                    soft_sign_matches += w_soft
                elif best_sign_ok is False:
                    if is_hard_match:
                        sign_mismatches += 1
                    soft_sign_mismatches += max(w_soft, 0.5 if is_hard_match else 0.0)
                pred_hit = preds[best_idx]
                rep_f2 = pred_hit[f1_key] if best_dir == 1 else pred_hit["f2_1h_ppm"]
                rep_f1 = pred_hit["f2_1h_ppm"] if best_dir == 1 else pred_hit[f1_key]
                peak_details.append(
                    {
                        "obs_f2_ppm": round(of2, 4),
                        "obs_f1_ppm": round(of1, 3),
                        "obs_sign": pk.get("sign"),
                        "matched": is_hard_match,
                        "soft_match_weight": round(w_soft, 4),
                        "pred_f2_ppm": rep_f2,
                        "pred_f1_ppm": rep_f1,
                        "pred_phase": pred_hit.get("phase"),
                        "sign_consistent": best_sign_ok,
                        "normalized_distance": round(best_dist, 3),
                    }
                )
            else:
                peak_details.append(
                    {
                        "obs_f2_ppm": round(of2, 4),
                        "obs_f1_ppm": round(of1, 3),
                        "obs_sign": pk.get("sign"),
                        "matched": False,
                        "soft_match_weight": 0.0,
                        "pred_f2_ppm": None,
                        "pred_f1_ppm": None,
                        "pred_phase": None,
                        "sign_consistent": None,
                        "normalized_distance": None,
                    }
                )

        obs_recall = matched_obs / len(obs_peaks)
        pred_coverage = len(matched_pred_indices) / max(1, len(preds))
        soft_recall = soft_obs_sum / len(obs_peaks)
        soft_coverage = sum(pred_best_weight.values()) / max(1, len(preds))

        # Edited-HSQC CH2 versus CH/CH3 count reconciliation: penalize candidates
        # whose multiplicity-edited CH2 / CH+CH3 group counts conflict with the
        # measured edited-HSQC plane (e.g., n-butyl 3 CH2s vs isobutyl 1 CH2).
        # Diastereotopic CH2 carbons can produce either 1 merged peak or 2 resolved
        # diastereotopic cross-peaks, so allow obs_ch2 within [n_ch2_carbons, n_ch2_pairs].
        mult_count_penalty = 0.0
        if exp_key == "hsqc" and sign_conv in {"edited_ch_pos_ch2_neg", "edited_ch_neg_ch2_pos"}:
            norm_signs = [
                _normalize_edited_hsqc_sign(pk.get("sign"), sign_conv) for pk in obs_peaks
            ]
            n_signed = sum(1 for s in norm_signs if s is not None)
            if n_signed > 0:
                obs_ch2 = sum(1 for s in norm_signs if s == -1)
                obs_ch_ch3 = sum(1 for s in norm_signs if s == 1)
                pred_ch2_pairs = sum(1 for pr in preds if pr.get("phase") == -1)
                ch2_cgroups = {
                    pr["c_group"] for pr in preds if pr.get("phase") == -1 and pr.get("c_group")
                }
                pred_ch2_min = len(ch2_cgroups) if ch2_cgroups else pred_ch2_pairs
                pred_ch_ch3 = sum(1 for pr in preds if pr.get("phase") == 1)
                if n_signed == len(obs_peaks):
                    if pred_ch2_min <= obs_ch2 <= pred_ch2_pairs:
                        ch2_diff = 0
                    else:
                        ch2_diff = min(abs(obs_ch2 - pred_ch2_min), abs(obs_ch2 - pred_ch2_pairs))
                    mult_count_penalty = 5.0 * ch2_diff + 2.5 * abs(obs_ch_ch3 - pred_ch_ch3)
                else:
                    mult_count_penalty = 5.0 * max(0, obs_ch2 - pred_ch2_pairs) + 2.5 * max(
                        0, obs_ch_ch3 - pred_ch_ch3
                    )

        # Smooth continuous 2D score: exact alignment (d=0 -> w=1.0) gives +18.0 + 2*sign_matches,
        # while borderline peaks decay smoothly without a discontinuous cliff.
        plane_delta = (
            12.0 * soft_recall
            + 6.0 * soft_coverage
            - 10.0 * (1.0 - soft_recall)
            - 6.0 * (1.0 - soft_coverage)
            + 2.0 * soft_sign_matches
            - 9.0 * soft_sign_mismatches
            - mult_count_penalty
        )
        plane_delta = max(-28.0, min(28.0, plane_delta))
        total_delta += plane_delta

        plane_reports.append(
            {
                "plane_id": plane.get("plane_id"),
                "experiment": exp_raw,
                "sign_convention": sign_conv,
                "status": "acquired",
                "applied": True,
                "n_observed_peaks": len(obs_peaks),
                "n_predicted_peaks": len(preds),
                "n_matched_obs": matched_obs,
                "obs_recall": round(obs_recall, 4),
                "pred_coverage": round(pred_coverage, 4),
                "sign_matches": sign_matches,
                "sign_mismatches": sign_mismatches,
                "score_delta": round(plane_delta, 4),
                "peak_matches": peak_details,
            }
        )

    cap_pos = 28.0 * max(1, n_active)
    cap_neg = -35.0 * max(1, n_active)
    return {
        "applied": n_active > 0,
        "n_planes": len(measured_planes),
        "n_active_planes": n_active,
        "score_delta": round(max(cap_neg, min(cap_pos, total_delta)), 4),
        "planes": plane_reports,
    }


def verify_multimodal_candidate_pool(
    *,
    solvent_name: str,
    experimental_1h_peaks: list[dict[str, Any]],
    experimental_13c_peaks: list[float],
    candidates: list[dict[str, Any]],
    formula: str | None = None,
    measured_2d_planes: list[dict[str, Any]] | None = None,
    ms_evidence: dict[str, Any] | None = None,
    ir_evidence: dict[str, Any] | None = None,
    engine: str = "physics_fallback",
    require_complete_stereo: bool = False,
    allow_implicit_salt_split: bool = False,
    tol_2d_1h_ppm: float = 0.35,
    tol_2d_13c_ppm: float = 4.5,
    excluded_1h_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    excluded_13c_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    include_2d_followup: bool = True,
) -> dict[str, Any]:
    """Blind multimodal verification combining 1D NMR, measured 2D planes, and MS/IR constraints."""
    Chem, _, _ = _require_rdkit()
    from rdkit.Chem import Descriptors

    solvent, solvent_warnings = resolve_solvent(solvent_name)
    has_2d_input = bool(measured_2d_planes)
    if not (bool(experimental_1h_peaks) or bool(experimental_13c_peaks) or has_2d_input):
        raise ValueError("Multimodal verification requires at least one 1D or 2D NMR dataset")

    eff_1h_peaks, n_excluded_1h = filter_1h_peaks_by_exclusions(
        experimental_1h_peaks, excluded_1h_intervals
    )
    eff_13c_peaks, n_excluded_13c = filter_13c_peaks_by_exclusions(
        experimental_13c_peaks, excluded_13c_intervals
    )
    has_13c = bool(eff_13c_peaks)
    has_1h = bool(eff_1h_peaks)
    has_usable_2d = any(
        str(pl.get("status", "acquired")).lower() == "acquired"
        and any(not pk.get("flag_t1_noise", False) for pk in pl.get("cross_peaks", []))
        for pl in (measured_2d_planes or [])
    )
    has_usable_nmr = has_1h or has_13c or has_usable_2d
    has_ms = (
        ms_evidence is not None and str(ms_evidence.get("status", "acquired")).lower() == "acquired"
    )
    has_ir = (
        ir_evidence is not None and str(ir_evidence.get("status", "acquired")).lower() == "acquired"
    )

    stoich = (
        summarize_stoichiometry(
            formula,
            has_13c_peaks=has_13c,
            allow_implicit_salt_split=allow_implicit_salt_split,
        )
        if formula
        else None
    )
    confidence_cap = (
        stoich.confidence_cap if stoich is not None else (85.0 if not has_13c else 100.0)
    )

    dedup_by_key: dict[str, dict[str, Any]] = {}
    evaluated: list[dict[str, Any]] = []
    precomputed_2d: dict[str, dict[str, list[dict[str, Any]]]] = {}
    neural_provenance: dict[str, Any] | None = None

    for idx, item in enumerate(candidates):
        raw_struct = str(item["structure"])
        fmt = str(item.get("input_format", "auto"))
        label = str(item.get("label") or f"cand-{idx + 1}")

        gate_eval = evaluate_25_gates(
            raw_struct,
            stoichiometry=stoich,
            solvent=solvent,
            experimental_1h_peaks=eff_1h_peaks,
            experimental_13c_peaks=eff_13c_peaks,
            require_complete_stereo=require_complete_stereo,
            input_format=fmt,
        )
        std = gate_eval["standard"] or {}
        dedup_key = (
            f"valid:{std['inchikey_27']}:{std['level2_smiles']}"
            if std.get("inchikey_27") and std.get("level2_smiles")
            else f"invalid:{raw_struct.strip()}"
        )
        if dedup_key in dedup_by_key:
            if label not in dedup_by_key[dedup_key]["aliases"]:
                dedup_by_key[dedup_key]["aliases"].append(label)
            continue

        if gate_eval["passed_constitutional"]:
            mol_no_h = Chem.RemoveHs(parse_structure_input(raw_struct, input_format=fmt))
            mol_h = Chem.AddHs(mol_no_h)
            counts: dict[str, int] = {}
            has_explicit_isotopes = False
            for atom in mol_h.GetAtoms():
                sym = atom.GetSymbol()
                counts[sym] = counts.get(sym, 0) + 1
                if atom.GetIsotope() != 0:
                    has_explicit_isotopes = True
            cand_exact_mass = float(Descriptors.ExactMolWt(mol_h))
            cand_formal_charge = int(Chem.GetFormalCharge(mol_h))

            sim = simulate_nmr_1d_2d(
                raw_struct,
                solvent=solvent,
                engine=engine,
                apply_calibration=False,
                include_2d=has_usable_2d,
                input_format=fmt,
            )
            neural_provenance = _merge_neural_metadata(
                neural_provenance, sim.get("neural_metadata")
            )
            a1h = align_1h_hungarian(eff_1h_peaks, sim["predicted_1h"])
            a13c = align_13c_hungarian(
                eff_13c_peaks,
                sim["predicted_13c"],
                excluded_intervals=excluded_13c_intervals,
                n_split_nuclei=split_nuclei(counts),
                allow_rotamer_doublets=has_rotamer_prone_motif(mol_no_h),
            )
            het_13c_allowance = SPLIT_LINES_PER_HETERONUCLEUS * split_nuclei(counts)
            unexplained = detect_unexplained_resonances(
                a1h,
                a13c,
                excluded_1h_intervals=excluded_1h_intervals,
                excluded_13c_intervals=excluded_13c_intervals,
                allowed_extra_13c_lines=het_13c_allowance,
            )
            res_2d = score_measured_2d_planes(
                sim["correlations_2d"] or {},
                measured_2d_planes or [],
                tol_1h_ppm=tol_2d_1h_ppm,
                tol_13c_ppm=tol_2d_13c_ppm,
            )
            res_ms = score_hrms_constraints(
                counts,
                ms_evidence,
                exact_neutral_mass=cand_exact_mass,
                has_explicit_isotopes=has_explicit_isotopes,
                formal_charge=cand_formal_charge,
            )
            res_ir = score_vibrational_constraints(mol_no_h, ir_evidence)
            is_stereo_eligible = (not require_complete_stereo) or bool(
                gate_eval["passed_stereochemical"]
            )
            if not has_usable_nmr or not is_stereo_eligible:
                # Never award a synthetic NMR baseline when only failed/missing/artifact
                # NMR records were provided or when required stereochemistry is incomplete.
                base_1d_score = 0.0
            else:
                # Compute uncapped 1D score before fusing 2D/MS/IR evidence so candidates
                # whose 1H-only score hits the 85-pt cap retain strictly monotone
                # multimodal discrimination inside [0, confidence_cap).
                base_1d_uncapped = (
                    _candidate_score(
                        gate_eval,
                        a1h,
                        a13c,
                        confidence_cap=100.0,
                        require_complete_stereo=require_complete_stereo,
                    )
                    if (has_1h or has_13c)
                    else 65.0
                )
                base_1d_score = min(confidence_cap, base_1d_uncapped)
                total_delta = (
                    float(res_2d["score_delta"])
                    + float(res_ms["score_delta"])
                    + float(res_ir["score_delta"])
                )
        else:
            sim = None
            a1h = {"mae_ppm": None, "n_observed": len(eff_1h_peaks), "matches": []}
            a13c = {"mae_ppm": None, "n_observed": len(eff_13c_peaks), "matches": []}
            gate16_failed = any(
                g["gate_id"] == "RDKIT_GATE_16" and not g["passed"] for g in gate_eval["gates"]
            )
            topicity_info = gate_eval.get("topicity") or {}
            cand_total_c = (
                sum(int(g.get("n_carbons", 1)) for g in topicity_info.get("c_groups", []))
                if gate16_failed and topicity_info
                else None
            )
            het_13c_allowance = 0
            if stoich is not None:
                het_13c_allowance = 4 * (
                    int(stoich.counts.get("F", 0)) + int(stoich.counts.get("P", 0))
                )
            elif std.get("formula"):
                try:
                    raw_f = re.sub(r"[+-]\d*$", "", str(std["formula"]).strip())
                    f_counts, _ = parse_formula(raw_f)
                    het_13c_allowance = 4 * (int(f_counts.get("F", 0)) + int(f_counts.get("P", 0)))
                except ValueError:
                    het_13c_allowance = 0
            unexplained = detect_unexplained_resonances(
                a1h,
                a13c,
                excluded_1h_intervals=excluded_1h_intervals,
                excluded_13c_intervals=excluded_13c_intervals,
                observed_13c_peaks=eff_13c_peaks if gate16_failed else (),
                candidate_total_carbons=cand_total_c,
                allowed_extra_13c_lines=het_13c_allowance,
            )
            base_1d_uncapped = 0.0
            base_1d_score = 0.0
            total_delta = 0.0
            res_2d = {
                "applied": False,
                "n_planes": len(measured_2d_planes or []),
                "score_delta": 0.0,
                "planes": [],
            }
            res_ms = {
                "status": "skipped_gate_fail",
                "applied": False,
                "score_delta": 0.0,
                "consistent": None,
            }
            res_ir = {
                "status": "skipped_gate_fail",
                "applied": False,
                "score_delta": 0.0,
                "consistent": None,
                "checks": [],
            }

        row = {
            "label": label,
            "aliases": [label],
            "input_structure": raw_struct,
            "_input_format": fmt,
            "_base_1d_uncapped": base_1d_uncapped
            if (
                gate_eval["passed_constitutional"]
                and has_usable_nmr
                and ((not require_complete_stereo) or bool(gate_eval["passed_stereochemical"]))
            )
            else 0.0,
            "_total_delta": total_delta
            if (
                gate_eval["passed_constitutional"]
                and has_usable_nmr
                and ((not require_complete_stereo) or bool(gate_eval["passed_stereochemical"]))
            )
            else 0.0,
            "_eligible_for_fusion": bool(
                gate_eval["passed_constitutional"]
                and has_usable_nmr
                and ((not require_complete_stereo) or bool(gate_eval["passed_stereochemical"]))
            ),
            "level1_smiles": std.get("level1_smiles"),
            "level2_smiles": std.get("level2_smiles"),
            "inchikey_14": std.get("inchikey_14"),
            "inchikey_27": std.get("inchikey_27"),
            "formula": std.get("formula"),
            "score_1d": round(base_1d_score, 4),
            "score": round(
                base_1d_uncapped
                if (
                    gate_eval["passed_constitutional"]
                    and has_usable_nmr
                    and ((not require_complete_stereo) or bool(gate_eval["passed_stereochemical"]))
                )
                else 0.0,
                4,
            ),
            "passed_constitutional": gate_eval["passed_constitutional"],
            "passed_stereochemical": gate_eval["passed_stereochemical"],
            "passed_all_gates": gate_eval["passed_all"],
            "n_gates_passed": gate_eval["n_passed"],
            "n_gates_total": gate_eval["n_total"],
            "stereo_regime": gate_eval["stereo_regime"],
            "stereo_disclosure": gate_eval["stereo_disclosure"],
            "mae_1h_ppm": a1h["mae_ppm"],
            "mae_13c_ppm": a13c["mae_ppm"],
            "alignment_1h": a1h,
            "alignment_13c": a13c,
            "predicted_1h": sim["predicted_1h"] if sim else [],
            "predicted_13c": sim["predicted_13c"] if sim else [],
            "unexplained_resonances": unexplained,
            "evidence_2d": res_2d,
            "evidence_ms": res_ms,
            "evidence_ir": res_ir,
        }
        if sim is not None and sim.get("correlations_2d") and std.get("level2_smiles"):
            precomputed_2d[str(std["level2_smiles"])] = sim["correlations_2d"]
        dedup_by_key[dedup_key] = row
        evaluated.append(row)

    for row in evaluated:
        row["aliases"] = sorted(row["aliases"])
        row["label"] = row["aliases"][0]

    # Guardrail #2: apply permutation-invariant pairwise 1D rdFMCS divergence refinement
    # before fusing 2D/MS/IR deltas so closely related stereoisomers/regioisomers keep
    # localized 13C/1H resolution consistent with 1D verification.
    if has_1h or has_13c:
        _apply_pairwise_mcs_refinement(
            evaluated,
            confidence_cap=100.0,
            require_complete_stereo=require_complete_stereo,
        )

    knee = 0.80 * confidence_cap
    for row in evaluated:
        eligible = bool(row.pop("_eligible_for_fusion", False))
        row.pop("_input_format", None)
        row.pop("_base_1d_uncapped", None)
        total_delta = float(row.pop("_total_delta", 0.0))
        if not eligible:
            row["score_1d"] = 0.0
            row["score"] = 0.0
            continue
        refined_1d = float(row["score"])
        row["score_1d"] = round(min(confidence_cap, refined_1d), 4)
        raw_combined = refined_1d + total_delta
        if raw_combined <= knee:
            comb = max(0.0, raw_combined)
        else:
            # Smooth C^1 headroom compression inside [knee, confidence_cap):
            # strictly monotone in (refined_1d + total_delta) with zero
            # flat ceiling ties at 85 (1H-only) or 100 (1H+13C).
            comb = knee + (confidence_cap - knee) * (1.0 - math.exp(-(raw_combined - knee) / 25.0))
        row["score"] = round(comb, 4)

    evaluated.sort(
        key=lambda r: (
            -float(r["score"]),
            -float(r["score_1d"]),
            r["inchikey_14"] or "~",
            r["level2_smiles"] or r["input_structure"],
        )
    )

    confidence = compute_open_world_confidence(
        [float(r["score"]) for r in evaluated],
        confidence_cap=confidence_cap,
    )
    for rank, (row, prob) in enumerate(zip(evaluated, confidence["probabilities"]), start=1):
        row["rank"] = rank
        row["posterior_probability"] = prob

    n_eligible = sum(
        1
        for r in evaluated
        if r["passed_constitutional"]
        and (not require_complete_stereo or r["passed_stereochemical"])
    )
    confidence_tier = (
        "underdetermined" if (not has_usable_nmr or n_eligible == 0) else confidence["tier"]
    )
    abstain = not has_usable_nmr or confidence_tier == "underdetermined" or n_eligible == 0
    reasons: list[str] = []
    if not has_usable_nmr:
        reasons.append("No acquired, usable 1D or 2D NMR evidence was available")
    if not any(r["passed_constitutional"] for r in evaluated):
        reasons.append("No candidate passed all 19 constitutional hard RDKit gates")
    elif require_complete_stereo and n_eligible == 0:
        reasons.append(
            "No candidate passed the required stereochemical completeness gate (require_complete_stereo=true)"
        )
    if confidence_tier == "underdetermined":
        reasons.append("Open-world Student-t confidence tier is underdetermined")
    top_unexplained = (
        evaluated[0]["unexplained_resonances"]
        if evaluated
        else {
            "mixture_or_impurity_warning": False,
            "has_unexplained_resonances": False,
            "n_flagged": 0,
            "warning": None,
            "flagged_resonances": [],
        }
    )
    pool_warnings = list(solvent_warnings) + (list(stoich.warnings) if stoich else [])
    if n_excluded_1h > 0:
        pool_warnings.append(
            f"Excluded {n_excluded_1h} 1H peak(s) falling inside declared solvent exclusion interval(s) prior to gating and alignment"
        )
    if n_excluded_13c > 0:
        pool_warnings.append(
            f"Excluded {n_excluded_13c} 13C peak(s) falling inside declared solvent exclusion interval(s) prior to gating and alignment"
        )
    if top_unexplained.get("warning"):
        pool_warnings.append(str(top_unexplained["warning"]))
    if top_unexplained.get("mixture_or_impurity_warning"):
        abstain = True
        reasons.append(
            "Unmatched extra high-SNR 1D NMR resonance(s) outside excluded solvent intervals suggest a mixture or impurity"
        )
    acq_ms_coeluting = bool(
        has_ms
        and ms_evidence is not None
        and any(
            float(ion.get("rel_intensity", 0.0)) >= 0.15
            for ion in ms_evidence.get("coeluting_ions", [])
        )
    )
    if acq_ms_coeluting or (
        evaluated and evaluated[0]["evidence_ms"].get("coeluting_impurity_warning")
    ):
        abstain = True
        reasons.append(
            "Linked MS spectrum contains significant co-eluting impurity ion(s) >= 15% base peak"
        )

    acquired_2d_exps = _extract_acquired_2d_experiments(measured_2d_planes)
    prospective_2d_followup = (
        summarize_2d_followup_discriminators(
            evaluated,
            solvent_name=solvent_name,
            engine=engine,
            exclude_experiments=acquired_2d_exps,
            precomputed_2d=precomputed_2d,
        )
        if (
            include_2d_followup
            and confidence_tier in {"ambiguous", "underdetermined"}
            and n_eligible >= 2
        )
        else None
    )

    return {
        "blind_isolation": True,
        "apply_calibration": False,
        "engine": engine,
        "neural_model_provenance": neural_provenance,
        "modalities_applied": {
            "nmr_1h": has_1h,
            "nmr_13c": has_13c,
            "nmr_2d": has_usable_2d,
            "ms_hrms": has_ms,
            "vibrational_ir": has_ir,
        },
        "stoichiometry": stoich.as_dict() if stoich else None,
        "solvent": solvent.as_dict()
        if solvent
        else {"canonical_name": None, "raw_name": solvent_name},
        "warnings": pool_warnings,
        "mixture_or_impurity_warning": bool(top_unexplained.get("mixture_or_impurity_warning")),
        "unexplained_resonances": top_unexplained,
        "confidence_tier": confidence_tier,
        "reserve_h0_probability": confidence["reserve_h0_probability"],
        "abstain": abstain,
        "abstention_reasons": reasons,
        "prospective_2d_followup": prospective_2d_followup,
        "n_input_candidates": len(candidates),
        "n_candidates": len(evaluated),
        "leaderboard": evaluated,
    }
