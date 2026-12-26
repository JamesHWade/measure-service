"""Stoichiometry-bounded Hungarian matching, Guardrails #1-#3, rdFMCS parity, and open-world scoring (V-10..V-14)."""

from __future__ import annotations

import math
from typing import Any

from .forward import (
    _mirror_enantiomer_smiles,
    simulate_nmr_1d_2d,
    synthesize_2d_from_predicted_1d,
)
from .gates import (
    _require_rdkit,
    evaluate_25_gates,
    has_rotamer_prone_motif,
    parse_structure_input,
)
from .solvents import resolve_solvent
from .spectra_1d import (
    detect_unexplained_resonances,
    filter_1h_peaks_by_exclusions,
    filter_13c_peaks_by_exclusions,
)
from .stoichiometry import summarize_stoichiometry

UNMATCHED_13C_PENALTY_PPM = 25.0
UNMATCHED_13C_ASSIGN_COST = 13.5
UNMATCHED_1H_PENALTY_PPM = 2.5
UNMATCHED_1H_ASSIGN_COST = 2.5
# Points lost for each line by which the 13C spectrum and the candidate's number
# of distinct carbons disagree. A symmetric candidate cannot give extra lines, and
# the shift error alone hides missing ones because only the best matches count.
# Chosen on half of 681 nmrshiftdb2 spectra; see docs/nmr-verification.md.
CARBON_COUNT_PENALTY = 4.0
CARBON_COUNT_PENALTY_MAX = 20.0
# Coupling to F or P splits carbon lines, so extra lines are not evidence there.
SPLIT_LINES_PER_HETERONUCLEUS = 4
DEPT_MISMATCH_PENALTY_PPM = 25.0
C13_BASE_SIGMA_PPM = 1.35
H1_BASE_SIGMA_PPM = 0.25
H1_LABILE_SIGMA_PPM = 1.50


def _require_scipy() -> tuple[Any, Any]:
    try:
        import numpy as np
        from scipy.optimize import linear_sum_assignment
    except ImportError as exc:
        raise RuntimeError(
            "NumPy and SciPy are required for measure_methods.nmr Hungarian alignment; "
            "install the optional 'nmr' extra"
        ) from exc
    return np, linear_sum_assignment


def _normalize_mult_code(mult: str | None) -> str:
    if not mult:
        return ""
    s = " ".join(mult.strip().lower().replace(".", "").split())
    if s in {"br s", "brs", "bs", "br", "broad s", "broad singlet", "singlet"}:
        return "s"
    if s in {"br d", "brd", "bd", "doublet"}:
        return "d"
    if s in {"br t", "brt", "bt", "triplet"}:
        return "t"
    if s in {"br q", "brq", "quartet"}:
        return "q"
    if s in {"br m", "brm", "bm", "multiplet", "comp", "complex"}:
        return "m"
    if s in {"p", "pent", "pentet", "quint", "quintet", "qt"}:
        return "quint"
    if s in {"sext", "sextet", "sx"}:
        return "sext"
    if s in {"sept", "septet", "hept", "heptet", "sp"}:
        return "sept"
    if s.startswith("br "):
        return s[3:].strip()
    return s


def _j_coupling_score(
    obs_j: list[float] | tuple[float, ...] | None,
    pred_j: list[float] | tuple[float, ...] | None,
) -> float | None:
    """Compare B0-invariant scalar coupling constants J (Hz) between observed and predicted multiplets."""
    if not obs_j or not pred_j:
        return None
    oj = [float(v) for v in obs_j if v is not None and math.isfinite(float(v)) and float(v) > 0.0]
    pj = [float(v) for v in pred_j if v is not None and math.isfinite(float(v)) and float(v) > 0.0]
    if not oj or not pj:
        return None
    # Compare dominant (largest) J coupling: exact within 1.5 Hz, decaying linearly to 0 at 6.0 Hz
    d_max = abs(max(oj) - max(pj))
    if d_max <= 1.5:
        return 1.0
    if d_max >= 6.0:
        return 0.0
    return round(1.0 - (d_max - 1.5) / 4.5, 4)


def _multiplicity_score(
    obs_mult: str | None,
    pred_mult: str | None,
    *,
    obs_j: list[float] | tuple[float, ...] | None = None,
    pred_j: list[float] | tuple[float, ...] | None = None,
) -> float:
    if not obs_mult or not pred_mult:
        return 1.0
    o = _normalize_mult_code(obs_mult)
    p = _normalize_mult_code(pred_mult)
    if not o or not p:
        return 1.0
    if o == p:
        return 1.0
    complex_mults = {"quint", "sext", "sept", "ddd", "ddt", "dtd", "tdd", "dq", "qd", "dt", "td"}
    if "m" in {o, p}:
        other = p if o == "m" else o
        if other in complex_mults:
            return 0.90
        return 0.75
    if {o, p} == {"t", "q"}:
        return 0.0
    if {o, p} == {"s", "t"} or {o, p} == {"s", "q"}:
        return 0.0
    if {o, p} == {"s", "d"}:
        # Narrow long-range (4J <= 2.5 Hz) or small 5-membered heteroaromatic (3J <= 4.0 Hz)
        # doublets frequently appear as broadened singlets or narrow doublets at 300-400 MHz.
        oj = [float(v) for v in (obs_j or ()) if v is not None and math.isfinite(float(v))]
        pj = [float(v) for v in (pred_j or ()) if v is not None and math.isfinite(float(v))]
        if o == "d" and oj and max(oj) <= 2.5:
            return 0.85
        if p == "d" and pj and max(pj) <= 4.0:
            return 0.65
        return 0.0
    # Apparent triplet / overlapping doublet-of-doublets & doublet-of-triplets families
    if {o, p} == {"dd", "t"}:
        return 0.75
    if o in {"dt", "td", "ddd"} and p in {"d", "t", "dd", "dt", "td", "ddd"}:
        return 0.75
    if p in {"dt", "td", "ddd"} and o in {"d", "t", "dd", "dt", "td", "ddd"}:
        return 0.75
    if o in {"dq", "qd"} and p in {"d", "q", "dd", "dq", "qd"}:
        return 0.75
    if p in {"dq", "qd"} and o in {"d", "q", "dd", "dq", "qd"}:
        return 0.75
    if o.startswith("d") and p.startswith("d"):
        return 0.70
    if o in complex_mults and p in complex_mults:
        return 0.65
    return 0.25


def split_nuclei(counts: dict[str, int]) -> int:
    """Number of F and P atoms, which split nearby carbon lines."""
    return int(counts.get("F", 0)) + int(counts.get("P", 0))


