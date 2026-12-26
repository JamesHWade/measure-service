"""Multi-agent Stage-1 consensus (SP1), six-axis pattern score (E_pat), Psi objective,
and OOD epistemic calibration for blind NMR structure elucidation (#172).

Pure-chemistry module inside ``measure_methods.nmr`` with zero MCP, SQLite, HTTP,
or web-lookup imports so ``audit_no_network_or_db_imports()`` remains strictly clean.
"""

from __future__ import annotations

import math
from typing import Any

from .gates import _require_rdkit, detect_intramolecular_chelate_hydrogens, parse_structure_input
from .multimodal import verify_multimodal_candidate_pool
from .scoring import verify_candidate_pool
from .spectra_1d import filter_1h_peaks_by_exclusions, filter_13c_peaks_by_exclusions

C13_BASE_SIGMA_PPM = 1.35
C13_OOD_ATOM_THRESHOLD_PPM = 1.80
ROTAMER_DOUBLET_DELTA_PPM = 0.30
ROTAMER_DOUBLET_MIN_PPM = 105.0

_HYB_BANDS: tuple[tuple[float, float], ...] = (
    (-50.0, 16.5),
    (16.5, 50.0),
    (50.0, 96.0),
    (96.0, 160.0),
    (160.0, 260.0),
)
_HYB_BUFFER_PPM = 3.5


def count_close_sp2_rotamer_doublets(observed_13c: list[float]) -> int:
    """Count non-overlapping closely spaced experimental sp2 13C doublets (<=0.30 ppm)."""
    sp2 = sorted(float(v) for v in observed_13c if float(v) >= ROTAMER_DOUBLET_MIN_PPM)
    n_doublets = 0
    i = 0
    while i + 1 < len(sp2):
        if (sp2[i + 1] - sp2[i]) <= ROTAMER_DOUBLET_DELTA_PPM:
            n_doublets += 1
            i += 2
        else:
            i += 1
    return n_doublets


def compute_13c_epistemic_diagnostics(alignment_13c: dict[str, Any]) -> dict[str, Any]:
    """Compute heteroscedastic 13C MAE and out-of-distribution epistemic uncertainty metrics."""
    matches = alignment_13c.get("matches") or []
    matched = [m for m in matches if not m.get("unmatched") and m.get("abs_error_ppm") is not None]
    stds = [
        float(m["epistemic_std_ppm"]) for m in matched if m.get("epistemic_std_ppm") is not None
    ]
    if not stds:
        return {
            "has_epistemic": False,
            "weighted_13c_mae_ppm": alignment_13c.get("matched_mae_ppm"),
            "mean_13c_epistemic_std_ppm": None,
            "max_13c_epistemic_std_ppm": None,
            "n_ood_13c_atoms": 0,
            "ood_high_epistemic": False,
        }

    s0_sq = C13_BASE_SIGMA_PPM * C13_BASE_SIGMA_PPM
    w_sum = 0.0
    we_sum = 0.0
    for m in matched:
        err = float(m["abs_error_ppm"])
        s_ep = float(m.get("epistemic_std_ppm") or 0.0)
        w = s0_sq / (s0_sq + s_ep * s_ep)
        w_sum += w
        we_sum += w * err
    w_mae = round(float(we_sum / max(w_sum, 1e-12)), 4)
    n_ood = sum(1 for s in stds if s >= C13_OOD_ATOM_THRESHOLD_PPM)
    max_std = max(stds)
    mean_std = sum(stds) / len(stds)
    return {
        "has_epistemic": True,
        "weighted_13c_mae_ppm": w_mae,
        "mean_13c_epistemic_std_ppm": round(mean_std, 4),
        "max_13c_epistemic_std_ppm": round(max_std, 4),
        "n_ood_13c_atoms": n_ood,
        "ood_high_epistemic": bool(n_ood >= 2 or max_std >= 2.50),
    }


