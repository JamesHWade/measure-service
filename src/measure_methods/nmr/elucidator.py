"""Localized NMR residual critic and deterministic formula-preserving structure refinement (#151).

Provides three composable pure-chemistry building blocks inside ``measure_methods.nmr``
(zero MCP, SQLite, HTTP, or web-lookup imports so blind isolation stays 100% clean):

1. ``diagnose_candidate_residuals``: atom-localized ¹H, ¹³C, multiplicity, 2D
   cross-peak / edited-HSQC phase, HRMS, and FTIR/Raman diagnostics plus
   actionable structural hypotheses and 5-fold epistemic uncertainty.
2. ``propose_structural_refinements``: formula-preserving constitutional and
   stereochemical neighbor generator (aromatic ring positional swaps, ester and
   amide orientation flips, alkyl branching isomers, carbonyl/heteroatom slides,
   and stereoisomer/(E)/(Z) enumeration).
3. ``elucidate_closed_loop``: multi-round beam-search critic loop that starts from
   initial hypotheses, diagnoses localized mismatches, proposes targeted mutations,
   and re-verifies with either ``sota_5fold`` or ``physics_fallback`` under strict
   blind isolation.
"""

from __future__ import annotations

import math
import re
from typing import Any

from .consensus import compute_13c_epistemic_diagnostics
from .forward import simulate_nmr_1d_2d
from .gates import (
    _require_rdkit,
    evaluate_25_gates,
    has_rotamer_prone_motif,
    parse_structure_input,
)
from .multimodal import (
    score_hrms_constraints,
    score_measured_2d_planes,
    score_vibrational_constraints,
    verify_multimodal_candidate_pool,
)
from .scoring import (
    _merge_neural_metadata,
    align_1h_hungarian,
    align_13c_hungarian,
    verify_candidate_pool,
)
from .solvents import resolve_solvent
from .spectra_1d import filter_1h_peaks_by_exclusions, filter_13c_peaks_by_exclusions
from .stoichiometry import format_hill_formula, summarize_stoichiometry