def align_13c_hungarian(
    observed_13c: list[float],
    predicted_13c: list[dict[str, Any]],
    *,
    observed_dept: dict[float, str] | None = None,
    excluded_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    n_split_nuclei: int = 0,
    allow_rotamer_doublets: bool = False,
) -> dict[str, Any]:
    """Stoichiometry-bounded Hungarian matching for 13C lines (V-10).

    ``n_line_mismatch`` is the difference between the number of observed lines and
    of distinct predicted carbons outside ``excluded_intervals``. Up to four extra
    lines are allowed for each of the ``n_split_nuclei`` F or P atoms. When
    ``allow_rotamer_doublets=True`` (gated to candidates carrying a rotamer-prone
    partial double-bond motif), closely spaced sp2 pairs (<= 0.30 ppm at >= 105 ppm)
    may share one predicted sp2 carbon slot without cascading errors across bands.
    """
    np, linear_sum_assignment = _require_scipy()
    if not observed_13c:
        return {
            "mae_ppm": None,
            "matched_mae_ppm": None,
            "weighted_mae_ppm": None,
            "rmse_ppm": None,
            "max_abs_error_ppm": None,
            "matched_max_abs_error_ppm": None,
            "n_observed": 0,
            "n_matched": 0,
            "n_unmatched_obs": 0,
            "n_predicted": len(predicted_13c),
            "n_missing_pred": 0,
            "pred_coverage": 1.0,
            "n_line_mismatch": 0,
            "matches": [],
        }
    obs = sorted(float(v) for v in observed_13c)
    n_obs = len(obs)
    # Identify experimental close sp2 doublets (<= 0.30 ppm at >= 105 ppm) only when
    # rotamer-doublet splitting is chemically permitted for the candidate structure.
    is_close_sp2_doublet = [False] * n_obs
    if allow_rotamer_doublets:
        for idx_o in range(n_obs):
            if obs[idx_o] < 105.0:
                continue
            left_close = idx_o > 0 and (obs[idx_o] - obs[idx_o - 1]) <= 0.30
            right_close = (idx_o + 1) < n_obs and (obs[idx_o + 1] - obs[idx_o]) <= 0.30
            if left_close or right_close:
                is_close_sp2_doublet[idx_o] = True
    has_sp2_rotamer_doublets = any(is_close_sp2_doublet)

    # Build stoichiometrically permitted slots: never split equivalence groups when
    # len(obs) <= len(predicted_13c); when observations outnumber predicted groups,
    # expose all stoichiometrically allowed split slots so Hungarian optimization
    # chooses the optimal group(s) to split rather than greedy shift order.
    # slot_kind: 0 = primary, 1 = stoichiometric multi-C split, 2 = sp2 rotamer-doublet split
    slots: list[tuple[dict[str, Any], int]] = [(grp, 0) for grp in predicted_13c]
    if n_obs > len(predicted_13c):
        needed = n_obs - len(predicted_13c)
        for grp in predicted_13c:
            n_c = int(grp.get("n_carbons", 1))
            extra_cap = min(needed, max(0, n_c - 1))
            for _ in range(extra_cap):
                slots.append((grp, 1))
            if (
                allow_rotamer_doublets
                and has_sp2_rotamer_doublets
                and n_c == 1
                and float(grp["shift_ppm"]) >= 105.0
            ):
                slots.append((grp, 2))

    n_slots = len(slots)
    if n_slots == 0:
        return {
            "mae_ppm": UNMATCHED_13C_PENALTY_PPM,
            "matched_mae_ppm": None,
            "weighted_mae_ppm": None,
            "rmse_ppm": UNMATCHED_13C_PENALTY_PPM,
            "max_abs_error_ppm": UNMATCHED_13C_PENALTY_PPM,
            "matched_max_abs_error_ppm": None,
            "n_observed": n_obs,
            "n_matched": 0,
            "n_unmatched_obs": n_obs,
            "n_predicted": 0,
            "n_missing_pred": 0,
            "pred_coverage": 1.0,
            "n_line_mismatch": n_obs,
            "matches": [],
        }

    # Always append n_obs explicit unmatched columns at UNMATCHED_13C_ASSIGN_COST
    # so a trace impurity/extra line plus missing quaternary carbons never forces
    # a non-physical cross-band domino cascade (e.g., aromatic 115 ppm -> aliphatic 54 ppm).
    n_cols = n_slots + n_obs
    cost = np.full((n_obs, n_cols), UNMATCHED_13C_ASSIGN_COST, dtype=float)
    raw_err = np.full((n_obs, n_cols), UNMATCHED_13C_PENALTY_PPM, dtype=float)
    for i, o_ppm in enumerate(obs):
        obs_d = observed_dept.get(o_ppm) if observed_dept else None
        for j, (slot, slot_kind) in enumerate(slots):
            if slot_kind == 2 and not is_close_sp2_doublet[i]:
                # Rotamer-doublet slots may ONLY absorb peaks belonging to an
                # experimental <= 0.30 ppm sp2 doublet.
                cost[i, j] = UNMATCHED_13C_ASSIGN_COST + 5.0
                continue
            c = abs(o_ppm - float(slot["shift_ppm"]))
            if obs_d and slot.get("dept_type") and obs_d.upper() != str(slot["dept_type"]).upper():
                c += DEPT_MISMATCH_PENALTY_PPM
            raw_err[i, j] = c
            if slot_kind == 0:
                extra_pen = 0.0
            elif slot_kind == 1:
                extra_pen = 1e-4
            else:
                extra_pen = 0.55
            cost[i, j] = c + extra_pen

    row_ind, col_ind = linear_sum_assignment(cost)
    matches: list[dict[str, Any]] = []
    abs_errs: list[float] = []
    matched_errs: list[float] = []
    n_unmatched = 0
    matched_gids: set[str] = set()
    for i, j in zip(row_ind, col_ind):
        o_ppm = obs[int(i)]
        if int(j) >= n_slots:
            n_unmatched += 1
            abs_errs.append(UNMATCHED_13C_PENALTY_PPM)
            matches.append(
                {
                    "obs_ppm": round(o_ppm, 3),
                    "pred_ppm": None,
                    "residual_ppm": None,
                    "abs_error_ppm": UNMATCHED_13C_PENALTY_PPM,
                    "group_id": None,
                    "atom_indices": [],
                    "unmatched": True,
                }
            )
        else:
            slot, _slot_kind = slots[int(j)]
            p_ppm = float(slot["shift_ppm"])
            res = p_ppm - o_ppm
            err = float(raw_err[int(i), int(j)])
            abs_errs.append(err)
            matched_errs.append(err)
            matched_gids.add(str(slot["group_id"]))
            matches.append(
                {
                    "obs_ppm": round(o_ppm, 3),
                    "pred_ppm": round(p_ppm, 3),
                    "residual_ppm": round(res, 3),
                    "abs_error_ppm": round(err, 3),
                    "group_id": slot["group_id"],
                    "dept_type": slot.get("dept_type"),
                    "atom_indices": list(slot.get("atom_indices", [])),
                    "epistemic_std_ppm": slot.get("epistemic_std_ppm"),
                    "unmatched": False,
                }
            )

    # Account for well-separated predicted 13C resonances missing from the experimental
    # spectrum while allowing legitimate accidental overlap within 2.5 ppm.
    n_missing_pred = 0
    for grp in predicted_13c:
        gid = str(grp["group_id"])
        if gid in matched_gids:
            continue
        p_ppm = float(grp["shift_ppm"])
        if min(abs(p_ppm - o_ppm) for o_ppm in obs) > 2.5:
            n_missing_pred += 1
    n_pred = len(predicted_13c)
    pred_cov = 1.0 - (n_missing_pred / n_pred) if n_pred > 0 else 1.0

    visible, _ = filter_13c_peaks_by_exclusions(
        [float(grp["shift_ppm"]) for grp in predicted_13c], excluded_intervals
    )
    surplus = n_obs - len(visible)
    if surplus > 0:
        surplus = max(0, surplus - SPLIT_LINES_PER_HETERONUCLEUS * n_split_nuclei)

    mae = float(sum(abs_errs) / len(abs_errs))
    matched_mae = float(sum(matched_errs) / len(matched_errs)) if matched_errs else None
    rmse = float(math.sqrt(sum(e * e for e in abs_errs) / len(abs_errs)))

    has_epistemic = any(
        (not m["unmatched"]) and m.get("epistemic_std_ppm") is not None for m in matches
    )
    weighted_mae: float | None = None
    if has_epistemic and matched_errs:
        s0_sq = C13_BASE_SIGMA_PPM * C13_BASE_SIGMA_PPM
        w_sum = 0.0
        we_sum = 0.0
        for m in matches:
            if m["unmatched"]:
                continue
            err = float(m["abs_error_ppm"])
            s_ep = float(m.get("epistemic_std_ppm") or 0.0)
            w = s0_sq / (s0_sq + s_ep * s_ep)
            w_sum += w
            we_sum += w * err
        weighted_mae = round(float(we_sum / max(w_sum, 1e-12)), 4)

    return {
        "mae_ppm": round(mae, 4),
        "matched_mae_ppm": round(matched_mae, 4) if matched_mae is not None else None,
        "weighted_mae_ppm": weighted_mae,
        "rmse_ppm": round(rmse, 4),
        "max_abs_error_ppm": round(max(abs_errs), 4),
        "matched_max_abs_error_ppm": round(max(matched_errs), 4) if matched_errs else None,
        "n_observed": n_obs,
        "n_matched": n_obs - n_unmatched,
        "n_unmatched_obs": n_unmatched,
        "n_predicted": n_pred,
        "n_missing_pred": n_missing_pred,
        "pred_coverage": round(pred_cov, 4),
        "n_line_mismatch": surplus,
        "matches": sorted(matches, key=lambda r: -r["obs_ppm"]),
    }


