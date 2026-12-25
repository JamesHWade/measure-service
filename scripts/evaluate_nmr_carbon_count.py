#!/usr/bin/env python3
"""Rank measured 13C spectra against positional isomers, with and without the line count.

The spectra are the experimental nmrshiftdb2 shifts distributed with CASCADE
(https://github.com/patonlab/CASCADE, folder data/Exp5K). They are not bundled:

    git clone --depth 1 https://github.com/patonlab/CASCADE
    python scripts/evaluate_nmr_carbon_count.py CASCADE/data/Exp5K --min-atoms 23 --max-atoms 40

Each molecule competes with up to four isomers made by moving one substituent
around its aromatic ring. Only 13C shifts are used. Lines come from assigned
shifts, so impurities and lines missed by the spectroscopist are absent; add them
with --perturb.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import random
from collections import defaultdict
from multiprocessing import Pool
from pathlib import Path

from rdkit import Chem, RDLogger
from rdkit.Chem.rdMolDescriptors import CalcMolFormula

from measure_methods.nmr.forward import simulate_nmr_1d_2d
from measure_methods.nmr.gates import evaluate_25_gates
from measure_methods.nmr.scoring import (
    CARBON_COUNT_PENALTY,
    CARBON_COUNT_PENALTY_MAX,
    _candidate_score,
    align_1h_hungarian,
    align_13c_hungarian,
    split_nuclei,
)
from measure_methods.nmr.solvents import resolve_solvent
from measure_methods.nmr.stoichiometry import summarize_stoichiometry

SOLVENT, _ = resolve_solvent("CDCl3")


def load(folder: Path) -> list[tuple[str, list[float]]]:
    shifts: dict[str, dict[int, float]] = defaultdict(dict)
    with gzip.open(folder / "Exp5K.csv.gz", "rt") as handle:
        for row in csv.DictReader(handle):
            if row["atom_type"] == "6":
                shifts[row["mol_id"]][int(row["atom_index"])] = float(row["Shift"])
    molecules = []
    with gzip.open(folder / "DFT.sdf.gz") as handle:
        for mol in Chem.ForwardSDMolSupplier(handle, removeHs=False):
            if mol is None:
                continue
            assigned = shifts.get(mol.GetProp("_Name").split("_")[0], {})
            carbons = {atom.GetIdx() for atom in mol.GetAtoms() if atom.GetAtomicNum() == 6}
            if carbons and carbons == set(assigned):
                smiles = Chem.MolToSmiles(Chem.RemoveHs(mol), isomericSmiles=False)
                molecules.append((smiles, sorted({round(v, 1) for v in assigned.values()})))
    return molecules


def positional_isomers(smiles: str) -> list[str]:
    mol = Chem.MolFromSmiles(smiles)
    found = set()
    for ring in mol.GetRingInfo().AtomRings():
        atoms = {index: mol.GetAtomWithIdx(index) for index in ring}
        if not all(atom.GetIsAromatic() for atom in atoms.values()):
            continue
        carbons = [index for index, atom in atoms.items() if atom.GetAtomicNum() == 6]
        free = [index for index in carbons if atoms[index].GetTotalNumHs() == 1]
        for origin in carbons:
            for neighbor in atoms[origin].GetNeighbors():
                moved = neighbor.GetIdx()
                bond = mol.GetBondBetweenAtoms(origin, moved)
                if bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE:
                    continue
                for target in free:
                    edited = Chem.RWMol(mol)
                    edited.RemoveBond(origin, moved)
                    edited.AddBond(target, moved, Chem.BondType.SINGLE)
                    try:
                        Chem.SanitizeMol(edited)
                    except Chem.MolSanitizeException:
                        continue
                    found.add(Chem.MolToSmiles(edited))
    return sorted(found - {smiles})


def score(job: tuple[list[str], list[float]]) -> list[tuple[float, float]] | None:
    """Return (score without count, score with count) per candidate, the true one first."""
    candidates, lines = job
    rows = []
    for smiles in candidates:
        stoich = summarize_stoichiometry(CalcMolFormula(Chem.MolFromSmiles(smiles)))
        gates = evaluate_25_gates(
            smiles,
            stoichiometry=stoich,
            solvent=SOLVENT,
            experimental_1h_peaks=[],
            experimental_13c_peaks=lines,
        )
        if not gates["passed_constitutional"]:
            if not rows:
                return None  # The gates reject the true structure; ranking cannot help.
            continue
        predicted = simulate_nmr_1d_2d(
            smiles,
            solvent=SOLVENT,
            engine="physics_fallback",
            apply_calibration=False,
            include_2d=False,
        )
        proton = align_1h_hungarian([], predicted["predicted_1h"])
        carbon = align_13c_hungarian(
            lines, predicted["predicted_13c"], n_split_nuclei=split_nuclei(stoich.counts)
        )
        without = _candidate_score(gates, proton, carbon | {"n_line_mismatch": 0})
        rows.append((without, _candidate_score(gates, proton, carbon)))
    return rows if len(rows) > 1 else None


def credit(rows: list[tuple[float, float]], column: int) -> float:
    """1 if the true structure wins, shared equally when it ties for first place."""
    scores = [row[column] for row in rows]
    best = max(scores)
    return 1 / scores.count(best) if scores[0] == best else 0.0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("data", type=Path)
    parser.add_argument("--min-atoms", type=int, default=6)
    parser.add_argument("--max-atoms", type=int, default=22)
    parser.add_argument("--limit", type=int, default=2000)
    parser.add_argument("--perturb", choices=["none", "missing", "impurity"], default="none")
    parser.add_argument("--seed", type=int, default=20261225)
    arguments = parser.parse_args()
    RDLogger.DisableLog("rdApp.*")

    generator = random.Random(arguments.seed)
    molecules = load(arguments.data)
    generator.shuffle(molecules)
    jobs = []
    for smiles, lines in molecules:
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            continue
        if not arguments.min_atoms <= mol.GetNumHeavyAtoms() <= arguments.max_atoms:
            continue
        smiles = Chem.MolToSmiles(mol)
        isomers = positional_isomers(smiles)
        if len(isomers) < 2:
            continue
        if arguments.perturb == "missing" and len(lines) > 4:
            lines = sorted(generator.sample(lines, len(lines) - 1))
        elif arguments.perturb == "impurity":
            lines = sorted([*lines, round(generator.uniform(10, 170), 1)])
        generator.shuffle(isomers)
        jobs.append(([smiles, *isomers[:4]], lines))
        if len(jobs) >= arguments.limit:
            break

    with Pool() as pool:
        scored = [rows for rows in pool.map(score, jobs, chunksize=4) if rows]
    before = [credit(rows, 0) for rows in scored]
    after = [credit(rows, 1) for rows in scored]
    count = len(scored)
    print(f"Penalty {CARBON_COUNT_PENALTY} per line, at most {CARBON_COUNT_PENALTY_MAX}")
    print(f"Spectra {count}, chance {sum(1 / len(rows) for rows in scored) / count:.3f}")
    print(
        f"First place without the count {sum(before) / count:.3f}, with it {sum(after) / count:.3f}"
    )
    print(
        f"Improved {sum(b > a for a, b in zip(before, after))}, "
        f"worse {sum(b < a for a, b in zip(before, after))}"
    )


if __name__ == "__main__":
    main()
