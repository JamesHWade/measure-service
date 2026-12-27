"""3D conformer generation, forward 1H/13C NMR shift prediction, and coordinate-locked 2D synthesis (V-06, V-07, V-08)."""

from __future__ import annotations

import math
from typing import Any

from .gates import (
    _require_rdkit,
    detect_intramolecular_chelate_hydrogens,
    parse_structure_input,
    perceive_topicity,
)
from .nmrnet import (
    inspect_sota_5fold_checkpoints,
    inspect_sota_10fold_checkpoints,
    predict_mol_shifts_sota_5fold,
    predict_mol_shifts_sota_10fold,
)
from .solvents import SolventSpec

SOTA_5FOLD_WEIGHTS: tuple[float, ...] = (0.3453, 0.1194, 0.2989, 0.1910, 0.0455)
SUPPORTED_FORWARD_ENGINES: tuple[str, ...] = ("physics_fallback", "sota_5fold", "sota_10fold")


def _reset_aromatic_rotors_90deg(mol_h: Any, conf_id: int, chelated_h: set[int]) -> int:
    """Post-minimization 90 deg reset on symmetrical para/meta aryl-X rotors (V-06).

    Preserves intramolecular syn-chelate H-bonds (d(H...O) <= 2.4 A), such as
    salicylaldehyde, so chelated OH geometry is never broken.
    """
    Chem, _, (_, _, rdMolTransforms) = _require_rdkit()
    conf = mol_h.GetConformer(conf_id)
    n_reset = 0
    # Match aryl-C(ar) single bond to sp2 substituent (amide, ester, carbonyl, vinyl, nitro).
    # Never twist Ar-OH / Ar-OR / Ar-SR out of plane (n->pi* conjugation keeps phenols coplanar).
    ranks = list(Chem.CanonicalRankAtoms(mol_h, breakTies=False))
    pat = Chem.MolFromSmarts("[c;r6]:[c;r6]-[C,N;X3]=[O,N,C]")
    if pat is None:
        return 0
    for match in mol_h.GetSubstructMatches(pat):
        c_ortho, c_ipso, x_sub, y_sub = match
        # Skip if any ortho substituent carries a syn-chelated hydrogen within 2.4 A of y_sub
        skip = False
        for h_idx in chelated_h:
            d = conf.GetAtomPosition(h_idx).Distance(conf.GetAtomPosition(y_sub))
            if d <= 2.45:
                skip = True
                break
        if skip:
            continue
        # Only reset symmetrically flanked aryl rings (two equivalent ortho carbons)
        ortho_nbs = [
            nb.GetIdx()
            for nb in mol_h.GetAtomWithIdx(c_ipso).GetNeighbors()
            if nb.GetIsAromatic() and nb.GetIdx() != x_sub
        ]
        if len(ortho_nbs) == 2 and ranks[ortho_nbs[0]] == ranks[ortho_nbs[1]]:
            try:
                rdMolTransforms.SetDihedralDeg(conf, c_ortho, c_ipso, x_sub, y_sub, 90.0)
                n_reset += 1
            except Exception:
                continue
    return n_reset


def _mirror_enantiomer_smiles(Chem: Any, mol_no_h: Any) -> str:
    """Return canonical isomeric SMILES of the mirror-image enantiomer (preserving E/Z)."""
    inv = Chem.Mol(mol_no_h)
    for atom in inv.GetAtoms():
        tag = atom.GetChiralTag()
        if tag == Chem.ChiralType.CHI_TETRAHEDRAL_CW:
            atom.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CCW)
        elif tag == Chem.ChiralType.CHI_TETRAHEDRAL_CCW:
            atom.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CW)
    Chem.AssignStereochemistry(inv, cleanIt=True, force=True)
    return str(Chem.MolToSmiles(inv, isomericSmiles=True, canonical=True))


def _align_prochiral_centers_across_conformers(mol_h: Any, cids: list[int]) -> None:
    """Align pro-R/pro-S tetrahedral parity of CH2/NH2 and geminal CH3 pairs across conformers.

    RDKit ETKDG embeds each conformer independently and randomly swaps prochiral explicit-H
    and terminal-CH3 atom indices (~50% probability), smearing diastereotopic 1H/13C shifts,
    Karplus 3J couplings, and NOESY distances during Boltzmann averaging. Swapping identical
    terminal groups when the signed tetrahedral volume flips relative to the reference
    conformer is an exact molecular graph automorphism that preserves all energies and
    interatomic distances while keeping pro-R/pro-S atom labels consistent across conformers.
    """
    if len(cids) < 2:
        return
    from rdkit.Geometry import Point3D

    ref_conf = mol_h.GetConformer(cids[0])
    sites: list[tuple[int, int, int, list[int], list[int]]] = []
    for atom in mol_h.GetAtoms():
        if atom.GetAtomicNum() not in (6, 7) or atom.GetDegree() != 4:
            continue
        nbs = list(atom.GetNeighbors())
        hs = [nb.GetIdx() for nb in nbs if nb.GetAtomicNum() == 1]
        heavies = [nb.GetIdx() for nb in nbs if nb.GetAtomicNum() != 1]
        if (
            len(hs) == 2
            and len(heavies) == 2
            and mol_h.GetAtomWithIdx(hs[0]).GetIsotope() == mol_h.GetAtomWithIdx(hs[1]).GetIsotope()
        ):
            sites.append((atom.GetIdx(), heavies[0], heavies[1], [hs[0]], [hs[1]]))
        me_groups: list[tuple[tuple[int, int], list[int]]] = []
        other: list[int] = []
        for nb in nbs:
            if nb.GetAtomicNum() == 6:
                nb_hs = [x.GetIdx() for x in nb.GetNeighbors() if x.GetAtomicNum() == 1]
                nb_hv = [x.GetIdx() for x in nb.GetNeighbors() if x.GetAtomicNum() != 1]
                if len(nb_hs) == 3 and len(nb_hv) == 1:
                    h_isos = {mol_h.GetAtomWithIdx(h_i).GetIsotope() for h_i in nb_hs}
                    if len(h_isos) == 1:
                        me_groups.append(
                            ((nb.GetIsotope(), next(iter(h_isos))), [nb.GetIdx(), *nb_hs])
                        )
                        continue
            other.append(nb.GetIdx())
        if len(me_groups) == 2 and len(other) == 2 and me_groups[0][0] == me_groups[1][0]:
            sites.append((atom.GetIdx(), other[0], other[1], me_groups[0][1], me_groups[1][1]))

    if not sites:
        return

    def _signed_vol(conf: Any, c_idx: int, n1: int, n2: int, g_root: int) -> float:
        pc = conf.GetAtomPosition(c_idx)
        p1 = conf.GetAtomPosition(n1)
        p2 = conf.GetAtomPosition(n2)
        pg = conf.GetAtomPosition(g_root)
        v1x, v1y, v1z = p1.x - pc.x, p1.y - pc.y, p1.z - pc.z
        v2x, v2y, v2z = p2.x - pc.x, p2.y - pc.y, p2.z - pc.z
        vgx, vgy, vgz = pg.x - pc.x, pg.y - pc.y, pg.z - pc.z
        cx = v1y * v2z - v1z * v2y
        cy = v1z * v2x - v1x * v2z
        cz = v1x * v2y - v1y * v2x
        return float(cx * vgx + cy * vgy + cz * vgz)

    ref_signs = [_signed_vol(ref_conf, s[0], s[1], s[2], s[3][0]) for s in sites]
    for cid in cids[1:]:
        conf = mol_h.GetConformer(cid)
        for site, v0 in zip(sites, ref_signs):
            if abs(v0) < 1e-6:
                continue
            vc = _signed_vol(conf, site[0], site[1], site[2], site[3][0])
            if v0 * vc < 0.0:
                for idx_a, idx_b in zip(site[3], site[4]):
                    pa = conf.GetAtomPosition(idx_a)
                    pb = conf.GetAtomPosition(idx_b)
                    conf.SetAtomPosition(idx_a, Point3D(pb.x, pb.y, pb.z))
                    conf.SetAtomPosition(idx_b, Point3D(pa.x, pa.y, pa.z))