def align_1h_hungarian(
    observed_1h: list[dict[str, Any]],
    predicted_1h: list[dict[str, Any]],
) -> dict[str, Any]:
    """Stoichiometry-bounded Hungarian matching for 1H multiplets (V-10)."""
    np, linear_sum_assignment = _require_scipy()
    if not observed_1h:
        return {
            "mae_ppm": None,
            "matched_mae_ppm": None,
            "weighted_mae_ppm": None,
            "rmse_ppm": None,
            "max_abs_error_ppm": None,
            "mean_multiplicity_score": None,
            "mean_j_score": None,
            "n_observed": 0,
            "n_matched": 0,
            "n_unmatched_obs": 0,
            "n_predicted": len(predicted_1h),
            "n_missing_pred": 0,
            "pred_coverage": 1.0,
            "matches": [],
        }

    obs = sorted(observed_1h, key=lambda p: -float(p["shift_ppm"]))
    # Active (non-exchanged) predicted groups: if every proton is exchanged in the
    # declared solvent (e.g., oxalic acid in D2O), keep active_preds empty so any
    # supplied 1H observations remain unmatched rather than undoing solvent exchange.
    active_preds = [g for g in predicted_1h if not g.get("exchanged_in_solvent", False)]
    non_labile_active = [g for g in active_preds if not g.get("is_labile", False)]

    n_obs = len(obs)
    # Always expose stoichiometrically permitted split slots for multi-proton non-labile
    # groups (capped at min(3, n_protons - 1)) so rotamer-split piperazine/amide CH2s or
    # diastereotopic pairs can split cleanly even when aromatic multiplets overlap elsewhere
    # in the spectrum (making n_obs <= len(non_labile_active)). A graduated tie-breaker
    # ensures primary 1-to-1 slots are always preferred unless splitting prevents a larger
    # cross-region mismatch or illegal labile-slot capture.
    slots: list[tuple[dict[str, Any], bool]] = [(grp, False) for grp in active_preds]
    for grp in active_preds:
        n_h = int(grp.get("n_protons", 1))
        n_parents = len(grp.get("parent_atom_indices") or [])
        if grp.get("is_labile"):
            if n_obs > len(active_preds):
                extra_cap = min(n_obs - len(active_preds), max(0, n_h - 1))
                for _ in range(extra_cap):
                    slots.append((grp, True))
        elif n_parents == 1 and n_h >= 3 and n_obs <= len(non_labile_active):
            # Freely rotating single-carbon methyl (-CH3) protons are strictly homotopic
            # in solution NMR; do not split them when observations do not exceed non-labile groups.
            continue
        else:
            max_split = (
                max(3, n_obs - len(non_labile_active)) if n_obs > len(non_labile_active) else 3
            )
            extra_cap = min(max_split, max(0, n_h - 1))
            for _ in range(extra_cap):
                slots.append((grp, True))

    n_slots = len(slots)
    # Always append n_obs explicit unmatched columns at UNMATCHED_1H_ASSIGN_COST
    # so missing resonances + extra peaks cannot trigger cross-region domino cascades.
    n_cols = n_slots + n_obs
    cost = np.full((n_obs, n_cols), UNMATCHED_1H_ASSIGN_COST, dtype=float)
    for i, pk in enumerate(obs):
        o_ppm = float(pk["shift_ppm"])
        o_mult = pk.get("multiplicity")
        o_int = pk.get("integral_h")
        o_j = pk.get("j_hz")
        for j, (slot, is_extra) in enumerate(slots):
            p_ppm = float(slot["shift_ppm"])
            p_j = slot.get("j_hz")
            m_score = _multiplicity_score(o_mult, slot.get("multiplicity"), obs_j=o_j, pred_j=p_j)
            j_score = _j_coupling_score(o_j, p_j)
            j_cost = 0.12 * (1.0 - j_score) if j_score is not None else 0.0
            int_cost = 0.0
            if o_int is not None and float(o_int) > 0.0:
                p_h_val = float(slot.get("n_protons", 1))
                if is_extra:
                    # A split sub-slot can only absorb a strict fraction of the parent group's
                    # protons (e.g., 1H + 1H from a 2H CH2, or 1H + 1H + 2H from a 4H pair);
                    # assigning a full-group integral (>= p_h_val) to an extra split slot
                    # would double-count protons (e.g., 2H + 2H = 4H on a 2H singlet).
                    if float(o_int) >= p_h_val - 0.15:
                        int_cost = 0.80 + 0.20 * max(0.0, float(o_int) - p_h_val) / max(
                            1.0, float(o_int)
                        )
                    else:
                        int_cost = 0.0
                else:
                    int_cost = 0.20 * abs(float(o_int) - p_h_val) / max(1.0, float(o_int))
            # Uncertainty-aware Bayesian assignment distance: predictions with large 5-fold
            # epistemic uncertainty (epistemic_std_ppm) are assigned on an uncertainty-scaled
            # metric so a noisy fold never forces an observed peak to steal another proton's
            # slot or drop into the unmatched column (raw |pred - obs| is always reported).
            raw_shift_err = abs(o_ppm - p_ppm)
            s_ep = float(slot.get("epistemic_std_ppm") or 0.0)
            shift_cost = (
                raw_shift_err / math.sqrt(1.0 + (s_ep / 0.45) ** 2) if s_ep > 0.0 else raw_shift_err
            )
            labile_mismatch_pen = 0.0
            if slot.get("is_labile"):
                o_norm = _normalize_mult_code(o_mult)
                is_labile_shape = o_norm in {"", "s"} or ("br" in (o_mult or "").lower())
                delta_op = o_ppm - p_ppm
                if is_labile_shape and (-2.0 <= delta_op <= 6.5):
                    shift_cost = min(shift_cost, UNMATCHED_1H_ASSIGN_COST - 0.05)
                elif (m_score >= 0.7 and -2.0 <= delta_op <= 3.5) or (
                    o_norm in {"d", "t", "dd", "q"} and abs(delta_op) <= 0.60
                ):
                    # Coupled amide/alcohol NH/OH (e.g., CONH-CH2 triplet in DMSO-d6)
                    # matching closely in shift is allowed without a non-labile mismatch penalty.
                    pass
                elif delta_op < -2.0:
                    # Never let epistemic downweighting drag a far-upfield aliphatic peak
                    # (>2 ppm below predicted NH/OH) into a downfield labile slot.
                    shift_cost = raw_shift_err
                    if not is_labile_shape:
                        labile_mismatch_pen = 0.65
                elif not is_labile_shape:
                    # Non-labile resolved multiplets (d, t, q, dd) strongly resist stealing labile OH/NH slots
                    labile_mismatch_pen = 0.65
            # Multiplicity, J-coupling, and proton-stoichiometry costs break shift ties;
            # extra split slots carry a graduated preference penalty so primary 1-to-1 slots
            # are always chosen first when no splitting is needed.
            if not is_extra:
                extra_pen = 0.0
            elif n_obs <= len(non_labile_active):
                extra_pen = 0.25
            elif n_obs <= len(active_preds):
                extra_pen = 0.08
            else:
                extra_pen = 1e-4
            cost[i, j] = (
                shift_cost
                + labile_mismatch_pen
                + 0.15 * (1.0 - m_score)
                + j_cost
                + int_cost
                + extra_pen
            )

    row_ind, col_ind = linear_sum_assignment(cost)
    matches: list[dict[str, Any]] = []
    abs_errs: list[float] = []
    matched_errs: list[float] = []
    mult_scores: list[float] = []
    j_scores: list[float] = []
    int_rel_errs: list[float] = []
    n_unmatched = 0
    matched_gids: set[str] = set()
    for i, j in zip(row_ind, col_ind):
        pk = obs[int(i)]
        o_ppm = float(pk["shift_ppm"])
        if int(j) >= n_slots:
            n_unmatched += 1
            abs_errs.append(UNMATCHED_1H_PENALTY_PPM)
            mult_scores.append(0.0)
            if pk.get("integral_h") is not None and float(pk["integral_h"]) > 0.0:
                int_rel_errs.append(1.0)
            matches.append(
                {
                    "obs_ppm": round(o_ppm, 4),
                    "obs_multiplicity": pk.get("multiplicity"),
                    "obs_integral_h": pk.get("integral_h"),
                    "obs_j_hz": pk.get("j_hz"),
                    "pred_ppm": None,
                    "pred_multiplicity": None,
                    "pred_j_hz": None,
                    "pred_n_protons": None,
                    "residual_ppm": None,
                    "abs_error_ppm": UNMATCHED_1H_PENALTY_PPM,
                    "multiplicity_score": 0.0,
                    "j_score": None,
                    "group_id": None,
                    "is_labile": False,
                    "epistemic_std_ppm": None,
                    "parent_atom_indices": [],
                    "unmatched": True,
                }
            )
        else:
            slot, _is_extra = slots[int(j)]
            p_ppm = float(slot["shift_ppm"])
            res = p_ppm - o_ppm
            err = abs(res)
            o_j = pk.get("j_hz")
            p_j = slot.get("j_hz")
            m_score = _multiplicity_score(
                pk.get("multiplicity"), slot.get("multiplicity"), obs_j=o_j, pred_j=p_j
            )
            j_score = _j_coupling_score(o_j, p_j)
            p_h = int(slot.get("n_protons", 1))
            abs_errs.append(err)
            matched_errs.append(err)
            mult_scores.append(m_score)
            if j_score is not None:
                j_scores.append(j_score)
            matched_gids.add(str(slot["group_id"]))
            matches.append(
                {
                    "obs_ppm": round(o_ppm, 4),
                    "obs_multiplicity": pk.get("multiplicity"),
                    "obs_integral_h": pk.get("integral_h"),
                    "obs_j_hz": o_j,
                    "pred_ppm": round(p_ppm, 4),
                    "pred_multiplicity": slot.get("multiplicity"),
                    "pred_j_hz": p_j,
                    "pred_n_protons": p_h,
                    "residual_ppm": round(res, 4),
                    "abs_error_ppm": round(err, 4),
                    "multiplicity_score": round(m_score, 3),
                    "j_score": round(j_score, 3) if j_score is not None else None,
                    "group_id": slot["group_id"],
                    "is_labile": bool(slot.get("is_labile", False)),
                    "epistemic_std_ppm": slot.get("epistemic_std_ppm"),
                    "parent_atom_indices": list(slot.get("parent_atom_indices", [])),
                    "unmatched": False,
                }
            )

    # Reconcile proton integrals at the predicted-group level so:
    # (1) a 2H group expanded across two 1H observations sums to 2H (0.0 error),
    # (2) when a split group has only partial integrals (some assigned observations omit
    #     integral_h), enforce only an upper bound (matching Gate 17 partial semantics),
    # (3) a single observed multiplet covering overlapping predicted groups within 0.35 ppm
    #     absorbs their summed proton count when the observed integral reflects overlap, and
    # (4) incompatible per-peak redistributions (e.g., 1H/4H vs 3H/2H) remain penalized.
    grouped_obs_ints: dict[str, dict[str, Any]] = {}
    grouped_has_unintegrated: dict[str, bool] = {}
    for m in matches:
        if m["unmatched"]:
            continue
        gid = str(m["group_id"])
        obs_h = m.get("obs_integral_h")
        if obs_h is not None and float(obs_h) > 0.0:
            if gid not in grouped_obs_ints:
                grouped_obs_ints[gid] = {
                    "pred_h": float(m["pred_n_protons"]),
                    "obs_list": [],
                    "obs_shifts": [],
                }
            grouped_obs_ints[gid]["obs_list"].append(float(obs_h))
            grouped_obs_ints[gid]["obs_shifts"].append(float(m["obs_ppm"]))
        else:
            grouped_has_unintegrated[gid] = True

    for grp in active_preds:
        gid = str(grp["group_id"])
        if gid in matched_gids:
            continue
        p_ppm = float(grp["shift_ppm"])
        p_h = float(grp.get("n_protons", 1))
        best_anchor: str | None = None
        best_dist = 0.35 + 1e-9
        for anchor_gid, info in grouped_obs_ints.items():
            obs_total = sum(info["obs_list"])
            cur_pred = float(info["pred_h"])
            if grouped_has_unintegrated.get(anchor_gid, False) and obs_total <= cur_pred:
                continue
            if abs(obs_total - (cur_pred + p_h)) >= abs(obs_total - cur_pred) - 1e-9:
                continue
            d_min = min(abs(p_ppm - o_s) for o_s in info["obs_shifts"])
            if d_min <= best_dist:
                best_dist = d_min
                best_anchor = anchor_gid
        if best_anchor is not None:
            grouped_obs_ints[best_anchor]["pred_h"] += p_h

    for gid, info in grouped_obs_ints.items():
        obs_total = sum(info["obs_list"])
        pred_h = float(info["pred_h"])
        if grouped_has_unintegrated.get(gid, False):
            err = max(0.0, obs_total - pred_h) / max(obs_total, pred_h)
            int_rel_errs.append(min(1.0, err))
        else:
            int_rel_errs.append(min(1.0, abs(obs_total - pred_h) / max(obs_total, pred_h)))

    # Check coverage of non-labile predicted 1H resonances (labile OH/NH/COOH may broaden
    # or exchange in solution; legitimate accidental overlap within 0.35 ppm is permitted).
    non_labile_preds = [g for g in active_preds if not g.get("is_labile", False)]
    obs_shifts = [float(pk["shift_ppm"]) for pk in obs]
    n_missing_pred = 0
    for grp in non_labile_preds:
        gid = str(grp["group_id"])
        if gid in matched_gids:
            continue
        p_ppm = float(grp["shift_ppm"])
        if min(abs(p_ppm - o_ppm) for o_ppm in obs_shifts) > 0.35:
            n_missing_pred += 1
    n_non_labile = len(non_labile_preds)
    pred_cov = 1.0 - (n_missing_pred / n_non_labile) if n_non_labile > 0 else 1.0

    mae = float(sum(abs_errs) / len(abs_errs))
    matched_mae = float(sum(matched_errs) / len(matched_errs)) if matched_errs else None
    rmse = float(math.sqrt(sum(e * e for e in abs_errs) / len(abs_errs)))
    mean_int_err = float(sum(int_rel_errs) / len(int_rel_errs)) if int_rel_errs else None

    # Heteroscedastic inverse-variance weighted 1H MAE using ensemble epistemic
    # uncertainty (when present) and textbook solvent/exchange variance for labile
    # -OH/-NH/-COOH protons. Unmatched peaks always keep full weight 1.0.
    has_epistemic = any(m.get("epistemic_std_ppm") is not None for m in matches)
    weighted_mae: float | None = None
    if has_epistemic:
        w_sum = 0.0
        we_sum = 0.0
        s0_sq = H1_BASE_SIGMA_PPM * H1_BASE_SIGMA_PPM
        slab_sq = H1_LABILE_SIGMA_PPM * H1_LABILE_SIGMA_PPM
        for m in matches:
            err = float(m["abs_error_ppm"])
            if m["unmatched"]:
                w = 1.0
            else:
                s_ep = float(m.get("epistemic_std_ppm") or 0.0)
                s_lab_sq = slab_sq if m.get("is_labile") else 0.0
                w = s0_sq / (s0_sq + s_ep * s_ep + s_lab_sq)
            w_sum += w
            we_sum += w * err
        weighted_mae = round(float(we_sum / max(w_sum, 1e-12)), 4)

    return {
        "mae_ppm": round(mae, 4),
        "matched_mae_ppm": round(matched_mae, 4) if matched_mae is not None else None,
        "weighted_mae_ppm": weighted_mae,
        "rmse_ppm": round(rmse, 4),
        "max_abs_error_ppm": round(max(abs_errs), 4),
        "mean_multiplicity_score": round(float(sum(mult_scores) / len(mult_scores)), 4),
        "mean_j_score": round(float(sum(j_scores) / len(j_scores)), 4) if j_scores else None,
        "mean_integral_rel_error": round(mean_int_err, 4) if mean_int_err is not None else None,
        "n_observed": n_obs,
        "n_matched": n_obs - n_unmatched,
        "n_unmatched_obs": n_unmatched,
        "n_predicted": n_non_labile,
        "n_missing_pred": n_missing_pred,
        "pred_coverage": round(pred_cov, 4),
        "matches": sorted(matches, key=lambda r: -r["obs_ppm"]),
    }