def diagnose_candidate_residuals(
    structure: str,
    *,
    solvent_name: str,
    experimental_1h_peaks: list[dict[str, Any]],
    experimental_13c_peaks: list[float],
    formula: str | None = None,
    measured_2d_planes: list[dict[str, Any]] | None = None,
    ms_evidence: dict[str, Any] | None = None,
    ir_evidence: dict[str, Any] | None = None,
    engine: str = "physics_fallback",
    input_format: str = "auto",
    top_k_outliers: int = 5,
    excluded_1h_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    excluded_13c_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
) -> dict[str, Any]:
    """Return atom-localized spectral residual critique and chemical refinement hypotheses."""
    Chem, _, rdMolDescriptors = _require_rdkit()
    from rdkit.Chem import Descriptors

    solvent, solvent_warnings = resolve_solvent(solvent_name)
    eff_1h_peaks, _ = filter_1h_peaks_by_exclusions(experimental_1h_peaks, excluded_1h_intervals)
    eff_13c_peaks, _ = filter_13c_peaks_by_exclusions(
        experimental_13c_peaks, excluded_13c_intervals
    )
    has_13c = bool(eff_13c_peaks)
    stoich = (
        summarize_stoichiometry(_coerce_formula_notation(formula), has_13c_peaks=has_13c)
        if formula is not None
        else None
    )
    gate_eval = evaluate_25_gates(
        structure,
        stoichiometry=stoich,
        solvent=solvent,
        experimental_1h_peaks=eff_1h_peaks,
        experimental_13c_peaks=eff_13c_peaks,
        input_format=input_format,
    )
    std = gate_eval["standard"] or {}
    failed_gates = [
        {"gate_id": g["gate_id"], "category": g["category"], "message": g["message"]}
        for g in gate_eval["gates"]
        if not g["passed"]
    ]
    if not gate_eval["passed_constitutional"]:
        return {
            "structure": structure,
            "canonical_smiles": std.get("level2_smiles"),
            "inchikey_27": std.get("inchikey_27"),
            "formula": std.get("formula"),
            "engine": engine,
            "neural_model_provenance": None,
            "passed_constitutional": False,
            "failed_gates": failed_gates,
            "mae_1h_ppm": None,
            "mae_13c_ppm": None,
            "ood_diagnostics": None,
            "worst_1h_outliers": [],
            "worst_13c_outliers": [],
            "multiplicity_mismatches": [],
            "hsqc_phase_conflicts": [],
            "ir_conflicts": [],
            "ms_conflict": None,
            "actionable_hypotheses": [
                {
                    "operator": "gate_violation_repair",
                    "priority": 1,
                    "rationale": f"Candidate failed {len(failed_gates)} constitutional gate(s): "
                    + "; ".join(f"{fg['gate_id']} ({fg['message']})" for fg in failed_gates[:3]),
                }
            ],
            "warnings": list(solvent_warnings),
        }

    mol_no_h = Chem.RemoveHs(parse_structure_input(structure, input_format=input_format))
    mol_h = Chem.AddHs(mol_no_h)
    sim = simulate_nmr_1d_2d(
        structure,
        solvent=solvent,
        engine=engine,
        apply_calibration=False,
        include_2d=bool(measured_2d_planes),
        input_format=input_format,
    )
    a1h = align_1h_hungarian(eff_1h_peaks, sim["predicted_1h"])
    a13c = align_13c_hungarian(
        eff_13c_peaks,
        sim["predicted_13c"],
        allow_rotamer_doublets=has_rotamer_prone_motif(mol_no_h),
    )

    # Index epistemic std per group_id when neural engine provided it
    h_std_by_gid = {g["group_id"]: g.get("epistemic_std_ppm") for g in sim["predicted_1h"]}
    c_std_by_gid = {g["group_id"]: g.get("epistemic_std_ppm") for g in sim["predicted_13c"]}

    h1_outliers = sorted(
        [
            {
                "obs_ppm": m["obs_ppm"],
                "pred_ppm": m["pred_ppm"],
                "residual_ppm": m["residual_ppm"],
                "abs_error_ppm": m["abs_error_ppm"],
                "obs_multiplicity": m["obs_multiplicity"],
                "pred_multiplicity": m["pred_multiplicity"],
                "multiplicity_score": m["multiplicity_score"],
                "group_id": m["group_id"],
                "parent_atom_indices": m["parent_atom_indices"],
                "epistemic_std_ppm": h_std_by_gid.get(m["group_id"]),
                "unmatched": m["unmatched"],
            }
            for m in a1h["matches"]
            if m["unmatched"] or float(m["abs_error_ppm"]) >= 0.15
        ],
        key=lambda r: -float(r["abs_error_ppm"]),
    )[:top_k_outliers]

    c13_outliers = sorted(
        [
            {
                "obs_ppm": m["obs_ppm"],
                "pred_ppm": m["pred_ppm"],
                "residual_ppm": m["residual_ppm"],
                "abs_error_ppm": m["abs_error_ppm"],
                "dept_type": m.get("dept_type"),
                "group_id": m.get("group_id"),
                "atom_indices": list(m.get("atom_indices", [])),
                "epistemic_std_ppm": c_std_by_gid.get(m.get("group_id")),
                "unmatched": m["unmatched"],
            }
            for m in a13c["matches"]
            if m["unmatched"] or float(m["abs_error_ppm"]) >= 2.0
        ],
        key=lambda r: -float(r["abs_error_ppm"]),
    )[:top_k_outliers]

    mult_mismatches = [
        {
            "obs_ppm": m["obs_ppm"],
            "obs_multiplicity": m["obs_multiplicity"],
            "pred_multiplicity": m["pred_multiplicity"],
            "multiplicity_score": m["multiplicity_score"],
            "group_id": m["group_id"],
        }
        for m in a1h["matches"]
        if not m["unmatched"]
        and m.get("obs_multiplicity")
        and m.get("pred_multiplicity")
        and float(m.get("multiplicity_score", 1.0)) < 0.5
    ]

    # 2D, MS, and IR diagnostics
    res_2d = score_measured_2d_planes(sim["correlations_2d"] or {}, measured_2d_planes or [])
    hsqc_phase_conflicts: list[dict[str, Any]] = []
    unmatched_2d_peaks: list[dict[str, Any]] = []
    for pl in res_2d.get("planes", []):
        if not pl.get("applied"):
            continue
        for pm in pl.get("peak_matches", []):
            if not pm.get("matched"):
                unmatched_2d_peaks.append(
                    {
                        "plane_id": pl.get("plane_id"),
                        "experiment": pl.get("experiment"),
                        "obs_f2_ppm": pm["obs_f2_ppm"],
                        "obs_f1_ppm": pm["obs_f1_ppm"],
                    }
                )
            elif pm.get("sign_consistent") is False:
                hsqc_phase_conflicts.append(
                    {
                        "plane_id": pl.get("plane_id"),
                        "obs_f2_ppm": pm["obs_f2_ppm"],
                        "obs_f1_ppm": pm["obs_f1_ppm"],
                        "obs_sign": pm["obs_sign"],
                        "pred_phase": pm["pred_phase"],
                    }
                )

    counts: dict[str, int] = {}
    has_iso = False
    for atom in mol_h.GetAtoms():
        sym = atom.GetSymbol()
        counts[sym] = counts.get(sym, 0) + 1
        if atom.GetIsotope() != 0:
            has_iso = True
    res_ms = score_hrms_constraints(
        counts,
        ms_evidence,
        exact_neutral_mass=float(Descriptors.ExactMolWt(mol_h)),
        has_explicit_isotopes=has_iso,
        formal_charge=int(Chem.GetFormalCharge(mol_h)),
    )
    res_ir = score_vibrational_constraints(mol_no_h, ir_evidence)
    ir_conflicts = [
        chk
        for chk in res_ir.get("checks", [])
        if chk.get("verdict") in {"contradicted_missing_band", "contradicted_unexpected_band"}
    ]
    ms_conflict = res_ms if res_ms.get("applied") and not res_ms.get("consistent", True) else None

    # Synthesize prioritized chemical hypotheses from localized mismatches
    hypotheses: list[dict[str, Any]] = []
    has_aromatic_ring = any(atom.GetIsAromatic() for atom in mol_no_h.GetAtoms())
    has_aza_heteroarene = mol_no_h.HasSubstructMatch(Chem.MolFromSmarts("[n;r6]"))
    has_azole_ring = mol_no_h.HasSubstructMatch(Chem.MolFromSmarts("[n,o,s;r5;a]"))
    has_hydrazone = mol_no_h.HasSubstructMatch(Chem.MolFromSmarts("[CX3]=[NX2][NX3]"))
    has_imine = mol_no_h.HasSubstructMatch(Chem.MolFromSmarts("[#6X3]=[NX2][#6]"))
    ring_info = mol_no_h.GetRingInfo()
    atom_rings = ring_info.AtomRings()
    has_fused_bicycle = any(
        ring_info.NumAtomRings(atom.GetIdx()) >= 2 for atom in mol_no_h.GetAtoms()
    )
    has_disjoint_multi_rings = any(
        not (set(atom_rings[i]) & set(atom_rings[j]))
        for i in range(len(atom_rings))
        for j in range(i + 1, len(atom_rings))
    )
    has_annulated_tricycle = len(atom_rings) >= 3 and has_fused_bicycle
    has_multi_ring_linker = any(
        mol_no_h.HasSubstructMatch(Chem.MolFromSmarts(pat))
        for pat in (
            "[#6]-[SX4;!R](=[OX1])(=[OX1])-[NX3H1,OX2;!R]-[#6]",
            "[#6]-[NX3H1;!R]-[CX3;!R](=[OX1])-[OX2;!R]-[#6]",
            "[c]-[CH2;!R]-[OX2,SX2,NX3H1;!R]-[c]",
            "[c]-[CH2;!R]-[CX3;!R](=[OX1])-[c]",
            "[c]-[CX3;!R](=[OX1])-[CX3H1;!R]=[CX3H1;!R]-[c]",
        )
    )
    has_multi_subst_ring = any(
        sum(
            1
            for r_idx in ring
            for nb in mol_no_h.GetAtomWithIdx(r_idx).GetNeighbors()
            if nb.GetIdx() not in set(ring)
            and mol_no_h.GetBondBetweenAtoms(r_idx, nb.GetIdx()) is not None
            and not mol_no_h.GetBondBetweenAtoms(r_idx, nb.GetIdx()).IsInRing()
            and mol_no_h.GetBondBetweenAtoms(r_idx, nb.GetIdx()).GetBondType()
            == Chem.BondType.SINGLE
        )
        >= 2
        for ring in atom_rings
    )
    has_ester = mol_no_h.HasSubstructMatch(Chem.MolFromSmarts("[CX3](=O)[OX2][#6]"))
    has_amide = mol_no_h.HasSubstructMatch(Chem.MolFromSmarts("[CX3](=O)[NX3][#6]"))
    has_acid = mol_no_h.HasSubstructMatch(Chem.MolFromSmarts("[CX3](=O)[OX2H1]"))

    aryl_h_errs = [o for o in h1_outliers if 6.3 <= float(o["obs_ppm"]) <= 9.2]
    aryl_c_errs = [o for o in c13_outliers if 105.0 <= float(o["obs_ppm"]) <= 165.0]
    chelated_h_errs = [o for o in h1_outliers if float(o["obs_ppm"]) >= 11.0]
    aliph_o_h_errs = [o for o in h1_outliers if 3.2 <= float(o["obs_ppm"]) <= 5.2]
    aliph_c_errs = [o for o in c13_outliers if 5.0 <= float(o["obs_ppm"]) <= 85.0]
    unmatched_hsqc_hmbc = [
        p for p in unmatched_2d_peaks if str(p.get("experiment", "")).upper() in {"HSQC", "HMBC"}
    ]
    if has_aromatic_ring and (aryl_h_errs or aryl_c_errs or mult_mismatches or unmatched_hsqc_hmbc):
        hypotheses.append(
            {
                "operator": "ring_positional_swap",
                "priority": 1,
                "rationale": (
                    f"Localized aromatic shift/multiplicity/2D residuals "
                    f"({len(aryl_h_errs)} 1H, {len(aryl_c_errs)} 13C, {len(unmatched_hsqc_hmbc)} 2D HSQC/HMBC) "
                    "indicate an ortho/meta/para or heterocyclic ring-substitution regioisomer"
                ),
            }
        )
    if has_multi_subst_ring and (
        aryl_h_errs or aryl_c_errs or mult_mismatches or unmatched_hsqc_hmbc
    ):
        hypotheses.append(
            {
                "operator": "ring_substituent_exchange",
                "priority": 1,
                "rationale": (
                    "Multi-substituted ring residuals suggest pairwise exchange of two "
                    "exocyclic substituents across rings"
                ),
            }
        )
    if has_disjoint_multi_rings and (
        aryl_h_errs or aryl_c_errs or aliph_c_errs or mult_mismatches or unmatched_hsqc_hmbc
    ):
        hypotheses.append(
            {
                "operator": "cross_ring_substituent_migration",
                "priority": 1,
                "rationale": (
                    "Multi-ring spectral or 2D HSQC/HMBC residuals suggest migrating a pendant "
                    "substituent from one ring onto an unsubstituted position of another ring"
                ),
            }
        )
    if has_multi_ring_linker and (
        aryl_h_errs
        or aryl_c_errs
        or aliph_o_h_errs
        or aliph_c_errs
        or unmatched_hsqc_hmbc
        or ir_conflicts
    ):
        hypotheses.append(
            {
                "operator": "multi_ring_linker_flip",
                "priority": 1,
                "rationale": (
                    "Residuals across a multi-ring sulfonamide, sulfonate, carbamate, "
                    "methylene-heteroatom, or chalcone linker suggest inverting linker orientation"
                ),
            }
        )
    if has_aza_heteroarene and (
        aryl_h_errs or aryl_c_errs or chelated_h_errs or unmatched_hsqc_hmbc
    ):
        hypotheses.append(
            {
                "operator": "heteroaryl_nitrogen_walk",
                "priority": 1,
                "rationale": (
                    "Aza-heteroarene shift or downfield chelated-NH/OH residuals suggest "
                    "a pyridyl/quinolyl/diazine ring-nitrogen positional isomer (2/3/4-aza)"
                ),
            }
        )
    if has_azole_ring and (aryl_h_errs or aryl_c_errs or chelated_h_errs or unmatched_hsqc_hmbc):
        hypotheses.append(
            {
                "operator": "azole_heteroatom_walk",
                "priority": 1,
                "rationale": (
                    "5-membered heteroaromatic residuals suggest an azole/benzazole heteroatom "
                    "positional isomer (e.g., oxazole/isoxazole, imidazole/pyrazole, benzimidazole/indazole)"
                ),
            }
        )
    if has_fused_bicycle and (aryl_h_errs or aryl_c_errs or aliph_c_errs or unmatched_hsqc_hmbc):
        hypotheses.append(
            {
                "operator": "fused_bicycle_attachment_walk",
                "priority": 1,
                "rationale": (
                    "Fused bicyclic residuals suggest relocating an exocyclic substituent "
                    "across non-fusion bicyclic ring positions"
                ),
            }
        )
    if has_annulated_tricycle and (aryl_h_errs or aryl_c_errs or unmatched_hsqc_hmbc):
        hypotheses.append(
            {
                "operator": "fused_ring_annulation_shift",
                "priority": 2,
                "rationale": (
                    "Polycyclic aromatic shift or HMBC residuals suggest linear versus angular "
                    "ring-fusion annulation isomerism"
                ),
            }
        )
    if has_hydrazone and (aryl_h_errs or aryl_c_errs or chelated_h_errs or unmatched_hsqc_hmbc):
        hypotheses.append(
            {
                "operator": "hydrazone_orientation_flip",
                "priority": 1,
                "rationale": (
                    "Acylhydrazone/hydrazone NH or C=N/C=O residuals suggest reversing "
                    "the hydrazone attachment orientation"
                ),
            }
        )
    if has_imine and not has_hydrazone and (aryl_h_errs or aryl_c_errs or unmatched_hsqc_hmbc):
        hypotheses.append(
            {
                "operator": "imine_orientation_flip",
                "priority": 2,
                "rationale": (
                    "Imine C=N shift residuals suggest swapping the carbon and nitrogen "
                    "substituents across the C=N bond"
                ),
            }
        )

    if has_ester and (aliph_o_h_errs or aliph_c_errs or ir_conflicts or unmatched_hsqc_hmbc):
        hypotheses.append(
            {
                "operator": "ester_orientation_flip",
                "priority": 1,
                "rationale": (
                    "O-CH / acyl-CH residuals on an ester scaffold suggest acyl-oxygen "
                    "transposition (R1-C(=O)O-R2 <-> R2-C(=O)O-R1) or ester-to-acid isomerism"
                ),
            }
        )
    if has_amide and (aliph_o_h_errs or aryl_h_errs or aryl_c_errs):
        hypotheses.append(
            {
                "operator": "amide_orientation_flip",
                "priority": 1,
                "rationale": (
                    "Carbonyl/alpha-substituent residuals on an amide scaffold suggest "
                    "acyl-nitrogen reversal (R1-C(=O)NH-R2 <-> R2-C(=O)NH-R1)"
                ),
            }
        )
    if hsqc_phase_conflicts or (
        aliph_c_errs and any(float(o["obs_ppm"]) < 55.0 for o in aliph_c_errs)
    ):
        hypotheses.append(
            {
                "operator": "alkyl_branching_rearrangement",
                "priority": 1 if hsqc_phase_conflicts else 2,
                "rationale": (
                    f"Edited-HSQC CH2/CH phase conflicts ({len(hsqc_phase_conflicts)}) or aliphatic "
                    "13C residuals indicate an alkyl branching isomer (e.g., n-alkyl vs iso/sec/tert-alkyl)"
                ),
            }
        )
    if has_acid or has_ester or ir_conflicts:
        hypotheses.append(
            {
                "operator": "functional_group_transposition",
                "priority": 2,
                "rationale": (
                    "Carbonyl / O-H / C-O band or 160-210 ppm 13C discrepancies suggest "
                    "carbonyl/heteroatom sliding or carboxylic-acid/ester transposition"
                ),
            }
        )

    # Check whether stereoisomers exist; promote diastereomer/(E)/(Z) exploration to
    # priority 1 whenever NOESY shows through-space conflicts or when constitutional /
    # multiplicity / HSQC / IR gates are already clean.
    stereo_info = Chem.FindPotentialStereo(mol_no_h)
    if stereo_info:
        noesy_conflicts = [
            p for p in unmatched_2d_peaks if str(p.get("experiment", "")).upper() == "NOESY"
        ]
        c_mae = a13c.get("mae_ppm")
        h_mae = a1h.get("mae_ppm")
        constitution_plausible = (
            not hsqc_phase_conflicts
            and not ir_conflicts
            and not mult_mismatches
            and (c_mae is None or float(c_mae) <= 6.0)
            and (h_mae is None or float(h_mae) <= 0.8)
        )
        stereo_priority = 0 if noesy_conflicts else (1 if constitution_plausible else 2)
        hypotheses.append(
            {
                "operator": "stereoisomer_enumeration",
                "priority": stereo_priority,
                "rationale": (
                    f"Candidate contains {len(stereo_info)} potential stereogenic element(s)"
                    + (
                        f" with {len(noesy_conflicts)} unmatched NOESY cross-peak(s)"
                        if noesy_conflicts
                        else " and clean constitutional/multiplicity gates"
                        if constitution_plausible
                        else ""
                    )
                    + "; enumerate diastereomers and (E)/(Z) geometric isomers"
                ),
            }
        )

    return {
        "structure": structure,
        "canonical_smiles": std.get("level2_smiles"),
        "inchikey_27": std.get("inchikey_27"),
        "formula": std.get("formula") or rdMolDescriptors.CalcMolFormula(mol_no_h),
        "engine": engine,
        "neural_model_provenance": _merge_neural_metadata(None, sim.get("neural_metadata")),
        "passed_constitutional": True,
        "failed_gates": failed_gates,
        "mae_1h_ppm": a1h["mae_ppm"],
        "mae_13c_ppm": a13c["mae_ppm"],
        "ood_diagnostics": compute_13c_epistemic_diagnostics(a13c),
        "mean_multiplicity_score": a1h.get("mean_multiplicity_score"),
        "mean_integral_rel_error": a1h.get("mean_integral_rel_error"),
        "worst_1h_outliers": h1_outliers,
        "worst_13c_outliers": c13_outliers,
        "multiplicity_mismatches": mult_mismatches,
        "hsqc_phase_conflicts": hsqc_phase_conflicts,
        "unmatched_2d_peaks": unmatched_2d_peaks[:top_k_outliers],
        "ir_conflicts": ir_conflicts,
        "ms_conflict": ms_conflict,
        "actionable_hypotheses": sorted(hypotheses, key=lambda h: h["priority"]),
        "warnings": list(solvent_warnings),
    }