def _embed_and_minimize_raw(
    Chem: Any,
    AllChem: Any,
    mol: Any,
    *,
    n_conformers: int,
    seed: int,
) -> tuple[Any, list[tuple[int, float]], str]:
    """Run deterministic ETKDGv3 + MMFF94s/UFF conformer sampling and return lowest-energy top-k."""
    mol_h = Chem.AddHs(mol)
    mol_h.RemoveAllConformers()
    chelated_h = detect_intramolecular_chelate_hydrogens(mol_h)
    keep_k = max(1, int(n_conformers))
    pool_size = keep_k

    params = AllChem.ETKDGv3()
    params.randomSeed = seed
    params.numThreads = 1
    params.useSmallRingTorsions = True
    params.maxIterations = 60
    cids = list(AllChem.EmbedMultipleConfs(mol_h, numConfs=pool_size, params=params))
    embed_path = "ETKDGv3"
    if not cids:
        params.useRandomCoords = True
        params.maxIterations = 100
        cids = list(AllChem.EmbedMultipleConfs(mol_h, numConfs=pool_size, params=params))
        embed_path = "ETKDGv3_random_coords"
    if not cids:
        cid = AllChem.EmbedMolecule(
            mol_h, randomSeed=seed, useRandomCoords=True, ignoreSmoothingFailures=True
        )
        cids = [cid] if cid >= 0 else []
        embed_path = "distance_geometry_fallback"
    if not cids:
        raise RuntimeError("Failed to embed any 3D conformer for candidate structure")

    energies: list[tuple[int, float]] = []
    has_mmff = AllChem.MMFFHasAllMoleculeParams(mol_h)
    props = AllChem.MMFFGetMoleculeProperties(mol_h, mmffVariant="MMFF94s") if has_mmff else None
    embed_path += "+MMFF94s" if has_mmff else "+UFF"
    exceptions = nonconverged = nonfinite = 0
    for cid in cids:
        try:
            ff = (
                AllChem.MMFFGetMoleculeForceField(mol_h, props, confId=cid)
                if has_mmff
                else AllChem.UFFGetMoleculeForceField(mol_h, confId=cid)
            )
            if ff.Minimize(maxIts=300) != 0:
                nonconverged += 1
                continue
            energy = float(ff.CalcEnergy())
        except Exception:
            # RDKit can reject a particular geometry even with valid parameters.
            exceptions += 1
            continue
        if not math.isfinite(energy):
            nonfinite += 1
            continue
        _reset_aromatic_rotors_90deg(mol_h, cid, chelated_h)
        energies.append((cid, energy))

    if len(energies) < pool_size:
        embed_path += (
            f" [retained={len(energies)}/{pool_size}, embedded={len(cids)}, "
            f"exceptions={exceptions}, nonconverged={nonconverged}, nonfinite={nonfinite}]"
        )
        if not energies:
            raise RuntimeError(f"No converged conformer with finite energy from {embed_path}")
        for cid in set(cids).difference(cid for cid, _ in energies):
            mol_h.RemoveConformer(cid)

    # Retain the top keep_k lowest-energy conformers and align prochiral tetrahedral parity
    energies.sort(key=lambda pair: (pair[1], pair[0]))
    selected = energies[:keep_k]
    _align_prochiral_centers_across_conformers(mol_h, [cid for cid, _ in selected])

    # Boltzmann weighting at 298.15 K (RT = 0.59248 kcal/mol)
    min_e = min(e for _, e in selected)
    rt = 0.59248
    raw_w = [math.exp(-max(0.0, e - min_e) / rt) for _, e in selected]
    w_sum = sum(raw_w) or 1.0
    weighted = [(cid, w / w_sum) for (cid, _), w in zip(selected, raw_w)]
    return mol_h, weighted, embed_path


def generate_boltzmann_conformers(
    mol: Any,
    *,
    n_conformers: int = 3,
    seed: int = 42,
) -> tuple[Any, list[tuple[int, float]], str]:
    """Generate SMILES-order- and parity-invariant explicit-H ETKDGv3/MMFF94s conformers (V-06)."""
    Chem, AllChem, _ = _require_rdkit()
    from rdkit.Geometry import Point3D

    mol_no_h = Chem.RemoveHs(mol)
    try:
        canon = str(Chem.MolToSmiles(mol_no_h, isomericSmiles=True, canonical=True))
        mir = _mirror_enantiomer_smiles(Chem, mol_no_h)
        use_mir = mir < canon
        rep_smi = mir if use_mir else canon
        rep_mol = Chem.MolFromSmiles(rep_smi)
    except Exception:
        rep_mol = None
        use_mir = False

    if rep_mol is None or rep_mol.GetNumAtoms() != mol_no_h.GetNumAtoms():
        return _embed_and_minimize_raw(
            Chem, AllChem, mol_no_h, n_conformers=n_conformers, seed=seed
        )

    rep_mh, rep_weighted, embed_path = _embed_and_minimize_raw(
        Chem, AllChem, rep_mol, n_conformers=n_conformers, seed=seed
    )

    if use_mir:
        # Exact 3D mirror reflection (z -> -z) restores the caller's enantiomer with
        # identical interatomic distances, energies, and achiral NMR shifts.
        for cid, _ in rep_weighted:
            conf = rep_mh.GetConformer(cid)
            for idx in range(rep_mh.GetNumAtoms()):
                pt = conf.GetAtomPosition(idx)
                conf.SetAtomPosition(idx, Point3D(pt.x, pt.y, -pt.z))
        for atom in rep_mh.GetAtoms():
            tag = atom.GetChiralTag()
            if tag == Chem.ChiralType.CHI_TETRAHEDRAL_CW:
                atom.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CCW)
            elif tag == Chem.ChiralType.CHI_TETRAHEDRAL_CCW:
                atom.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CW)
        Chem.AssignStereochemistry(rep_mh, cleanIt=True, force=True)

    # Map canonical/reflected coordinates back onto the caller's exact mol_h atom ordering
    rep_no_h = Chem.RemoveHs(rep_mh)
    if rep_no_h.GetNumAtoms() != mol_no_h.GetNumAtoms():
        return _embed_and_minimize_raw(
            Chem, AllChem, mol_no_h, n_conformers=n_conformers, seed=seed
        )
    match = mol_no_h.GetSubstructMatch(rep_no_h, useChirality=True)
    if len(match) != mol_no_h.GetNumAtoms():
        match = mol_no_h.GetSubstructMatch(rep_no_h, useChirality=False)
    if len(match) != mol_no_h.GetNumAtoms():
        return _embed_and_minimize_raw(
            Chem, AllChem, mol_no_h, n_conformers=n_conformers, seed=seed
        )

    mol_h = Chem.AddHs(mol_no_h)
    mol_h.RemoveAllConformers()
    if rep_mh.GetNumAtoms() != mol_h.GetNumAtoms():
        return _embed_and_minimize_raw(
            Chem, AllChem, mol_no_h, n_conformers=n_conformers, seed=seed
        )

    # Preserve exact isotope/chirality mappings for all atoms already in match
    # (including isotopic hydrogens retained by Chem.RemoveHs), then pair only
    # newly added hydrogens to guarantee a strict isotope-preserving bijection.
    rep_to_tgt: dict[int, int] = {rep_i: tgt_i for rep_i, tgt_i in enumerate(match)}
    used_tgt: set[int] = set(rep_to_tgt.values())
    if len(used_tgt) != len(match):
        return _embed_and_minimize_raw(
            Chem, AllChem, mol_no_h, n_conformers=n_conformers, seed=seed
        )
    for rep_i, tgt_i in enumerate(match):
        rep_hs = [
            nb.GetIdx()
            for nb in rep_mh.GetAtomWithIdx(rep_i).GetNeighbors()
            if nb.GetAtomicNum() == 1 and nb.GetIdx() not in rep_to_tgt
        ]
        tgt_hs = [
            nb.GetIdx()
            for nb in mol_h.GetAtomWithIdx(tgt_i).GetNeighbors()
            if nb.GetAtomicNum() == 1 and nb.GetIdx() not in used_tgt
        ]
        if len(rep_hs) != len(tgt_hs):
            return _embed_and_minimize_raw(
                Chem, AllChem, mol_no_h, n_conformers=n_conformers, seed=seed
            )
        for rh, th in zip(rep_hs, tgt_hs):
            rep_to_tgt[rh] = th
            used_tgt.add(th)

    if (
        len(rep_to_tgt) != mol_h.GetNumAtoms()
        or len(used_tgt) != mol_h.GetNumAtoms()
        or any(
            rep_mh.GetAtomWithIdx(ri).GetAtomicNum() != mol_h.GetAtomWithIdx(ti).GetAtomicNum()
            or rep_mh.GetAtomWithIdx(ri).GetIsotope() != mol_h.GetAtomWithIdx(ti).GetIsotope()
            for ri, ti in rep_to_tgt.items()
        )
    ):
        return _embed_and_minimize_raw(
            Chem, AllChem, mol_no_h, n_conformers=n_conformers, seed=seed
        )

    new_weighted: list[tuple[int, float]] = []
    for new_cid, (old_cid, w) in enumerate(rep_weighted):
        old_conf = rep_mh.GetConformer(old_cid)
        new_conf = Chem.Conformer(mol_h.GetNumAtoms())
        new_conf.SetId(new_cid)
        for rep_i, tgt_i in rep_to_tgt.items():
            pt = old_conf.GetAtomPosition(rep_i)
            new_conf.SetAtomPosition(tgt_i, Point3D(pt.x, pt.y, pt.z))
        mol_h.AddConformer(new_conf, assignId=False)
        new_weighted.append((new_cid, w))

    return mol_h, new_weighted, embed_path