def _candidate_score(
    gate_eval: dict[str, Any],
    align_1h: dict[str, Any],
    align_13c: dict[str, Any],
    *,
    confidence_cap: float = 100.0,
    require_complete_stereo: bool = False,
) -> float:
    """Deterministic zero-offset composite verification score (0..confidence_cap)."""
    if not gate_eval["passed_constitutional"]:
        return 0.0
    if require_complete_stereo and not gate_eval["passed_stereochemical"]:
        return 0.0
    mae_1h = align_1h.get("weighted_mae_ppm")
    if mae_1h is None:
        mae_1h = align_1h["mae_ppm"]
    mae_13c = align_13c.get("matched_mae_ppm")
    if mae_13c is None:
        mae_13c = align_13c["mae_ppm"]
    if mae_1h is None and mae_13c is None:
        return 0.0
    score = float(confidence_cap)
    if mae_13c is not None:
        # 13C MAE: 1.5 ppm -> ~6 pt penalty; 5 ppm -> ~20 pt penalty
        score -= min(55.0, 4.0 * mae_13c)
        n_unm_c = int(align_13c.get("n_unmatched_obs", 0))
        if n_unm_c > 0:
            score -= min(24.0, 4.5 * n_unm_c)
        c_max = align_13c.get("matched_max_abs_error_ppm")
        if c_max is None:
            c_max = align_13c.get("max_abs_error_ppm")
        if c_max is not None and c_max > 6.0:
            score -= min(18.0, 1.2 * (c_max - 6.0))
        cov_13c = float(align_13c.get("pred_coverage", 1.0))
        if cov_13c < 1.0:
            score -= min(45.0, 45.0 * (1.0 - cov_13c))
        score -= min(
            CARBON_COUNT_PENALTY_MAX,
            CARBON_COUNT_PENALTY * abs(align_13c.get("n_line_mismatch", 0)),
        )
    if mae_1h is not None:
        score -= min(40.0, 18.0 * mae_1h)
        m_score = align_1h.get("mean_multiplicity_score")
        if m_score is not None:
            score -= 8.0 * (1.0 - m_score)
        j_score = align_1h.get("mean_j_score")
        if j_score is not None:
            score -= 3.0 * (1.0 - j_score)
        int_err = align_1h.get("mean_integral_rel_error")
        if int_err is not None:
            score -= min(18.0, 18.0 * int_err)
        cov_1h = float(align_1h.get("pred_coverage", 1.0))
        if cov_1h < 1.0:
            score -= min(35.0, 35.0 * (1.0 - cov_1h))
    if not gate_eval["passed_stereochemical"]:
        score -= 10.0
    return round(float(max(0.0, min(confidence_cap, score))), 4)


def compute_open_world_confidence(
    scores: list[float],
    *,
    confidence_cap: float = 100.0,
    nu: float = 4.0,
    scale: float = 5.0,
    reserve_baseline: float = 72.0,
) -> dict[str, Any]:
    """Monotone Student-t open-world posterior with unseen-isomer reserve H0 (V-14)."""
    if not scores:
        return {
            "probabilities": [],
            "reserve_h0_probability": 1.0,
            "top1_probability": 0.0,
            "tier": "underdetermined",
        }
    best = max(scores)

    # Student-t log-likelihood weights relative to ideal score (confidence_cap)
    # ensures monotone mapping: higher score -> strictly higher weight, permutation invariant.
    def _student_t_weight(s: float) -> float:
        d = max(0.0, confidence_cap - s) / scale
        return (1.0 + (d * d) / nu) ** (-(nu + 1.0) / 2.0)

    weights = [_student_t_weight(s) for s in scores]
    # Reserve hypothesis H0 stays anchored at reserve_baseline so the posterior
    # probability of any candidate is strictly monotone in its score (V-14).
    w_h0 = _student_t_weight(min(confidence_cap - 1.0, reserve_baseline))
    total = sum(weights) + w_h0
    probs = [w / total for w in weights]
    p_h0 = w_h0 / total
    top1_p = max(probs)

    if top1_p >= 0.65 and best >= 75.0:
        tier = "high_confidence"
    elif top1_p >= 0.30 and best >= 55.0:
        tier = "ambiguous"
    else:
        tier = "underdetermined"

    return {
        "probabilities": [round(p, 6) for p in probs],
        "reserve_h0_probability": round(p_h0, 6),
        "top1_probability": round(top1_p, 6),
        "tier": tier,
    }


def _merge_neural_metadata(
    acc: dict[str, Any] | None, meta: dict[str, Any] | None
) -> dict[str, Any] | None:
    if not meta:
        return acc
    if acc is None:
        merged: dict[str, Any] = {
            "device": meta.get("device"),
            "zenodo_doi": meta.get("zenodo_doi"),
            "manifest_sha256": meta.get("manifest_sha256"),
            "dict_sha256": meta.get("dict_sha256"),
            "n_folds_1h": meta.get("n_folds_1h", 0),
            "n_folds_13c": meta.get("n_folds_13c", 0),
            "folds_1h": list(meta.get("folds_1h") or []),
            "folds_13c": list(meta.get("folds_13c") or []),
            "checkpoint_sha256": {
                k: dict(v) for k, v in (meta.get("checkpoint_sha256") or {}).items()
            },
        }
        if meta.get("ensemble_mode") is not None:
            merged["ensemble_mode"] = meta["ensemble_mode"]
        return merged
    if meta.get("ensemble_mode") is not None and acc.get("ensemble_mode") is None:
        acc["ensemble_mode"] = meta["ensemble_mode"]
    if int(meta.get("n_folds_1h") or 0) > int(acc.get("n_folds_1h") or 0):
        acc["n_folds_1h"] = meta["n_folds_1h"]
        acc["folds_1h"] = list(meta.get("folds_1h") or [])
    if int(meta.get("n_folds_13c") or 0) > int(acc.get("n_folds_13c") or 0):
        acc["n_folds_13c"] = meta["n_folds_13c"]
        acc["folds_13c"] = list(meta.get("folds_13c") or [])
    for nuc, digests in (meta.get("checkpoint_sha256") or {}).items():
        acc.setdefault("checkpoint_sha256", {}).setdefault(nuc, {}).update(digests)
    return acc


def _morgan_tanimoto(mol_a: Any, mol_b: Any) -> float:
    from rdkit import DataStructs
    from rdkit.Chem import rdFingerprintGenerator

    gen = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048)
    fp_a = gen.GetFingerprint(mol_a)
    fp_b = gen.GetFingerprint(mol_b)
    return round(float(DataStructs.TanimotoSimilarity(fp_a, fp_b)), 4)