def _coerce_formula_notation(formula: str) -> str:
    """Convert RDKit multi-charge suffixes (e.g., C4H14N2+2) into bracketed notation."""
    text = formula.strip()
    m = re.fullmatch(r"([A-Za-z0-9]+)([+-])(\d+)", text)
    if m:
        return f"[{m.group(1)}]{m.group(3)}{m.group(2)}"
    return text


def _normalize_target_formula(formula: str) -> str:
    """Normalize molecular formulas (including RDKit multi-charge suffixes like C4H14N2+2)."""
    return summarize_stoichiometry(_coerce_formula_notation(formula)).normalized_formula


def _mol_canonical_key(Chem: Any, mol: Any) -> tuple[str, str, str] | None:
    try:
        m_copy = Chem.Mol(mol)
        Chem.SanitizeMol(m_copy)
        Chem.AssignStereochemistry(m_copy, cleanIt=True, force=True)
        smi = Chem.MolToSmiles(m_copy, isomericSmiles=True, canonical=True)
        ik = Chem.MolToInchiKey(m_copy)
        m_h = Chem.AddHs(m_copy)
        counts: dict[str, int] = {}
        for atom in m_h.GetAtoms():
            sym = atom.GetSymbol()
            counts[sym] = counts.get(sym, 0) + 1
        charge = int(Chem.GetFormalCharge(m_h))
        form = format_hill_formula(counts, charge)
        return smi, ik, form
    except Exception:
        return None


def _propose_ring_positional_swaps(Chem: Any, mol: Any) -> list[tuple[str, Any]]:
    """Relocate substituents around every aromatic/saturated ring to enumerate regioisomers."""
    out: list[tuple[str, Any]] = []
    ring_info = mol.GetRingInfo()
    atom_rings = ring_info.AtomRings()
    if not atom_rings:
        return out

    for ring in atom_rings:
        ring_set = set(ring)
        # Identify exocyclic single-bonded substituents attached to ring atoms
        substituents: list[tuple[int, int]] = []  # (ring_atom_idx, outside_neighbor_idx)
        for r_idx in ring:
            r_atom = mol.GetAtomWithIdx(r_idx)
            for nb in r_atom.GetNeighbors():
                n_idx = nb.GetIdx()
                if n_idx in ring_set:
                    continue
                bond = mol.GetBondBetweenAtoms(r_idx, n_idx)
                if bond is None or bond.GetBondType() != Chem.BondType.SINGLE:
                    continue
                # Avoid cutting fused/bridged ring bonds
                if bond.IsInRing():
                    continue
                substituents.append((r_idx, n_idx))

        # Candidate unsubstituted CH ring carbons that can accept a relocated substituent
        free_ring_carbons = [
            r_idx
            for r_idx in ring
            if mol.GetAtomWithIdx(r_idx).GetAtomicNum() == 6
            and mol.GetAtomWithIdx(r_idx).GetTotalNumHs() >= 1
        ]
        if not substituents:
            continue

        # 1. Move any single substituent to any unsubstituted ring carbon
        for src_r, ext_idx in substituents:
            orig_b = mol.GetBondBetweenAtoms(src_r, ext_idx)
            orig_dir = orig_b.GetBondDir() if orig_b is not None else Chem.BondDir.NONE
            for dst_r in free_ring_carbons:
                if dst_r == src_r:
                    continue
                rw = Chem.RWMol(mol)
                rw.RemoveBond(src_r, ext_idx)
                rw.AddBond(dst_r, ext_idx, Chem.BondType.SINGLE)
                for idx_touch in (src_r, dst_r):
                    a_t = rw.GetAtomWithIdx(idx_touch)
                    if a_t.GetAtomicNum() == 6:
                        a_t.SetNoImplicit(False)
                        a_t.SetNumExplicitHs(0)
                        a_t.SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
                if orig_dir != Chem.BondDir.NONE:
                    new_b = rw.GetBondBetweenAtoms(dst_r, ext_idx)
                    if new_b is not None:
                        new_b.SetBondDir(orig_dir)
                out.append(("ring_positional_swap", rw.GetMol()))

        # 2. Swap two distinct substituents between their ring attachment points
        if len(substituents) >= 2:
            for i in range(len(substituents)):
                r1, e1 = substituents[i]
                for j in range(i + 1, len(substituents)):
                    r2, e2 = substituents[j]
                    if r1 == r2:
                        continue
                    rw = Chem.RWMol(mol)
                    rw.RemoveBond(r1, e1)
                    rw.RemoveBond(r2, e2)
                    rw.AddBond(r1, e2, Chem.BondType.SINGLE)
                    rw.AddBond(r2, e1, Chem.BondType.SINGLE)
                    out.append(("ring_positional_swap", rw.GetMol()))

        # 3. Heterocyclic N-alkyl tautomer shift (e.g., 1,3,9- <-> 1,3,7-trimethylxanthine /
        #    N-alkyl <-> C-alkyl migration inside aromatic 5-membered N-heterocycles)
        if len(ring) == 5:
            ring_ns = [r_idx for r_idx in ring if mol.GetAtomWithIdx(r_idx).GetAtomicNum() == 7]
            if len(ring_ns) >= 2:
                for src_r, ext_idx in substituents:
                    if mol.GetAtomWithIdx(src_r).GetAtomicNum() != 7:
                        continue
                    for dst_n in ring_ns:
                        if dst_n == src_r:
                            continue
                        dst_atom = mol.GetAtomWithIdx(dst_n)
                        if dst_atom.GetDegree() == 2 and dst_atom.GetTotalNumHs() == 0:
                            # Migrate N-substituent onto pyridine-like =N- in the same azole ring
                            # by kekulizing and flipping the C=N / C-N(R) bond alternation.
                            try:
                                k_mol = Chem.Mol(mol)
                                Chem.Kekulize(k_mol, clearAromaticFlags=True)
                                rw = Chem.RWMol(k_mol)
                                rw.RemoveBond(src_r, ext_idx)
                                rw.AddBond(dst_n, ext_idx, Chem.BondType.SINGLE)
                                # Flip bond orders along the ring path between src_r and dst_n
                                # so src_r becomes =N- and dst_n becomes -N(R)-
                                ring_bonds = []
                                for b_i in range(len(ring)):
                                    u = ring[b_i]
                                    v = ring[(b_i + 1) % len(ring)]
                                    b = rw.GetBondBetweenAtoms(u, v)
                                    if b is not None:
                                        ring_bonds.append((u, v, b.GetBondType()))
                                for u, v, bt in ring_bonds:
                                    if {u, v} & {src_r, dst_n}:
                                        b = rw.GetBondBetweenAtoms(u, v)
                                        if dst_n in (u, v) and bt == Chem.BondType.DOUBLE:
                                            b.SetBondType(Chem.BondType.SINGLE)
                                        elif (
                                            src_r in (u, v)
                                            and bt == Chem.BondType.SINGLE
                                            and not (
                                                mol.GetAtomWithIdx(u).GetRingInfo().NumAtomRings(u)
                                                > 1
                                                if False
                                                else False
                                            )
                                        ):
                                            # Try promoting an incident single bond on src_r to double
                                            other = v if u == src_r else u
                                            if rw.GetAtomWithIdx(other).GetAtomicNum() == 6:
                                                # Check if other shares a bond with dst_n (amidine C)
                                                if rw.GetBondBetweenAtoms(other, dst_n) is not None:
                                                    b.SetBondType(Chem.BondType.DOUBLE)
                                out.append(("ring_n_alkyl_shift", rw.GetMol()))
                            except Exception:
                                pass
    return out


def _propose_ring_heteroatom_rearrangements(Chem: Any, mol: Any) -> list[tuple[str, Any]]:
    """Enumerate heterocyclic ring carbonyl and heteroatom-position isomers (e.g., chromone <-> coumarin)."""
    out: list[tuple[str, Any]] = []
    ring_info = mol.GetRingInfo()
    atom_rings = ring_info.AtomRings()
    if not atom_rings:
        return out

    # Count how many rings each atom participates in so we never alter ring-fusion atoms
    atom_ring_count: dict[int, int] = {}
    for ring in atom_rings:
        for idx in ring:
            atom_ring_count[idx] = atom_ring_count.get(idx, 0) + 1

    try:
        kek = Chem.Mol(mol)
        Chem.Kekulize(kek, clearAromaticFlags=True)
    except Exception:
        return out

    for ring in atom_rings:
        if len(ring) not in {5, 6}:
            continue
        ring_set = set(ring)
        # Non-fusion ring atoms that are plain CH, C(=O), or divalent O/S
        non_fusion = [idx for idx in ring if atom_ring_count.get(idx, 0) == 1]
        if len(non_fusion) < 3:
            continue

        # Identify divalent ring O/S atoms and ring C(=O) atoms among non-fusion members
        het_atoms = [
            idx
            for idx in non_fusion
            if kek.GetAtomWithIdx(idx).GetAtomicNum() in {8, 16}
            and kek.GetAtomWithIdx(idx).GetDegree() == 2
        ]
        carbonyl_pairs: list[tuple[int, int]] = []
        for idx in non_fusion:
            a = kek.GetAtomWithIdx(idx)
            if a.GetAtomicNum() != 6:
                continue
            for nb in a.GetNeighbors():
                if nb.GetIdx() not in ring_set and nb.GetAtomicNum() == 8 and nb.GetDegree() == 1:
                    b = kek.GetBondBetweenAtoms(idx, nb.GetIdx())
                    if b is not None and b.GetBondType() == Chem.BondType.DOUBLE:
                        carbonyl_pairs.append((idx, nb.GetIdx()))

        if not het_atoms or not carbonyl_pairs:
            continue

        # For each non-fusion ordering along the contiguous heterocyclic segment (e.g., 4-atom
        # non-fusion chain of a benzopyranone: chromone O=C-CH=CH-O vs coumarin O-C(=O)-CH=CH
        # vs isocoumarin CH=CH-O-C(=O)), try placing the ring O/S and C(=O) at every valid pair
        # of distinct non-fusion positions while connecting the remaining carbons with double bonds.
        if len(het_atoms) == 1 and len(carbonyl_pairs) == 1:
            orig_het = het_atoms[0]
            orig_c, orig_o = carbonyl_pairs[0]
            het_z = kek.GetAtomWithIdx(orig_het).GetAtomicNum()
            # Ensure the other non-fusion ring atoms are unsubstituted CH carbons
            other_nf = [idx for idx in non_fusion if idx not in {orig_het, orig_c}]
            if not all(
                kek.GetAtomWithIdx(idx).GetAtomicNum() == 6
                and kek.GetAtomWithIdx(idx).GetDegree() == 2
                for idx in other_nf
            ):
                continue

            # Order the non-fusion atoms along the ring path
            ring_list = list(ring)
            nf_set = set(non_fusion)
            # Find ordered path of non-fusion atoms
            n_r = len(ring_list)
            start_pos = next(
                (
                    i
                    for i in range(n_r)
                    if ring_list[i] in nf_set and ring_list[(i - 1) % n_r] not in nf_set
                ),
                0,
            )
            ordered_nf = [
                ring_list[(start_pos + k) % n_r]
                for k in range(n_r)
                if ring_list[(start_pos + k) % n_r] in nf_set
            ]
            if len(ordered_nf) != len(non_fusion):
                continue

            for new_het in ordered_nf:
                for new_c in ordered_nf:
                    if new_het == new_c or (new_het == orig_het and new_c == orig_c):
                        continue
                    rw = Chem.RWMol(kek)
                    # Reset all non-fusion ring atoms to carbon, remove old =O
                    rw.RemoveBond(orig_c, orig_o)
                    for idx in ordered_nf:
                        rw.GetAtomWithIdx(idx).SetAtomicNum(6)
                        rw.GetAtomWithIdx(idx).SetIsAromatic(False)
                    # Set new heteroatom and attach =O to new_c
                    rw.GetAtomWithIdx(new_het).SetAtomicNum(het_z)
                    rw.AddBond(new_c, orig_o, Chem.BondType.DOUBLE)
                    # Reset all ring bonds touching non-fusion atoms to SINGLE, then add DOUBLE
                    # bond(s) between adjacent remaining CH carbons
                    rem_ch = [idx for idx in ordered_nf if idx not in {new_het, new_c}]
                    for i_r in range(n_r):
                        u, v = ring_list[i_r], ring_list[(i_r + 1) % n_r]
                        if u in nf_set or v in nf_set:
                            b = rw.GetBondBetweenAtoms(u, v)
                            if b is not None:
                                b.SetBondType(Chem.BondType.SINGLE)
                                b.SetIsAromatic(False)
                    # Pair adjacent remaining CH carbons with double bonds
                    used: set[int] = set()
                    for idx_a in rem_ch:
                        if idx_a in used:
                            continue
                        for idx_b in rem_ch:
                            if idx_b in used or idx_b == idx_a:
                                continue
                            b = rw.GetBondBetweenAtoms(idx_a, idx_b)
                            if b is not None:
                                b.SetBondType(Chem.BondType.DOUBLE)
                                used.add(idx_a)
                                used.add(idx_b)
                                break
                    out.append(("ring_heteroatom_rearrangement", rw.GetMol()))

    return out