def _johnson_bovey_ring_current(mol_h: Any, conf: Any, atom_idx: int) -> float:
    """Approximate 3D aromatic ring-current shielding delta_ppm for atom_idx."""
    ring_info = mol_h.GetRingInfo()
    pos = conf.GetAtomPosition(atom_idx)
    delta = 0.0
    for ring in ring_info.AtomRings():
        if len(ring) not in {5, 6}:
            continue
        atoms = [mol_h.GetAtomWithIdx(i) for i in ring]
        if not all(a.GetIsAromatic() for a in atoms):
            continue
        if atom_idx in ring:
            continue
        # Ring centroid and approximate normal from first three atoms
        pts = [conf.GetAtomPosition(i) for i in ring]
        cx = sum(p.x for p in pts) / len(pts)
        cy = sum(p.y for p in pts) / len(pts)
        cz = sum(p.z for p in pts) / len(pts)
        vx, vy, vz = pos.x - cx, pos.y - cy, pos.z - cz
        r2 = vx * vx + vy * vy + vz * vz
        if r2 < 1.2 or r2 > 36.0:
            continue
        u1x, u1y, u1z = pts[1].x - pts[0].x, pts[1].y - pts[0].y, pts[1].z - pts[0].z
        u2x, u2y, u2z = pts[2].x - pts[0].x, pts[2].y - pts[0].y, pts[2].z - pts[0].z
        nx = u1y * u2z - u1z * u2y
        ny = u1z * u2x - u1x * u2z
        nz = u1x * u2y - u1y * u2x
        n_norm = math.sqrt(nx * nx + ny * ny + nz * nz)
        if n_norm < 1e-6:
            continue
        r = math.sqrt(r2)
        cos_theta = (vx * nx + vy * ny + vz * nz) / (r * n_norm)
        # Dipole field factor (1 - 3 cos^2 theta) / r^3: negative above ring (shielding),
        # positive in ring plane (deshielding).
        delta += 4.2 * (1.0 - 3.0 * cos_theta * cos_theta) / (r2 * r)
    return max(-1.2, min(1.2, delta))


def _mcconnell_carbonyl_anisotropy(mol_h: Any, conf: Any, atom_idx: int) -> float:
    """Approximate 3D McConnell carbonyl magnetic anisotropy perturbation (ppm)."""
    Chem, _, _ = _require_rdkit()
    pos = conf.GetAtomPosition(atom_idx)
    delta = 0.0
    for bond in mol_h.GetBonds():
        if bond.GetBondType() != Chem.BondType.DOUBLE:
            continue
        a1, a2 = bond.GetBeginAtom(), bond.GetEndAtom()
        if {a1.GetAtomicNum(), a2.GetAtomicNum()} != {6, 8}:
            continue
        c_idx = a1.GetIdx() if a1.GetAtomicNum() == 6 else a2.GetIdx()
        o_idx = a2.GetIdx() if a1.GetAtomicNum() == 6 else a1.GetIdx()
        if atom_idx in {c_idx, o_idx}:
            continue
        pc = conf.GetAtomPosition(c_idx)
        po = conf.GetAtomPosition(o_idx)
        mx, my, mz = 0.5 * (pc.x + po.x), 0.5 * (pc.y + po.y), 0.5 * (pc.z + po.z)
        ax, ay, az = po.x - pc.x, po.y - pc.y, po.z - pc.z
        a_norm = math.sqrt(ax * ax + ay * ay + az * az)
        vx, vy, vz = pos.x - mx, pos.y - my, pos.z - mz
        r2 = vx * vx + vy * vy + vz * vz
        if a_norm < 1e-6 or r2 < 2.0 or r2 > 25.0:
            continue
        r = math.sqrt(r2)
        cos_t = (vx * ax + vy * ay + vz * az) / (r * a_norm)
        delta += 2.2 * (3.0 * cos_t * cos_t - 1.0) / (r2 * r)
    return max(-0.8, min(0.8, delta))