def compare_isomers_mcs_parity(
    structure_a: str,
    structure_b: str,
    *,
    formula: str,
    solvent_name: str,
    experimental_1h_peaks: list[dict[str, Any]],
    experimental_13c_peaks: list[float],
    engine: str = "physics_fallback",
    allow_implicit_salt_split: bool = False,
) -> dict[str, Any]:
    """Pairwise Guardrail #2 rdFMCS localized divergence parity analysis (V-11, V-12)."""
    Chem, _, _ = _require_rdkit()
    from rdkit.Chem import rdFMCS

    solvent, solvent_warnings = resolve_solvent(solvent_name)
    stoich = summarize_stoichiometry(
        formula,
        has_13c_peaks=bool(experimental_13c_peaks),
        allow_implicit_salt_split=allow_implicit_salt_split,
    )

    mol_a = Chem.RemoveHs(parse_structure_input(structure_a))
    mol_b = Chem.RemoveHs(parse_structure_input(structure_b))
    Chem.AssignStereochemistry(mol_a, cleanIt=True, force=True)
    Chem.AssignStereochemistry(mol_b, cleanIt=True, force=True)
    tanimoto = _morgan_tanimoto(mol_a, mol_b)

    mcs = rdFMCS.FindMCS(
        [mol_a, mol_b],
        ringMatchesRingOnly=True,
        completeRingsOnly=False,
        bondCompare=rdFMCS.BondCompare.CompareOrderExact,
        atomCompare=rdFMCS.AtomCompare.CompareElements,
        timeout=5,
    )
    mcs_smarts = mcs.smartsString if mcs and mcs.numAtoms > 0 else ""
    mcs_pat = Chem.MolFromSmarts(mcs_smarts) if mcs_smarts else None

    def _mapped_stereo_divergences(
        m_a: Any,
        m_b: Any,
        pat: Any,
    ) -> tuple[set[int], set[int], set[int], set[int]]:
        if pat is None:
            return set(), set(), set(), set()
        match_a = m_a.GetSubstructMatch(pat)
        matches_b = m_b.GetSubstructMatches(pat, uniquify=False)
        if not match_a or not matches_b:
            return set(match_a), set(matches_b[0]) if matches_b else set(), set(), set()

        def _atom_stereo_sig(mol: Any, idx: int) -> tuple[str | None, bool]:
            atom = mol.GetAtomWithIdx(idx)
            cip = atom.GetProp("_CIPCode") if atom.HasProp("_CIPCode") else None
            has_tag = atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED
            return (cip, has_tag)

        def _bond_stereo_sig(mol: Any, u: int, v: int) -> Any:
            bond = mol.GetBondBetweenAtoms(u, v)
            if bond is None or bond.GetBondType() != Chem.BondType.DOUBLE:
                return None
            return bond.GetStereo()

        pat_bonds = [(b.GetBeginAtomIdx(), b.GetEndAtomIdx()) for b in pat.GetBonds()]
        best_diff_a: set[int] | None = None
        best_diff_b: set[int] | None = None
        best_match_b: tuple[int, ...] = matches_b[0]
        for cand_b in matches_b[:64]:
            diff_a: set[int] = set()
            diff_b: set[int] = set()
            for ia, ib in zip(match_a, cand_b):
                if _atom_stereo_sig(m_a, ia) != _atom_stereo_sig(m_b, ib):
                    diff_a.add(ia)
                    diff_b.add(ib)
            for u, v in pat_bonds:
                sa = _bond_stereo_sig(m_a, match_a[u], match_a[v])
                sb = _bond_stereo_sig(m_b, cand_b[u], cand_b[v])
                if sa != sb:
                    diff_a.update((match_a[u], match_a[v]))
                    diff_b.update((cand_b[u], cand_b[v]))
            if best_diff_a is None or len(diff_a) < len(best_diff_a):
                best_diff_a = diff_a
                best_diff_b = diff_b
                best_match_b = cand_b
                if not diff_a:
                    break

        stereo_a = best_diff_a or set()
        stereo_b = best_diff_b or set()
        # Handle symmetric relative-stereo diastereomers (e.g., cis/trans 1,4-disubstituted rings)
        # where CIP labels are absent on both isomers even though isomeric SMILES differ.
        if (
            not stereo_a
            and len(match_a) == m_a.GetNumHeavyAtoms()
            and len(best_match_b) == m_b.GetNumHeavyAtoms()
            and Chem.MolToSmiles(m_a, isomericSmiles=True)
            != Chem.MolToSmiles(m_b, isomericSmiles=True)
        ):
            for mol, target in ((m_a, stereo_a), (m_b, stereo_b)):
                for atom in mol.GetAtoms():
                    if atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED:
                        target.add(atom.GetIdx())
                for bond in mol.GetBonds():
                    if (
                        bond.GetBondType() == Chem.BondType.DOUBLE
                        and bond.GetStereo() != Chem.BondStereo.STEREONONE
                    ):
                        target.update((bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()))

        return set(match_a), set(best_match_b), stereo_a, stereo_b

    def _expand_diagnostic_locus(mol: Any, mcs_atoms: set[int], stereo_diff: set[int]) -> set[int]:
        n_heavy = mol.GetNumHeavyAtoms()
        core_div = (set(range(n_heavy)) - mcs_atoms) | set(stereo_diff)
        # Expand by 1-bond neighbor shell around constitutional and stereochemical divergences (Guardrail #2)
        diag = set(core_div)
        for idx in core_div:
            for nb in mol.GetAtomWithIdx(idx).GetNeighbors():
                diag.add(nb.GetIdx())
        return diag

    mcs_a, mcs_b, stereo_diff_a, stereo_diff_b = _mapped_stereo_divergences(mol_a, mol_b, mcs_pat)
    diag_a = _expand_diagnostic_locus(mol_a, mcs_a, stereo_diff_a)
    diag_b = _expand_diagnostic_locus(mol_b, mcs_b, stereo_diff_b)
    mcs_fraction = round(
        float(len(mcs_a)) / max(1, max(mol_a.GetNumHeavyAtoms(), mol_b.GetNumHeavyAtoms())), 4
    )

    # Guardrail #1: apply_calibration=False strictly enforced for inverse divergence auditing
    results = {}
    neural_provenance: dict[str, Any] | None = None
    for label, smi, cand_mol, diag_atoms in (
        ("candidate_a", structure_a, mol_a, diag_a),
        ("candidate_b", structure_b, mol_b, diag_b),
    ):
        gates = evaluate_25_gates(
            smi,
            stoichiometry=stoich,
            solvent=solvent,
            experimental_1h_peaks=experimental_1h_peaks,
            experimental_13c_peaks=experimental_13c_peaks,
        )
        sim = simulate_nmr_1d_2d(
            smi,
            solvent=solvent,
            engine=engine,
            apply_calibration=False,
            include_2d=False,
        )
        neural_provenance = _merge_neural_metadata(neural_provenance, sim.get("neural_metadata"))
        a1h = align_1h_hungarian(experimental_1h_peaks, sim["predicted_1h"])
        a13c = align_13c_hungarian(
            experimental_13c_peaks,
            sim["predicted_13c"],
            n_split_nuclei=split_nuclei(stoich.counts),
            allow_rotamer_doublets=has_rotamer_prone_motif(cand_mol),
        )
        score = _candidate_score(gates, a1h, a13c, confidence_cap=stoich.confidence_cap)

        # Partition 13C and non-labile 1H errors into diagnostic locus vs global
        def _locus_stats(
            matches: list[dict[str, Any]], key_atoms: str, exclude_labile: bool = False
        ) -> dict[str, Any]:
            all_errs = []
            diag_errs = []
            outliers = []
            for m in matches:
                if exclude_labile and m.get("is_labile"):
                    continue
                err = m.get("abs_error_ppm")
                if err is None:
                    continue
                all_errs.append(float(err))
                atoms = set(m.get(key_atoms, []))
                in_diag = bool(atoms & diag_atoms) or m.get("unmatched", False)
                if in_diag:
                    diag_errs.append(float(err))
                    outliers.append(m)
            mae_g = sum(all_errs) / len(all_errs) if all_errs else None
            mae_d = sum(diag_errs) / len(diag_errs) if diag_errs else None
            dil = (mae_d / mae_g) if (mae_g and mae_g > 1e-9 and mae_d is not None) else None
            return {
                "mae_global_ppm": round(mae_g, 4) if mae_g is not None else None,
                "mae_diagnostic_ppm": round(mae_d, 4) if mae_d is not None else None,
                "dilution_ratio": round(dil, 3) if dil is not None else None,
                "n_diagnostic_nuclei": len(diag_errs),
                "top_diagnostic_outliers": sorted(
                    outliers, key=lambda r: -(r.get("abs_error_ppm") or 0.0)
                )[:5],
            }

        results[label] = {
            "standard": gates["standard"],
            "score": score,
            "passed_constitutional": gates["passed_constitutional"],
            "passed_all_gates": gates["passed_all"],
            "stereo_regime": gates["stereo_regime"],
            "alignment_1h": a1h,
            "alignment_13c": a13c,
            "diagnostic_13c": _locus_stats(a13c["matches"], "atom_indices"),
            "diagnostic_1h": _locus_stats(
                a1h["matches"], "parent_atom_indices", exclude_labile=True
            ),
            "diagnostic_heavy_atom_indices": sorted(diag_atoms),
        }

    score_a = results["candidate_a"]["score"]
    score_b = results["candidate_b"]["score"]
    margin = round(score_a - score_b, 4)
    winner = "candidate_a" if score_a > score_b else ("candidate_b" if score_b > score_a else "tie")

    # Six-part structured spectroscopic evidence summary
    six_part_judge = {
        "1_divergence_mapping": (
            f"Shared MCS covers {mcs_fraction * 100:.1f}% of heavy atoms (Morgan Tanimoto {tanimoto:.3f}); "
            f"diagnostic locus isolates {len(diag_a)} atoms in candidate A and {len(diag_b)} atoms in candidate B."
        ),
        "2_electronic_steric_trends": (
            f"Forward engine={engine}, apply_calibration=False (Guardrail #1 zero per-candidate rescaling), "
            f"solvent={solvent.canonical_name if solvent else solvent_name}."
        ),
        "3_coupling_topology": (
            f"1H mean multiplicity match: A={results['candidate_a']['alignment_1h']['mean_multiplicity_score']}, "
            f"B={results['candidate_b']['alignment_1h']['mean_multiplicity_score']}."
        ),
        "4_local_forward_residuals": {
            "candidate_a_13c": results["candidate_a"]["diagnostic_13c"],
            "candidate_b_13c": results["candidate_b"]["diagnostic_13c"],
            "candidate_a_1h": results["candidate_a"]["diagnostic_1h"],
            "candidate_b_1h": results["candidate_b"]["diagnostic_1h"],
        },
        "5_fatal_gate_flaws": {
            "candidate_a_passed_all": results["candidate_a"]["passed_all_gates"],
            "candidate_b_passed_all": results["candidate_b"]["passed_all_gates"],
        },
        "6_verdict": (
            f"{winner} leads by {abs(margin):.2f} points "
            f"(A={score_a:.2f} vs B={score_b:.2f}; Guardrail #1 uncalibrated residuals)."
        ),
    }

    return {
        "apply_calibration": False,
        "engine": engine,
        "neural_model_provenance": neural_provenance,
        "solvent": solvent.as_dict()
        if solvent
        else {"canonical_name": None, "raw_name": solvent_name},
        "mcs_smarts": mcs_smarts,
        "mcs_fraction": mcs_fraction,
        "morgan_tanimoto": tanimoto,
        "winner": winner,
        "score_margin": margin,
        "warnings": list(solvent_warnings) + list(stoich.warnings),
        "candidate_a": results["candidate_a"],
        "candidate_b": results["candidate_b"],
        "six_part_judge": six_part_judge,
    }


