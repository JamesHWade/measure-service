"""First-principles DFT GIAO shielding calibration and targeted OOD NMR recalibration (#182).

Pure-chemistry offline module inside ``measure_methods.nmr`` (zero network, SQLite,
subprocess, or proprietary quantum binary imports) providing:

1. Verified CHESHIRE linear-scaling presets (Lodewyk, Siebert & Tantillo, *Chem. Rev.*
   2012, 112, 1839-1862) plus custom ``(slope, intercept)`` and direct TMS referencing.
2. Boltzmann conformer averaging for multi-conformer DFT isotropic shieldings (``kcal/mol``
   or ``hartree`` energies at ``298.15 K``).
3. Deterministic parsers for standard Gaussian and ORCA GIAO-NMR shielding output tables.
4. Ready-to-run ORCA / Gaussian GIAO-NMR input deck export from our parity-invariant,
   prochirally aligned Boltzmann 3D conformers (for high-epistemic-std OOD candidates).
5. ``recalibrate_simulation_with_dft_shieldings()``: full or OOD-targeted recalibration
   of neural ``predicted_1h`` / ``predicted_13c`` (and coordinate-locked 2D correlations)
   while strictly preserving ``observed_measurement: False``.
"""

from __future__ import annotations

import math
import re
from typing import Any

from .forward import generate_boltzmann_conformers
from .gates import _require_rdkit, parse_structure_input, perceive_topicity
from .solvents import resolve_solvent

HARTREE_TO_KCAL_MOL = 627.509474
R_KCAL_MOL_K = 0.00198720425864083

# Peer-reviewed CHESHIRE linear scaling presets: delta = (intercept - sigma) / (-slope)
CHESHIRE_SCALING_PRESETS: dict[str, dict[str, Any]] = {
    "mpw1pw91_6311gdp_smd_cdcl3": {
        "level_of_theory": "mPW1PW91/6-311+G(2d,p) SMD(CHCl3)//B3LYP/6-31+G(d,p)",
        "solvent": "CDCl3",
        "slope_13c": -1.0533,
        "intercept_13c": 186.5242,
        "slope_1h": -1.0936,
        "intercept_1h": 31.8018,
        "citation": (
            "Lodewyk, M. W.; Siebert, M. R.; Tantillo, D. J. Chem. Rev. 2012, 112, "
            "1839-1862; CHESHIRE repository (cheshirenmr.info)"
        ),
    },
}

_SOLVENT_TO_GAUSSIAN_SMD: dict[str, str] = {
    "CDCl3": "chloroform",
    "DMSO-d6": "dmso",
    "CD3OD": "methanol",
    "D2O": "water",
    "Acetone-d6": "acetone",
    "CD3CN": "acetonitrile",
    "C6D6": "benzene",
    "Toluene-d8": "toluene",
    "Pyridine-d5": "pyridine",
    "THF-d8": "tetrahydrofuran",
    "CD2Cl2": "dichloromethane",
    "1,4-Dioxane-d8": "1,4-dioxane",
    "CCl4": "carbontetrachloride",
    "CD3NO2": "nitromethane",
    "DMF-d7": "n,n-dimethylformamide",
}

_SOLVENT_TO_ORCA_CPCM: dict[str, str] = {
    "CDCl3": "Chloroform",
    "DMSO-d6": "DMSO",
    "CD3OD": "Methanol",
    "D2O": "Water",
    "Acetone-d6": "Acetone",
    "CD3CN": "Acetonitrile",
    "C6D6": "Benzene",
    "Toluene-d8": "Toluene",
    "Pyridine-d5": "Pyridine",
    "THF-d8": "THF",
    "CD2Cl2": "CH2Cl2",
    "CCl4": "CCl4",
    "DMF-d7": "DMF",
}