def _propose_heteroaryl_nitrogen_walks(Chem: Any, mol: Any) -> list[tuple[str, Any]]:
    """Walk ring nitrogen (n <-> cH) around 6-membered aromatic aza-rings (e.g. 2/3/4-Py, quinoline/isoquinoline)."""
    out: list[tuple[str, Any]] = []
    ring_info = mol.GetRingInfo()
    atom_rings = ring_info.AtomRings()
    ring_count: dict[int, int] = {}
    for ring in atom_rings:
        for idx in ring:
            ring_count[idx] = ring_count.get(idx, 0) + 1

    for ring in atom_rings:
        if len(ring) != 6:
            continue
        atoms = [mol.GetAtomWithIdx(i) for i in ring]
        if not all(a.GetIsAromatic() for a in atoms):
            continue
        aza_n = [
            i
            for i in ring
            if mol.GetAtomWithIdx(i).GetAtomicNum() == 7
            and mol.GetAtomWithIdx(i).GetDegree() == 2
            and mol.GetAtomWithIdx(i).GetTotalNumHs() == 0
            and ring_count.get(i, 0) == 1
        ]
        ch_sites = [
            i
            for i in ring
            if mol.GetAtomWithIdx(i).GetAtomicNum() == 6
            and mol.GetAtomWithIdx(i).GetDegree() == 2
            and mol.GetAtomWithIdx(i).GetTotalNumHs() == 1
            and ring_count.get(i, 0) == 1
        ]
        if not aza_n or not ch_sites:
            continue
        for n_idx in aza_n:
            for c_idx in ch_sites:
                rw = Chem.RWMol(mol)
                rw.GetAtomWithIdx(n_idx).SetAtomicNum(6)
                rw.GetAtomWithIdx(n_idx).SetNumExplicitHs(0)
                rw.GetAtomWithIdx(c_idx).SetAtomicNum(7)
                rw.GetAtomWithIdx(c_idx).SetNumExplicitHs(0)
                out.append(("heteroaryl_nitrogen_walk", rw.GetMol()))
    return out


def _preserve_bond_dir(
    Chem: Any, old_bond: Any, old_from: int, new_bond: Any, new_from: int
) -> None:
    """Copy E/Z single-bond direction from old_bond (oriented out of old_from) onto new_bond."""
    if old_bond is None or new_bond is None:
        return
    orig_dir = old_bond.GetBondDir()
    if orig_dir not in (Chem.BondDir.ENDUPRIGHT, Chem.BondDir.ENDDOWNRIGHT):
        return
    old_same = old_bond.GetBeginAtomIdx() == old_from
    new_same = new_bond.GetBeginAtomIdx() == new_from
    if old_same == new_same:
        new_bond.SetBondDir(orig_dir)
    else:
        flipped = (
            Chem.BondDir.ENDDOWNRIGHT
            if orig_dir == Chem.BondDir.ENDUPRIGHT
            else Chem.BondDir.ENDUPRIGHT
        )
        new_bond.SetBondDir(flipped)


def _propose_hydrazone_and_imine_flips(Chem: Any, mol: Any) -> list[tuple[str, Any]]:
    """Flip acyclic acylhydrazone R1-C(=O)-NH-N=CH-R2 and imine R1-CH=N-R2 orientations."""
    out: list[tuple[str, Any]] = []
    # Acylhydrazone: [R1:0]-[C:1](=[O:2])-[NH:3]-[N:4]=[CH:5]-[R2:6]
    hyd_q = Chem.MolFromSmarts(
        "[#6:0]-[CX3;!R:1](=[OX1:2])-[NX3H1;!R:3]-[NX2;!R:4]=[CX3H1;!R:5]-[#6:6]"
    )
    for match in mol.GetSubstructMatches(hyd_q):
        r1, c_carb, _o, _nh, _n2, c_im, r2 = match
        b_r1 = mol.GetBondBetweenAtoms(r1, c_carb)
        b_r2 = mol.GetBondBetweenAtoms(c_im, r2)
        if b_r1.IsInRing() or b_r2.IsInRing():
            continue
        rw = Chem.RWMol(mol)
        rw.RemoveBond(r1, c_carb)
        rw.RemoveBond(c_im, r2)
        rw.AddBond(r2, c_carb, Chem.BondType.SINGLE)
        rw.AddBond(c_im, r1, Chem.BondType.SINGLE)
        _preserve_bond_dir(Chem, b_r2, c_im, rw.GetBondBetweenAtoms(c_im, r1), c_im)
        out.append(("hydrazone_orientation_flip", rw.GetMol()))

    # Aldimine: [R1:0]-[CH:1]=[N:2]-[R2:3]
    im_q = Chem.MolFromSmarts("[#6:0]-[CX3H1;!R:1]=[NX2;!R:2]-[#6:3]")
    for match in mol.GetSubstructMatches(im_q):
        r1, c_im, n_im, r2 = match
        b_c = mol.GetBondBetweenAtoms(r1, c_im)
        b_n = mol.GetBondBetweenAtoms(n_im, r2)
        if b_c.IsInRing() or b_n.IsInRing():
            continue
        rw = Chem.RWMol(mol)
        rw.RemoveBond(r1, c_im)
        rw.RemoveBond(n_im, r2)
        rw.AddBond(r2, c_im, Chem.BondType.SINGLE)
        rw.AddBond(n_im, r1, Chem.BondType.SINGLE)
        _preserve_bond_dir(Chem, b_c, c_im, rw.GetBondBetweenAtoms(c_im, r2), c_im)
        _preserve_bond_dir(Chem, b_n, n_im, rw.GetBondBetweenAtoms(n_im, r1), n_im)
        out.append(("imine_orientation_flip", rw.GetMol()))
    return out


def _propose_ring_substituent_exchanges(Chem: Any, mol: Any) -> list[tuple[str, Any]]:
    """Exchange pendant exocyclic substituents across two distinct aromatic rings."""
    out: list[tuple[str, Any]] = []
    ring_info = mol.GetRingInfo()
    atom_rings = ring_info.AtomRings()
    ring_count: dict[int, int] = {}
    for ring in atom_rings:
        for idx in ring:
            ring_count[idx] = ring_count.get(idx, 0) + 1

    ar_rings = [
        set(r)
        for r in atom_rings
        if len(r) in {5, 6} and all(mol.GetAtomWithIdx(i).GetIsAromatic() for i in r)
    ]
    if len(ar_rings) < 2:
        return out

    # Collect pendant (non-linker) exocyclic single-bonded substituents per aromatic ring
    ring_pendants: list[tuple[set[int], list[tuple[int, int]]]] = []
    all_ar_atoms = set().union(*ar_rings)
    for r_set in ar_rings:
        pendants: list[tuple[int, int]] = []
        for idx in sorted(r_set):
            if ring_count.get(idx, 0) > 1:
                continue
            a = mol.GetAtomWithIdx(idx)
            if a.GetAtomicNum() != 6:
                continue
            for nb in a.GetNeighbors():
                n_idx = nb.GetIdx()
                if n_idx in r_set:
                    continue
                b = mol.GetBondBetweenAtoms(idx, n_idx)
                if b is None or b.IsInRing() or b.GetBondType() != Chem.BondType.SINGLE:
                    continue
                # Verify removing (idx, n_idx) separates a pendant group containing NO other ring atoms
                rw_chk = Chem.RWMol(mol)
                rw_chk.RemoveBond(idx, n_idx)
                frags = Chem.GetMolFrags(rw_chk)
                if len(frags) != 2:
                    continue
                sub_frag = next((set(f) for f in frags if n_idx in f), set())
                if sub_frag & all_ar_atoms:
                    continue
                pendants.append((idx, n_idx))
        if pendants:
            ring_pendants.append((r_set, pendants))

    for i_a in range(len(ring_pendants)):
        r_a, p_a = ring_pendants[i_a]
        for i_b in range(i_a + 1, len(ring_pendants)):
            r_b, p_b = ring_pendants[i_b]
            if r_a & r_b:
                continue
            for rc1, exo1 in p_a:
                for rc2, exo2 in p_b:
                    rw = Chem.RWMol(mol)
                    b1 = mol.GetBondBetweenAtoms(rc1, exo1)
                    b2 = mol.GetBondBetweenAtoms(rc2, exo2)
                    rw.RemoveBond(rc1, exo1)
                    rw.RemoveBond(rc2, exo2)
                    rw.AddBond(rc1, exo2, Chem.BondType.SINGLE)
                    rw.AddBond(rc2, exo1, Chem.BondType.SINGLE)
                    _preserve_bond_dir(Chem, b2, rc2, rw.GetBondBetweenAtoms(rc1, exo2), rc1)
                    _preserve_bond_dir(Chem, b1, rc1, rw.GetBondBetweenAtoms(rc2, exo1), rc2)
                    out.append(("ring_substituent_exchange", rw.GetMol()))
                    if len(out) >= 16:
                        return out
    return out