def predict_2d_discriminators(
    structure_a: str,
    structure_b: str,
    *,
    solvent_name: str,
    engine: str = "physics_fallback",
    tol_1h_ppm: float = 0.20,
    tol_13c_ppm: float = 2.5,
    include_4j_w: bool = False,
) -> dict[str, Any]:
    """Compute coordinate-locked 2D correlations and discriminating *Unique cross-peaks."""
    solvent, solvent_warnings = resolve_solvent(solvent_name)
    sim_a = simulate_nmr_1d_2d(
        structure_a,
        solvent=solvent,
        engine=engine,
        apply_calibration=False,
        include_2d=True,
        include_4j_w=include_4j_w,
    )
    sim_b = simulate_nmr_1d_2d(
        structure_b,
        solvent=solvent,
        engine=engine,
        apply_calibration=False,
        include_2d=True,
        include_4j_w=include_4j_w,
    )

    c_a = sim_a["correlations_2d"]
    c_b = sim_b["correlations_2d"]
    assert c_a is not None and c_b is not None

    discriminators: dict[str, dict[str, list[dict[str, Any]]]] = {}
    specs = (
        ("cosy", "f2_1h_ppm", "f1_1h_ppm", tol_1h_ppm, tol_1h_ppm, True),
        ("hsqc", "f2_1h_ppm", "f1_13c_ppm", tol_1h_ppm, tol_13c_ppm, False),
        ("hmbc", "f2_1h_ppm", "f1_13c_ppm", tol_1h_ppm, tol_13c_ppm, False),
        ("noesy", "f2_1h_ppm", "f1_1h_ppm", tol_1h_ppm, tol_1h_ppm, True),
    )
    for exp_kind, k2, k1, t2, t1, sym in specs:
        discriminators[exp_kind] = {
            "unique_to_candidate_a": _find_unique_2d_peaks(
                c_a[exp_kind], c_b[exp_kind], k2, k1, t2, t1, symmetric=sym
            ),
            "unique_to_candidate_b": _find_unique_2d_peaks(
                c_b[exp_kind], c_a[exp_kind], k2, k1, t2, t1, symmetric=sym
            ),
        }

    neural_provenance = _merge_neural_metadata(
        sim_a.get("neural_metadata"), sim_b.get("neural_metadata")
    )

    return {
        "engine": engine,
        "neural_model_provenance": neural_provenance,
        "solvent": solvent.canonical_name if solvent else solvent_name,
        "tolerances": {"1h_ppm": tol_1h_ppm, "13c_ppm": tol_13c_ppm},
        "warnings": list(solvent_warnings),
        "candidate_a_2d": c_a,
        "candidate_b_2d": c_b,
        "discriminators": discriminators,
    }


def _find_unique_2d_peaks(
    peaks_src: list[dict[str, Any]],
    peaks_ref: list[dict[str, Any]],
    f2_key: str,
    f1_key: str,
    tol_f2: float,
    tol_f1: float,
    *,
    symmetric: bool = False,
) -> list[dict[str, Any]]:
    unique: list[dict[str, Any]] = []
    for pk in peaks_src:
        x, y = float(pk[f2_key]), float(pk[f1_key])
        matched = any(
            (abs(x - float(r[f2_key])) <= tol_f2 and abs(y - float(r[f1_key])) <= tol_f1)
            or (
                symmetric
                and abs(x - float(r[f1_key])) <= tol_f2
                and abs(y - float(r[f2_key])) <= tol_f1
            )
            for r in peaks_ref
        )
        if not matched:
            unique.append(pk)
    return unique


def summarize_2d_followup_discriminators(
    leaderboard: list[dict[str, Any]],
    *,
    solvent_name: str,
    engine: str = "physics_fallback",
    exclude_experiments: set[str] | frozenset[str] = frozenset(),
    tol_1h_ppm: float = 0.20,
    tol_13c_ppm: float = 2.5,
    max_sample_peaks: int = 5,
    precomputed_2d: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
) -> dict[str, Any] | None:
    """Summarize qualitative prospective 2D discriminators for the top two distinct contenders.

    Reuses already-computed ``predicted_1h`` and ``predicted_13c`` shifts via
    ``synthesize_2d_from_predicted_1d`` (zero redundant neural inference). Returns
    strictly qualitative forward correlation differences without converting verifier
    scores into calibrated detection probabilities or numerical information gain.
    """
    eligible = [r for r in leaderboard if r.get("passed_constitutional") and r.get("level2_smiles")]
    if len(eligible) < 2:
        return None

    Chem, _, _ = _require_rdkit()
    top_a = eligible[0]
    smi_a = str(top_a["level2_smiles"])
    try:
        mir_a = _mirror_enantiomer_smiles(Chem, parse_structure_input(smi_a))
    except Exception:
        mir_a = None

    # Prefer comparing top_a against the highest-ranked non-enantiomeric contender
    top_b = next(
        (r for r in eligible[1:] if str(r.get("level2_smiles")) not in {smi_a, mir_a}),
        eligible[1],
    )
    smi_b = str(top_b["level2_smiles"])
    is_enantiomeric = mir_a is not None and smi_b == mir_a and smi_b != smi_a

    def _cand_summary(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "label": row.get("label"),
            "level2_smiles": row.get("level2_smiles"),
            "inchikey_14": row.get("inchikey_14"),
            "inchikey_27": row.get("inchikey_27"),
            "score": row.get("consensus_rank_score", row.get("score")),
        }

    solvent, solvent_warnings = resolve_solvent(solvent_name)
    excl_lower = {e.strip().lower() for e in exclude_experiments if str(e).strip()}

    if is_enantiomeric:
        return {
            "observed_measurement": False,
            "qualitative_only": True,
            "calibration_note": (
                "Qualitative forward correlation differences only (not calibrated detection "
                "probabilities or numerical information gain)."
            ),
            "engine": engine,
            "solvent": solvent.canonical_name if solvent else solvent_name,
            "tolerances": {"1h_ppm": tol_1h_ppm, "13c_ppm": tol_13c_ppm},
            "warnings": list(solvent_warnings),
            "discrimination_type": "enantiomeric_pair",
            "compared_candidates": [_cand_summary(top_a), _cand_summary(top_b)],
            "excluded_already_acquired": sorted(e.upper() for e in excl_lower),
            "recommended_experiments": [],
            "note": (
                "Top two candidates are mirror-image enantiomers with identical 1D/2D NMR "
                "spectra in achiral solvents; chiral solvating agents, Mosher esters, VCD/ECD, "
                "or X-ray crystallography are required to assign absolute configuration."
            ),
        }

    ik14_a = top_a.get("inchikey_14")
    ik14_b = top_b.get("inchikey_14")
    disc_type = (
        "diastereomer_or_ez" if (ik14_a and ik14_a == ik14_b) else "constitutional_regioisomer"
    )

    c_a = (precomputed_2d or {}).get(smi_a)
    if c_a is None:
        c_a = synthesize_2d_from_predicted_1d(
            str(top_a.get("input_structure") or smi_a),
            predicted_1h=top_a.get("predicted_1h") or [],
            predicted_13c=top_a.get("predicted_13c") or [],
            solvent=solvent,
            engine=engine,
            input_format=str(top_a.get("_input_format") or "auto"),
            n_conformers=top_a.get("n_conformers"),
        )
    c_b = (precomputed_2d or {}).get(smi_b)
    if c_b is None:
        c_b = synthesize_2d_from_predicted_1d(
            str(top_b.get("input_structure") or smi_b),
            predicted_1h=top_b.get("predicted_1h") or [],
            predicted_13c=top_b.get("predicted_13c") or [],
            solvent=solvent,
            engine=engine,
            input_format=str(top_b.get("_input_format") or "auto"),
            n_conformers=top_b.get("n_conformers"),
        )

    specs = (
        ("hmbc", "HMBC", "f2_1h_ppm", "f1_13c_ppm", tol_1h_ppm, tol_13c_ppm, False),
        ("hsqc", "HSQC", "f2_1h_ppm", "f1_13c_ppm", tol_1h_ppm, tol_13c_ppm, False),
        ("noesy", "NOESY", "f2_1h_ppm", "f1_1h_ppm", tol_1h_ppm, tol_1h_ppm, True),
        ("cosy", "COSY", "f2_1h_ppm", "f1_1h_ppm", tol_1h_ppm, tol_1h_ppm, True),
    )

    # Physical relevance tie-breaker order: NOESY leads for diastereomers/(E)/(Z),
    # HMBC/HSQC lead for constitutional regioisomers.
    priority_order = (
        {"NOESY": 0, "HSQC": 1, "HMBC": 2, "COSY": 3}
        if disc_type == "diastereomer_or_ez"
        else {"HMBC": 0, "HSQC": 1, "COSY": 2, "NOESY": 3}
    )

    recommendations: list[dict[str, Any]] = []
    for exp_key, exp_label, k2, k1, t2, t1, sym in specs:
        if exp_key in excl_lower:
            continue
        uniq_a = _find_unique_2d_peaks(c_a[exp_key], c_b[exp_key], k2, k1, t2, t1, symmetric=sym)
        uniq_b = _find_unique_2d_peaks(c_b[exp_key], c_a[exp_key], k2, k1, t2, t1, symmetric=sym)
        n_total = len(uniq_a) + len(uniq_b)
        if n_total == 0:
            continue
        recommendations.append(
            {
                "experiment": exp_label,
                "n_unique_to_a": len(uniq_a),
                "n_unique_to_b": len(uniq_b),
                "n_total_discriminating": n_total,
                "sample_unique_to_a": uniq_a[:max_sample_peaks],
                "sample_unique_to_b": uniq_b[:max_sample_peaks],
            }
        )

    if disc_type == "diastereomer_or_ez":
        # Keep NOESY ahead whenever it offers discriminating cross-peaks
        recommendations.sort(
            key=lambda r: (
                0 if r["experiment"] == "NOESY" else 1,
                -int(r["n_total_discriminating"]),
                priority_order.get(r["experiment"], 9),
            )
        )
    else:
        recommendations.sort(
            key=lambda r: (
                -int(r["n_total_discriminating"]),
                priority_order.get(r["experiment"], 9),
            )
        )

    limitation_note: str | None = None
    if not recommendations:
        limitation_note = (
            f"No unacquired 2D NMR experiment yields distinguishing predicted cross-peaks "
            f"between the leading candidates within tolerances (+/-{tol_1h_ppm:g} ppm 1H, "
            f"+/-{tol_13c_ppm:g} ppm 13C); no preferred 2D experiment is recommended. "
            "Consider tighter 1H J-coupling inspection, additional nuclei/modalities, or "
            "higher-level DFT shift calculations."
        )

    return {
        "observed_measurement": False,
        "qualitative_only": True,
        "calibration_note": (
            "Qualitative forward correlation differences only (not calibrated detection "
            "probabilities or numerical information gain)."
        ),
        "engine": engine,
        "solvent": solvent.canonical_name if solvent else solvent_name,
        "tolerances": {"1h_ppm": tol_1h_ppm, "13c_ppm": tol_13c_ppm},
        "warnings": list(solvent_warnings),
        "discrimination_type": disc_type,
        "compared_candidates": [_cand_summary(top_a), _cand_summary(top_b)],
        "excluded_already_acquired": sorted(e.upper() for e in excl_lower),
        "recommended_experiments": recommendations,
        "note": limitation_note,
    }