def scale_giao_shielding_to_shift(
    isotropic_shielding_ppm: float,
    *,
    nucleus: str,
    preset: str | None = "mpw1pw91_6311gdp_smd_cdcl3",
    slope: float | None = None,
    intercept: float | None = None,
    tms_shielding_ppm: float | None = None,
) -> float:
    """Convert a DFT GIAO isotropic magnetic shielding (ppm) to chemical shift (ppm vs TMS)."""
    sigma = float(isotropic_shielding_ppm)
    if not math.isfinite(sigma):
        raise ValueError(f"Non-finite isotropic shielding value: {isotropic_shielding_ppm!r}")

    nuc = nucleus.strip().upper()
    if nuc not in {"1H", "H", "13C", "C"}:
        raise ValueError(f"Unsupported NMR nucleus {nucleus!r}; expected '1H' or '13C'")
    is_c = nuc in {"13C", "C"}

    if tms_shielding_ppm is not None:
        tms = float(tms_shielding_ppm)
        if not math.isfinite(tms):
            raise ValueError(f"Non-finite TMS shielding reference: {tms_shielding_ppm!r}")
        return float(tms - sigma)

    if slope is not None or intercept is not None:
        if slope is None or intercept is None:
            raise ValueError("Custom linear scaling requires both 'slope' and 'intercept'")
        s_val = float(slope)
        b_val = float(intercept)
    else:
        if preset not in CHESHIRE_SCALING_PRESETS:
            raise ValueError(
                f"Unknown CHESHIRE scaling preset {preset!r}; choose from "
                f"{sorted(CHESHIRE_SCALING_PRESETS)} or pass custom slope/intercept or tms_shielding_ppm"
            )
        p = CHESHIRE_SCALING_PRESETS[preset]
        s_val = float(p["slope_13c"] if is_c else p["slope_1h"])
        b_val = float(p["intercept_13c"] if is_c else p["intercept_1h"])

    if not math.isfinite(s_val) or not math.isfinite(b_val) or s_val >= -1e-6:
        raise ValueError(
            f"Invalid GIAO linear scaling parameters (slope={s_val!r}, intercept={b_val!r}); "
            "slope must be strictly negative (delta = (intercept - sigma) / (-slope))"
        )
    return float((b_val - sigma) / (-s_val))


def boltzmann_average_dft_conformers(
    conformer_shieldings: list[dict[str, Any]],
    *,
    energy_unit: str = "kcal_mol",
    temperature_k: float = 298.15,
) -> tuple[dict[int, float], list[float]]:
    """Boltzmann-average per-atom DFT isotropic shieldings across conformers.

    Each conformer item must provide ``shieldings`` (mapping integer atom index ->
    isotropic shielding in ppm) and optional ``energy`` (default ``0.0``).
    """
    if not conformer_shieldings:
        raise ValueError("conformer_shieldings must contain at least one conformer entry")
    if temperature_k <= 0.0 or not math.isfinite(temperature_k):
        raise ValueError(f"temperature_k must be positive and finite (got {temperature_k!r})")
    unit = energy_unit.strip().lower()
    if unit not in {"kcal_mol", "hartree"}:
        raise ValueError(f"Unsupported energy_unit {energy_unit!r}; use 'kcal_mol' or 'hartree'")

    scale = HARTREE_TO_KCAL_MOL if unit == "hartree" else 1.0
    energies_kcal = [float(item.get("energy", 0.0)) * scale for item in conformer_shieldings]
    if not all(math.isfinite(e) for e in energies_kcal):
        raise ValueError("Non-finite conformer energy encountered in DFT Boltzmann averaging")

    min_e = min(energies_kcal)
    rt = R_KCAL_MOL_K * float(temperature_k)
    raw_w = [math.exp(-max(0.0, e - min_e) / rt) for e in energies_kcal]
    w_sum = sum(raw_w) or 1.0
    weights = [w / w_sum for w in raw_w]

    parsed_maps: list[dict[int, float]] = []
    for c_idx, item in enumerate(conformer_shieldings):
        raw_map = item.get("shieldings") or {}
        if not raw_map:
            raise ValueError(
                f"Conformer {c_idx} has an empty shielding map; all conformers must provide "
                "complete atom coverage for Boltzmann averaging"
            )
        cur: dict[int, float] = {}
        for k, v in raw_map.items():
            idx = int(k)
            val = float(v)
            if not math.isfinite(val):
                raise ValueError(f"Non-finite DFT shielding for atom {idx}: {v!r}")
            cur[idx] = val
        parsed_maps.append(cur)

    ref_atoms = set(parsed_maps[0])
    for c_idx, cur in enumerate(parsed_maps[1:], start=1):
        cur_atoms = set(cur)
        if cur_atoms != ref_atoms:
            missing = sorted(ref_atoms - cur_atoms)
            extra = sorted(cur_atoms - ref_atoms)
            raise ValueError(
                f"Inconsistent DFT atom coverage in conformer {c_idx} relative to conformer 0 "
                f"(missing={missing}, extra={extra}); all conformers must report the same atoms"
            )

    avg_shieldings: dict[int, float] = {
        idx: float(sum(w * cur[idx] for w, cur in zip(weights, parsed_maps)))
        for idx in sorted(ref_atoms)
    }

    return avg_shieldings, weights