def _propose_azole_heteroatom_walks(Chem: Any, mol: Any) -> list[tuple[str, Any]]:
    """Enumerate 5-membered aromatic azole/benzazole heteroatom positional isomers.

    Swaps pyridine-like ``=n-`` with unsubstituted ``cH`` inside 5-membered aromatic rings
    (e.g., oxazole <-> isoxazole, thiazole <-> isothiazole, imidazole <-> pyrazole,
    benzimidazole <-> indazole, benzoxazole <-> benzisoxazole, 1,2,3- <-> 1,2,4-triazole).
    """
    out: list[tuple[str, Any]] = []
    ring_info = mol.GetRingInfo()
    atom_rings = ring_info.AtomRings()
    ring_count: dict[int, int] = {}
    for ring in atom_rings:
        for idx in ring:
            ring_count[idx] = ring_count.get(idx, 0) + 1

    for ring in atom_rings:
        if len(ring) != 5:
            continue
        if not all(mol.GetAtomWithIdx(i).GetIsAromatic() for i in ring):
            continue
        aza_n = [
            i
            for i in ring
            if mol.GetAtomWithIdx(i).GetAtomicNum() == 7
            and mol.GetAtomWithIdx(i).GetDegree() == 2
            and mol.GetAtomWithIdx(i).GetTotalNumHs() == 0
            and ring_count.get(i, 0) == 1
        ]
        ch_sites = [
            i
            for i in ring
            if mol.GetAtomWithIdx(i).GetAtomicNum() == 6
            and mol.GetAtomWithIdx(i).GetDegree() == 2
            and mol.GetAtomWithIdx(i).GetTotalNumHs() == 1
            and ring_count.get(i, 0) == 1
        ]
        if not aza_n or not ch_sites:
            continue
        for n_idx in aza_n:
            for c_idx in ch_sites:
                rw = Chem.RWMol(mol)
                rw.GetAtomWithIdx(n_idx).SetAtomicNum(6)
                rw.GetAtomWithIdx(n_idx).SetNumExplicitHs(0)
                rw.GetAtomWithIdx(c_idx).SetAtomicNum(7)
                rw.GetAtomWithIdx(c_idx).SetNumExplicitHs(0)
                out.append(("azole_heteroatom_walk", rw.GetMol()))
    return out


def _propose_cross_ring_substituent_migrations(Chem: Any, mol: Any) -> list[tuple[str, Any]]:
    """Migrate a pendant substituent from one ring onto a symmetry-unique open CH of another ring."""
    out: list[tuple[str, Any]] = []
    ring_info = mol.GetRingInfo()
    atom_rings = ring_info.AtomRings()
    if len(atom_rings) < 2:
        return out

    ring_count: dict[int, int] = {}
    for ring in atom_rings:
        for idx in ring:
            ring_count[idx] = ring_count.get(idx, 0) + 1

    all_ring_atoms = set(ring_count)
    ranks = list(Chem.CanonicalRankAtoms(mol, breakTies=False))
    rings_meta: list[tuple[set[int], bool, list[tuple[int, int]], list[int]]] = []

    for ring in atom_rings:
        if len(ring) not in {5, 6}:
            continue
        r_set = set(ring)
        is_ar = all(mol.GetAtomWithIdx(i).GetIsAromatic() for i in r_set)
        pendants: list[tuple[int, int]] = []
        free_sites: list[int] = []
        seen_free_ranks: set[int] = set()
        for idx in sorted(r_set):
            if ring_count.get(idx, 0) > 1:
                continue
            a = mol.GetAtomWithIdx(idx)
            if a.GetAtomicNum() != 6:
                continue
            if a.GetTotalNumHs() >= 1 and ranks[idx] not in seen_free_ranks:
                free_sites.append(idx)
                seen_free_ranks.add(ranks[idx])
            for nb in a.GetNeighbors():
                n_idx = nb.GetIdx()
                if n_idx in r_set:
                    continue
                b = mol.GetBondBetweenAtoms(idx, n_idx)
                if b is None or b.IsInRing() or b.GetBondType() != Chem.BondType.SINGLE:
                    continue
                rw_chk = Chem.RWMol(mol)
                rw_chk.RemoveBond(idx, n_idx)
                frags = Chem.GetMolFrags(rw_chk)
                if len(frags) != 2:
                    continue
                sub_frag = next((set(f) for f in frags if n_idx in f), set())
                if sub_frag & all_ring_atoms:
                    continue
                pendants.append((idx, n_idx))
        rings_meta.append((r_set, is_ar, pendants, free_sites))

    for i_src, (r_src, ar_src, pendants, _) in enumerate(rings_meta):
        if not pendants:
            continue
        for i_dst, (r_dst, ar_dst, _, free_sites) in enumerate(rings_meta):
            if i_src == i_dst or (r_src & r_dst) or ar_src != ar_dst or not free_sites:
                continue
            for src_r, exo_idx in pendants:
                b_old = mol.GetBondBetweenAtoms(src_r, exo_idx)
                for dst_r in free_sites:
                    rw = Chem.RWMol(mol)
                    rw.RemoveBond(src_r, exo_idx)
                    rw.AddBond(dst_r, exo_idx, Chem.BondType.SINGLE)
                    for idx_touch in (src_r, dst_r):
                        a_t = rw.GetAtomWithIdx(idx_touch)
                        if a_t.GetAtomicNum() == 6:
                            a_t.SetNoImplicit(False)
                            a_t.SetNumExplicitHs(0)
                            a_t.SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
                    _preserve_bond_dir(
                        Chem, b_old, src_r, rw.GetBondBetweenAtoms(dst_r, exo_idx), dst_r
                    )
                    out.append(("cross_ring_substituent_migration", rw.GetMol()))
                    if len(out) >= 24:
                        return out
    return out


def _propose_multi_ring_linker_flips(Chem: Any, mol: Any) -> list[tuple[str, Any]]:
    """Invert unsymmetrical linkers bridging multi-ring/heavy scaffolds.

    Covers sulfonamides (R1-SO2-NH-R2), sulfonates (R1-SO2-O-R2), carbamates
    (R1-NH-C(=O)-O-R2), diaryl methylene-heteroatom/carbonyl spacers
    (Ar1-CH2-X-Ar2), and chalcones (Ar1-C(=O)-CH=CH-Ar2).
    """
    out: list[tuple[str, Any]] = []
    # (smarts, end_a_idx_in_match, anchor_a_idx, anchor_b_idx, end_b_idx)
    linker_specs = (
        ("[#6:0]-[SX4;!R:1](=[OX1])(=[OX1])-[NX3H1;!R:2]-[#6:3]", 0, 1, 4, 5),
        ("[#6:0]-[SX4;!R:1](=[OX1])(=[OX1])-[OX2;!R:2]-[#6:3]", 0, 1, 4, 5),
        ("[#6:0]-[NX3H1;!R:1]-[CX3;!R:2](=[OX1])-[OX2;!R:3]-[#6:4]", 0, 1, 4, 5),
        ("[c:0]-[CH2;!R:1]-[OX2,SX2,NX3H1;!R:2]-[c:3]", 0, 1, 2, 3),
        ("[c:0]-[CH2;!R:1]-[CX3;!R:2](=[OX1])-[c:3]", 0, 1, 2, 4),
        ("[c:0]-[CX3;!R:1](=[OX1])-[CX3H1;!R:2]=[CX3H1;!R:3]-[c:4]", 0, 1, 4, 5),
    )
    for smarts, ia, anc_a, anc_b, ib in linker_specs:
        q = Chem.MolFromSmarts(smarts)
        if q is None:
            continue
        for match in mol.GetSubstructMatches(q):
            r1 = match[ia]
            a_end = match[anc_a]
            b_end = match[anc_b]
            r2 = match[ib]
            if r1 == r2:
                continue
            b1 = mol.GetBondBetweenAtoms(r1, a_end)
            b2 = mol.GetBondBetweenAtoms(b_end, r2)
            if b1 is None or b2 is None or b1.IsInRing() or b2.IsInRing():
                continue
            rw = Chem.RWMol(mol)
            rw.RemoveBond(r1, a_end)
            rw.RemoveBond(b_end, r2)
            rw.AddBond(r2, a_end, Chem.BondType.SINGLE)
            rw.AddBond(b_end, r1, Chem.BondType.SINGLE)
            _preserve_bond_dir(Chem, b2, b_end, rw.GetBondBetweenAtoms(b_end, r1), b_end)
            _preserve_bond_dir(Chem, b1, a_end, rw.GetBondBetweenAtoms(r2, a_end), a_end)
            out.append(("multi_ring_linker_flip", rw.GetMol()))
    return out


def _propose_fused_ring_annulation_shifts(Chem: Any, mol: Any) -> list[tuple[str, Any]]:
    """Enumerate linear <-> angular annulation isomers on fused polycyclic aromatic scaffolds."""
    out: list[tuple[str, Any]] = []
    ring_info = mol.GetRingInfo()
    atom_rings = [
        list(r)
        for r in ring_info.AtomRings()
        if len(r) in {5, 6} and all(mol.GetAtomWithIdx(i).GetIsAromatic() for i in r)
    ]
    if len(atom_rings) < 3:
        return out

    ring_sets = [set(r) for r in atom_rings]
    ring_count: dict[int, int] = {}
    for rs in ring_sets:
        for idx in rs:
            ring_count[idx] = ring_count.get(idx, 0) + 1

    try:
        kek = Chem.Mol(mol)
        Chem.Kekulize(kek, clearAromaticFlags=True)
    except Exception:
        return out

    for t_idx, term_set in enumerate(ring_sets):
        # Identify terminal ring fused along exactly one 2-atom edge to exactly one central ring
        shared_neighbors = [
            (m_idx, term_set & ring_sets[m_idx])
            for m_idx in range(len(ring_sets))
            if m_idx != t_idx and len(term_set & ring_sets[m_idx]) >= 2
        ]
        if len(shared_neighbors) != 1:
            continue
        m_idx, shared = shared_neighbors[0]
        if len(shared) != 2:
            continue
        u, v = sorted(shared)
        mid_set = ring_sets[m_idx]
        if mol.GetBondBetweenAtoms(u, v) is None:
            continue
        # Only shift across an adjacent non-fusion cH on the middle ring
        term_outer = term_set - shared
        for pivot, detach in ((u, v), (v, u)):
            # Find term_outer neighbor attached to detach
            detach_nbs = [
                nb.GetIdx()
                for nb in mol.GetAtomWithIdx(detach).GetNeighbors()
                if nb.GetIdx() in term_outer
            ]
            if len(detach_nbs) != 1:
                continue
            outer_end = detach_nbs[0]
            # Find adjacent unsubstituted non-fusion cH on middle ring bonded to pivot
            for nb in mol.GetAtomWithIdx(pivot).GetNeighbors():
                w = nb.GetIdx()
                if w == detach or w not in mid_set or ring_count.get(w, 0) != 1:
                    continue
                wa = mol.GetAtomWithIdx(w)
                if wa.GetAtomicNum() != 6 or wa.GetTotalNumHs() != 1:
                    continue
                rw = Chem.RWMol(kek)
                old_b = rw.GetBondBetweenAtoms(detach, outer_end)
                if old_b is None:
                    continue
                old_bt = old_b.GetBondType()
                rw.RemoveBond(detach, outer_end)
                rw.AddBond(w, outer_end, old_bt)
                # Ensure clean valence on moved junction carbons before sanitization/aromatization
                for idx_touch in (detach, w, pivot, outer_end):
                    a_t = rw.GetAtomWithIdx(idx_touch)
                    a_t.SetIsAromatic(False)
                    if a_t.GetAtomicNum() == 6:
                        a_t.SetNoImplicit(False)
                        a_t.SetNumExplicitHs(0)
                # Try both kekule placements on the middle ring if direct sanitization fails
                cand = rw.GetMol()
                try:
                    Chem.SanitizeMol(cand)
                    out.append(("fused_ring_annulation_shift", cand))
                except Exception:
                    try:
                        # Re-perceive aromaticity from conjugated sp2 carbon connectivity
                        rw2 = Chem.RWMol(mol)
                        rw2.RemoveBond(detach, outer_end)
                        rw2.AddBond(w, outer_end, Chem.BondType.AROMATIC)
                        for idx_touch in (detach, w):
                            a_t = rw2.GetAtomWithIdx(idx_touch)
                            if a_t.GetAtomicNum() == 6:
                                a_t.SetNoImplicit(False)
                                a_t.SetNumExplicitHs(0)
                        c2 = rw2.GetMol()
                        Chem.SanitizeMol(c2)
                        out.append(("fused_ring_annulation_shift", c2))
                    except Exception:
                        continue
    return out