def verify_candidate_pool(
    *,
    formula: str,
    solvent_name: str,
    experimental_1h_peaks: list[dict[str, Any]],
    experimental_13c_peaks: list[float],
    candidates: list[dict[str, Any]],
    engine: str = "physics_fallback",
    require_complete_stereo: bool = False,
    allow_implicit_salt_split: bool = False,
    excluded_1h_intervals: list[dict[str, Any]] | None = None,
    excluded_13c_intervals: list[dict[str, Any]] | None = None,
    include_2d_followup: bool = True,
) -> dict[str, Any]:
    """Deterministically verify and rank a candidate pool with permutation invariance (V-14)."""
    solvent, solvent_warnings = resolve_solvent(solvent_name)
    eff_1h_peaks, n_excluded_1h = filter_1h_peaks_by_exclusions(
        experimental_1h_peaks, excluded_1h_intervals or ()
    )
    eff_13c_peaks, n_excluded_13c = filter_13c_peaks_by_exclusions(
        experimental_13c_peaks, excluded_13c_intervals or ()
    )
    stoich = summarize_stoichiometry(
        formula,
        has_13c_peaks=bool(eff_13c_peaks),
        allow_implicit_salt_split=allow_implicit_salt_split,
    )

    evaluated: list[dict[str, Any]] = []
    neural_provenance: dict[str, Any] | None = None
    # Deduplicate by canonical stereochemical identity before computing open-world
    # confidence so repeated identical candidates cannot dilute posterior probabilities.
    dedup_by_key: dict[str, dict[str, Any]] = {}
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
            existing = dedup_by_key[dedup_key]
            if label not in existing["aliases"]:
                existing["aliases"].append(label)
            continue

        if gate_eval["passed_constitutional"]:
            sim = simulate_nmr_1d_2d(
                raw_struct,
                solvent=solvent,
                engine=engine,
                apply_calibration=False,
                include_2d=False,
                input_format=fmt,
            )
            neural_provenance = _merge_neural_metadata(
                neural_provenance, sim.get("neural_metadata")
            )
            a1h = align_1h_hungarian(eff_1h_peaks, sim["predicted_1h"])
            cand_mol = parse_structure_input(raw_struct, input_format=fmt)
            a13c = align_13c_hungarian(
                eff_13c_peaks,
                sim["predicted_13c"],
                excluded_intervals=excluded_13c_intervals or (),
                n_split_nuclei=split_nuclei(stoich.counts),
                allow_rotamer_doublets=has_rotamer_prone_motif(cand_mol),
            )
            score = _candidate_score(
                gate_eval,
                a1h,
                a13c,
                confidence_cap=stoich.confidence_cap,
                require_complete_stereo=require_complete_stereo,
            )
        else:
            sim = None
            a1h = {
                "mae_ppm": None,
                "rmse_ppm": None,
                "max_abs_error_ppm": None,
                "mean_multiplicity_score": None,
                "n_observed": len(eff_1h_peaks),
                "n_matched": 0,
                "n_unmatched_obs": len(eff_1h_peaks),
                "matches": [],
            }
            a13c = {
                "mae_ppm": None,
                "rmse_ppm": None,
                "max_abs_error_ppm": None,
                "n_observed": len(eff_13c_peaks),
                "n_matched": 0,
                "n_unmatched_obs": len(eff_13c_peaks),
                "matches": [],
            }
            score = 0.0

        gate16_failed = any(
            g["gate_id"] == "RDKIT_GATE_16" and not g["passed"] for g in gate_eval["gates"]
        )
        topicity_info = gate_eval.get("topicity") or {}
        cand_total_c = (
            sum(int(g.get("n_carbons", 1)) for g in topicity_info.get("c_groups", []))
            if gate16_failed and topicity_info
            else None
        )
        het_13c_allowance = 4 * (int(stoich.counts.get("F", 0)) + int(stoich.counts.get("P", 0)))
        unexplained = detect_unexplained_resonances(
            a1h,
            a13c,
            excluded_1h_intervals=excluded_1h_intervals or (),
            excluded_13c_intervals=excluded_13c_intervals or (),
            observed_13c_peaks=eff_13c_peaks if gate16_failed else (),
            candidate_total_carbons=cand_total_c,
            allowed_extra_13c_lines=het_13c_allowance,
        )
        row_entry = {
            "label": label,
            "aliases": [label],
            "input_structure": raw_struct,
            "_input_format": fmt,
            "level1_smiles": std.get("level1_smiles"),
            "level2_smiles": std.get("level2_smiles"),
            "inchikey_14": std.get("inchikey_14"),
            "inchikey_27": std.get("inchikey_27"),
            "score": score,
            "passed_constitutional": gate_eval["passed_constitutional"],
            "passed_stereochemical": gate_eval["passed_stereochemical"],
            "passed_all_gates": gate_eval["passed_all"],
            "n_gates_passed": gate_eval["n_passed"],
            "n_gates_total": gate_eval["n_total"],
            "stereo_regime": gate_eval["stereo_regime"],
            "stereo_disclosure": gate_eval["stereo_disclosure"],
            "failed_gates": [g for g in gate_eval["gates"] if not g["passed"]],
            "mae_1h_ppm": a1h["mae_ppm"],
            "mae_13c_ppm": a13c["mae_ppm"],
            "alignment_1h": a1h,
            "alignment_13c": a13c,
            "unexplained_resonances": unexplained,
            "predicted_1h": sim["predicted_1h"] if sim else [],
            "predicted_13c": sim["predicted_13c"] if sim else [],
            "embed_path": sim["embed_path"] if sim else None,
        }
        dedup_by_key[dedup_key] = row_entry
        evaluated.append(row_entry)

    for row in evaluated:
        row["aliases"] = sorted(row["aliases"])
        row["label"] = row["aliases"][0]

    # Guardrail #2: permutation-invariant pairwise rdFMCS localized divergence resolution
    # among closely ranked high-MCS contenders so shared scaffolds cannot dilute diagnostic
    # 13C/1H residuals at the site of regioisomeric or stereochemical divergence.
    _apply_pairwise_mcs_refinement(
        evaluated,
        confidence_cap=stoich.confidence_cap,
        require_complete_stereo=require_complete_stereo,
    )

    for row in evaluated:
        row.pop("_input_format", None)

    # Deterministic, permutation-invariant sort: score desc, 13C MAE asc, 1H MAE asc, inchikey_14 asc
    evaluated.sort(
        key=lambda r: (
            -float(r["score"]),
            float(r["mae_13c_ppm"]) if r["mae_13c_ppm"] is not None else 1e9,
            float(r["mae_1h_ppm"]) if r["mae_1h_ppm"] is not None else 1e9,
            r["inchikey_14"] or "~",
            r["level2_smiles"] or r["input_structure"],
        )
    )

    confidence = compute_open_world_confidence(
        [float(r["score"]) for r in evaluated],
        confidence_cap=stoich.confidence_cap,
    )
    for rank, (row, prob) in enumerate(zip(evaluated, confidence["probabilities"]), start=1):
        row["rank"] = rank
        row["posterior_probability"] = prob

    has_spectral_evidence = bool(eff_1h_peaks) or bool(eff_13c_peaks)
    n_eligible = sum(
        1
        for r in evaluated
        if r["passed_constitutional"]
        and (not require_complete_stereo or r["passed_stereochemical"])
    )
    abstain = (
        (not has_spectral_evidence) or confidence["tier"] == "underdetermined" or n_eligible == 0
    )
    abstention_reasons: list[str] = []
    if not has_spectral_evidence:
        abstention_reasons.append(
            "No experimental 1H or 13C peaks were supplied (zero spectral evidence)"
        )
    if not any(r["passed_constitutional"] for r in evaluated):
        abstention_reasons.append("No candidate passed all 19 constitutional hard RDKit gates")
    elif require_complete_stereo and n_eligible == 0:
        abstention_reasons.append(
            "No candidate passed the required stereochemical completeness gate (require_complete_stereo=true)"
        )
    if confidence["tier"] == "underdetermined":
        abstention_reasons.append(
            "Open-world Student-t confidence tier is underdetermined (unseen-isomer reserve H0 dominates)"
        )
    if solvent is None:
        abstention_reasons.append(
            f"Solvent {solvent_name!r} is outside the 17-solvent parameter table"
        )
    if evaluated and evaluated[0]["stereo_regime"] == "ENANTIOMERIC_PAIR":
        abstention_reasons.append(
            "Top candidate is an enantiomeric pair in an achiral solvent (relative configuration only)"
        )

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
    pool_warnings = list(solvent_warnings) + list(stoich.warnings)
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
        abstention_reasons.append(
            "Unmatched extra high-SNR resonance(s) outside excluded solvent intervals suggest a mixture or impurity"
        )

    final_tier = "underdetermined" if n_eligible == 0 else confidence["tier"]
    prospective_2d_followup = (
        summarize_2d_followup_discriminators(
            evaluated,
            solvent_name=solvent_name,
            engine=engine,
        )
        if (
            include_2d_followup
            and final_tier in {"ambiguous", "underdetermined"}
            and n_eligible >= 2
        )
        else None
    )

    return {
        "blind_isolation": True,
        "apply_calibration": False,
        "engine": engine,
        "neural_model_provenance": neural_provenance,
        "stoichiometry": stoich.as_dict(),
        "solvent": solvent.as_dict()
        if solvent
        else {"canonical_name": None, "raw_name": solvent_name},
        "warnings": pool_warnings,
        "mixture_or_impurity_warning": bool(top_unexplained.get("mixture_or_impurity_warning")),
        "unexplained_resonances": top_unexplained,
        "confidence_tier": final_tier,
        "reserve_h0_probability": confidence["reserve_h0_probability"],
        "abstain": abstain,
        "abstention_reasons": abstention_reasons,
        "prospective_2d_followup": prospective_2d_followup,
        "n_input_candidates": len(candidates),
        "n_candidates": len(evaluated),
        "n_gate_clean": n_eligible,
        "leaderboard": evaluated,
    }