def _predict_c13_atom_physics(
    mol_h: Any,
    atom_idx: int,
    gasteiger_q: float,
    solvent: SolventSpec | None,
) -> float:
    """Rule- and physics-grounded 13C chemical shift estimator (zero neural weights)."""
    Chem, _, _ = _require_rdkit()
    atom = mol_h.GetAtomWithIdx(atom_idx)
    hyb = atom.GetHybridization()
    nbs = list(atom.GetNeighbors())
    heavy_nbs = [nb for nb in nbs if nb.GetAtomicNum() != 1]
    n_h = sum(1 for nb in nbs if nb.GetAtomicNum() == 1)

    # Check carbonyl / imine / nitrile / heteroaromatic / aromatic / alkene / alkyne / sp3
    dbl_o = [
        b.GetOtherAtom(atom)
        for b in atom.GetBonds()
        if b.GetBondType() == Chem.BondType.DOUBLE and b.GetOtherAtom(atom).GetAtomicNum() == 8
    ]
    dbl_n = [
        b.GetOtherAtom(atom)
        for b in atom.GetBonds()
        if b.GetBondType() == Chem.BondType.DOUBLE and b.GetOtherAtom(atom).GetAtomicNum() == 7
    ]
    trp_n = [
        b.GetOtherAtom(atom)
        for b in atom.GetBonds()
        if b.GetBondType() == Chem.BondType.TRIPLE and b.GetOtherAtom(atom).GetAtomicNum() == 7
    ]

    if trp_n:
        shift = 117.5
    elif dbl_o:
        # Aldehyde / ketone / ester / acid / amide / carbonate / urea
        o_single = sum(
            1
            for b in atom.GetBonds()
            if b.GetBondType() == Chem.BondType.SINGLE and b.GetOtherAtom(atom).GetAtomicNum() == 8
        )
        n_single = sum(
            1
            for b in atom.GetBonds()
            if b.GetBondType() == Chem.BondType.SINGLE and b.GetOtherAtom(atom).GetAtomicNum() == 7
        )
        if o_single >= 2:
            shift = 155.0
        elif n_single >= 2:
            shift = 158.0
        elif o_single == 1 and n_single == 1:
            shift = 156.5
        elif o_single == 1:
            # Formate / formic acid / ester / lactone / carboxylic acid
            has_oh = any(
                nb.GetAtomicNum() == 8 and any(x.GetAtomicNum() == 1 for x in nb.GetNeighbors())
                for nb in heavy_nbs
            )
            if n_h == 1:
                shift = 166.0 if has_oh else 161.0
            else:
                shift = 176.0 if has_oh else 169.5
            if any(
                nb.GetIsAromatic() or nb.GetHybridization() == Chem.HybridizationType.SP2
                for nb in heavy_nbs
                if nb.GetAtomicNum() == 6
            ):
                shift -= 4.5
        elif n_single == 1:
            # Formamide (~162.5 ppm) vs generic amide (~169.5 ppm)
            shift = 162.5 if n_h == 1 else 169.5
            if any(nb.GetIsAromatic() for nb in heavy_nbs if nb.GetAtomicNum() == 6):
                shift -= 3.5
        elif n_h >= 1:
            # True aldehyde (C-CHO or H2C=O)
            shift = 194.0 if any(nb.GetIsAromatic() for nb in heavy_nbs) else 201.0
        else:
            # Ketone
            conj = sum(
                1
                for nb in heavy_nbs
                if nb.GetAtomicNum() == 6
                and (nb.GetIsAromatic() or nb.GetHybridization() == Chem.HybridizationType.SP2)
            )
            shift = 207.0 - 9.0 * conj
            if atom.IsInRingSize(5):
                shift += 8.0
        if solvent is not None:
            shift += solvent.delta_c_carbonyl_ppm
    elif dbl_n and not atom.GetIsAromatic():
        # Oxime / hydrazone / imine / amidine
        n_atom = dbl_n[0]
        has_n_o = any(x.GetAtomicNum() == 8 for x in n_atom.GetNeighbors())
        has_n_n = any(x.GetAtomicNum() == 7 for x in n_atom.GetNeighbors())
        if has_n_o:
            shift = 158.5 if n_h == 0 else 149.0
        elif has_n_n:
            shift = 148.0 if n_h >= 1 else 155.0
        else:
            shift = 163.0 if n_h == 0 else 158.0
    elif atom.GetIsAromatic():
        # Aromatic / heteroaromatic ring carbon
        shift = 128.5
        ring_n_adj = sum(1 for nb in heavy_nbs if nb.GetIsAromatic() and nb.GetAtomicNum() == 7)
        ring_o_adj = sum(1 for nb in heavy_nbs if nb.GetIsAromatic() and nb.GetAtomicNum() == 8)
        ring_s_adj = sum(1 for nb in heavy_nbs if nb.GetIsAromatic() and nb.GetAtomicNum() == 16)
        # Distinguish pyridine/pyrazine-type N (=n:) vs pyrrole-type N (nH / bridgehead n)
        pyridine_n_adj = sum(
            1
            for nb in heavy_nbs
            if nb.GetIsAromatic()
            and nb.GetAtomicNum() == 7
            and nb.GetTotalDegree() == 2
            and nb.GetTotalNumHs() == 0
        )
        pyrrole_n_adj = ring_n_adj - pyridine_n_adj
        shift += 15.0 * pyridine_n_adj - 2.0 * pyrrole_n_adj
        shift += 13.0 * ring_o_adj + 2.0 * ring_s_adj
        if pyridine_n_adj >= 1 and pyrrole_n_adj >= 1:
            # N-CH=N bridgehead pyrimidine-like carbon sits distinctly upfield of C-CH=N
            shift -= 5.5
        if atom.IsInRingSize(5) and not atom.IsInRingSize(6):
            shift -= 14.5
        # Exocyclic substituents on ipso carbon
        for nb in heavy_nbs:
            if nb.GetIsAromatic():
                continue
            z = nb.GetAtomicNum()
            if z == 8:
                shift += 29.0
            elif z == 7:
                shift += 18.0
            elif z == 9:
                shift += 34.0
            elif z == 17:
                shift += 6.0
            elif z == 35:
                shift -= 5.5
            elif z == 53:
                shift -= 32.0
            elif z == 6:
                if any(
                    b.GetBondType() == Chem.BondType.DOUBLE
                    and b.GetOtherAtom(nb).GetAtomicNum() == 8
                    for b in nb.GetBonds()
                ):
                    shift += 3.5
                else:
                    shift += 8.5
            elif z == 16:
                shift += 10.0
        # Ortho/para effects from aromatic ring neighbors
        for nb in heavy_nbs:
            if not nb.GetIsAromatic():
                continue
            for nb2 in nb.GetNeighbors():
                if nb2.GetIdx() == atom_idx or nb2.GetIsAromatic():
                    continue
                if nb2.GetAtomicNum() == 8:
                    shift -= 13.5
                elif nb2.GetAtomicNum() == 7:
                    shift -= 12.5
                elif nb2.GetAtomicNum() == 9:
                    shift -= 12.0
    elif hyb == Chem.HybridizationType.SP2:
        # Non-aromatic alkene
        shift = 123.0 + (11.0 * (2 - n_h))
        for nb in heavy_nbs:
            z = nb.GetAtomicNum()
            if z == 8:
                shift += 26.0
            elif z == 7:
                shift += 16.0
            elif z == 6:
                if any(
                    b.GetBondType() == Chem.BondType.DOUBLE
                    and b.GetOtherAtom(nb).GetAtomicNum() == 8
                    for b in nb.GetBonds()
                ):
                    shift += 5.0
                elif nb.GetIsAromatic():
                    shift += 8.0
    elif hyb == Chem.HybridizationType.SP:
        shift = 76.0 + (8.0 if n_h == 0 else -5.0)
    else:
        # sp3 aliphatic carbon: textbook Grant-Paul (1964) methane-origin alpha/beta/gamma increments
        shift = -2.3
        for nb in heavy_nbs:
            z = nb.GetAtomicNum()
            if z == 8:
                is_acyl_o = any(
                    any(
                        b.GetBondType() == Chem.BondType.DOUBLE
                        and b.GetOtherAtom(x).GetAtomicNum() == 8
                        for b in x.GetBonds()
                    )
                    for x in nb.GetNeighbors()
                    if x.GetIdx() != atom_idx and x.GetAtomicNum() == 6
                )
                shift += 52.0 if is_acyl_o else 48.0
            elif z == 7:
                shift += 31.0
            elif z == 9:
                shift += 68.0
            elif z == 17:
                shift += 32.0
            elif z == 35:
                shift += 20.0
            elif z == 16:
                shift += 22.0
            elif z == 6:
                if nb.GetIsAromatic():
                    shift += 18.5
                elif any(
                    b.GetBondType() == Chem.BondType.DOUBLE
                    and b.GetOtherAtom(nb).GetAtomicNum() in {7, 8}
                    for b in nb.GetBonds()
                ):
                    shift += 20.0
                elif nb.GetHybridization() == Chem.HybridizationType.SP2:
                    shift += 14.0
                else:
                    shift += 9.1
            # Beta-substituent increments (heavy atoms 2 bonds away, excluding carbonyl O)
            for nb2 in nb.GetNeighbors():
                if nb2.GetIdx() == atom_idx or nb2.GetAtomicNum() == 1:
                    continue
                if nb.GetAtomicNum() == 6 and any(
                    b.GetBondType() == Chem.BondType.DOUBLE
                    and b.GetOtherAtomIdx(nb.GetIdx()) == nb2.GetIdx()
                    for b in nb.GetBonds()
                ):
                    continue
                z2 = nb2.GetAtomicNum()
                if z2 == 6:
                    shift += 6.5 if nb2.GetIsAromatic() else 7.5
                elif z2 in {7, 8, 9, 16, 17}:
                    shift += 7.5
                # Gamma-gauche shielding (heavy atoms 3 bonds away)
                for nb3 in nb2.GetNeighbors():
                    if nb3.GetIdx() in {atom_idx, nb.GetIdx()} or nb3.GetAtomicNum() == 1:
                        continue
                    shift -= 1.5
        if atom.IsInRingSize(3):
            shift -= 18.0
        elif atom.IsInRingSize(4):
            shift -= 6.0

    # Small Gasteiger electronic adjustment
    if math.isfinite(gasteiger_q):
        shift += 8.0 * max(-0.4, min(0.4, gasteiger_q))
    return float(max(-10.0, min(230.0, shift)))