def _propose_fused_bicycle_attachment_walks(Chem: Any, mol: Any) -> list[tuple[str, Any]]:
    """Walk an exocyclic substituent across non-fusion carbons of any fused ring system."""
    out: list[tuple[str, Any]] = []
    ring_info = mol.GetRingInfo()
    atom_rings = [set(r) for r in ring_info.AtomRings() if len(r) in {5, 6}]
    if len(atom_rings) < 2:
        return out

    # Group fused ring components (rings sharing >= 2 atoms), covering aromatic,
    # partially saturated (tetralin/chromane/indane), and alicyclic bicycles.
    n_r = len(atom_rings)
    visited = [False] * n_r
    components: list[set[int]] = []
    fusion_atoms: set[int] = set()
    for i in range(n_r):
        for j in range(i + 1, n_r):
            shared = atom_rings[i] & atom_rings[j]
            if len(shared) >= 2:
                fusion_atoms.update(shared)
    for i in range(n_r):
        if visited[i]:
            continue
        comp = set(atom_rings[i])
        stack = [i]
        visited[i] = True
        ring_cnt = 1
        while stack:
            cur = stack.pop()
            for nxt in range(n_r):
                if not visited[nxt] and len(atom_rings[cur] & atom_rings[nxt]) >= 2:
                    visited[nxt] = True
                    comp.update(atom_rings[nxt])
                    stack.append(nxt)
                    ring_cnt += 1
        if ring_cnt >= 2:
            components.append(comp)

    for comp in components:
        ar_ch_sites = [
            idx
            for idx in comp
            if idx not in fusion_atoms
            and mol.GetAtomWithIdx(idx).GetAtomicNum() == 6
            and mol.GetAtomWithIdx(idx).GetIsAromatic()
            and mol.GetAtomWithIdx(idx).GetDegree() == 2
            and mol.GetAtomWithIdx(idx).GetTotalNumHs() == 1
        ]
        sp3_ch_sites = [
            idx
            for idx in comp
            if idx not in fusion_atoms
            and mol.GetAtomWithIdx(idx).GetAtomicNum() == 6
            and (not mol.GetAtomWithIdx(idx).GetIsAromatic())
            and mol.GetAtomWithIdx(idx).GetHybridization() == Chem.HybridizationType.SP3
            and mol.GetAtomWithIdx(idx).GetTotalNumHs() >= 1
        ]
        attachments: list[tuple[int, int, bool]] = []
        for idx in comp:
            if idx in fusion_atoms:
                continue
            a = mol.GetAtomWithIdx(idx)
            if a.GetAtomicNum() != 6:
                continue
            is_ar = bool(a.GetIsAromatic())
            if not is_ar and a.GetHybridization() != Chem.HybridizationType.SP3:
                continue
            exo = [
                nb.GetIdx()
                for nb in a.GetNeighbors()
                if nb.GetIdx() not in comp
                and not mol.GetBondBetweenAtoms(idx, nb.GetIdx()).IsInRing()
                and mol.GetBondBetweenAtoms(idx, nb.GetIdx()).GetBondType() == Chem.BondType.SINGLE
            ]
            if len(exo) == 1:
                attachments.append((idx, exo[0], is_ar))
        for src_c, exo_idx, is_ar in attachments:
            dst_sites = ar_ch_sites if is_ar else sp3_ch_sites
            b_old = mol.GetBondBetweenAtoms(src_c, exo_idx)
            for dst_c in dst_sites:
                if dst_c == src_c:
                    continue
                rw = Chem.RWMol(mol)
                rw.RemoveBond(src_c, exo_idx)
                rw.AddBond(dst_c, exo_idx, Chem.BondType.SINGLE)
                for idx_touch in (src_c, dst_c):
                    a_t = rw.GetAtomWithIdx(idx_touch)
                    if a_t.GetAtomicNum() == 6:
                        a_t.SetNoImplicit(False)
                        a_t.SetNumExplicitHs(0)
                        a_t.SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
                _preserve_bond_dir(
                    Chem, b_old, src_c, rw.GetBondBetweenAtoms(dst_c, exo_idx), dst_c
                )
                out.append(("fused_bicycle_attachment_walk", rw.GetMol()))
    return out


def _propose_ester_and_amide_flips(Chem: Any, mol: Any) -> list[tuple[str, Any]]:
    """Flip ester R1-C(=O)-O-R2 <-> R2-C(=O)-O-R1 and amide R1-C(=O)-NH-R2 <-> R2-C(=O)-NH-R1."""
    out: list[tuple[str, Any]] = []
    # Acyclic ester: [R1:0]-[C:1](=[O:2])-[O:3]-[R2:4]
    ester_q = Chem.MolFromSmarts("[#6;!$(*=O):0]-[CX3;!R:1](=[OX1:2])-[OX2;!R:3]-[#6:4]")
    for match in mol.GetSubstructMatches(ester_q):
        r1, c_carb, _o_dbl, o_sgl, r2 = match
        if (
            mol.GetBondBetweenAtoms(r1, c_carb).IsInRing()
            or mol.GetBondBetweenAtoms(o_sgl, r2).IsInRing()
        ):
            continue
        rw = Chem.RWMol(mol)
        rw.RemoveBond(r1, c_carb)
        rw.RemoveBond(o_sgl, r2)
        rw.AddBond(r2, c_carb, Chem.BondType.SINGLE)
        rw.AddBond(o_sgl, r1, Chem.BondType.SINGLE)
        out.append(("ester_orientation_flip", rw.GetMol()))

    # Secondary acyclic amide: [R1:0]-[C:1](=[O:2])-[NH:3]-[R2:4]
    amide_q = Chem.MolFromSmarts("[#6;!$(*=O):0]-[CX3;!R:1](=[OX1:2])-[NX3H1;!R:3]-[#6:4]")
    for match in mol.GetSubstructMatches(amide_q):
        r1, c_carb, _o_dbl, n_am, r2 = match
        if (
            mol.GetBondBetweenAtoms(r1, c_carb).IsInRing()
            or mol.GetBondBetweenAtoms(n_am, r2).IsInRing()
        ):
            continue
        rw = Chem.RWMol(mol)
        rw.RemoveBond(r1, c_carb)
        rw.RemoveBond(n_am, r2)
        rw.AddBond(r2, c_carb, Chem.BondType.SINGLE)
        rw.AddBond(n_am, r1, Chem.BondType.SINGLE)
        out.append(("amide_orientation_flip", rw.GetMol()))

    # Formate/methyl-ester <-> carboxylic-acid or chain-shifted ester swaps:
    # Move one CH2/CH3 between acyl side and alkoxy side (R-CH2-C(=O)O-R' <-> R-C(=O)O-CH2-R')
    ester_acyl_ch = Chem.MolFromSmarts("[#6:0]-[CH2,CH3;!R:1]-[CX3;!R:2](=[OX1])-[OX2;!R:3]-[#6:4]")
    for match in mol.GetSubstructMatches(ester_acyl_ch):
        a0, ch_idx, c_carb, _o_dbl, o_sgl, r2 = match
        if mol.GetBondBetweenAtoms(a0, ch_idx).IsInRing():
            continue
        rw = Chem.RWMol(mol)
        rw.RemoveBond(a0, ch_idx)
        rw.RemoveBond(ch_idx, c_carb)
        rw.RemoveBond(o_sgl, r2)
        rw.AddBond(a0, c_carb, Chem.BondType.SINGLE)
        rw.AddBond(o_sgl, ch_idx, Chem.BondType.SINGLE)
        rw.AddBond(ch_idx, r2, Chem.BondType.SINGLE)
        out.append(("ester_chain_shift", rw.GetMol()))

    ester_alk_ch = Chem.MolFromSmarts("[#6:0]-[CX3;!R:1](=[OX1])-[OX2;!R:2]-[CH2;!R:3]-[#6:4]")
    for match in mol.GetSubstructMatches(ester_alk_ch):
        r1, c_carb, _o_dbl, o_sgl, ch_idx, a4 = match
        if mol.GetBondBetweenAtoms(ch_idx, a4).IsInRing():
            continue
        rw = Chem.RWMol(mol)
        rw.RemoveBond(r1, c_carb)
        rw.RemoveBond(o_sgl, ch_idx)
        rw.RemoveBond(ch_idx, a4)
        rw.AddBond(r1, ch_idx, Chem.BondType.SINGLE)
        rw.AddBond(ch_idx, c_carb, Chem.BondType.SINGLE)
        rw.AddBond(o_sgl, a4, Chem.BondType.SINGLE)
        out.append(("ester_chain_shift", rw.GetMol()))

    # Carboxylic acid <-> methyl ester on an adjacent CH2/CH3 (R-CH2-C(=O)OH <-> R-C(=O)O-CH3)
    acid_q = Chem.MolFromSmarts("[#6:0]-[CH2;!R:1]-[CX3;!R:2](=[OX1])-[OX2H1:3]")
    for match in mol.GetSubstructMatches(acid_q):
        a0, ch2_idx, c_carb, _o_dbl, oh_idx = match
        if mol.GetBondBetweenAtoms(a0, ch2_idx).IsInRing():
            continue
        rw = Chem.RWMol(mol)
        rw.RemoveBond(a0, ch2_idx)
        rw.RemoveBond(ch2_idx, c_carb)
        rw.AddBond(a0, c_carb, Chem.BondType.SINGLE)
        rw.AddBond(oh_idx, ch2_idx, Chem.BondType.SINGLE)
        out.append(("functional_group_transposition", rw.GetMol()))

    # Methyl ester <-> extended carboxylic acid (R-C(=O)O-CH3 -> R-CH2-C(=O)OH)
    me_ester_q = Chem.MolFromSmarts("[#6:0]-[CX3;!R:1](=[OX1])-[OX2;!R:2]-[CH3:3]")
    for match in mol.GetSubstructMatches(me_ester_q):
        r1, c_carb, _o_dbl, o_sgl, ch3_idx = match
        if mol.GetBondBetweenAtoms(r1, c_carb).IsInRing():
            continue
        rw = Chem.RWMol(mol)
        rw.RemoveBond(r1, c_carb)
        rw.RemoveBond(o_sgl, ch3_idx)
        rw.AddBond(r1, ch3_idx, Chem.BondType.SINGLE)
        rw.AddBond(ch3_idx, c_carb, Chem.BondType.SINGLE)
        out.append(("functional_group_transposition", rw.GetMol()))

    return out