def _has_strong_downfield_labile_motif(Chem: Any, mol: Any) -> bool:
    """Return True if mol has a functional motif capable of labile 1H >= 11.2 ppm."""
    mol_h = Chem.AddHs(mol)
    if detect_intramolecular_chelate_hydrogens(mol_h):
        return True
    smarts_list = (
        "[CX3](=O)[OX2H1]",  # carboxylic acid
        "[CX3](=O)[NX3H1][NX2]=[CX3]",  # acylhydrazone NH
        "[CX3](=O)[NX3H1][CX3](=O)",  # imide NH
        "[c,C](=O)[nH;r5,r6]",  # lactam / pyridone / pyrimidinone NH
        "[NX3H1;r5,r6][CX3](=O)",  # cyclic lactam NH
        "[nX2]1ccccc1-[CX3](=O)[NX3H1]",  # 2-picolinamide / 2-picolinohydrazide S(5) NH
        "[OX2H1][c]1[c]([CX3]=O)[c,n][c,n][c,n][c,n]1",  # ortho-hydroxyaryl carbonyl
        "[OX2H1][CX3]=[CX3][CX3]=O",  # beta-dicarbonyl enol
    )
    for sma in smarts_list:
        pat = Chem.MolFromSmarts(sma)
        if pat is not None and mol.HasSubstructMatch(pat):
            return True
    return False


def _count_s6_alkoxy_benzamide_chelates(Chem: Any, mol: Any) -> int:
    """Count S(6) ortho-alkoxy/hydroxy benzamide chelates (o-RO-Ar-C(=O)NH-)."""
    pat = Chem.MolFromSmarts("[OX2;H1,$(O-[#6])]-[c;r6]:[c;r6]-[CX3](=O)-[NX3H1]")
    if pat is None:
        return 0
    return len(mol.GetSubstructMatches(pat))


def _count_ortho_alkoxy_anilides(Chem: Any, mol: Any) -> int:
    """Count ortho-alkoxy/hydroxy anilides (o-RO-Ar-NH-C(=O)-)."""
    pat = Chem.MolFromSmarts("[OX2;H1,$(O-[#6])]-[c;r6]:[c;r6]-[NX3H1]-[CX3](=O)")
    if pat is None:
        return 0
    return len(mol.GetSubstructMatches(pat))