def _predict_h1_atom_physics(
    mol_h: Any,
    conf: Any,
    h_idx: int,
    chelated_h: set[int],
    gasteiger_q: float,
    solvent: SolventSpec | None,
) -> float:
    """Rule- and 3D-physics-grounded 1H chemical shift estimator (zero neural weights)."""
    Chem, _, _ = _require_rdkit()
    h_atom = mol_h.GetAtomWithIdx(h_idx)
    parent = h_atom.GetNeighbors()[0]
    pz = parent.GetAtomicNum()

    # Labile OH / NH / SH
    if pz in {7, 8, 16}:
        if h_idx in chelated_h:
            shift = 11.2
        elif pz == 8:
            # Carboxylic acid vs phenol vs alcohol
            p_nbs = [nb for nb in parent.GetNeighbors() if nb.GetAtomicNum() != 1]
            if p_nbs and p_nbs[0].GetAtomicNum() == 6:
                c = p_nbs[0]
                is_acid = any(
                    b.GetBondType() == Chem.BondType.DOUBLE
                    and b.GetOtherAtom(c).GetAtomicNum() == 8
                    for b in c.GetBonds()
                )
                if is_acid:
                    shift = 11.4
                elif c.GetIsAromatic():
                    shift = 5.4
                else:
                    shift = 2.2
            else:
                shift = 3.5
        elif pz == 7:
            p_nbs = [nb for nb in parent.GetNeighbors() if nb.GetAtomicNum() != 1]
            is_amide = any(
                nb.GetAtomicNum() == 6
                and any(
                    b.GetBondType() == Chem.BondType.DOUBLE
                    and b.GetOtherAtom(nb).GetAtomicNum() == 8
                    for b in nb.GetBonds()
                )
                for nb in p_nbs
            )
            if is_amide:
                shift = 7.6
            elif parent.GetIsAromatic():
                shift = 8.4
            elif any(nb.GetIsAromatic() for nb in p_nbs):
                shift = 4.2
            else:
                shift = 1.8
        else:
            shift = 1.6
        if solvent is not None and not solvent.protic_exchange and h_idx not in chelated_h:
            shift += solvent.delta_h_labile_ppm
        return float(max(-1.0, min(16.0, shift)))

    # Carbon-bound proton (C-H)
    hyb = parent.GetHybridization()
    heavy_nbs = [nb for nb in parent.GetNeighbors() if nb.GetAtomicNum() != 1]
    n_h = sum(1 for nb in parent.GetNeighbors() if nb.GetAtomicNum() == 1)

    has_c_dbl_o = any(
        b.GetBondType() == Chem.BondType.DOUBLE and b.GetOtherAtom(parent).GetAtomicNum() == 8
        for b in parent.GetBonds()
    )
    has_c_dbl_n = any(
        b.GetBondType() == Chem.BondType.DOUBLE and b.GetOtherAtom(parent).GetAtomicNum() == 7
        for b in parent.GetBonds()
    )

    if has_c_dbl_o:
        # Aldehyde or formate
        shift = 9.75 if any(nb.GetAtomicNum() == 6 for nb in heavy_nbs) else 8.1
    elif has_c_dbl_n and not parent.GetIsAromatic():
        shift = 8.15
    elif parent.GetIsAromatic():
        shift = 7.26
        for nb in heavy_nbs:
            if nb.GetIsAromatic():
                if nb.GetAtomicNum() == 7:
                    # Pyridine/pyrazine alpha-CH is strongly deshielded (~8.5 ppm)
                    shift += 1.20 if nb.GetTotalDegree() == 2 else 0.35
                elif nb.GetAtomicNum() == 8:
                    shift += 0.20
                for nb2 in nb.GetNeighbors():
                    if nb2.GetIdx() == parent.GetIdx() or nb2.GetIsAromatic():
                        continue
                    if nb2.GetAtomicNum() == 8:
                        shift -= 0.42
                    elif nb2.GetAtomicNum() == 7:
                        shift -= 0.55
                    elif nb2.GetAtomicNum() == 6 and any(
                        b.GetBondType() == Chem.BondType.DOUBLE
                        and b.GetOtherAtom(nb2).GetAtomicNum() == 8
                        for b in nb2.GetBonds()
                    ):
                        shift += 0.55
        if parent.IsInRingSize(5) and not parent.IsInRingSize(6):
            shift -= 0.65
    elif hyb == Chem.HybridizationType.SP2:
        shift = 5.45
        for nb in heavy_nbs:
            z = nb.GetAtomicNum()
            if z == 8:
                shift += 1.35
            elif z == 7:
                shift += 0.95
            elif z == 6:
                if nb.GetIsAromatic():
                    shift += 0.95
                elif any(
                    b.GetBondType() == Chem.BondType.DOUBLE
                    and b.GetOtherAtom(nb).GetAtomicNum() in {7, 8}
                    for b in nb.GetBonds()
                ):
                    shift += 0.85
    elif hyb == Chem.HybridizationType.SP:
        shift = 2.45
    else:
        # sp3 C-H (Shoolery-style increments)
        base_by_h = {3: 0.90, 2: 1.25, 1: 1.50}
        shift = base_by_h.get(n_h, 1.30)
        for nb in heavy_nbs:
            z = nb.GetAtomicNum()
            if z == 8:
                is_ester_o = any(
                    any(
                        b.GetBondType() == Chem.BondType.DOUBLE
                        and b.GetOtherAtom(x).GetAtomicNum() == 8
                        for b in x.GetBonds()
                    )
                    for x in nb.GetNeighbors()
                    if x.GetIdx() != parent.GetIdx() and x.GetAtomicNum() == 6
                )
                shift += 2.85 if is_ester_o else 2.35
            elif z == 7:
                shift += 1.85
            elif z == 9:
                shift += 3.20
            elif z == 17:
                shift += 2.35
            elif z == 35:
                shift += 2.15
            elif z == 16:
                shift += 1.50
            elif z == 6:
                if nb.GetIsAromatic():
                    shift += 1.25
                elif any(
                    b.GetBondType() == Chem.BondType.DOUBLE
                    and b.GetOtherAtom(nb).GetAtomicNum() in {7, 8}
                    for b in nb.GetBonds()
                ):
                    shift += 1.05
                elif nb.GetHybridization() == Chem.HybridizationType.SP2:
                    shift += 0.80
        if parent.IsInRingSize(3):
            shift -= 0.75

    # 3D magnetic anisotropy + ring current + Gasteiger charge
    shift += _johnson_bovey_ring_current(mol_h, conf, h_idx)
    shift += _mcconnell_carbonyl_anisotropy(mol_h, conf, h_idx)
    if math.isfinite(gasteiger_q):
        shift += 2.5 * max(-0.3, min(0.3, gasteiger_q))
    if solvent is not None and solvent.a_ring != 0.0:
        shift += 0.15 * solvent.a_ring
    return float(max(-0.5, min(14.5, shift)))