def _propose_alkyl_branching_and_slides(Chem: Any, mol: Any) -> list[tuple[str, Any]]:
    """Enumerate terminal methyl migrations (n-alkyl <-> iso/sec/tert-alkyl) and carbonyl/ether slides."""
    out: list[tuple[str, Any]] = []
    # 1. Relocate any terminal sp3 methyl (-CH3) onto any other sp3 carbon with >=1 H
    methyl_pairs: list[tuple[int, int]] = []
    for atom in mol.GetAtoms():
        if (
            atom.GetAtomicNum() == 6
            and not atom.IsInRing()
            and atom.GetDegree() == 1
            and atom.GetTotalNumHs() == 3
        ):
            nb = atom.GetNeighbors()[0]
            bond = mol.GetBondBetweenAtoms(atom.GetIdx(), nb.GetIdx())
            if bond is not None and bond.GetBondType() == Chem.BondType.SINGLE:
                methyl_pairs.append((atom.GetIdx(), nb.GetIdx()))

    sp3_acceptors = [
        atom.GetIdx()
        for atom in mol.GetAtoms()
        if atom.GetAtomicNum() == 6
        and atom.GetHybridization() == Chem.HybridizationType.SP3
        and atom.GetTotalNumHs() >= 1
    ]
    for me_idx, parent_idx in methyl_pairs:
        for dst_idx in sp3_acceptors:
            if dst_idx in {me_idx, parent_idx}:
                continue
            # Keep graph connected: don't attach onto a neighbor if parent is already only attached to me
            rw = Chem.RWMol(mol)
            rw.RemoveBond(me_idx, parent_idx)
            rw.AddBond(me_idx, dst_idx, Chem.BondType.SINGLE)
            out.append(("alkyl_branching_rearrangement", rw.GetMol()))

    # 2. Carbonyl =O slide along acyclic sp3 carbons (e.g., 2-pentanone <-> 3-pentanone <-> pentanal)
    #    or between non-fusion CH2 ring carbons in the same ring (e.g., epicamphor <-> camphor).
    ketone_q = Chem.MolFromSmarts("[CX3:0]=[OX1:1]")
    ring_info = mol.GetRingInfo()
    atom_rings = ring_info.AtomRings()
    for c_idx, o_idx in mol.GetSubstructMatches(ketone_q):
        c_atom = mol.GetAtomWithIdx(c_idx)
        # Only slide ketones/aldehydes (not esters/acids/amides where C is bonded to O/N)
        if any(
            nb.GetAtomicNum() in {7, 8, 16} and nb.GetIdx() != o_idx for nb in c_atom.GetNeighbors()
        ):
            continue
        c_in_ring = c_atom.IsInRing()
        same_ring_atoms: set[int] = set()
        if c_in_ring:
            for ring in atom_rings:
                if c_idx in ring:
                    same_ring_atoms.update(ring)
        for dst in mol.GetAtoms():
            d_idx = dst.GetIdx()
            if (
                d_idx != c_idx
                and dst.GetAtomicNum() == 6
                and dst.GetHybridization() == Chem.HybridizationType.SP3
                and dst.GetTotalNumHs() >= 2
            ):
                if c_in_ring and d_idx not in same_ring_atoms:
                    continue
                if (not c_in_ring) and dst.IsInRing():
                    continue
                rw = Chem.RWMol(mol)
                rw.RemoveBond(c_idx, o_idx)
                rw.AddBond(d_idx, o_idx, Chem.BondType.DOUBLE)
                out.append(("carbonyl_position_shift", rw.GetMol()))

    # 3. Single-bonded heteroatom substituent (-OH, -OCH3, -NH2, -Cl, -F, -Br) slide between sp3 carbons
    for atom in mol.GetAtoms():
        if (
            atom.GetAtomicNum() in {7, 8, 9, 17, 35}
            and not atom.IsInRing()
            and atom.GetDegree() == 1
        ):
            p_idx = atom.GetNeighbors()[0].GetIdx()
            bond = mol.GetBondBetweenAtoms(atom.GetIdx(), p_idx)
            if bond is None or bond.GetBondType() != Chem.BondType.SINGLE:
                continue
            for dst_idx in sp3_acceptors:
                if dst_idx == p_idx:
                    continue
                rw = Chem.RWMol(mol)
                rw.RemoveBond(atom.GetIdx(), p_idx)
                rw.AddBond(atom.GetIdx(), dst_idx, Chem.BondType.SINGLE)
                out.append(("heteroatom_position_shift", rw.GetMol()))

    return out


def _mirror_enantiomer_smiles(Chem: Any, mol: Any) -> str | None:
    """Return canonical isomeric SMILES of the exact mirror-image enantiomer (preserving E/Z)."""
    try:
        inv = Chem.Mol(mol)
        for atom in inv.GetAtoms():
            tag = atom.GetChiralTag()
            if tag == Chem.ChiralType.CHI_TETRAHEDRAL_CW:
                atom.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CCW)
            elif tag == Chem.ChiralType.CHI_TETRAHEDRAL_CCW:
                atom.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CW)
        Chem.AssignStereochemistry(inv, cleanIt=True, force=True)
        return str(Chem.MolToSmiles(inv, canonical=True, isomericSmiles=True))
    except Exception:
        return None


def _propose_stereoisomers(Chem: Any, mol: Any, max_iso: int = 16) -> list[tuple[str, Any, int]]:
    """Enumerate distinct (R)/(S) diastereomers and (E)/(Z) isomers, prioritizing non-enantiomers."""
    raw: list[Any] = []
    try:
        from rdkit.Chem import rdEnumerateStereoisomers as _stereo

        opts = _stereo.StereoEnumerationOptions(
            tryEmbedding=False,
            onlyUnassigned=False,
            unique=True,
            maxIsomers=max_iso,
        )
        enumerator = _stereo.StereoisomerEnumerator(mol, opts)
        while len(raw) < max_iso:
            iso = enumerator.next()
            if iso is None:
                break
            raw.append(iso)
    except Exception:
        try:
            from rdkit.Chem.EnumerateStereoisomers import (
                EnumerateStereoisomers,
                StereoEnumerationOptions,
            )

            opts = StereoEnumerationOptions(
                tryEmbedding=False,
                onlyUnassigned=False,
                unique=True,
                maxIsomers=max_iso,
            )
            raw = list(EnumerateStereoisomers(mol, options=opts))
        except Exception:
            return []

    # Separate diastereomers / (E)/(Z) geometric isomers (distinct in achiral 3D NMR)
    # from pure mirror-image enantiomers (identical in achiral NMR) so diastereomers
    # always get explored first under tight proposal budgets.
    seed_smi = Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True)
    seed_mirror = _mirror_enantiomer_smiles(Chem, mol)
    seen_diastereomer_classes: set[str] = {seed_smi}
    if seed_mirror:
        seen_diastereomer_classes.add(seed_mirror)

    diastereomers: list[tuple[str, Any, int]] = []
    enantiomers: list[tuple[str, Any, int]] = []
    for iso in raw:
        smi = Chem.MolToSmiles(iso, canonical=True, isomericSmiles=True)
        if smi == seed_smi:
            continue
        if smi in seen_diastereomer_classes:
            enantiomers.append(("stereoisomer_enumeration", iso, 1))
            continue
        diastereomers.append(("stereoisomer_enumeration", iso, 0))
        seen_diastereomer_classes.add(smi)
        mir = _mirror_enantiomer_smiles(Chem, iso)
        if mir:
            seen_diastereomer_classes.add(mir)
    return (diastereomers + enantiomers)[:max_iso]


def _has_unspecified_stereo(Chem: Any, mol: Any) -> bool:
    """Return True if the molecule has any unspecified tetrahedral center or E/Z double bond."""
    try:
        for si in Chem.FindPotentialStereo(mol):
            if si.specified == Chem.StereoSpecified.Unspecified:
                return True
        return False
    except Exception:
        return False