_GAUSSIAN_SHIELDING_RE = re.compile(
    r"^\s*(\d+)\s+([A-Za-z]{1,2})\s+Isotropic\s*=\s*([-+]?\d+(?:\.\d+)?)"
)
_ORCA_SHIELDING_RE = re.compile(
    r"^\s*(\d+)\s+([A-Za-z]{1,2})\s+([-+]?\d+(?:\.\d+)?)\s+([-+]?\d+(?:\.\d+)?)"
)


def parse_gaussian_giao_shieldings(log_text: str) -> dict[int, float]:
    """Parse 0-indexed per-atom isotropic magnetic shieldings (ppm) from Gaussian GIAO output."""
    out: dict[int, float] = {}
    for line in log_text.splitlines():
        m = _GAUSSIAN_SHIELDING_RE.match(line)
        if m:
            # Gaussian atom numbering is 1-indexed; convert to RDKit 0-indexed atom index
            atom_idx = int(m.group(1)) - 1
            if atom_idx >= 0:
                out[atom_idx] = float(m.group(3))
    return out


def parse_orca_giao_shieldings(log_text: str) -> dict[int, float]:
    """Parse 0-indexed per-atom isotropic magnetic shieldings (ppm) from ORCA GIAO output."""
    out: dict[int, float] = {}
    in_summary = False
    for line in log_text.splitlines():
        if "CHEMICAL SHIELDING SUMMARY" in line.upper():
            in_summary = True
            continue
        if in_summary:
            if not line.strip():
                if out:
                    break
                continue
            m = _ORCA_SHIELDING_RE.match(line)
            if m:
                # ORCA atom indices in CHEMICAL SHIELDING SUMMARY are 0-indexed
                out[int(m.group(1))] = float(m.group(3))
    return out


def export_dft_giao_inputs(
    structure: str,
    *,
    solvent_name: str = "CDCl3",
    program: str = "orca",
    n_conformers: int = 3,
    seed: int = 42,
    functional: str = "mPW1PW91",
    basis_set: str = "6-311+G(2d,p)",
    input_format: str = "auto",
) -> dict[str, Any]:
    """Export ready-to-run ORCA or Gaussian GIAO-NMR decks from parity-invariant conformers."""
    Chem, _, _ = _require_rdkit()
    prog = program.strip().lower()
    if prog not in {"orca", "gaussian"}:
        raise ValueError(f"Unsupported quantum program {program!r}; choose 'orca' or 'gaussian'")

    solvent, solvent_warnings = resolve_solvent(solvent_name)
    canon_solv = solvent.canonical_name if solvent is not None else solvent_name
    mol = Chem.RemoveHs(parse_structure_input(structure, input_format=input_format))
    charge = int(Chem.GetFormalCharge(mol))
    mol_h, weighted_confs, embed_path = generate_boltzmann_conformers(
        mol, n_conformers=max(1, int(n_conformers)), seed=seed
    )
    # Spin multiplicity assuming closed-shell singlet (2S + 1 = 1) for even electron count
    n_electrons = sum(a.GetAtomicNum() for a in mol_h.GetAtoms()) - charge
    multiplicity = 1 if n_electrons % 2 == 0 else 2

    decks: list[dict[str, Any]] = []
    warnings_out = list(solvent_warnings)
    if prog == "orca" and canon_solv not in _SOLVENT_TO_ORCA_CPCM:
        warnings_out.append(
            f"No built-in ORCA CPCM solvent keyword for {canon_solv!r}; exported gas-phase deck"
        )
    elif prog == "gaussian" and canon_solv not in _SOLVENT_TO_GAUSSIAN_SMD:
        warnings_out.append(
            f"No built-in Gaussian SMD solvent keyword for {canon_solv!r}; exported gas-phase deck"
        )

    for k_idx, (cid, weight) in enumerate(weighted_confs):
        conf = mol_h.GetConformer(cid)
        xyz_lines = []
        for idx in range(mol_h.GetNumAtoms()):
            sym = mol_h.GetAtomWithIdx(idx).GetSymbol()
            pt = conf.GetAtomPosition(idx)
            xyz_lines.append(f"{sym:<2s} {pt.x:14.8f} {pt.y:14.8f} {pt.z:14.8f}")
        xyz_block = "\n".join(xyz_lines)

        if prog == "orca":
            cpcm = _SOLVENT_TO_ORCA_CPCM.get(canon_solv)
            solv_kw = f" CPCM({cpcm})" if cpcm else ""
            text = (
                f"! {functional} {basis_set} NMR{solv_kw}\n"
                f"* xyz {charge} {multiplicity}\n"
                f"{xyz_block}\n"
                f"*\n"
                "%eprnmr\n"
                "  Nuclei = all C { shift }\n"
                "  Nuclei = all H { shift }\n"
                "end\n"
            )
        else:
            smd = _SOLVENT_TO_GAUSSIAN_SMD.get(canon_solv)
            scrf_kw = f" scrf=(smd,solvent={smd})" if smd else ""
            text = (
                f"#p nmr=giao {functional}/{basis_set}{scrf_kw}\n\n"
                f"GIAO NMR conformer {k_idx} (MMFF Boltzmann weight={weight:.4f})\n\n"
                f"{charge} {multiplicity}\n"
                f"{xyz_block}\n\n"
            )
        decks.append(
            {
                "conformer_index": k_idx,
                "mmff_boltzmann_weight": round(float(weight), 4),
                "input_text": text,
            }
        )

    return {
        "observed_measurement": False,
        "program": prog,
        "functional": functional,
        "basis_set": basis_set,
        "solvent": canon_solv,
        "charge": charge,
        "multiplicity": multiplicity,
        "embed_path": embed_path,
        "n_atoms": mol_h.GetNumAtoms(),
        "conformer_inputs": decks,
        "warnings": warnings_out,
    }