def compute_spectroscopic_pattern_score(
    *,
    structure: str,
    input_format: str = "auto",
    solvent_name: str,
    observed_1h_peaks: list[dict[str, Any]],
    observed_13c_peaks: list[float],
    predicted_1h: list[dict[str, Any]],
    predicted_13c: list[dict[str, Any]],
    alignment_1h: dict[str, Any],
    alignment_13c: dict[str, Any],
) -> dict[str, Any]:
    """Compute the six-axis spectroscopic pattern score E_pat in [0, 1] (zero dataset priors)."""
    Chem, _, _ = _require_rdkit()
    mol = Chem.RemoveHs(parse_structure_input(structure, input_format=input_format))

    # 1. S_sym: rotamer-aware unique carbon-count symmetry concordance
    n_obs_c = len(observed_13c_peaks)
    n_pred_c = len(predicted_13c)
    n_rot_doublets = count_close_sp2_rotamer_doublets(observed_13c_peaks)
    if n_obs_c == 0:
        s_sym = 1.0
    else:
        c_def = max(0, n_obs_c - (n_pred_c + n_rot_doublets))
        c_surp = max(0, n_pred_c - n_obs_c - max(2, round(0.10 * n_pred_c)))
        s_sym = math.exp(-0.45 * c_def - 0.10 * c_surp)

    # 2. S_hyb: 5-band 13C hybridization budget with +/- 3.5 ppm boundary buffer
    if n_obs_c == 0 or n_pred_c == 0:
        s_hyb = 1.0
    else:
        pred_c_shifts = [float(g["shift_ppm"]) for g in predicted_13c]
        band_deficit = 0
        for lo, hi in _HYB_BANDS:
            n_o = sum(1 for v in observed_13c_peaks if lo <= float(v) < hi)
            # Buffer gives predicted shifts near band edges credit in neighboring bands
            n_p = sum(
                1 for v in pred_c_shifts if (lo - _HYB_BUFFER_PPM) <= v < (hi + _HYB_BUFFER_PPM)
            )
            band_deficit += max(0, n_o - n_p)
        s_hyb = math.exp(-0.35 * band_deficit)

    # 3. S_spin,J: multiplicity and J-coupling concordance
    mult_rate = alignment_1h.get("mean_multiplicity_score")
    j_score = alignment_1h.get("mean_j_score")
    if mult_rate is None:
        s_spin_j = 1.0
    else:
        n_j_matched = sum(
            1
            for m in (alignment_1h.get("matches") or [])
            if not m.get("unmatched") and m.get("j_score") is not None
        )
        if j_score is not None and n_j_matched > 0:
            w_j = min(0.45, 0.12 * n_j_matched)
            s_spin_j = (1.0 - w_j) * float(mult_rate) + w_j * float(j_score)
        else:
            s_spin_j = float(mult_rate)
        s_spin_j = max(0.0, min(1.0, s_spin_j))

    # 4. S_pol: mean-centered sub-manifold internal spacing + outlier tail decay
    c_matches = [
        m
        for m in (alignment_13c.get("matches") or [])
        if not m.get("unmatched") and m.get("residual_ppm") is not None
    ]
    if c_matches:
        sub_manifolds = (
            [float(m["residual_ppm"]) for m in c_matches if float(m["obs_ppm"]) >= 142.0],
            [float(m["residual_ppm"]) for m in c_matches if 96.0 <= float(m["obs_ppm"]) < 142.0],
            [float(m["residual_ppm"]) for m in c_matches if float(m["obs_ppm"]) < 96.0],
        )
        centered_errs: list[float] = []
        for res_list in sub_manifolds:
            if len(res_list) >= 2:
                mu = sum(res_list) / len(res_list)
                centered_errs.extend(abs(r - mu) for r in res_list)
            elif len(res_list) == 1:
                centered_errs.append(abs(res_list[0]))
        mae_int = sum(centered_errs) / max(1, len(centered_errs))
        s_spacing = math.exp(-mae_int / 2.20)
        c_max = float(alignment_13c.get("matched_max_abs_error_ppm") or 0.0)
    else:
        s_spacing = 1.0
        c_max = 0.0

    h_nonlab_errs = [
        float(m["abs_error_ppm"])
        for m in (alignment_1h.get("matches") or [])
        if not m.get("unmatched") and not m.get("is_labile") and m.get("abs_error_ppm") is not None
    ]
    h_max = max(h_nonlab_errs) if h_nonlab_errs else 0.0
    s_tail = math.exp(-max(0.0, c_max - 8.5) / 7.5) * math.exp(-max(0.0, h_max - 0.35) / 0.45)
    s_pol = 0.55 * s_spacing + 0.45 * s_tail

    # 5. S_labile: intramolecular H-bond and deshielded-labile consistency
    labile_pen = 0.0
    obs_shifts_1h = [float(p["shift_ppm"]) for p in observed_1h_peaks]
    has_very_downfield = any(v >= 11.2 for v in obs_shifts_1h)
    if has_very_downfield and not _has_strong_downfield_labile_motif(Chem, mol):
        labile_pen += 0.25
    # S(6) chelated ortho-alkoxy benzamide check when observed NH in 9.2..11.2 ppm
    has_chelated_nh_band = any(
        9.2 <= float(p["shift_ppm"]) <= 11.2
        and str(p.get("multiplicity") or "").strip().lower() in {"", "s", "br s", "bs"}
        for p in observed_1h_peaks
    )
    if has_chelated_nh_band:
        n_s6 = _count_s6_alkoxy_benzamide_chelates(Chem, mol)
        n_anilide_o = _count_ortho_alkoxy_anilides(Chem, mol)
        if n_s6 > 0:
            labile_pen -= 0.05
        elif n_anilide_o > 0:
            labile_pen += 0.06
    if solvent_name.lower().startswith("dmso"):
        n_obs_lab = sum(
            1
            for p in observed_1h_peaks
            if float(p["shift_ppm"]) >= 9.5
            and str(p.get("multiplicity") or "").strip().lower() in {"", "s", "br s", "bs"}
        )
        n_pred_lab = sum(int(g.get("n_protons", 1)) for g in predicted_1h if g.get("is_labile"))
        if n_obs_lab > n_pred_lab + 1:
            labile_pen += 0.25
    s_labile = max(0.0, min(1.0, 1.0 - labile_pen))

    # 6. S_2d: non-labile C-H proton stoichiometry parity (critical in protic solvents)
    obs_h_total = sum(
        float(p["integral_h"])
        for p in observed_1h_peaks
        if p.get("integral_h") is not None and float(p["integral_h"]) > 0.0
    )
    all_have_int = bool(observed_1h_peaks) and all(
        p.get("integral_h") is not None and float(p["integral_h"]) > 0.0 for p in observed_1h_peaks
    )
    if all_have_int and obs_h_total > 0.0:
        pred_ch_h = sum(
            int(g.get("n_protons", 1))
            for g in predicted_1h
            if not g.get("is_labile") and not g.get("exchanged_in_solvent")
        )
        pred_all_vis_h = sum(
            int(g.get("n_protons", 1)) for g in predicted_1h if not g.get("exchanged_in_solvent")
        )
        # Observed total integrals should lie between non-labile C-H and all visible H
        if pred_ch_h - 0.5 <= obs_h_total <= pred_all_vis_h + 0.5:
            s_2d = 1.0
        else:
            nearest = pred_ch_h if obs_h_total < pred_ch_h else pred_all_vis_h
            s_2d = max(
                0.0, 1.0 - abs(obs_h_total - nearest) / max(1.0, obs_h_total, float(nearest))
            )
    else:
        s_2d = 1.0

    e_pat = (
        0.22 * s_sym + 0.18 * s_hyb + 0.22 * s_spin_j + 0.18 * s_pol + 0.10 * s_labile + 0.10 * s_2d
    )
    return {
        "e_pat": round(e_pat, 4),
        "s_sym": round(s_sym, 4),
        "s_hyb": round(s_hyb, 4),
        "s_spin_j": round(s_spin_j, 4),
        "s_pol": round(s_pol, 4),
        "s_labile": round(s_labile, 4),
        "s_2d": round(s_2d, 4),
        "n_rotamer_doublets_detected": n_rot_doublets,
    }