def propose_structural_refinements(
    structure: str,
    *,
    formula: str | None = None,
    diagnosis: dict[str, Any] | None = None,
    max_proposals: int = 24,
    include_stereoisomers: bool = True,
    input_format: str = "auto",
    exclude_inchikeys: set[str] | frozenset[str] | None = None,
    exclude_smiles: set[str] | frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """Deterministically propose formula-preserving constitutional and stereochemical neighbors."""
    Chem, _, rdMolDescriptors = _require_rdkit()
    seed_mol = Chem.RemoveHs(parse_structure_input(structure, input_format=input_format))
    seed_key = _mol_canonical_key(Chem, seed_mol)
    if seed_key is None:
        return []
    seed_smi, seed_ik, seed_formula = seed_key
    target_formula = _normalize_target_formula(formula) if formula is not None else seed_formula
    seed_stereo_elements = list(Chem.FindPotentialStereo(seed_mol))
    seed_stereo_complete = bool(seed_stereo_elements) and not _has_unspecified_stereo(
        Chem, seed_mol
    )
    seed_ik14 = seed_ik.split("-")[0]

    # Order mutation families according to critic diagnosis hypotheses when provided
    preferred_ops: list[str] = []
    if diagnosis:
        for h in diagnosis.get("actionable_hypotheses", []):
            op = str(h.get("operator", ""))
            if op and op not in preferred_ops:
                preferred_ops.append(op)

    raw_candidates: list[tuple[str, Any, int]] = []
    for op_name, cand_mol in (
        _propose_ring_positional_swaps(Chem, seed_mol)
        + _propose_ring_substituent_exchanges(Chem, seed_mol)
        + _propose_cross_ring_substituent_migrations(Chem, seed_mol)
        + _propose_heteroaryl_nitrogen_walks(Chem, seed_mol)
        + _propose_azole_heteroatom_walks(Chem, seed_mol)
        + _propose_fused_bicycle_attachment_walks(Chem, seed_mol)
        + _propose_fused_ring_annulation_shifts(Chem, seed_mol)
        + _propose_ring_heteroatom_rearrangements(Chem, seed_mol)
        + _propose_multi_ring_linker_flips(Chem, seed_mol)
        + _propose_ester_and_amide_flips(Chem, seed_mol)
        + _propose_hydrazone_and_imine_flips(Chem, seed_mol)
        + _propose_alkyl_branching_and_slides(Chem, seed_mol)
    ):
        raw_candidates.append((op_name, cand_mol, 0))
    if include_stereoisomers:
        raw_candidates.extend(_propose_stereoisomers(Chem, seed_mol))

    seen_keys: set[str] = {f"{seed_ik}:{seed_smi}"}
    scored_proposals: list[tuple[tuple[int, int, str, str, str], dict[str, Any]]] = []
    for op_name, cand_mol, sub_rank in raw_candidates:
        # Must remain single-component connected molecule matching exact formula
        if len(Chem.GetMolFrags(cand_mol)) != 1:
            continue
        ck = _mol_canonical_key(Chem, cand_mol)
        if ck is None:
            continue
        c_smi, c_ik, c_formula = ck
        if c_formula != target_formula:
            continue
        # Never pollute stereochemically complete refinement runs with flat stereo-erased
        # copies of the same scaffold or with unspecified E/Z double bonds dropped by ring moves.
        if seed_stereo_complete and op_name != "stereoisomer_enumeration":
            c_mol_check = Chem.MolFromSmiles(c_smi)
            if c_mol_check is not None and _has_unspecified_stereo(Chem, c_mol_check):
                if c_ik.split("-")[0] == seed_ik14 or any(
                    si.type == Chem.StereoType.Bond_Double
                    and si.specified == Chem.StereoSpecified.Unspecified
                    for si in Chem.FindPotentialStereo(c_mol_check)
                ):
                    continue
        dedup = f"{c_ik}:{c_smi}"
        if dedup in seen_keys:
            continue
        if (exclude_inchikeys and c_ik in exclude_inchikeys) or (
            exclude_smiles and c_smi in exclude_smiles
        ):
            continue
        seen_keys.add(dedup)
        prio = preferred_ops.index(op_name) if op_name in preferred_ops else len(preferred_ops) + 1
        prop = {
            "structure": c_smi,
            "inchikey_27": c_ik,
            "inchikey_14": c_ik.split("-")[0],
            "formula": c_formula,
            "mutation_operator": op_name,
            "parent_smiles": seed_smi,
            "diagnosis_priority": prio,
        }
        scored_proposals.append(((prio, sub_rank, op_name, c_ik, c_smi), prop))

    scored_proposals.sort(key=lambda item: item[0])
    return [prop for _, prop in scored_proposals[:max_proposals]]


def elucidate_closed_loop(
    *,
    seed_structures: list[dict[str, Any]],
    solvent_name: str,
    experimental_1h_peaks: list[dict[str, Any]],
    experimental_13c_peaks: list[float],
    formula: str | None = None,
    measured_2d_planes: list[dict[str, Any]] | None = None,
    ms_evidence: dict[str, Any] | None = None,
    ir_evidence: dict[str, Any] | None = None,
    engine: str = "physics_fallback",
    max_rounds: int = 3,
    beam_width: int = 2,
    max_proposals_per_round: int = 20,
    include_stereoisomers: bool = True,
    excluded_1h_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    excluded_13c_intervals: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
) -> dict[str, Any]:
    """Run multi-round blind verify -> residual critique -> structural mutation -> re-verify."""
    if not seed_structures:
        raise ValueError("elucidate_closed_loop requires at least one seed structure")

    use_multimodal = bool(measured_2d_planes or ms_evidence or ir_evidence) or formula is None

    def _run_verify(pool: list[dict[str, Any]]) -> dict[str, Any]:
        if use_multimodal:
            return verify_multimodal_candidate_pool(
                solvent_name=solvent_name,
                experimental_1h_peaks=experimental_1h_peaks,
                experimental_13c_peaks=experimental_13c_peaks,
                candidates=pool,
                formula=formula,
                measured_2d_planes=measured_2d_planes,
                ms_evidence=ms_evidence,
                ir_evidence=ir_evidence,
                engine=engine,
                excluded_1h_intervals=excluded_1h_intervals,
                excluded_13c_intervals=excluded_13c_intervals,
            )
        return verify_candidate_pool(
            formula=str(formula),
            solvent_name=solvent_name,
            experimental_1h_peaks=experimental_1h_peaks,
            experimental_13c_peaks=experimental_13c_peaks,
            candidates=pool,
            engine=engine,
            excluded_1h_intervals=excluded_1h_intervals,
            excluded_13c_intervals=excluded_13c_intervals,
        )

    # Track all unique candidate structures discovered across rounds
    pool_by_struct: dict[str, dict[str, Any]] = {}
    lineage: dict[str, dict[str, Any]] = {}
    for idx, item in enumerate(seed_structures):
        s = str(item["structure"])
        if not s.strip():
            raise ValueError("Seed structure must be a non-empty string")
        lbl = str(item.get("label") or f"seed-{idx + 1}")
        pool_by_struct[s] = {
            "label": lbl,
            "structure": s,
            "input_format": item.get("input_format", "auto"),
        }
        lineage[s] = {"round": 0, "mutation_operator": "seed", "parent_smiles": None}

    rounds_history: list[dict[str, Any]] = []
    verdict = _run_verify(list(pool_by_struct.values()))
    seen_inchikeys: set[str] = {
        str(r["inchikey_27"]) for r in verdict["leaderboard"] if r.get("inchikey_27")
    }
    seen_canon_smiles: set[str] = {
        str(r["level2_smiles"]) for r in verdict["leaderboard"] if r.get("level2_smiles")
    }
    initial_top1 = verdict["leaderboard"][0] if verdict["leaderboard"] else None
    best_score = float(initial_top1["score"]) if initial_top1 else 0.0
    rounds_history.append(
        {
            "round": 0,
            "n_candidates_evaluated": verdict["n_candidates"],
            "n_new_proposals": 0,
            "top1_label": initial_top1["label"] if initial_top1 else None,
            "top1_smiles": initial_top1.get("level2_smiles") if initial_top1 else None,
            "top1_score": best_score,
            "confidence_tier": verdict["confidence_tier"],
            "abstain": verdict["abstain"],
        }
    )

    expanded_seeds: set[str] = set()
    expansion_counts: dict[str, int] = {}
    converged = False
    last_diagnosis: dict[str, Any] | None = None

    for r_idx in range(1, max(0, int(max_rounds)) + 1):
        beam_rows = [
            row
            for row in verdict["leaderboard"]
            if row.get("passed_constitutional") and row.get("level2_smiles")
        ][: max(1, int(beam_width))]
        if not beam_rows:
            break

        # Prioritize never-expanded beam candidates ahead of partially expanded ones so
        # tight round proposal budgets (e.g. max_proposals_per_round=1, beam_width=2)
        # rotate fairly across the beam instead of starving the second seed.
        ordered_beam = sorted(
            enumerate(beam_rows),
            key=lambda pair: (expansion_counts.get(str(pair[1]["level2_smiles"]), 0), pair[0]),
        )

        new_props: list[dict[str, Any]] = []
        per_beam_budget = max(4, math.ceil(max_proposals_per_round / len(beam_rows)))
        for b_idx, row in ordered_beam:
            smi = str(row["level2_smiles"])
            if smi in expanded_seeds:
                continue
            remaining_round = max_proposals_per_round - len(new_props)
            if remaining_round <= 0:
                break
            seed_quota = min(per_beam_budget, remaining_round)
            diag = diagnose_candidate_residuals(
                smi,
                solvent_name=solvent_name,
                experimental_1h_peaks=experimental_1h_peaks,
                experimental_13c_peaks=experimental_13c_peaks,
                formula=formula or row.get("formula"),
                measured_2d_planes=measured_2d_planes,
                ms_evidence=ms_evidence,
                ir_evidence=ir_evidence,
                engine=engine,
                excluded_1h_intervals=excluded_1h_intervals,
                excluded_13c_intervals=excluded_13c_intervals,
            )
            if b_idx == 0:
                last_diagnosis = diag
            props = propose_structural_refinements(
                smi,
                formula=formula or row.get("formula"),
                diagnosis=diag,
                max_proposals=seed_quota + 1,
                include_stereoisomers=include_stereoisomers,
                exclude_inchikeys=seen_inchikeys,
                exclude_smiles=seen_canon_smiles,
            )
            accepted_for_seed = 0
            truncated_by_budget = False
            for p in props:
                c_smi = p["structure"]
                c_ik = p["inchikey_27"]
                if (
                    c_smi not in pool_by_struct
                    and c_smi not in seen_canon_smiles
                    and c_ik not in seen_inchikeys
                ):
                    if accepted_for_seed >= seed_quota or len(new_props) >= max_proposals_per_round:
                        truncated_by_budget = True
                        break
                    label = f"r{r_idx}_{p['mutation_operator']}_{len(new_props) + 1}"
                    pool_by_struct[c_smi] = {"label": label, "structure": c_smi}
                    seen_canon_smiles.add(c_smi)
                    seen_inchikeys.add(c_ik)
                    lineage[c_smi] = {
                        "round": r_idx,
                        "mutation_operator": p["mutation_operator"],
                        "parent_smiles": p["parent_smiles"],
                    }
                    new_props.append(p)
                    accepted_for_seed += 1
            expansion_counts[smi] = expansion_counts.get(smi, 0) + 1
            if not truncated_by_budget:
                expanded_seeds.add(smi)

        if not new_props:
            converged = True
            break

        verdict = _run_verify(list(pool_by_struct.values()))
        top1 = verdict["leaderboard"][0] if verdict["leaderboard"] else None
        new_score = float(top1["score"]) if top1 else 0.0
        rounds_history.append(
            {
                "round": r_idx,
                "n_candidates_evaluated": verdict["n_candidates"],
                "n_new_proposals": len(new_props),
                "top1_label": top1["label"] if top1 else None,
                "top1_smiles": top1.get("level2_smiles") if top1 else None,
                "top1_score": new_score,
                "confidence_tier": verdict["confidence_tier"],
                "abstain": verdict["abstain"],
            }
        )
        if new_score <= best_score + 0.05:
            # Only declare convergence when no unexpanded beam candidate remains;
            # if a later round improves, converged stays False unless it exhausts.
            if all(
                str(row.get("level2_smiles")) in expanded_seeds
                for row in verdict["leaderboard"][: max(1, int(beam_width))]
                if row.get("passed_constitutional")
            ):
                converged = True
                break
        else:
            best_score = new_score
            converged = False

    final_top1 = verdict["leaderboard"][0] if verdict["leaderboard"] else None
    if final_top1 and final_top1.get("level2_smiles"):
        last_diagnosis = diagnose_candidate_residuals(
            str(final_top1["level2_smiles"]),
            solvent_name=solvent_name,
            experimental_1h_peaks=experimental_1h_peaks,
            experimental_13c_peaks=experimental_13c_peaks,
            formula=formula or final_top1.get("formula"),
            measured_2d_planes=measured_2d_planes,
            ms_evidence=ms_evidence,
            ir_evidence=ir_evidence,
            engine=engine,
            excluded_1h_intervals=excluded_1h_intervals,
            excluded_13c_intervals=excluded_13c_intervals,
        )

    # Annotate leaderboard rows with discovery round & mutation lineage
    for row in verdict["leaderboard"]:
        lin = lineage.get(str(row.get("input_structure"))) or lineage.get(
            str(row.get("level2_smiles"))
        )
        if lin:
            row["refinement_lineage"] = lin

    init_score = float(initial_top1["score"]) if initial_top1 else 0.0
    final_score = float(final_top1["score"]) if final_top1 else 0.0
    neural_prov = _merge_neural_metadata(
        verdict.get("neural_model_provenance"),
        last_diagnosis.get("neural_model_provenance") if last_diagnosis else None,
    )
    return {
        "blind_isolation": True,
        "engine": engine,
        "neural_model_provenance": neural_prov,
        "converged": converged,
        "n_rounds": len(rounds_history) - 1,
        "n_total_candidates": verdict["n_candidates"],
        "initial_top1_smiles": initial_top1.get("level2_smiles") if initial_top1 else None,
        "final_top1_smiles": final_top1.get("level2_smiles") if final_top1 else None,
        "score_gain": round(final_score - init_score, 4),
        "rounds": rounds_history,
        "final_diagnosis": last_diagnosis,
        "verdict": verdict,
    }