def _relock_2d_correlations_to_1d(
    correlations_2d: dict[str, list[dict[str, Any]]],
    predicted_1h: list[dict[str, Any]],
    predicted_13c: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Update existing 2D cross-peak shift coordinates from recalibrated 1D group shifts.

    Preserves the exact original 2D correlation topology (including 4J W-couplings,
    custom NOESY distance cutoffs, and conformer ensemble weights) with 0.0 ppm drift.
    """
    h_shift = {str(g["group_id"]): float(g["shift_ppm"]) for g in predicted_1h if "group_id" in g}
    c_shift = {str(g["group_id"]): float(g["shift_ppm"]) for g in predicted_13c if "group_id" in g}

    updated: dict[str, list[dict[str, Any]]] = {}
    for exp_key, peaks in correlations_2d.items():
        new_peaks: list[dict[str, Any]] = []
        if exp_key in {"hsqc", "hmbc"}:
            for pk in peaks:
                row = dict(pk)
                hg = str(row.get("h_group", ""))
                cg = str(row.get("c_group", ""))
                if hg in h_shift:
                    row["f2_1h_ppm"] = h_shift[hg]
                if cg in c_shift:
                    row["f1_13c_ppm"] = c_shift[cg]
                new_peaks.append(row)
            new_peaks.sort(key=lambda r: (float(r["f2_1h_ppm"]), float(r["f1_13c_ppm"])))
        elif exp_key in {"cosy", "noesy"}:
            for pk in peaks:
                row = dict(pk)
                g1 = str(row.get("h1_group", ""))
                g2 = str(row.get("h2_group", ""))
                s1 = h_shift.get(g1, float(row["f2_1h_ppm"]))
                s2 = h_shift.get(g2, float(row["f1_1h_ppm"]))
                if (s1, g1) >= (s2, g2):
                    row["h1_group"], row["h2_group"] = g1, g2
                    row["f2_1h_ppm"], row["f1_1h_ppm"] = s1, s2
                else:
                    row["h1_group"], row["h2_group"] = g2, g1
                    row["f2_1h_ppm"], row["f1_1h_ppm"] = s2, s1
                new_peaks.append(row)
            if exp_key == "noesy":
                new_peaks.sort(
                    key=lambda r: (float(r.get("distance_angstrom", 0.0)), float(r["f2_1h_ppm"]))
                )
            else:
                new_peaks.sort(key=lambda r: (float(r["f2_1h_ppm"]), float(r["f1_1h_ppm"])))
        else:
            new_peaks = [dict(pk) for pk in peaks]
        updated[exp_key] = new_peaks
    return updated


def recalibrate_simulation_with_dft_shieldings(
    structure: str,
    base_simulation: dict[str, Any],
    conformer_shieldings: list[dict[str, Any]],
    *,
    solvent_name: str | None = None,
    preset: str | None = "mpw1pw91_6311gdp_smd_cdcl3",
    slope_13c: float | None = None,
    intercept_13c: float | None = None,
    slope_1h: float | None = None,
    intercept_1h: float | None = None,
    tms_shielding_13c_ppm: float | None = None,
    tms_shielding_1h_ppm: float | None = None,
    energy_unit: str = "kcal_mol",
    temperature_k: float = 298.15,
    mode: str = "ood_only",
    epistemic_std_threshold_13c: float = 1.5,
    epistemic_std_threshold_1h: float = 0.25,
    input_format: str = "auto",
) -> dict[str, Any]:
    """Recalibrate a neural/physics simulation using Boltzmann-averaged DFT GIAO shieldings.

    In ``mode='ood_only'`` (default), only symmetry groups whose neural ``epistemic_std_ppm``
    exceeds the configured threshold (or all groups lacking epistemic std) are replaced with
    calibrated DFT shifts; in ``mode='full'``, every group with complete DFT atom shieldings
    is replaced. Preserves coordinate-locked 2D correlations when present.
    """
    eff_mode = mode.strip().lower()
    if eff_mode not in {"ood_only", "full"}:
        raise ValueError(f"Unsupported recalibration mode {mode!r}; choose 'ood_only' or 'full'")

    def _resolve_nuc_calibration(
        nuc: str,
        slope_val: float | None,
        intercept_val: float | None,
        tms_val: float | None,
    ) -> dict[str, Any]:
        if tms_val is not None:
            return {
                "method": "tms_reference",
                "preset": None,
                "slope": None,
                "intercept": None,
                "tms_shielding_ppm": float(tms_val),
            }
        if slope_val is not None or intercept_val is not None:
            if slope_val is None or intercept_val is None:
                raise ValueError(
                    f"Custom linear scaling for {nuc} requires both 'slope' and 'intercept'"
                )
            return {
                "method": "custom_linear",
                "preset": None,
                "slope": float(slope_val),
                "intercept": float(intercept_val),
                "tms_shielding_ppm": None,
            }
        if preset in CHESHIRE_SCALING_PRESETS:
            p = CHESHIRE_SCALING_PRESETS[preset]
            is_c = nuc == "13C"
            return {
                "method": "cheshire_preset",
                "preset": preset,
                "slope": float(p["slope_13c"] if is_c else p["slope_1h"]),
                "intercept": float(p["intercept_13c"] if is_c else p["intercept_1h"]),
                "tms_shielding_ppm": None,
            }
        return {
            "method": "unconfigured",
            "preset": preset,
            "slope": None,
            "intercept": None,
            "tms_shielding_ppm": None,
        }

    cal_13c = _resolve_nuc_calibration("13C", slope_13c, intercept_13c, tms_shielding_13c_ppm)
    cal_1h = _resolve_nuc_calibration("1H", slope_1h, intercept_1h, tms_shielding_1h_ppm)

    Chem, _, _ = _require_rdkit()
    solv_raw = solvent_name or str(base_simulation.get("solvent") or "CDCl3")
    solvent, solvent_warnings = resolve_solvent(solv_raw)
    warnings_out = list(solvent_warnings)
    uses_preset = cal_13c["method"] == "cheshire_preset" or cal_1h["method"] == "cheshire_preset"
    if (
        uses_preset
        and preset is not None
        and preset in CHESHIRE_SCALING_PRESETS
        and solvent is not None
        and solvent.canonical_name != CHESHIRE_SCALING_PRESETS[preset]["solvent"]
    ):
        warnings_out.append(
            f"CHESHIRE preset {preset!r} was parameterized for "
            f"{CHESHIRE_SCALING_PRESETS[preset]['solvent']!r}, whereas requested solvent is "
            f"{solvent.canonical_name!r}; supply custom solvent-matched scaling parameters for "
            "quantitative accuracy"
        )

    mol_no_h = Chem.RemoveHs(parse_structure_input(structure, input_format=input_format))
    mol_h = Chem.AddHs(mol_no_h)
    n_atoms = mol_h.GetNumAtoms()
    # Validate atom topology against explicit-H graph
    _ = perceive_topicity(mol_no_h, solvent=solvent)

    avg_shieldings, dft_weights = boltzmann_average_dft_conformers(
        conformer_shieldings,
        energy_unit=energy_unit,
        temperature_k=temperature_k,
    )

    atom_dft_13c: dict[int, float] = {}
    atom_dft_1h: dict[int, float] = {}
    for idx, sigma in avg_shieldings.items():
        if not (0 <= idx < n_atoms):
            continue
        z = mol_h.GetAtomWithIdx(idx).GetAtomicNum()
        if z == 6:
            atom_dft_13c[idx] = scale_giao_shielding_to_shift(
                sigma,
                nucleus="13C",
                preset=preset,
                slope=slope_13c,
                intercept=intercept_13c,
                tms_shielding_ppm=tms_shielding_13c_ppm,
            )
        elif z == 1:
            atom_dft_1h[idx] = scale_giao_shielding_to_shift(
                sigma,
                nucleus="1H",
                preset=preset,
                slope=slope_1h,
                intercept=intercept_1h,
                tms_shielding_ppm=tms_shielding_1h_ppm,
            )

    new_13c: list[dict[str, Any]] = []
    n_recal_c = 0
    for grp in base_simulation.get("predicted_13c") or ():
        entry = dict(grp)
        idxs = [int(i) for i in entry.get("atom_indices") or ()]
        ep_std = entry.get("epistemic_std_ppm")
        should_recal = (eff_mode == "full") or (
            ep_std is None or float(ep_std) >= float(epistemic_std_threshold_13c)
        )
        if should_recal and idxs and all(i in atom_dft_13c for i in idxs):
            dft_shift = round(sum(atom_dft_13c[i] for i in idxs) / len(idxs), 3)
            entry["pre_dft_shift_ppm"] = entry["shift_ppm"]
            prev_std = entry.pop("epistemic_std_ppm", None)
            if prev_std is not None:
                entry["pre_dft_epistemic_std_ppm"] = prev_std
            entry["shift_ppm"] = dft_shift
            entry["shift_source"] = "dft_giao"
            n_recal_c += 1
        new_13c.append(entry)

    new_1h: list[dict[str, Any]] = []
    n_recal_h = 0
    for grp in base_simulation.get("predicted_1h") or ():
        entry = dict(grp)
        idxs = [int(i) for i in entry.get("atom_indices") or ()]
        ep_std = entry.get("epistemic_std_ppm")
        should_recal = (eff_mode == "full") or (
            ep_std is None or float(ep_std) >= float(epistemic_std_threshold_1h)
        )
        if should_recal and idxs and all(i in atom_dft_1h for i in idxs):
            dft_shift = round(sum(atom_dft_1h[i] for i in idxs) / len(idxs), 4)
            entry["pre_dft_shift_ppm"] = entry["shift_ppm"]
            prev_std = entry.pop("epistemic_std_ppm", None)
            if prev_std is not None:
                entry["pre_dft_epistemic_std_ppm"] = prev_std
            entry["shift_ppm"] = dft_shift
            entry["shift_source"] = "dft_giao"
            n_recal_h += 1
        new_1h.append(entry)

    new_13c.sort(key=lambda r: -float(r["shift_ppm"]))
    new_1h.sort(key=lambda r: -float(r["shift_ppm"]))

    out = dict(base_simulation)
    out["observed_measurement"] = False
    out["predicted_13c"] = new_13c
    out["predicted_1h"] = new_1h
    if base_simulation.get("correlations_2d") is not None:
        out["correlations_2d"] = _relock_2d_correlations_to_1d(
            base_simulation["correlations_2d"],
            predicted_1h=new_1h,
            predicted_13c=new_13c,
        )
    shared_preset = (
        cal_13c["preset"]
        if (cal_13c["method"] == "cheshire_preset" and cal_1h["method"] == "cheshire_preset")
        else None
    )
    out["dft_calibration_provenance"] = {
        "observed_measurement": False,
        "mode": eff_mode,
        "preset": shared_preset,
        "calibration": {
            "13c": cal_13c,
            "1h": cal_1h,
        },
        "energy_unit": energy_unit,
        "temperature_k": float(temperature_k),
        "n_dft_conformers": len(conformer_shieldings),
        "dft_boltzmann_weights": [round(float(w), 4) for w in dft_weights],
        "epistemic_std_threshold_13c": float(epistemic_std_threshold_13c),
        "epistemic_std_threshold_1h": float(epistemic_std_threshold_1h),
        "n_recalibrated_13c_groups": n_recal_c,
        "n_recalibrated_1h_groups": n_recal_h,
        "warnings": warnings_out,
    }
    return out