def _estimate_h1_multiplicity(
    mol_h: Any,
    h_atom_indices: list[int],
    solvent: SolventSpec | None,
    exchanged_set: set[int],
    weighted_confs: list[tuple[int, float]] | None = None,
) -> tuple[str, list[float]]:
    """Estimate first-order 1H multiplet code and physically grounded J_HH couplings (Hz)."""
    Chem, _, (_, _, rdMolTransforms) = _require_rdkit()
    rep_idx = h_atom_indices[0]
    h_atom = mol_h.GetAtomWithIdx(rep_idx)
    parent = h_atom.GetNeighbors()[0]
    if parent.GetAtomicNum() in {7, 8, 16}:
        if solvent is not None and solvent.activates_hcoh_coupling and parent.GetAtomicNum() == 8:
            c_nbs = [nb for nb in parent.GetNeighbors() if nb.GetAtomicNum() == 6]
            if c_nbs:
                n_ch = sum(1 for x in c_nbs[0].GetNeighbors() if x.GetAtomicNum() == 1)
                if n_ch == 1:
                    return "d", [5.2]
                if n_ch == 2:
                    return "t", [5.5]
                if n_ch == 3:
                    return "q", [5.2]
        return "br s", []

    raw_confs = weighted_confs if weighted_confs else [(0, 1.0)]
    pos_confs = [(mol_h.GetConformer(int(cid)), float(w)) for cid, w in raw_confs if float(w) > 0.0]
    if not pos_confs:
        pos_confs = [(mol_h.GetConformer(0), 1.0)]
    w_tot = sum(w for _, w in pos_confs)
    norm_confs = [(c, w / w_tot) for c, w in pos_confs]

    # All protons in this equivalence group attached to the same representative parent carbon
    same_parent_hs = [
        h_i
        for h_i in h_atom_indices
        if mol_h.GetAtomWithIdx(h_i).GetNeighbors()[0].GetIdx() == parent.GetIdx()
    ] or [rep_idx]
    ring_info = mol_h.GetRingInfo()
    atom_rings = ring_info.AtomRings()

    couplings: list[float] = []

    # 1. Geminal 2J coupling for diastereotopic CH2 / terminal =CH2 protons
    other_gem_hs = [
        nb.GetIdx()
        for nb in parent.GetNeighbors()
        if nb.GetAtomicNum() == 1 and nb.GetIdx() not in h_atom_indices
    ]
    if other_gem_hs:
        is_alkene_ch2 = parent.GetHybridization() == Chem.HybridizationType.SP2
        couplings.extend([1.8 if is_alkene_ch2 else 12.5] * len(other_gem_hs))

    # 2. Vicinal 3J couplings on adjacent carbons (and OH in DMSO-d6)
    for nb in parent.GetNeighbors():
        if nb.GetAtomicNum() == 1:
            continue
        if nb.GetAtomicNum() == 6:
            nb_hs = [
                x.GetIdx()
                for x in nb.GetNeighbors()
                if x.GetAtomicNum() == 1 and x.GetIdx() not in h_atom_indices
            ]
            if not nb_hs:
                continue
            bond = mol_h.GetBondBetweenAtoms(parent.GetIdx(), nb.GetIdx())
            if parent.GetIsAromatic() and nb.GetIsAromatic():
                # Ring-size and heteroatom-aware aromatic 3J
                shared_5 = [
                    r
                    for r in atom_rings
                    if len(r) == 5 and parent.GetIdx() in r and nb.GetIdx() in r
                ]
                shared_6 = [
                    r
                    for r in atom_rings
                    if len(r) == 6 and parent.GetIdx() in r and nb.GetIdx() in r
                ]
                if shared_5 and not shared_6:
                    ring_zs = {mol_h.GetAtomWithIdx(i).GetAtomicNum() for i in shared_5[0]}
                    if 8 in ring_zs:
                        j_est = 3.5  # furan 3J(H3,H4)
                    elif 16 in ring_zs:
                        j_est = 5.0  # thiophene 3J
                    elif 7 in ring_zs:
                        j_est = 2.8  # pyrrole 3J
                    else:
                        j_est = 3.8
                else:
                    # Pyridine alpha-beta 3J (~4.9 Hz) vs benzenoid 3J (~7.8 Hz)
                    adj_ring_n = any(
                        x.GetIsAromatic() and x.GetAtomicNum() == 7 and x.GetTotalDegree() == 2
                        for x in list(parent.GetNeighbors()) + list(nb.GetNeighbors())
                    )
                    j_est = 5.0 if adj_ring_n else 7.8
                couplings.extend([round(j_est, 1)] * len(nb_hs))
            elif bond is not None and bond.GetBondType() == Chem.BondType.DOUBLE:
                ang = abs(
                    rdMolTransforms.GetDihedralDeg(
                        norm_confs[0][0], rep_idx, parent.GetIdx(), nb.GetIdx(), nb_hs[0]
                    )
                )
                j_est = 15.5 if ang > 120.0 else 10.5
                couplings.extend([round(j_est, 1)] * len(nb_hs))
            else:
                # Single C-C bond: rotationally average freely rotating acyclic rotors
                # (CH3, acyclic CH2/CH) across all equivalent parent Hs and conformers;
                # keep individual diastereotopic couplings distinct on rigid ring bonds.
                is_freely_rotating = (bond is None or not bond.IsInRing()) or len(
                    same_parent_hs
                ) >= 3
                if is_freely_rotating:
                    j_accum = 0.0
                    n_pairs = len(same_parent_hs) * len(nb_hs)
                    for conf, w in norm_confs:
                        pair_sum = 0.0
                        for hi in same_parent_hs:
                            for nh in nb_hs:
                                phi = math.radians(
                                    rdMolTransforms.GetDihedralDeg(
                                        conf, hi, parent.GetIdx(), nb.GetIdx(), nh
                                    )
                                )
                                j_val = 7.76 * (math.cos(phi) ** 2) - 1.10 * math.cos(phi) + 1.40
                                pair_sum += max(0.5, j_val)
                        j_accum += w * (pair_sum / max(1, n_pairs))
                    # For methyl/ethyl free rotation, blend toward classical rotational average ~6.8 Hz
                    if len(same_parent_hs) == 3 and (bond is None or not bond.IsInRing()):
                        j_accum = 0.5 * j_accum + 0.5 * 6.8
                    couplings.extend([round(j_accum, 1)] * len(nb_hs))
                else:
                    for nh in nb_hs:
                        j_nh = 0.0
                        for conf, w in norm_confs:
                            phi = math.radians(
                                rdMolTransforms.GetDihedralDeg(
                                    conf, rep_idx, parent.GetIdx(), nb.GetIdx(), nh
                                )
                            )
                            j_val = 7.76 * (math.cos(phi) ** 2) - 1.10 * math.cos(phi) + 1.40
                            j_nh += w * max(0.5, j_val)
                        couplings.append(round(j_nh, 1))
        elif nb.GetAtomicNum() == 8 and solvent is not None and solvent.activates_hcoh_coupling:
            oh_hs = [
                x.GetIdx()
                for x in nb.GetNeighbors()
                if x.GetAtomicNum() == 1 and x.GetIdx() not in exchanged_set
            ]
            couplings.extend([5.2] * len(oh_hs))

    couplings.sort(reverse=True)
    n_coup = len(couplings)
    if n_coup == 0:
        return "s", []
    if n_coup == 1:
        return "d", [couplings[0]]
    if n_coup == 2:
        if abs(couplings[0] - couplings[1]) <= 1.5:
            return "t", [round(sum(couplings) / 2.0, 1)]
        return "dd", couplings
    if n_coup == 3:
        if couplings[0] - couplings[2] <= 1.5:
            return "q", [round(sum(couplings) / 3.0, 1)]
        if abs(couplings[0] - couplings[1]) <= 1.5:
            return "td", [round(0.5 * (couplings[0] + couplings[1]), 1), couplings[2]]
        if abs(couplings[1] - couplings[2]) <= 1.5:
            return "dt", [couplings[0], round(0.5 * (couplings[1] + couplings[2]), 1)]
        return "ddd", couplings
    if n_coup == 4 and couplings[0] - couplings[-1] <= 1.6:
        return "quint", [round(sum(couplings) / 4.0, 1)]
    return "m", couplings[:3]