def _apply_pairwise_mcs_refinement(
    evaluated: list[dict[str, Any]],
    *,
    confidence_cap: float = 100.0,
    require_complete_stereo: bool = False,
    score_window: float = 5.0,
    min_mcs_fraction: float = 0.65,
    max_contenders: int = 6,
) -> None:
    """Permutation-invariant Guardrail #2 rdFMCS localized divergence adjustment in place.

    Identifies closely ranked high-MCS contenders (regioisomers / diastereomers where
    a large shared scaffold dilutes global MAE) and applies a strictly antisymmetric,
    bounded adjustment based on localized diagnostic-locus 13C and non-labile 1H errors.
    """
    eligible = [
        r
        for r in evaluated
        if r.get("passed_constitutional")
        and (not require_complete_stereo or r.get("passed_stereochemical"))
        and r.get("level2_smiles")
        and float(r.get("score", 0.0)) > 0.0
    ]
    if len(eligible) < 2:
        return
    top_score = max(float(r["score"]) for r in eligible)
    contenders = [r for r in eligible if float(r["score"]) >= top_score - score_window]
    if len(contenders) < 2:
        return
    # Canonical sort ensures exact permutation invariance regardless of input order
    contenders.sort(
        key=lambda r: (
            -float(r["score"]),
            str(r.get("inchikey_27") or ""),
            str(r.get("level2_smiles") or ""),
        )
    )
    contenders = contenders[:max_contenders]

    Chem, _, _ = _require_rdkit()
    from rdkit.Chem import rdFMCS

    mols: dict[int, Any] = {}
    for idx, row in enumerate(contenders):
        # Parse the exact input_structure used during simulate_nmr_1d_2d so heavy-atom
        # indices match alignment_13c['matches'][*]['atom_indices'] 1-to-1.
        src_struct = str(row.get("input_structure") or row["level2_smiles"])
        src_fmt = str(row.get("_input_format") or "auto")
        mol = Chem.RemoveHs(parse_structure_input(src_struct, input_format=src_fmt))
        Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
        mols[idx] = mol

    def _diag_loss(row: dict[str, Any], diag_atoms: set[int]) -> tuple[float | None, int]:
        c_errs = [
            float(m["abs_error_ppm"])
            for m in row.get("alignment_13c", {}).get("matches", [])
            if not m.get("unmatched")
            and m.get("abs_error_ppm") is not None
            and (set(m.get("atom_indices", [])) & diag_atoms)
        ]
        if len(c_errs) < 2:
            return None, len(c_errs)
        h_errs = [
            float(m["abs_error_ppm"])
            for m in row.get("alignment_1h", {}).get("matches", [])
            if not m.get("unmatched")
            and not m.get("is_labile")
            and m.get("abs_error_ppm") is not None
            and (set(m.get("parent_atom_indices", [])) & diag_atoms)
        ]
        c_mean = sum(c_errs) / len(c_errs)
        c_max = max(c_errs)
        loss = (c_mean / 1.50) + 0.25 * max(0.0, c_max - 2.5) / 1.50
        if h_errs:
            loss += 0.35 * ((sum(h_errs) / len(h_errs)) / 0.15)
        return loss, len(c_errs)

    orig_scores = [float(r["score"]) for r in contenders]
    deltas: dict[int, list[float]] = {i: [] for i in range(len(contenders))}
    peers: dict[int, set[int]] = {i: {i} for i in range(len(contenders))}
    for i in range(len(contenders)):
        for j in range(i + 1, len(contenders)):
            ma, mb = mols[i], mols[j]
            max_heavy = max(1, max(ma.GetNumHeavyAtoms(), mb.GetNumHeavyAtoms()))
            mcs = rdFMCS.FindMCS(
                [ma, mb],
                ringMatchesRingOnly=True,
                completeRingsOnly=False,
                bondCompare=rdFMCS.BondCompare.CompareOrderExact,
                atomCompare=rdFMCS.AtomCompare.CompareElements,
                timeout=2,
            )
            if not mcs or mcs.numAtoms == 0:
                continue
            mcs_frac = float(mcs.numAtoms) / max_heavy
            if mcs_frac < min_mcs_fraction:
                continue
            pat = Chem.MolFromSmarts(mcs.smartsString)
            if pat is None:
                continue
            match_a = set(ma.GetSubstructMatch(pat))
            match_b = set(mb.GetSubstructMatch(pat))
            if not match_a or not match_b:
                continue

            def _expand(m: Any, shared: set[int]) -> set[int]:
                core = set(range(m.GetNumHeavyAtoms())) - shared
                if not core:
                    # Pure stereoisomers: use chiral centers and E/Z double bonds
                    for a in m.GetAtoms():
                        if a.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED:
                            core.add(a.GetIdx())
                    for b in m.GetBonds():
                        if (
                            b.GetBondType() == Chem.BondType.DOUBLE
                            and b.GetStereo() != Chem.BondStereo.STEREONONE
                        ):
                            core.update((b.GetBeginAtomIdx(), b.GetEndAtomIdx()))
                diag = set(core)
                for u in core:
                    for nb in m.GetAtomWithIdx(u).GetNeighbors():
                        diag.add(nb.GetIdx())
                return diag

            diag_a = _expand(ma, match_a)
            diag_b = _expand(mb, match_b)
            loss_a, nc_a = _diag_loss(contenders[i], diag_a)
            loss_b, nc_b = _diag_loss(contenders[j], diag_b)
            if loss_a is None or loss_b is None or nc_a < 2 or nc_b < 2:
                continue
            # Scale smoothly by how strongly the shared scaffold dilutes global MAE
            dilution_w = min(2.5, 0.8 + 2.0 * max(0.0, mcs_frac - min_mcs_fraction))
            adv = max(-3.5, min(3.5, dilution_w * (loss_b - loss_a)))
            deltas[i].append(adv)
            deltas[j].append(-adv)
            peers[i].add(j)
            peers[j].add(i)

    for idx, row in enumerate(contenders):
        if deltas[idx]:
            adj = sum(deltas[idx]) / len(deltas[idx])
            # Independence of irrelevant alternatives (IIA) ceiling: winning a pairwise
            # localized comparison against a lower-scoring high-MCS sibling can reorder
            # within the peer group but must never inflate a candidate above the highest
            # raw score in its compared peer neighborhood (so adding a weak sibling can
            # never catapult a scaffold past an unrelated higher-scoring contender).
            peer_ceiling = min(confidence_cap, max(orig_scores[k] for k in peers[idx]))
            new_score = max(0.0, min(peer_ceiling, orig_scores[idx] + adj))
            row["mcs_localized_adjustment"] = round(new_score - orig_scores[idx], 4)
            row["score"] = round(float(new_score), 4)