def _bounded_offset_13c_mae(
    alignment_13c: dict[str, Any], max_offset_ppm: float = 2.0
) -> float | None:
    """Compute legacy Stage-1 13C MAE after a single bounded global offset in [-2, +2] ppm."""
    matched = [
        m
        for m in (alignment_13c.get("matches") or [])
        if not m.get("unmatched") and m.get("residual_ppm") is not None
    ]
    if not matched:
        return None
    residuals = sorted(float(m["residual_ppm"]) for m in matched)
    med = residuals[len(residuals) // 2]
    offset = max(-max_offset_ppm, min(max_offset_ppm, med))
    return float(sum(abs(r - offset) for r in residuals) / len(residuals))


def compute_psi_and_sp1(
    *,
    row: dict[str, Any],
    pattern: dict[str, Any],
    ood: dict[str, Any],
    n_obs_13c: int,
    n_obs_1h: int,
    votes: int = 0,
    n_agents: int = 1,
    n_pipelines: int = 1,
) -> dict[str, Any]:
    """Compute Psi(G), Stage-1 consensus SP1, cross-pipeline M1, and cumulative score S_cum."""
    passed_const = bool(row.get("passed_constitutional"))
    n_failed = max(0, int(row.get("n_gates_total", 25)) - int(row.get("n_gates_passed", 0)))

    a13 = row.get("alignment_13c") or {}
    a1 = row.get("alignment_1h") or {}

    c_matched = a13.get("matched_mae_ppm")
    if c_matched is None:
        c_matched = a13.get("mae_ppm")
    c_weighted = ood.get("weighted_13c_mae_ppm")
    if c_matched is not None and c_weighted is not None and ood.get("ood_high_epistemic"):
        # Under high OOD epistemic variance, blend heteroscedastic and raw matched 13C MAE
        c_eff = 0.55 * float(c_weighted) + 0.45 * float(c_matched)
    elif c_matched is not None:
        c_eff = float(c_matched)
    else:
        c_eff = None

    h_eff = a1.get("weighted_mae_ppm")
    if h_eff is None:
        h_eff = a1.get("matched_mae_ppm")
    if h_eff is None:
        h_eff = a1.get("mae_ppm")

    # Degree-of-freedom-balanced shift loss L_shift
    has_1d_shifts = c_eff is not None or h_eff is not None
    if c_eff is not None and h_eff is not None:
        sq_c = math.sqrt(max(1, n_obs_13c))
        sq_h = math.sqrt(max(1, n_obs_1h))
        w_c = sq_c / (sq_c + sq_h)
        w_h = 1.0 - w_c
        l_shift = w_c * (float(c_eff) / 1.50) + w_h * (float(h_eff) / 0.15)
    elif c_eff is not None:
        l_shift = float(c_eff) / 1.50
    elif h_eff is not None:
        l_shift = float(h_eff) / 0.15
    else:
        l_shift = max(0.0, (100.0 - float(row.get("score", 0.0))) / 18.0)

    # Soft penalties for unmatched resonances beyond detected rotamer doublets
    n_unm_c = int(a13.get("n_unmatched_obs", 0))
    n_rot = int(pattern.get("n_rotamer_doublets_detected", 0))
    excess_unm_c = max(0, n_unm_c - n_rot)
    n_unm_h = int(a1.get("n_unmatched_obs", 0))
    n_soft = float(excess_unm_c) + 0.5 * float(n_unm_h)

    e_pat = float(pattern["e_pat"])
    if not passed_const:
        psi = max(0.0, min(24.9, 25.0 - 8.0 * l_shift - 10.0 * max(1, n_failed)))
    elif not has_1d_shifts:
        # 2D-only / multimodal-without-1D mode: preserve the verified multimodal score directly
        psi = max(0.0, min(100.0, float(row.get("score", 0.0))))
    else:
        psi_raw = 100.0 - 18.0 * l_shift + 12.0 * e_pat - 4.5 * n_soft
        if psi_raw > 95.0:
            psi = 95.0 + 4.95 * math.tanh((psi_raw - 95.0) / 15.0)
        else:
            psi = max(0.0, psi_raw)

    # Stage-1 consensus score SP1 (only active when multi-agent votes are provided)
    c_ref = _bounded_offset_13c_mae(a13, max_offset_ppm=2.0)
    h_raw = (
        a1.get("matched_mae_ppm") if a1.get("matched_mae_ppm") is not None else a1.get("mae_ppm")
    )
    if c_ref is not None and h_raw is not None:
        l_legacy = float(c_ref) + 6.0 * float(h_raw)
    elif c_ref is not None:
        l_legacy = float(c_ref)
    elif h_raw is not None:
        l_legacy = 6.0 * float(h_raw)
    else:
        l_legacy = max(0.0, (100.0 - float(row.get("score", 0.0))) / 8.0)

    sp1: float | None = None
    vote_frac = float(votes) / max(1, int(n_agents)) if n_agents > 0 else 0.0
    layer2_score = float(row.get("score", 0.0))
    # Strict spectroscopic safeguard: consensus vote tier requires passing all constitutional
    # gates AND a viable spectroscopic fit (e_pat >= 0.55, l_legacy <= 6.0, Layer-2 >= 65.0).
    strong_consensus = (
        int(n_agents) >= 3
        and int(votes) >= 3
        and vote_frac >= 0.60
        and passed_const
        and e_pat >= 0.55
        and l_legacy <= 6.0
        and layer2_score >= 65.0
    )
    if int(n_agents) >= 2 and int(votes) > 0:
        if not passed_const:
            sp1 = max(
                2.0, 24.80 - 16.0 * math.tanh(l_legacy / 12.0) - 2.5 * min(3, max(0, n_failed - 1))
            )
        elif strong_consensus:
            sp1 = 98.80 - 15.00 * math.tanh(l_legacy / 10.0)
        else:
            sp1 = 83.50 - 35.00 * math.tanh(l_legacy / 14.0)

    # Cross-pipeline merge M1 and cumulative score S_cum
    if not passed_const or psi <= 0.0:
        m1 = 0.0
        s_cum = max(0.0, sp1 or 0.0) if not passed_const else 0.0
    elif sp1 is not None:
        m1 = 0.55 * max(sp1, psi) + 0.25 * sp1 + 0.20 * psi
        s_cum = max(sp1, m1, psi)
    else:
        pipe_factor = min(3, max(1, int(n_pipelines))) / 3.0
        m1 = 0.55 * psi + 0.25 * psi * pipe_factor + 0.20 * psi
        s_cum = max(psi, m1)

    return {
        "l_shift": round(l_shift, 4),
        "l_legacy": round(l_legacy, 4),
        "psi": round(psi, 4),
        "sp1": round(sp1, 4) if sp1 is not None else None,
        "m1": round(m1, 4),
        "cumulative_score": round(s_cum, 4),
        "strong_consensus": strong_consensus,
        "votes": int(votes),
        "n_agents": int(n_agents),
        "vote_fraction": round(vote_frac, 4),
    }


def evaluate_escalation_triggers(
    *,
    leaderboard: list[dict[str, Any]],
    confidence_tier: str,
    score_threshold: float = 90.0,
    max_13c_err_threshold: float = 5.0,
) -> dict[str, Any]:
    """Decide whether automatic Deeper Search / multi-agent escalation is warranted."""
    if not leaderboard:
        return {
            "escalation_recommended": True,
            "consensus_conflict": False,
            "escalation_reasons": ["No valid candidates in leaderboard"],
        }

    top1 = leaderboard[0]
    reasons: list[str] = []
    raw_score = float(top1.get("score", 0.0))
    a13 = top1.get("alignment_13c") or {}
    ood = top1.get("ood_diagnostics") or {}

    if not top1.get("passed_constitutional"):
        reasons.append("Top-1 candidate failed hard constitutional RDKit gates")
    if raw_score < score_threshold:
        reasons.append(
            f"Top-1 Layer-2 score ({raw_score:.2f}) is below threshold ({score_threshold:.1f})"
        )
    n_unm_c = int(a13.get("n_unmatched_obs", 0))
    if n_unm_c > 0:
        reasons.append(f"Top-1 leaves {n_unm_c} observed 13C resonance(s) unmatched")
    c_max = a13.get("matched_max_abs_error_ppm")
    if c_max is not None and float(c_max) > max_13c_err_threshold:
        reasons.append(
            f"Top-1 max matched 13C residual ({float(c_max):.2f} ppm) exceeds {max_13c_err_threshold:.1f} ppm"
        )
    if confidence_tier in {"ambiguous", "underdetermined", "refuted"}:
        reasons.append(f"Open-world confidence tier is {confidence_tier!r}")

    # Check margin against top distinct Level-1 runner-up under high OOD epistemic uncertainty
    top1_ik14 = top1.get("inchikey_14")
    runner_up = next(
        (r for r in leaderboard[1:] if r.get("inchikey_14") != top1_ik14),
        None,
    )
    if ood.get("ood_high_epistemic"):
        if runner_up is None or (raw_score - float(runner_up.get("score", 0.0))) < 3.0:
            reasons.append(
                f"High 13C OOD epistemic uncertainty (max std {ood.get('max_13c_epistemic_std_ppm')} ppm, "
                f"{ood.get('n_ood_13c_atoms')} OOD atom(s)) with tight runner-up margin"
            )

    # Detect conflict between highest raw Layer-2 score and highest multi-agent vote count
    best_raw = max(leaderboard, key=lambda r: float(r.get("score", 0.0)))
    best_voted = max(
        leaderboard,
        key=lambda r: (
            int((r.get("consensus") or {}).get("votes", 0)),
            float(r.get("score", 0.0)),
        ),
    )
    consensus_conflict = int(
        (best_voted.get("consensus") or {}).get("votes", 0)
    ) >= 2 and best_raw.get("inchikey_14") != best_voted.get("inchikey_14")
    if consensus_conflict:
        reasons.append(
            f"Stage-1 consensus leader ({best_voted.get('inchikey_14')}) differs from raw Layer-2 leader ({best_raw.get('inchikey_14')})"
        )

    return {
        "escalation_recommended": bool(reasons),
        "consensus_conflict": consensus_conflict,
        "escalation_reasons": reasons,
    }


def rank_consensus_elucidation_pool(
    *,
    formula: str | None,
    solvent_name: str,
    experimental_1h_peaks: list[dict[str, Any]],
    experimental_13c_peaks: list[float],
    candidates: list[dict[str, Any]],
    n_agents: int | None = None,
    measured_2d_planes: list[dict[str, Any]] | None = None,
    ms_evidence: dict[str, Any] | None = None,
    ir_evidence: dict[str, Any] | None = None,
    engine: str = "physics_fallback",
    require_complete_stereo: bool = False,
    excluded_1h_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    excluded_13c_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
) -> dict[str, Any]:
    """Verify and rank a multi-agent elucidation pool using Layer-2 + E_pat + Psi + SP1 consensus.

    Each candidate dict accepts:
      - ``structure`` (required SMILES/InChI/MolBlock)
      - ``label`` (optional string)
      - ``votes`` (optional int, Stage-1 proposer vote count)
      - ``proposers`` (optional list[str] of independent agent/pipeline IDs; deduplicated
        at the canonical Level-1 ``inchikey_14`` level)
      - ``n_pipelines`` (optional int in 1..3 for cross-pipeline discovery count)
    """
    if not candidates:
        raise ValueError("rank_consensus_elucidation_pool requires at least one candidate")

    eff_1h, _ = filter_1h_peaks_by_exclusions(experimental_1h_peaks, excluded_1h_intervals)
    eff_13c, _ = filter_13c_peaks_by_exclusions(experimental_13c_peaks, excluded_13c_intervals)

    use_multimodal = bool(measured_2d_planes or ms_evidence or ir_evidence) or formula is None
    if use_multimodal:
        base_verdict = verify_multimodal_candidate_pool(
            solvent_name=solvent_name,
            experimental_1h_peaks=experimental_1h_peaks,
            experimental_13c_peaks=experimental_13c_peaks,
            candidates=candidates,
            formula=formula,
            measured_2d_planes=measured_2d_planes,
            ms_evidence=ms_evidence,
            ir_evidence=ir_evidence,
            engine=engine,
            require_complete_stereo=require_complete_stereo,
            excluded_1h_intervals=list(excluded_1h_intervals),
            excluded_13c_intervals=list(excluded_13c_intervals),
        )
    else:
        base_verdict = verify_candidate_pool(
            formula=str(formula),
            solvent_name=solvent_name,
            experimental_1h_peaks=experimental_1h_peaks,
            experimental_13c_peaks=experimental_13c_peaks,
            candidates=candidates,
            engine=engine,
            require_complete_stereo=require_complete_stereo,
            excluded_1h_intervals=list(excluded_1h_intervals),
            excluded_13c_intervals=list(excluded_13c_intervals),
        )

    # Aggregate independent agent votes and proposer sets at the canonical Level-1 (IK14) level
    Chem, _, _ = _require_rdkit()
    proposers_by_ik14: dict[str, set[str]] = {}
    explicit_votes_by_ik14: dict[str, int] = {}
    pipelines_by_ik14: dict[str, int] = {}
    all_proposers: set[str] = set()
    max_explicit_votes = 0

    for item in candidates:
        raw_s = str(item.get("structure") or "")
        fmt = str(item.get("input_format", "auto"))
        try:
            mol = Chem.RemoveHs(parse_structure_input(raw_s, input_format=fmt))
            ik14 = Chem.MolToInchiKey(mol).split("-")[0]
        except Exception:
            ik14 = f"invalid:{raw_s.strip()}"
        props = [str(p).strip() for p in (item.get("proposers") or []) if str(p).strip()]
        if props:
            proposers_by_ik14.setdefault(ik14, set()).update(props)
            all_proposers.update(props)
        v_raw = int(item.get("votes") or 0)
        if v_raw > 0:
            explicit_votes_by_ik14[ik14] = max(explicit_votes_by_ik14.get(ik14, 0), v_raw)
            max_explicit_votes = max(max_explicit_votes, v_raw)
        np_raw = int(item.get("n_pipelines") or 1)
        pipelines_by_ik14[ik14] = max(pipelines_by_ik14.get(ik14, 1), np_raw)

    eff_n_agents = (
        int(n_agents) if n_agents is not None else max(1, len(all_proposers), max_explicit_votes)
    )

    enriched: list[dict[str, Any]] = []
    for row in base_verdict["leaderboard"]:
        r = dict(row)
        ik14 = str(r.get("inchikey_14") or f"invalid:{r.get('input_structure')}")
        prop_set = sorted(proposers_by_ik14.get(ik14, set()))
        votes = max(len(prop_set), explicit_votes_by_ik14.get(ik14, 0))
        n_pipes = pipelines_by_ik14.get(ik14, 1)

        ood = compute_13c_epistemic_diagnostics(r.get("alignment_13c") or {})
        if r.get("passed_constitutional") and r.get("level2_smiles"):
            pattern = compute_spectroscopic_pattern_score(
                structure=str(r.get("input_structure") or r["level2_smiles"]),
                input_format=str(r.get("_input_format") or "auto"),
                solvent_name=solvent_name,
                observed_1h_peaks=eff_1h,
                observed_13c_peaks=eff_13c,
                predicted_1h=r.get("predicted_1h") or [],
                predicted_13c=r.get("predicted_13c") or [],
                alignment_1h=r.get("alignment_1h") or {},
                alignment_13c=r.get("alignment_13c") or {},
            )
        else:
            pattern = {
                "e_pat": 0.0,
                "s_sym": 0.0,
                "s_hyb": 0.0,
                "s_spin_j": 0.0,
                "s_pol": 0.0,
                "s_labile": 0.0,
                "s_2d": 0.0,
                "n_rotamer_doublets_detected": count_close_sp2_rotamer_doublets(eff_13c),
            }

        cons = compute_psi_and_sp1(
            row=r,
            pattern=pattern,
            ood=ood,
            n_obs_13c=len(eff_13c),
            n_obs_1h=len(eff_1h),
            votes=votes,
            n_agents=eff_n_agents,
            n_pipelines=n_pipes,
        )
        # Preserve multimodal delta contribution on top of Psi when 2D/MS/IR evidence is present
        mm_delta = 0.0
        if use_multimodal:
            mm_delta = (
                float((r.get("evidence_2d") or {}).get("score_delta", 0.0))
                + float((r.get("evidence_ms") or {}).get("score_delta", 0.0))
                + float((r.get("evidence_ir") or {}).get("score_delta", 0.0))
            )
            cons["multimodal_delta"] = round(mm_delta, 4)
            if r.get("passed_constitutional"):
                cons["cumulative_score"] = round(
                    max(0.0, min(100.0, float(cons["cumulative_score"]) + 0.5 * mm_delta)), 4
                )

        # Anchor spectroscopic ranking on our Guardrail-#2-verified Layer-2 score
        # (preserving localized rdFMCS parity, 1H multiplicity/integral scoring, and
        # carbon-line symmetry discrimination), adding a bounded chelation tie-break
        # when a downfield (>= 11.2 ppm) exchangeable/chelated signal is observed.
        has_downfield_labile = any(float(p.get("shift_ppm", 0.0)) >= 11.2 for p in eff_1h)
        labile_adj = (
            round(0.40 * (float(pattern["s_labile"]) - 0.5), 4)
            if (r.get("passed_constitutional") and has_downfield_labile)
            else 0.0
        )
        layer2_score = float(r.get("score", 0.0))
        spectroscopic_score = round(max(0.0, min(100.0, layer2_score + labile_adj)), 4)

        has_votes = eff_n_agents >= 3 and any(
            v > 0 for v in (votes, max_explicit_votes, len(all_proposers))
        )
        if not r.get("passed_constitutional"):
            rank_score = round(min(24.9, layer2_score), 4)
        elif has_votes and cons["strong_consensus"] and cons["sp1"] is not None:
            # Independent Stage-1 majority consensus on a spectroscopically viable candidate
            # provides calibrated OOD-resilient promotion without ever overriding hard gates.
            blended_sp1 = 0.65 * float(cons["sp1"]) + 0.35 * spectroscopic_score
            rank_score = round(max(spectroscopic_score, blended_sp1), 4)
        elif has_votes and votes > 0:
            # Under split/non-consensus votes, keep Layer-2 physics authoritative with a
            # small vote tie-break.
            rank_score = round(
                min(100.0, spectroscopic_score + 1.0 * float(cons["vote_fraction"])), 4
            )
        else:
            rank_score = spectroscopic_score

        r["ood_diagnostics"] = ood
        r["pattern_score"] = pattern
        r["consensus"] = {**cons, "proposers": prop_set, "labile_tiebreak": labile_adj}
        r["layer2_score"] = layer2_score
        r["consensus_rank_score"] = rank_score
        enriched.append(r)

    def _sort_key(row: dict[str, Any]) -> tuple[Any, ...]:
        a13 = row.get("alignment_13c") or {}
        a1 = row.get("alignment_1h") or {}
        c_mae = a13.get("matched_mae_ppm") if a13.get("matched_mae_ppm") is not None else 999.0
        h_mae = a1.get("matched_mae_ppm") if a1.get("matched_mae_ppm") is not None else 999.0
        return (
            -round(float(row["consensus_rank_score"]), 4),
            -round(float(row["layer2_score"]), 4),
            float(c_mae),
            float(h_mae),
            str(row.get("inchikey_27") or ""),
            str(row.get("level2_smiles") or ""),
        )

    enriched.sort(key=_sort_key)
    for rank_idx, row in enumerate(enriched, start=1):
        row["rank"] = rank_idx

    # Distinct Level-1 (IK14) margin
    top1_ik14 = enriched[0].get("inchikey_14") if enriched else None
    runner_l1 = next((r for r in enriched[1:] if r.get("inchikey_14") != top1_ik14), None)
    level1_margin = (
        round(
            float(enriched[0]["consensus_rank_score"]) - float(runner_l1["consensus_rank_score"]),
            4,
        )
        if enriched and runner_l1 is not None
        else None
    )

    escalation = evaluate_escalation_triggers(
        leaderboard=enriched,
        confidence_tier=str(base_verdict.get("confidence_tier", "underdetermined")),
    )

    return {
        "blind_isolation": True,
        "apply_calibration": False,
        "engine": engine,
        "n_agents": eff_n_agents,
        "n_candidates": len(enriched),
        "confidence_tier": base_verdict.get("confidence_tier"),
        "abstain": base_verdict.get("abstain"),
        "abstention_reasons": base_verdict.get("abstention_reasons", []),
        "level1_margin": level1_margin,
        "escalation": escalation,
        "neural_model_provenance": base_verdict.get("neural_model_provenance"),
        "leaderboard": enriched,
    }