def _synthesize_2d_correlations(
    mol_h: Any,
    topicity: dict[str, Any],
    h_shift_by_atom: dict[int, float],
    c_shift_by_atom: dict[int, float],
    h_group_by_atom: dict[int, str],
    c_group_by_atom: dict[int, str],
    solvent: SolventSpec | None,
    *,
    include_4j_w: bool = False,
    noesy_cutoff_angstrom: float = 4.0,
    weighted_confs: list[tuple[int, float]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Coordinate-locked 1D-to-2D synthesis (gCOSY, edited HSQC, gHMBC, NOESY) with 0.0 ppm drift (V-08)."""
    Chem, _, _ = _require_rdkit()
    exchanged_h = {
        idx
        for grp in topicity["h_groups"]
        if grp["exchanged_in_solvent"]
        for idx in grp["atom_indices"]
    }
    chelated_h = {
        idx for grp in topicity["h_groups"] if grp["is_chelated"] for idx in grp["atom_indices"]
    }
    dist_mat = Chem.GetDistanceMatrix(mol_h)
    raw_confs = weighted_confs if weighted_confs else [(0, 1.0)]
    pos_confs = [
        (mol_h.GetConformer(int(cid)), float(w))
        for cid, w in raw_confs
        if math.isfinite(float(w)) and float(w) > 0.0
    ]
    if not pos_confs:
        pos_confs = [(mol_h.GetConformer(0), 1.0)]
    total_w = sum(w for _, w in pos_confs)
    norm_confs = [(c, w / total_w) for c, w in pos_confs]

    # 1. Edited HSQC (exact 1-bond C-H, zero quaternary carbons)
    hsqc_seen: set[tuple[str, str]] = set()
    hsqc: list[dict[str, Any]] = []
    c_dept = {idx: grp["dept_type"] for grp in topicity["c_groups"] for idx in grp["atom_indices"]}
    for h_idx, h_ppm in h_shift_by_atom.items():
        if h_idx in exchanged_h:
            continue
        parent = mol_h.GetAtomWithIdx(h_idx).GetNeighbors()[0]
        if parent.GetAtomicNum() != 6:
            continue
        c_idx = parent.GetIdx()
        key = (h_group_by_atom[h_idx], c_group_by_atom[c_idx])
        if key in hsqc_seen:
            continue
        hsqc_seen.add(key)
        dept = c_dept[c_idx]
        hsqc.append(
            {
                "h_group": key[0],
                "c_group": key[1],
                "f2_1h_ppm": h_ppm,
                "f1_13c_ppm": c_shift_by_atom[c_idx],
                "dept_type": dept,
                "phase": -1 if dept == "CH2" else 1,
            }
        )

    # 2. gCOSY (3-bond H-C-C-H, geminal diastereotopic 2-bond H-C-H, and DMSO-d6 H-C-O-H)
    cosy_seen: set[tuple[str, str]] = set()
    cosy: list[dict[str, Any]] = []
    active_h = [idx for idx in sorted(h_shift_by_atom) if idx not in exchanged_h]
    for i, h1 in enumerate(active_h):
        g1 = h_group_by_atom[h1]
        p1 = mol_h.GetAtomWithIdx(h1).GetNeighbors()[0]
        for h2 in active_h[i + 1 :]:
            g2 = h_group_by_atom[h2]
            if g1 == g2:
                continue
            d_bonds = int(round(dist_mat[h1, h2]))
            if d_bonds not in {2, 3}:
                continue
            p2 = mol_h.GetAtomWithIdx(h2).GetNeighbors()[0]
            # Suppress non-DMSO labile O-H/N-H COSY couplings
            if p1.GetAtomicNum() in {7, 8, 16} or p2.GetAtomicNum() in {7, 8, 16}:
                if not (solvent is not None and solvent.activates_hcoh_coupling):
                    continue
                if h1 in chelated_h or h2 in chelated_h:
                    continue
            pair = (min(g1, g2), max(g1, g2))
            if pair in cosy_seen:
                continue
            cosy_seen.add(pair)
            s1, s2 = h_shift_by_atom[h1], h_shift_by_atom[h2]
            if (s1, g1) >= (s2, g2):
                f2_g, f1_g, f2_ppm, f1_ppm = g1, g2, s1, s2
            else:
                f2_g, f1_g, f2_ppm, f1_ppm = g2, g1, s2, s1
            cosy.append(
                {
                    "h1_group": f2_g,
                    "h2_group": f1_g,
                    "f2_1h_ppm": f2_ppm,
                    "f1_1h_ppm": f1_ppm,
                    "n_bonds": d_bonds,
                }
            )

    # 3. gHMBC (2-bond and 3-bond C-H; zero 1-bond leakage; include_4j_w=False default)
    hmbc_seen: set[tuple[str, str]] = set()
    hmbc: list[dict[str, Any]] = []
    allowed_hmbc_bonds = {2, 3, 4} if include_4j_w else {2, 3}
    for h_idx in active_h:
        p_h = mol_h.GetAtomWithIdx(h_idx).GetNeighbors()[0]
        if p_h.GetAtomicNum() in {7, 8, 16} and not (
            solvent is not None and solvent.activates_hcoh_coupling
        ):
            continue
        hg = h_group_by_atom[h_idx]
        for c_idx, c_ppm in c_shift_by_atom.items():
            d_bonds = int(round(dist_mat[h_idx, c_idx]))
            if d_bonds == 1 or d_bonds not in allowed_hmbc_bonds:
                continue
            # On benzene-like aromatic rings where all carbons are equivalent,
            # record the dominant 3J(C,H) path rather than weaker 2J(C,H).
            cg = c_group_by_atom[c_idx]
            key = (hg, cg)
            if key in hmbc_seen:
                continue
            if p_h.GetIsAromatic() and mol_h.GetAtomWithIdx(c_idx).GetIsAromatic():
                # Check if a 3-bond path exists between hg and cg; prefer 3-bond on symmetric rings
                if d_bonds == 2:
                    has_3j = any(
                        int(round(dist_mat[h_idx, c2])) == 3
                        for c2, cg2 in c_group_by_atom.items()
                        if cg2 == cg
                    )
                    if has_3j:
                        continue
            hmbc_seen.add(key)
            hmbc.append(
                {
                    "h_group": hg,
                    "c_group": cg,
                    "f2_1h_ppm": h_shift_by_atom[h_idx],
                    "f1_13c_ppm": c_ppm,
                    "n_bonds": d_bonds,
                }
            )

    # 4. NOESY (Boltzmann <r^-6>^(-1/6) through-space H...H <= 4.0 A across conformers;
    #    keep shortest effective dipole-dipole distance per equivalence-group pair)
    noesy_best: dict[tuple[str, str], dict[str, Any]] = {}
    h_positions = [
        (w, {h_idx: c.GetAtomPosition(h_idx) for h_idx in active_h}) for c, w in norm_confs
    ]
    for i, h1 in enumerate(active_h):
        g1 = h_group_by_atom[h1]
        for h2 in active_h[i + 1 :]:
            g2 = h_group_by_atom[h2]
            if g1 == g2:
                continue
            avg_inv_r6 = 0.0
            for w, pos_map in h_positions:
                d_k = max(float(pos_map[h1].Distance(pos_map[h2])), 0.5)
                avg_inv_r6 += w * (d_k**-6)
            if avg_inv_r6 <= 0.0:
                continue
            dist_a = float(avg_inv_r6 ** (-1.0 / 6.0))
            if dist_a <= noesy_cutoff_angstrom:
                pair = (min(g1, g2), max(g1, g2))
                s1, s2 = h_shift_by_atom[h1], h_shift_by_atom[h2]
                if (s1, g1) >= (s2, g2):
                    f2_g, f1_g, f2_ppm, f1_ppm = g1, g2, s1, s2
                else:
                    f2_g, f1_g, f2_ppm, f1_ppm = g2, g1, s2, s1
                dist_r = round(dist_a, 3)
                prev = noesy_best.get(pair)
                if prev is None or dist_r < prev["distance_angstrom"]:
                    noesy_best[pair] = {
                        "h1_group": f2_g,
                        "h2_group": f1_g,
                        "f2_1h_ppm": f2_ppm,
                        "f1_1h_ppm": f1_ppm,
                        "distance_angstrom": dist_r,
                    }
    noesy = list(noesy_best.values())

    return {
        "cosy": sorted(cosy, key=lambda r: (r["f2_1h_ppm"], r["f1_1h_ppm"])),
        "hsqc": sorted(hsqc, key=lambda r: (r["f2_1h_ppm"], r["f1_13c_ppm"])),
        "hmbc": sorted(hmbc, key=lambda r: (r["f2_1h_ppm"], r["f1_13c_ppm"])),
        "noesy": sorted(noesy, key=lambda r: (r["distance_angstrom"], r["f2_1h_ppm"])),
    }


def _check_sota_5fold_available() -> tuple[bool, str]:
    status = inspect_sota_5fold_checkpoints()
    return status.available, status.reason


def _check_sota_10fold_available() -> tuple[bool, str]:
    status = inspect_sota_10fold_checkpoints()
    return status.available, status.reason


def _resolve_n_conformers(
    mol_no_h: Any,
    *,
    engine: str = "physics_fallback",
    n_conformers: int | None = None,
) -> int:
    """Resolve effective Boltzmann conformer count consistently across 1D and 2D synthesis."""
    if n_conformers is not None:
        return max(1, int(n_conformers))
    if engine in {"sota_5fold", "sota_10fold"}:
        _, _, (_, rdMolDescriptors, _) = _require_rdkit()
        n_rot = int(rdMolDescriptors.CalcNumRotatableBonds(mol_no_h))
        return 3 if n_rot <= 8 else 5
    return 3


def simulate_nmr_1d_2d(
    structure: str,
    *,
    solvent: SolventSpec | None = None,
    engine: str = "physics_fallback",
    apply_calibration: bool = False,
    include_2d: bool = True,
    include_4j_w: bool = False,
    n_conformers: int | None = None,
    seed: int = 42,
    input_format: str = "auto",
) -> dict[str, Any]:
    """Forward-simulate 1D 1H/13C shifts and coordinate-locked 2D correlations."""
    if engine not in SUPPORTED_FORWARD_ENGINES:
        raise ValueError(
            f"Unsupported forward engine {engine!r}; choose from {SUPPORTED_FORWARD_ENGINES}"
        )
    if engine == "sota_5fold":
        sota_ok, reason = _check_sota_5fold_available()
        if not sota_ok:
            raise RuntimeError(
                f"Forward engine 'sota_5fold' is unavailable ({reason}); "
                "refusing silent fallback to physics_fallback"
            )
    elif engine == "sota_10fold":
        sota_ok, reason = _check_sota_10fold_available()
        if not sota_ok:
            raise RuntimeError(
                f"Forward engine 'sota_10fold' is unavailable ({reason}); "
                "refusing silent fallback to sota_5fold or physics_fallback"
            )

    Chem, AllChem, _ = _require_rdkit()
    mol = parse_structure_input(structure, input_format=input_format)
    mol_no_h = Chem.RemoveHs(mol)
    eff_n_conf = _resolve_n_conformers(mol_no_h, engine=engine, n_conformers=n_conformers)
    mol_h, weighted_confs, embed_path = generate_boltzmann_conformers(
        mol_no_h, n_conformers=eff_n_conf, seed=seed
    )
    topicity = perceive_topicity(
        mol_no_h,
        solvent=solvent,
        mol_h_3d=mol_h,
        conf_id=weighted_confs[0][0],
    )
    AllChem.ComputeGasteigerCharges(mol_h)
    chelated_h = detect_intramolecular_chelate_hydrogens(mol_h)

    # Boltzmann-averaged per-atom shifts (and per-fold predictions when neural engine active)
    atom_h_shifts: dict[int, float] = {}
    atom_c_shifts: dict[int, float] = {}
    fold_h_shifts: list[dict[int, float]] = []
    fold_c_shifts: list[dict[int, float]] = []
    neural_meta: dict[str, Any] | None = None
    is_neural_engine = engine in {"sota_5fold", "sota_10fold"}

    if is_neural_engine:
        neural_out = (
            predict_mol_shifts_sota_10fold(mol_h, weighted_confs)
            if engine == "sota_10fold"
            else predict_mol_shifts_sota_5fold(mol_h, weighted_confs)
        )
        atom_h_shifts = dict(neural_out["atom_h_shifts"])
        atom_c_shifts = dict(neural_out["atom_c_shifts"])
        fold_h_shifts = list(neural_out.get("fold_h_shifts", []))
        fold_c_shifts = list(neural_out.get("fold_c_shifts", []))
        neural_meta = {
            "ensemble_mode": neural_out.get("ensemble_mode", "sota_5fold_single_task"),
            "n_folds_1h": neural_out["n_folds_1h"],
            "n_folds_13c": neural_out["n_folds_13c"],
            "folds_1h": list(neural_out.get("folds_1h") or []),
            "folds_13c": list(neural_out.get("folds_13c") or []),
            "device": neural_out["device"],
            "zenodo_doi": neural_out["zenodo_doi"],
            "manifest_sha256": neural_out.get("manifest_sha256"),
            "dict_sha256": neural_out.get("dict_sha256"),
            "checkpoint_sha256": {
                k: dict(v) for k, v in (neural_out.get("checkpoint_sha256") or {}).items()
            },
        }
        if "inter_ensemble_1h_gap_max_ppm" in neural_out:
            neural_meta["inter_ensemble_1h_gap_max_ppm"] = neural_out[
                "inter_ensemble_1h_gap_max_ppm"
            ]
        if "inter_ensemble_13c_gap_max_ppm" in neural_out:
            neural_meta["inter_ensemble_13c_gap_max_ppm"] = neural_out[
                "inter_ensemble_13c_gap_max_ppm"
            ]

    # Fill physics shifts for physics_fallback; fail closed if neural engine missed any H/C atom
    for atom in mol_h.GetAtoms():
        idx = atom.GetIdx()
        z = atom.GetAtomicNum()
        if z == 6 and idx in atom_c_shifts:
            continue
        if z == 1 and idx in atom_h_shifts:
            continue
        if is_neural_engine and z in (1, 6):
            raise RuntimeError(
                f"Forward engine {engine!r} did not produce a shift for atom {idx} (Z={z}); "
                "refusing silent fallback to physics_fallback"
            )
        try:
            q = float(atom.GetProp("_GasteigerCharge"))
        except Exception:
            q = 0.0
        if not math.isfinite(q):
            q = 0.0
        if z == 6:
            atom_c_shifts[idx] = _predict_c13_atom_physics(mol_h, idx, q, solvent)
        elif z == 1:
            avg_h = 0.0
            for cid, weight in weighted_confs:
                conf = mol_h.GetConformer(cid)
                avg_h += weight * _predict_h1_atom_physics(mol_h, conf, idx, chelated_h, q, solvent)
            atom_h_shifts[idx] = avg_h

    def _fold_pooled_std(
        fold_maps: list[dict[int, float]], atom_idxs: list[int], digits: int
    ) -> float | None:
        if not fold_maps:
            return None
        fold_means = [sum(f_map[i] for i in atom_idxs) / len(atom_idxs) for f_map in fold_maps]
        if len(fold_means) <= 1:
            return 0.0
        mean_val = sum(fold_means) / len(fold_means)
        var = sum((v - mean_val) ** 2 for v in fold_means) / len(fold_means)
        return round(float(math.sqrt(max(0.0, var))), digits)

    # Symmetry-pool within equivalence groups so equivalent atoms have identical shifts
    h_shift_by_atom: dict[int, float] = {}
    h_group_by_atom: dict[int, str] = {}
    exchanged_set = {
        idx
        for grp in topicity["h_groups"]
        if grp["exchanged_in_solvent"]
        for idx in grp["atom_indices"]
    }
    predicted_1h: list[dict[str, Any]] = []
    for grp in topicity["h_groups"]:
        idxs = grp["atom_indices"]
        pooled = sum(atom_h_shifts[i] for i in idxs) / len(idxs)
        pooled_std = _fold_pooled_std(fold_h_shifts, idxs, 4) if is_neural_engine else None
        if (
            apply_calibration
            and grp["is_labile"]
            and not grp["is_chelated"]
            and solvent is not None
        ):
            # Optional empirical-Bayes labile shrinkage (never double-shifts Table S4 delta_h)
            pooled = 0.85 * pooled + 0.15 * 4.5
        pooled_r = round(float(pooled), 4)
        for i in idxs:
            h_shift_by_atom[i] = pooled_r
            h_group_by_atom[i] = grp["group_id"]
        mult, j_hz = _estimate_h1_multiplicity(
            mol_h, idxs, solvent, exchanged_set, weighted_confs=weighted_confs
        )
        h_entry: dict[str, Any] = {
            "group_id": grp["group_id"],
            "shift_ppm": pooled_r,
            "n_protons": grp["n_protons"],
            "multiplicity": mult,
            "j_hz": j_hz,
            "is_labile": grp["is_labile"],
            "is_chelated": grp["is_chelated"],
            "exchanged_in_solvent": grp["exchanged_in_solvent"],
            "atom_indices": idxs,
            "parent_atom_indices": grp["parent_atom_indices"],
        }
        if pooled_std is not None:
            h_entry["epistemic_std_ppm"] = pooled_std
        predicted_1h.append(h_entry)

    c_shift_by_atom: dict[int, float] = {}
    c_group_by_atom: dict[int, str] = {}
    predicted_13c: list[dict[str, Any]] = []
    for grp in topicity["c_groups"]:
        idxs = grp["atom_indices"]
        pooled = sum(atom_c_shifts[i] for i in idxs) / len(idxs)
        pooled_std = _fold_pooled_std(fold_c_shifts, idxs, 3) if is_neural_engine else None
        pooled_r = round(float(pooled), 3)
        for i in idxs:
            c_shift_by_atom[i] = pooled_r
            c_group_by_atom[i] = grp["group_id"]
        c_entry: dict[str, Any] = {
            "group_id": grp["group_id"],
            "shift_ppm": pooled_r,
            "n_carbons": grp["n_carbons"],
            "dept_type": grp["dept_type"],
            "atom_indices": idxs,
        }
        if pooled_std is not None:
            c_entry["epistemic_std_ppm"] = pooled_std
        predicted_13c.append(c_entry)

    correlations_2d: dict[str, list[dict[str, Any]]] | None = None
    if include_2d:
        correlations_2d = _synthesize_2d_correlations(
            mol_h,
            topicity,
            h_shift_by_atom,
            c_shift_by_atom,
            h_group_by_atom,
            c_group_by_atom,
            solvent,
            include_4j_w=include_4j_w,
            weighted_confs=weighted_confs,
        )

    out_sim: dict[str, Any] = {
        "engine": engine,
        "apply_calibration": bool(apply_calibration),
        "embed_path": embed_path,
        "n_conformers": len(weighted_confs),
        "solvent": solvent.canonical_name if solvent is not None else None,
        "predicted_1h": sorted(predicted_1h, key=lambda r: -r["shift_ppm"]),
        "predicted_13c": sorted(predicted_13c, key=lambda r: -r["shift_ppm"]),
        "correlations_2d": correlations_2d,
    }
    if neural_meta is not None:
        out_sim["neural_metadata"] = neural_meta
    return out_sim


def synthesize_2d_from_predicted_1d(
    structure: str,
    *,
    predicted_1h: list[dict[str, Any]],
    predicted_13c: list[dict[str, Any]],
    solvent: SolventSpec | None,
    engine: str = "physics_fallback",
    input_format: str = "auto",
    n_conformers: int | None = None,
    seed: int = 42,
    include_4j_w: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Synthesize coordinate-locked 2D correlations from already-predicted 1D shifts (zero neural rerun)."""
    Chem, _, _ = _require_rdkit()
    mol = parse_structure_input(structure, input_format=input_format)
    mol_no_h = Chem.RemoveHs(mol)
    eff_n_conf = _resolve_n_conformers(mol_no_h, engine=engine, n_conformers=n_conformers)
    mol_h, weighted_confs, _ = generate_boltzmann_conformers(
        mol_no_h, n_conformers=eff_n_conf, seed=seed
    )
    topicity = perceive_topicity(
        mol_no_h,
        solvent=solvent,
        mol_h_3d=mol_h,
        conf_id=weighted_confs[0][0],
    )
    n_atoms = mol_h.GetNumAtoms()
    h_shift_by_atom: dict[int, float] = {}
    h_group_by_atom: dict[int, str] = {}
    for grp in predicted_1h:
        shift = float(grp["shift_ppm"])
        gid = str(grp["group_id"])
        for idx in grp.get("atom_indices") or ():
            i = int(idx)
            if 0 <= i < n_atoms:
                h_shift_by_atom[i] = shift
                h_group_by_atom[i] = gid

    c_shift_by_atom: dict[int, float] = {}
    c_group_by_atom: dict[int, str] = {}
    for grp in predicted_13c:
        shift = float(grp["shift_ppm"])
        gid = str(grp["group_id"])
        for idx in grp.get("atom_indices") or ():
            i = int(idx)
            if 0 <= i < n_atoms:
                c_shift_by_atom[i] = shift
                c_group_by_atom[i] = gid

    return _synthesize_2d_correlations(
        mol_h,
        topicity,
        h_shift_by_atom,
        c_shift_by_atom,
        h_group_by_atom,
        c_group_by_atom,
        solvent,
        include_4j_w=include_4j_w,
        weighted_confs=weighted_confs,
    )
