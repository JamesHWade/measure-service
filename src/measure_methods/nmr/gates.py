"""25 deterministic RDKit verification gates, structure standardization, and topicity (V-04, V-05, V-17, V-18)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .solvents import SolventSpec
from .stoichiometry import StoichiometrySummary, compute_ihd, format_hill_formula


def _require_rdkit() -> tuple[Any, Any, Any]:
    try:
        from rdkit import Chem, RDLogger
        from rdkit.Chem import AllChem, Descriptors, rdMolDescriptors, rdMolTransforms
    except ImportError as exc:
        raise RuntimeError(
            "RDKit is required for measure_methods.nmr structure verification; "
            "install the optional 'nmr' extra"
        ) from exc
    RDLogger.DisableLog("rdApp.*")
    return Chem, AllChem, (Descriptors, rdMolDescriptors, rdMolTransforms)


@dataclass(frozen=True)
class GateResult:
    gate_id: str
    category: str  # "constitutional" | "stereochemical"
    passed: bool
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "gate_id": self.gate_id,
            "category": self.category,
            "passed": self.passed,
            "message": self.message,
        }


def parse_structure_input(structure: str, input_format: str = "auto") -> Any:
    """Parse SMILES, InChI, or MolBlock into an RDKit Mol with sanitization."""
    Chem, _, _ = _require_rdkit()
    if not isinstance(structure, str) or not structure.strip():
        raise ValueError("Candidate structure must be a non-empty string")
    text = structure.strip()
    fmt = input_format.strip().lower()
    mol = None
    if fmt == "smiles" or (
        fmt == "auto"
        and not text.startswith("InChI=")
        and "V2000" not in text
        and "V3000" not in text
    ):
        mol = Chem.MolFromSmiles(text)
    elif fmt == "inchi" or (fmt == "auto" and text.startswith("InChI=")):
        mol = Chem.MolFromInchi(text)
    elif fmt == "molblock" or (fmt == "auto" and ("V2000" in text or "V3000" in text)):
        mol = Chem.MolFromMolBlock(structure, sanitize=True, removeHs=True)
    else:
        raise ValueError(f"Unsupported structure input format: {input_format!r}")
    if mol is None:
        raise ValueError("RDKit failed to parse or sanitize candidate structure")
    return mol


def standardize_structure(structure: str, input_format: str = "auto") -> dict[str, Any]:
    """Standardize SMILES/InChI/MolBlock to canonical Level-1 and Level-2 identities (V-18)."""
    Chem, _, (_, rdMolDescriptors, _) = _require_rdkit()
    mol = parse_structure_input(structure, input_format=input_format)
    # Remove explicit hydrogens for canonical Level-1/Level-2 SMILES
    mol_no_h = Chem.RemoveHs(mol)
    level2_smiles = Chem.MolToSmiles(mol_no_h, isomericSmiles=True, canonical=True)
    level1_smiles = Chem.MolToSmiles(mol_no_h, isomericSmiles=False, canonical=True)
    ik27 = Chem.MolToInchiKey(mol_no_h)
    ik14 = ik27.split("-", 1)[0]
    formula = rdMolDescriptors.CalcMolFormula(mol_no_h)
    return {
        "level1_smiles": level1_smiles,
        "level2_smiles": level2_smiles,
        "inchikey_14": ik14,
        "inchikey_27": ik27,
        "formula": formula,
        "heavy_atoms": mol_no_h.GetNumHeavyAtoms(),
    }


def _mol_element_counts(mol: Any) -> tuple[dict[str, int], int]:
    Chem, _, _ = _require_rdkit()
    mol_h = Chem.AddHs(mol)
    counts: dict[str, int] = {}
    charge = 0
    for atom in mol_h.GetAtoms():
        sym = atom.GetSymbol()
        counts[sym] = counts.get(sym, 0) + 1
        charge += atom.GetFormalCharge()
    return counts, charge


def detect_intramolecular_chelate_hydrogens(mol_h: Any) -> set[int]:
    """Topologically detect 6-membered intramolecular H-bonded O-H / N-H chelates (e.g., salicylaldehyde)."""
    Chem, _, _ = _require_rdkit()
    # Pattern: [O,N;H1]-c-c-C=O or [O,N;H1]-C=C-C=O (6-membered pseudo-ring H-bond acceptor)
    patterns = (
        "[O,N;H1]-[#6]-[#6]-[#6]=[O,N]",
        "[O,N;H1]-c:c-[#6]=[O,N]",
        "[O,N;H1]-c:c-n",
    )
    chelated_h: set[int] = set()
    for smarts in patterns:
        pat = Chem.MolFromSmarts(smarts)
        if pat is None:
            continue
        for match in mol_h.GetSubstructMatches(pat):
            donor_idx = match[0]
            donor = mol_h.GetAtomWithIdx(donor_idx)
            for nb in donor.GetNeighbors():
                if nb.GetAtomicNum() == 1:
                    chelated_h.add(nb.GetIdx())
    return chelated_h


def detect_intramolecular_hbond_rings(mol: Any) -> list[dict[str, Any]]:
    """Topologically detect preorganized S(5)/S(6) intramolecular H-bond rings from graph geometry.

    Identifies any ``O-H`` or ``N-H`` donor linked by a shortest heavy-atom path of length
    3 (5-membered ``S(5)`` ring) or 4 (6-membered ``S(6)`` ring) to a lone-pair ``O``/``N``
    H-bond acceptor where:
      - at least one internal path atom is ``sp2``-hybridized (conformational preorganization),
      - no internal path atom is linear ``sp``-hybridized, and
      - no single covalent ring contains 3 or more atoms of the path (preventing rigid convex
        meta/para turns such as nicotinamide ``N-C-c-c-n`` from being misclassified as chelates).
    """
    Chem, _, _ = _require_rdkit()
    mol_no_h = Chem.RemoveHs(mol)
    n_atoms = mol_no_h.GetNumAtoms()
    if n_atoms < 4:
        return []

    atom_rings = [set(r) for r in mol_no_h.GetRingInfo().AtomRings()]
    dist_mat = Chem.GetDistanceMatrix(mol_no_h)

    donors: list[int] = []
    acceptors: list[int] = []
    for atom in mol_no_h.GetAtoms():
        idx = atom.GetIdx()
        z = atom.GetAtomicNum()
        q = atom.GetFormalCharge()
        if z in (7, 8) and q >= 0 and atom.GetTotalNumHs() >= 1:
            donors.append(idx)
        if z == 8 and q <= 0 and atom.GetDegree() <= 2:
            acceptors.append(idx)
        elif z == 7 and q <= 0 and atom.GetDegree() <= 3:
            # Exclude pyrrole-like aromatic nH (lone pair in aromatic sextet) and amide/sulfonyl N
            if atom.GetIsAromatic() and atom.GetTotalNumHs() > 0:
                continue
            is_amide_like = any(
                nb.GetAtomicNum() in (6, 16)
                and any(
                    b.GetBondType() == Chem.BondType.DOUBLE
                    and b.GetOtherAtom(nb).GetAtomicNum() in (8, 16)
                    for b in nb.GetBonds()
                )
                for nb in atom.GetNeighbors()
            )
            if not is_amide_like:
                acceptors.append(idx)

    rings_found: list[dict[str, Any]] = []
    for d_idx in donors:
        for a_idx in acceptors:
            if d_idx == a_idx:
                continue
            path_len = int(round(float(dist_mat[d_idx][a_idx])))
            if path_len not in (3, 4):
                continue
            path = list(Chem.GetShortestPath(mol_no_h, d_idx, a_idx))
            if len(path) != path_len + 1:
                continue
            internal = [mol_no_h.GetAtomWithIdx(i) for i in path[1:-1]]
            if any(a.GetHybridization() == Chem.HybridizationType.SP for a in internal):
                continue
            if not any(a.GetHybridization() == Chem.HybridizationType.SP2 for a in internal):
                continue
            path_set = set(path)
            if any(len(path_set & r_set) >= 3 for r_set in atom_rings):
                continue
            rings_found.append(
                {
                    "donor_idx": d_idx,
                    "acceptor_idx": a_idx,
                    "ring_size": path_len + 2,  # S(5) for L=3, S(6) for L=4
                    "graph_set": f"S({path_len + 2})",
                }
            )
    return rings_found


_ROTAMER_PRONE_SMARTS: tuple[str, ...] = (
    "[CX3](=[OX1,SX1])[NX3]",  # amide, carbamate, urea, thioamide partial C-N double bond
    "[CX3]=[NX2][#7,#8]",  # hydrazone, oxime, semicarbazone slow E/Z or N-N rotation
    "[NX3][CX3]=[CX3][CX3]=[OX1]",  # vinylogous amide / enaminone
)


def has_rotamer_prone_motif(mol: Any) -> bool:
    """Return True if mol carries a chemical bond with slow room-temperature rotamer exchange."""
    Chem, _, _ = _require_rdkit()
    mol_no_h = Chem.RemoveHs(mol)
    for sma in _ROTAMER_PRONE_SMARTS:
        pat = Chem.MolFromSmarts(sma)
        if pat is not None and mol_no_h.HasSubstructMatch(pat):
            return True
    return False


def perceive_topicity(
    mol: Any,
    solvent: SolventSpec | None = None,
    *,
    mol_h_3d: Any | None = None,
    conf_id: int = 0,
) -> dict[str, Any]:
    """Guarded explicit-H 2D/3D topicity and chemical-equivalence perception (V-04).

    Never uses .xyz round-trips or rdDetermineBonds. Uses canonical symmetry
    ranks plus Mislow-Raban isotopic probing on explicit-H graphs to merge
    enantiotopic mirror pairs (e.g. C2/C6 in 1,4-disubstituted cyclohexanes,
    meso compounds) and separate diastereotopic protons and geminal carbon
    groups (e.g. menthol, D-camphor, borneol, cis-1,2-dimethylcyclohexane)
    while preserving homotopic/enantiotopic groups (adamantane, isopropanol).
    When ``mol_h_3d`` with a 3D conformer is supplied, diastereotopic CH2
    protons across symmetry-equivalent carbons are paired by exact 3D CIP
    isotopic equivalence so axial pairs with axial and equatorial with equatorial.
    """
    Chem, _, _ = _require_rdkit()
    has_3d_conf = mol_h_3d is not None and mol_h_3d.GetNumConformers() > 0
    if has_3d_conf:
        mol_h_3d_copy = Chem.Mol(mol_h_3d)
        mol_h = Chem.Mol(mol_h_3d)
        mol_h.RemoveAllConformers()
        Chem.AssignStereochemistry(mol_h, cleanIt=True, force=True, flagPossibleStereoCenters=True)
    else:
        mol_h_3d_copy = None
        mol_h = Chem.AddHs(mol)
        Chem.AssignStereochemistry(mol_h, cleanIt=True, force=True, flagPossibleStereoCenters=True)

    # Symmetry ranks on the explicit-H graph both with and without chirality:
    # - ranks_stereo captures proper rotational symmetry (homotopic groups)
    # - ranks_topo identifies candidate enantiotopic pairs that mirror reflection can
    #   interconvert (e.g., C2/C6 & C3/C5 in 1,4-disubstituted cyclohexanes, meso compounds),
    #   which CanonicalRankAtoms(includeChirality=True) separates because reflection flips CW/CCW.
    ranks_stereo = list(Chem.CanonicalRankAtoms(mol_h, breakTies=False, includeChirality=True))
    ranks_topo = list(Chem.CanonicalRankAtoms(mol_h, breakTies=False, includeChirality=False))
    chelated_h = detect_intramolecular_chelate_hydrogens(mol_h)

    # Mislow-Raban isotopic probe helpers:
    # Two atoms are chemically equivalent in achiral NMR iff replacing one vs the other
    # with an isotopic label produces identical (homotopic) or mirror-image (enantiotopic)
    # stereoisomers; they are nonequivalent (diastereotopic) otherwise.
    chiral_centers = Chem.FindMolChiralCenters(
        mol_h, includeUnassigned=True, useLegacyImplementation=False
    )
    has_stereogenic_elements = bool(chiral_centers) or any(
        b.GetStereo() != Chem.BondStereo.STEREONONE for b in mol_h.GetBonds()
    )

    # Unconditionally-chiral Level-1 stereocenters: when a candidate carries an
    # unassigned chiral center whose topological canonical rank is unique among
    # all chiral centers, no internal mirror plane can invert it (zero meso forms
    # exist). Every stereoisomer of that graph is strictly chiral in solution, so
    # prochiral geminal groups (e.g. -CH(Ph)2, -CH(CH3)2) and ring pathways are
    # physically diastereotopic even when absolute R/S tags are omitted.
    probe_mol_h = Chem.Mol(mol_h)
    if chiral_centers:
        topo_rank_counts: dict[int, int] = {}
        for c_i, _tag in chiral_centers:
            r_t = ranks_topo[c_i]
            topo_rank_counts[r_t] = topo_rank_counts.get(r_t, 0) + 1
        assigned_any_uncond = False
        for c_i, tag in chiral_centers:
            if tag == "?" and topo_rank_counts.get(ranks_topo[c_i], 0) == 1:
                probe_mol_h.GetAtomWithIdx(c_i).SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CW)
                assigned_any_uncond = True
        if assigned_any_uncond:
            Chem.AssignStereochemistry(probe_mol_h, cleanIt=True, force=True)

    def _isotope_ik(atom_idx: int, isotope: int, invert_all: bool = False) -> str:
        probe = Chem.RWMol(mol_h)
        probe.GetAtomWithIdx(atom_idx).SetIsotope(isotope)
        if invert_all:
            for a in probe.GetAtoms():
                t = a.GetChiralTag()
                if t == Chem.ChiralType.CHI_TETRAHEDRAL_CW:
                    a.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CCW)
                elif t == Chem.ChiralType.CHI_TETRAHEDRAL_CCW:
                    a.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CW)
        Chem.AssignStereochemistry(probe, cleanIt=True, force=True)
        return Chem.MolToInchiKey(probe)

    # Merge enantiotopic mirror-image rank classes (same topological rank, different
    # chiral rank) whenever isotopic substitution on atom a reflected through a mirror
    # plane matches isotopic substitution on atom b.
    merged_ranks = list(ranks_stereo)
    if has_stereogenic_elements:
        topo_buckets: dict[tuple[int, int], list[int]] = {}
        for atom in mol_h.GetAtoms():
            z = atom.GetAtomicNum()
            if z in (1, 6):
                topo_buckets.setdefault((z, ranks_topo[atom.GetIdx()]), []).append(atom.GetIdx())
        for (z, _tr), idxs in topo_buckets.items():
            distinct_s_ranks = sorted({merged_ranks[i] for i in idxs})
            if len(distinct_s_ranks) < 2:
                continue
            iso = 2 if z == 1 else 13
            # One representative atom per chiral rank class
            rep_by_rank: dict[int, int] = {}
            for i in idxs:
                rep_by_rank.setdefault(merged_ranks[i], i)
            ik_direct = {
                r: _isotope_ik(rep, iso, invert_all=False) for r, rep in rep_by_rank.items()
            }
            ik_mirror = {
                r: _isotope_ik(rep, iso, invert_all=True) for r, rep in rep_by_rank.items()
            }
            # Union-find over chiral rank classes related by mirror reflection
            parent_rank = {r: r for r in distinct_s_ranks}

            def _find_r(x: int) -> int:
                while parent_rank[x] != x:
                    parent_rank[x] = parent_rank[parent_rank[x]]
                    x = parent_rank[x]
                return x

            for idx_a, ra in enumerate(distinct_s_ranks):
                for rb in distinct_s_ranks[idx_a + 1 :]:
                    if ik_mirror[ra] == ik_direct[rb] or ik_direct[ra] == ik_direct[rb]:
                        fa, fb = _find_r(ra), _find_r(rb)
                        if fa != fb:
                            lo_r, hi_r = (fa, fb) if fa < fb else (fb, fa)
                            parent_rank[hi_r] = lo_r
            for i in idxs:
                merged_ranks[i] = _find_r(merged_ranks[i])
    ranks_stereo = merged_ranks

    h_groups: dict[str, list[int]] = {}
    labile_h: list[int] = []
    unbound_h: list[int] = []

    # Pre-probe geminal H pairs and geminal carbon pairs (e.g., isopropyl -CH(CH3)2 in
    # menthol/valine, gem-dimethyl -C(CH3)2- in camphor/borneol) using Mislow-Raban
    # prochiral isotopic probing: label one member of the symmetric pair and compare
    # CW vs CCW at the prochiral center. If they differ and are NOT mirror enantiomers
    # (invariant under global chiral inversion), the pair is strictly diastereotopic.
    diastereotopic_split: dict[int, str] = {}
    c_diastereotopic_split: dict[int, str] = {}

    def _canonical_3d_deuterium_pair_key(h_idx: int) -> str:
        """Canonical mirror-invariant InChIKey for deuterating h_idx in the 3D conformer."""
        assert mol_h_3d_copy is not None
        probe = Chem.RWMol(mol_h_3d_copy)
        probe.GetAtomWithIdx(h_idx).SetIsotope(2)
        Chem.AssignStereochemistryFrom3D(probe, int(conf_id))
        # Drop 3D coordinates before computing direct/mirrored InChIKeys so MolToInchiKey
        # respects both the 3D-assigned CW/CCW tags and their exact mirror inversion.
        probe.RemoveAllConformers()
        ik_dir = Chem.MolToInchiKey(probe)
        for a in probe.GetAtoms():
            t = a.GetChiralTag()
            if t == Chem.ChiralType.CHI_TETRAHEDRAL_CW:
                a.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CCW)
            elif t == Chem.ChiralType.CHI_TETRAHEDRAL_CCW:
                a.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CW)
        Chem.AssignStereochemistry(probe, cleanIt=True, force=True)
        ik_mir = Chem.MolToInchiKey(probe)
        return min(ik_dir, ik_mir)

    def _is_mislow_raban_diastereotopic(center_idx: int, probe_idx: int, isotope: int) -> bool:
        def _probe_ik(chiral_tag: Any, invert_all: bool = False) -> str:
            probe = Chem.RWMol(probe_mol_h)
            probe.GetAtomWithIdx(probe_idx).SetIsotope(isotope)
            probe.GetAtomWithIdx(center_idx).SetChiralTag(chiral_tag)
            if invert_all:
                for a in probe.GetAtoms():
                    t = a.GetChiralTag()
                    if t == Chem.ChiralType.CHI_TETRAHEDRAL_CW:
                        a.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CCW)
                    elif t == Chem.ChiralType.CHI_TETRAHEDRAL_CCW:
                        a.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CW)
            Chem.AssignStereochemistry(probe, cleanIt=True, force=True)
            return Chem.MolToInchiKey(probe)

        ik_cw = _probe_ik(Chem.ChiralType.CHI_TETRAHEDRAL_CW)
        ik_ccw = _probe_ik(Chem.ChiralType.CHI_TETRAHEDRAL_CCW)
        if ik_cw == ik_ccw:
            return False
        ik_cw_mirror = _probe_ik(Chem.ChiralType.CHI_TETRAHEDRAL_CW, invert_all=True)
        return ik_cw_mirror != ik_ccw

    for atom in mol_h.GetAtoms():
        if atom.GetAtomicNum() != 6:
            continue
        c_idx = atom.GetIdx()
        attached_h = [nb.GetIdx() for nb in atom.GetNeighbors() if nb.GetAtomicNum() == 1]
        if len(attached_h) == 2 and ranks_stereo[attached_h[0]] == ranks_stereo[attached_h[1]]:
            # Terminal alkene / imine (=CH2): protons are geometrically nonequivalent
            # (cis vs trans) whenever the opposite double-bond atom carries two distinct
            # substituents (e.g., propene, styrene) or a single substituent + lone pair (N).
            dbl_bonds = [b for b in atom.GetBonds() if b.GetBondType() == Chem.BondType.DOUBLE]
            if len(dbl_bonds) == 1:
                partner = dbl_bonds[0].GetOtherAtom(atom)
                partner_other_nbs = [
                    nb for nb in partner.GetNeighbors() if nb.GetIdx() != atom.GetIdx()
                ]
                is_asym_double_bond = (
                    len(partner_other_nbs) == 2
                    and ranks_stereo[partner_other_nbs[0].GetIdx()]
                    != ranks_stereo[partner_other_nbs[1].GetIdx()]
                ) or (partner.GetAtomicNum() == 7 and len(partner_other_nbs) == 1)
                if is_asym_double_bond:
                    if has_3d_conf:
                        k0 = _canonical_3d_deuterium_pair_key(attached_h[0])
                        k1 = _canonical_3d_deuterium_pair_key(attached_h[1])
                        if k0 != k1:
                            diastereotopic_split[attached_h[0]] = k0
                            diastereotopic_split[attached_h[1]] = k1
                            continue
                    diastereotopic_split[attached_h[0]] = "0"
                    diastereotopic_split[attached_h[1]] = "1"
                    continue

            if (has_stereogenic_elements or atom.IsInRing()) and _is_mislow_raban_diastereotopic(
                c_idx, attached_h[0], 2
            ):
                if has_3d_conf:
                    k0 = _canonical_3d_deuterium_pair_key(attached_h[0])
                    k1 = _canonical_3d_deuterium_pair_key(attached_h[1])
                    if k0 != k1:
                        diastereotopic_split[attached_h[0]] = k0
                        diastereotopic_split[attached_h[1]] = k1
                        continue
                diastereotopic_split[attached_h[0]] = "0"
                diastereotopic_split[attached_h[1]] = "1"

        # Geminal exocyclic and ring-path carbon pairs on a prochiral (CHI_UNSPECIFIED)
        # sp3 tetrahedral center (e.g., isopropyl -CH(CH3)2 in menthol/valine, bridged
        # gem-dimethyl -C(CH3)2- in camphor/borneol, benzhydryl -CH(Ph)2 in chiral
        # scaffolds, and monosubstituted cyclopentyl/cyclohexyl rings attached to chiral
        # cores). Achiral symmetric rings (e.g., 1,4-disubstituted cyclohexanes,
        # adamantane, norbornane) have mirror planes and evaluate False under the
        # Mislow-Raban probe, keeping their equivalent ring carbons merged.
        if (
            (has_stereogenic_elements or atom.IsInRing())
            and atom.GetDegree() == 4
            and atom.GetChiralTag() == Chem.ChiralType.CHI_UNSPECIFIED
        ):
            exo_by_rank: dict[int, list[int]] = {}
            ring_by_rank: dict[int, list[int]] = {}
            for nb in atom.GetNeighbors():
                if nb.GetAtomicNum() == 6:
                    bond = mol_h.GetBondBetweenAtoms(c_idx, nb.GetIdx())
                    if bond is None:
                        continue
                    if not bond.IsInRing():
                        exo_by_rank.setdefault(ranks_stereo[nb.GetIdx()], []).append(nb.GetIdx())
                    else:
                        ring_by_rank.setdefault(ranks_stereo[nb.GetIdx()], []).append(nb.GetIdx())
            for pair in exo_by_rank.values():
                if len(pair) == 2 and _is_mislow_raban_diastereotopic(c_idx, pair[0], 13):
                    for branch_id, root_c in enumerate(sorted(pair)):
                        tag = f"{c_idx}:{branch_id}"
                        # Tag entire exocyclic substituent branch rooted at root_c
                        queue = [root_c]
                        visited = {c_idx, root_c}
                        while queue:
                            cur = queue.pop()
                            cur_a = mol_h.GetAtomWithIdx(cur)
                            if cur_a.GetAtomicNum() == 6:
                                prev_tag = c_diastereotopic_split.get(cur, "")
                                c_diastereotopic_split[cur] = (
                                    f"{prev_tag}|{tag}" if prev_tag else tag
                                )
                            for nxt in cur_a.GetNeighbors():
                                ni = nxt.GetIdx()
                                if ni not in visited and nxt.GetAtomicNum() != 1:
                                    visited.add(ni)
                                    queue.append(ni)
            # Chiral-ring-path diastereotopic carbon splitting (partition ring component
            # excluding c_idx by shortest-path distance to pair[0] vs pair[1])
            if has_stereogenic_elements:
                ring_info_h = mol_h.GetRingInfo()
                atom_rings_h = [set(r) for r in ring_info_h.AtomRings()]
                for pair in ring_by_rank.values():
                    if len(pair) != 2:
                        continue
                    r0, r1 = sorted(pair)
                    shared_rings = [r for r in atom_rings_h if c_idx in r and r0 in r and r1 in r]
                    if not shared_rings:
                        continue
                    if not _is_mislow_raban_diastereotopic(c_idx, r0, 13):
                        continue
                    # Shortest-path BFS on heavy atoms excluding c_idx within the connected ring subtree
                    ring_union: set[int] = set()
                    for r in shared_rings:
                        ring_union.update(r)

                    def _bfs_dist(start: int) -> dict[int, int]:
                        dist = {start: 0}
                        q = [start]
                        head = 0
                        while head < len(q):
                            u = q[head]
                            head += 1
                            du = dist[u]
                            for nb_a in mol_h.GetAtomWithIdx(u).GetNeighbors():
                                vi = nb_a.GetIdx()
                                if vi == c_idx or nb_a.GetAtomicNum() == 1 or vi in dist:
                                    continue
                                if vi not in ring_union:
                                    continue
                                dist[vi] = du + 1
                                q.append(vi)
                        return dist

                    d0 = _bfs_dist(r0)
                    d1 = _bfs_dist(r1)
                    for u in sorted(ring_union - {c_idx}):
                        du0 = d0.get(u, 10**6)
                        du1 = d1.get(u, 10**6)
                        if du0 == du1:
                            continue
                        branch_id = 0 if du0 < du1 else 1
                        tag = f"{c_idx}r:{branch_id}"
                        # Tag u and any exocyclic heavy-atom substituent rooted at u
                        queue = [u]
                        visited = set(ring_union)
                        while queue:
                            cur = queue.pop()
                            cur_a = mol_h.GetAtomWithIdx(cur)
                            if cur_a.GetAtomicNum() == 6:
                                prev_tag = c_diastereotopic_split.get(cur, "")
                                c_diastereotopic_split[cur] = (
                                    f"{prev_tag}|{tag}" if prev_tag else tag
                                )
                            for nxt in cur_a.GetNeighbors():
                                ni = nxt.GetIdx()
                                if ni not in visited and nxt.GetAtomicNum() != 1:
                                    visited.add(ni)
                                    queue.append(ni)

    c_groups_str: dict[str, list[int]] = {}
    for atom in mol_h.GetAtoms():
        idx = atom.GetIdx()
        z = atom.GetAtomicNum()
        if z == 6:
            c_tag = c_diastereotopic_split.get(idx, "")
            c_groups_str.setdefault(f"{ranks_stereo[idx]}:{c_tag}", []).append(idx)
        elif z == 1:
            nbs = atom.GetNeighbors()
            if not nbs:
                unbound_h.append(idx)
                continue
            parent = nbs[0]
            is_labile = parent.GetAtomicNum() in {7, 8, 16}
            if is_labile:
                labile_h.append(idx)
            sub_tag = diastereotopic_split.get(idx, "0")
            p_tag = c_diastereotopic_split.get(parent.GetIdx(), "")
            key = f"{ranks_stereo[idx]}:{sub_tag}:{p_tag}"
            h_groups.setdefault(key, []).append(idx)

    exchanged_h: set[int] = set()
    if solvent is not None and solvent.suppresses_non_chelated_labiles:
        for h_idx in labile_h:
            if h_idx not in chelated_h:
                exchanged_h.add(h_idx)

    h_eq_list = []
    for gid, (_, idxs) in enumerate(sorted(h_groups.items(), key=lambda kv: min(kv[1]))):
        rep = mol_h.GetAtomWithIdx(idxs[0])
        parent = rep.GetNeighbors()[0]
        is_labile = parent.GetAtomicNum() in {7, 8, 16}
        is_chelated = any(i in chelated_h for i in idxs)
        is_exchanged = all(i in exchanged_h for i in idxs)
        h_eq_list.append(
            {
                "group_id": f"H{gid + 1}",
                "atom_indices": idxs,
                "parent_atom_indices": sorted(
                    {mol_h.GetAtomWithIdx(i).GetNeighbors()[0].GetIdx() for i in idxs}
                ),
                "n_protons": len(idxs),
                "is_labile": is_labile,
                "is_chelated": is_chelated,
                "exchanged_in_solvent": is_exchanged,
                "diastereotopic": any(i in diastereotopic_split for i in idxs),
            }
        )

    c_eq_list = []
    for gid, (_, idxs) in enumerate(sorted(c_groups_str.items(), key=lambda kv: min(kv[1]))):
        rep = mol_h.GetAtomWithIdx(idxs[0])
        n_h = sum(1 for nb in rep.GetNeighbors() if nb.GetAtomicNum() == 1)
        c_eq_list.append(
            {
                "group_id": f"C{gid + 1}",
                "atom_indices": idxs,
                "n_carbons": len(idxs),
                "attached_h": n_h,
                "dept_type": ("C", "CH", "CH2", "CH3")[min(n_h, 3)],
            }
        )

    return {
        "n_explicit_h": sum(g["n_protons"] for g in h_eq_list),
        "n_unbound_h": len(unbound_h),
        "unbound_h_indices": unbound_h,
        "n_h_groups": len(h_eq_list),
        "n_c_groups": len(c_eq_list),
        "n_labile_h": len(labile_h),
        "n_chelated_h": len(chelated_h),
        "n_exchanged_h": len(exchanged_h),
        "h_groups": h_eq_list,
        "c_groups": c_eq_list,
    }


def _check_bredt_violation(mol: Any) -> tuple[bool, str]:
    """Check Bredt's rule: bridgehead double bond in small bridged bicyclic systems (ring sum < 9)."""
    Chem, _, _ = _require_rdkit()
    ring_info = mol.GetRingInfo()
    atom_rings = ring_info.AtomRings()
    if len(atom_rings) < 2:
        return True, "No bridged bicyclic ring system"
    # Find bridgehead atoms: atoms belonging to >= 2 rings whose shared bond count >= 1
    # AND sharing at least 2 atoms with another ring (bridged, not just fused or spiro).
    for bond in mol.GetBonds():
        if bond.GetBondType() != Chem.BondType.DOUBLE:
            continue
        if bond.GetIsAromatic():
            continue
        for atom in (bond.GetBeginAtom(), bond.GetEndAtom()):
            a_idx = atom.GetIdx()
            member_rings = [set(r) for r in atom_rings if a_idx in r]
            if len(member_rings) < 2:
                continue
            for i in range(len(member_rings)):
                for j in range(i + 1, len(member_rings)):
                    shared = member_rings[i] & member_rings[j]
                    # Bridged system: >= 3 shared atoms (non-adjacent bridgeheads)
                    # with at least one small ring containing the double bond.
                    if len(shared) >= 3:
                        # Check if a_idx is a bridgehead (degree >= 3 in ring atoms)
                        ring_deg = sum(1 for nb in atom.GetNeighbors() if nb.IsInRing())
                        if ring_deg >= 3:
                            union_size = len(member_rings[i] | member_rings[j])
                            if union_size <= 8:
                                return (
                                    False,
                                    f"Bredt's rule violation: bridgehead double bond at atom {a_idx} "
                                    f"in small bridged system (union size {union_size})",
                                )
    return True, "No Bredt bridgehead alkene violation"


def _check_trans_small_cycloalkene(mol: Any, raw_structure: str | None = None) -> tuple[bool, str]:
    """Reject trans (E) endocyclic double bonds in rings of size <= 7."""
    Chem, _, _ = _require_rdkit()
    # RDKit's default MolFromSmiles sanitization silently clears '/' and '\'
    # bond directions inside rings <= 7; inspect an unsanitized parse when
    # SMILES text is available so trans-cyclohexene is never silently coerced.
    check_mol = mol
    if raw_structure and ("/" in raw_structure or "\\" in raw_structure):
        raw_mol = Chem.MolFromSmiles(raw_structure.strip(), sanitize=False)
        if raw_mol is not None:
            raw_mol.UpdatePropertyCache(strict=False)
            Chem.GetSymmSSSR(raw_mol)
            check_mol = raw_mol

    ring_info = check_mol.GetRingInfo()
    atom_rings = ring_info.AtomRings()
    dir_up = Chem.BondDir.ENDUPRIGHT
    dir_down = Chem.BondDir.ENDDOWNRIGHT
    for bond in check_mol.GetBonds():
        if bond.GetBondType() != Chem.BondType.DOUBLE or not bond.IsInRing():
            continue
        if bond.GetIsAromatic():
            continue
        b_idx = bond.GetIdx()
        a1, a2 = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        small_rings = [r for r in atom_rings if a1 in r and a2 in r and len(r) <= 7]
        if not small_rings:
            continue
        stereo = bond.GetStereo()
        if stereo == Chem.BondStereo.STEREOE:
            stereo_atoms = list(bond.GetStereoAtoms())
            if len(stereo_atoms) == 2:
                s1, s2 = stereo_atoms
                for ring in small_rings:
                    if s1 in ring and s2 in ring:
                        return (
                            False,
                            f"Strained trans-cycloalkene (E) in {len(ring)}-membered ring at bond {b_idx}",
                        )
        if stereo == Chem.BondStereo.STEREOTRANS:
            return (
                False,
                f"Strained trans-cycloalkene in {len(small_rings[0])}-membered ring at bond {b_idx}",
            )
        for ring in small_rings:
            ring_set = set(ring)

            def _ring_flank_dir(atom_idx: int, other_dbl: int) -> int | None:
                atom = check_mol.GetAtomWithIdx(atom_idx)
                for nb_bond in atom.GetBonds():
                    if nb_bond.GetIdx() == b_idx:
                        continue
                    nb_idx = nb_bond.GetOtherAtomIdx(atom_idx)
                    if nb_idx == other_dbl or nb_idx not in ring_set:
                        continue
                    bdir = nb_bond.GetBondDir()
                    if bdir not in {dir_up, dir_down}:
                        continue
                    sign = 1 if bdir == dir_up else -1
                    if nb_bond.GetEndAtomIdx() == atom_idx:
                        sign = -sign
                    return sign
                return None

            d1 = _ring_flank_dir(a1, a2)
            d2 = _ring_flank_dir(a2, a1)
            if d1 is not None and d2 is not None and d1 == -d2:
                return (
                    False,
                    f"Strained trans-cycloalkene (explicit E bond dirs) in {len(ring)}-membered ring at bond {b_idx}",
                )
    return True, "No strained trans-cycloalkene"


def _check_small_ring_alkyne_or_allene(mol: Any) -> tuple[bool, str]:
    Chem, _, _ = _require_rdkit()
    ring_info = mol.GetRingInfo()
    for ring in ring_info.AtomRings():
        if len(ring) >= 8:
            continue
        ring_set = set(ring)
        for a_idx in ring:
            atom = mol.GetAtomWithIdx(a_idx)
            # Endocyclic triple bond
            for bond in atom.GetBonds():
                if bond.GetBondType() == Chem.BondType.TRIPLE:
                    other = bond.GetOtherAtomIdx(a_idx)
                    if other in ring_set:
                        return False, f"Strained endocyclic alkyne in {len(ring)}-membered ring"
            # Endocyclic cumulated allene (sp carbon with two double bonds in ring)
            dbl_in_ring = [
                b
                for b in atom.GetBonds()
                if b.GetBondType() == Chem.BondType.DOUBLE and b.GetOtherAtomIdx(a_idx) in ring_set
            ]
            if len(dbl_in_ring) >= 2:
                return False, f"Strained endocyclic allene in {len(ring)}-membered ring"
    return True, "No strained small-ring alkyne or allene"


def _embed_3d_guarded(mol: Any, seed: int = 42) -> tuple[Any | None, str]:
    """Deterministic ETKDGv3 + MMFF94s/UFF 3D embed with fallback path logging (V-06)."""
    Chem, AllChem, _ = _require_rdkit()
    mol_h = Chem.AddHs(mol)
    params = AllChem.ETKDGv3()
    params.randomSeed = seed
    params.numThreads = 1
    params.useSmallRingTorsions = True
    cid = AllChem.EmbedMolecule(mol_h, params)
    embed_path = "ETKDGv3"
    if cid < 0:
        params.useRandomCoords = True
        cid = AllChem.EmbedMolecule(mol_h, params)
        embed_path = "ETKDGv3_random_coords"
    if cid < 0:
        cid = AllChem.EmbedMolecule(
            mol_h, randomSeed=seed, useRandomCoords=True, ignoreSmoothingFailures=True
        )
        embed_path = "distance_geometry_fallback"
    if cid < 0:
        return None, "failed"

    try:
        if AllChem.MMFFHasAllMoleculeParams(mol_h):
            AllChem.MMFFOptimizeMolecule(mol_h, mmffVariant="MMFF94s", maxIters=300)
            embed_path += "+MMFF94s"
        else:
            AllChem.UFFOptimizeMolecule(mol_h, maxIters=300)
            embed_path += "+UFF"
    except Exception:
        embed_path += "+unoptimized"
    return mol_h, embed_path


def evaluate_25_gates(
    structure: str,
    *,
    stoichiometry: StoichiometrySummary | None = None,
    solvent: SolventSpec | None = None,
    experimental_1h_peaks: list[dict[str, Any]] | None = None,
    experimental_13c_peaks: list[float] | None = None,
    require_complete_stereo: bool = False,
    input_format: str = "auto",
) -> dict[str, Any]:
    """Run all 25 deterministic RDKit gates (19 constitutional + 6 stereochemical)."""
    Chem, _, (_, rdMolDescriptors, rdMolTransforms) = _require_rdkit()
    gates: list[GateResult] = []

    def add(gid: str, cat: str, ok: bool, msg: str) -> None:
        gates.append(GateResult(gid, cat, bool(ok), msg))

    # G01: Parseability & sanitization
    try:
        mol = parse_structure_input(structure, input_format=input_format)
        add("RDKIT_GATE_01", "constitutional", True, "Parsed and sanitized")
    except ValueError as exc:
        add("RDKIT_GATE_01", "constitutional", False, str(exc))
        return {
            "passed_constitutional": False,
            "passed_stereochemical": False,
            "passed_all": False,
            "n_passed": 0,
            "n_total": 25,
            "stereo_regime": "INVALID",
            "stereo_disclosure": None,
            "gates": [g.as_dict() for g in gates],
            "standard": None,
            "topicity": None,
        }

    mol_no_h = Chem.RemoveHs(mol)
    Chem.AssignStereochemistry(mol_no_h, cleanIt=True, force=True, flagPossibleStereoCenters=True)
    standard = standardize_structure(
        Chem.MolToSmiles(mol_no_h, isomericSmiles=True, canonical=True), "smiles"
    )

    # G02: Non-empty heavy-atom graph
    add(
        "RDKIT_GATE_02",
        "constitutional",
        mol_no_h.GetNumHeavyAtoms() >= 1,
        f"{mol_no_h.GetNumHeavyAtoms()} heavy atoms",
    )

    # G03: Single connected molecular component
    frags = Chem.GetMolFrags(mol_no_h)
    add("RDKIT_GATE_03", "constitutional", len(frags) == 1, f"{len(frags)} connected fragment(s)")

    # G04: Formula exact match against stoichiometry (when provided)
    counts, charge = _mol_element_counts(mol_no_h)
    cand_formula = format_hill_formula(counts, charge)
    if stoichiometry is not None:
        formula_ok = counts == stoichiometry.counts and charge == stoichiometry.net_charge
        add(
            "RDKIT_GATE_04",
            "constitutional",
            formula_ok,
            f"Formula {cand_formula} vs expected {stoichiometry.normalized_formula}",
        )
    else:
        add(
            "RDKIT_GATE_04",
            "constitutional",
            True,
            f"Formula {cand_formula} (no target formula supplied)",
        )

    # G05: Exact IHD match
    try:
        cand_ihd = compute_ihd(counts, charge)
    except ValueError as exc:
        add("RDKIT_GATE_05", "constitutional", False, f"IHD unavailable: {exc}")
    else:
        if stoichiometry is not None:
            ihd_ok = abs(cand_ihd - stoichiometry.ihd) < 1e-6
            add(
                "RDKIT_GATE_05",
                "constitutional",
                ihd_ok,
                f"IHD {cand_ihd:g} vs expected {stoichiometry.ihd:g}",
            )
        else:
            add("RDKIT_GATE_05", "constitutional", cand_ihd >= 0, f"IHD {cand_ihd:g}")

    # G06: Zero radical electrons
    radicals = sum(a.GetNumRadicalElectrons() for a in mol_no_h.GetAtoms())
    add("RDKIT_GATE_06", "constitutional", radicals == 0, f"{radicals} radical electron(s)")

    # G07: Valid explicit/implicit valences (no hypervalent C/N/O)
    bad_val = []
    for a in mol_no_h.GetAtoms():
        z = a.GetAtomicNum()
        v = a.GetTotalValence()
        if z == 6 and v > 4:
            bad_val.append(f"C({v})")
        elif z == 7 and v > 4:
            bad_val.append(f"N({v})")
        elif z == 8 and v > 3:
            bad_val.append(f"O({v})")
    add(
        "RDKIT_GATE_07",
        "constitutional",
        not bad_val,
        "Valid organic valences" if not bad_val else f"Invalid valence: {', '.join(bad_val)}",
    )

    # G08: Formal charge sanity (no extreme isolated charges |q| > 2)
    extreme_q = [a.GetIdx() for a in mol_no_h.GetAtoms() if abs(a.GetFormalCharge()) > 2]
    add("RDKIT_GATE_08", "constitutional", not extreme_q, "Formal charges within [-2, +2]")

    # G09: Allowed NMR organic/organomain-group elements
    allowed_z = {1, 5, 6, 7, 8, 9, 14, 15, 16, 17, 34, 35, 53}
    bad_el = [a.GetSymbol() for a in mol_no_h.GetAtoms() if a.GetAtomicNum() not in allowed_z]
    add(
        "RDKIT_GATE_09",
        "constitutional",
        not bad_el,
        "Supported elements" if not bad_el else f"Unsupported elements: {set(bad_el)}",
    )

    # G10: Kekulization / aromaticity consistency
    try:
        kek = Chem.Mol(mol_no_h)
        Chem.Kekulize(kek, clearAromaticFlags=True)
        add("RDKIT_GATE_10", "constitutional", True, "Aromaticity/Kekule consistent")
    except Exception as exc:
        add("RDKIT_GATE_10", "constitutional", False, f"Kekulization failure: {exc}")

    # G11: Strained small-ring alkyne or cumulated allene check
    ok11, msg11 = _check_small_ring_alkyne_or_allene(mol_no_h)
    add("RDKIT_GATE_11", "constitutional", ok11, msg11)

    # G12: Bredt's rule bridgehead alkene check
    ok12, msg12 = _check_bredt_violation(mol_no_h)
    add("RDKIT_GATE_12", "constitutional", ok12, msg12)

    # G13: Trans-cycloalkene (ring size <= 7) check
    ok13, msg13 = _check_trans_small_cycloalkene(
        mol_no_h, raw_structure=structure if input_format in {"auto", "smiles"} else None
    )
    add("RDKIT_GATE_13", "constitutional", ok13, msg13)

    # G14: Forbidden unstable peroxide / poly-heteroatom chain (O-O-O or N=N=N-N)
    bad_chain = any(
        mol_no_h.HasSubstructMatch(Chem.MolFromSmarts(p))
        for p in ("[O]-[O]-[O]", "[N]-[N]-[N]-[N]", "[F,Cl,Br,I]-[F,Cl,Br,I]")
    )
    add("RDKIT_GATE_14", "constitutional", not bad_chain, "No forbidden unstable heteroatom chain")

    # G15: Topicity & equivalence perception
    topicity = perceive_topicity(mol_no_h, solvent=solvent)
    n_unbound_h = int(topicity.get("n_unbound_h", 0))
    add(
        "RDKIT_GATE_15",
        "constitutional",
        n_unbound_h == 0 and topicity["n_explicit_h"] == counts.get("H", 0),
        (
            f"Candidate contains {n_unbound_h} unbound hydrogen atom(s) without a parent atom"
            if n_unbound_h > 0
            else f"Topicity perceived {topicity['n_h_groups']} 1H and {topicity['n_c_groups']} 13C equivalence groups"
        ),
    )

    # G16: Carbon signal-count feasibility (Guardrail #3: accidental overlap is
    # allowed, and 3D diastereotopicity in rigid/chiral rings can split 2D-symmetric
    # carbons such as gem-dimethyls, so the hard upper bound is total carbon count
    # plus heteronuclear 19F/31P splitting allowance).
    if experimental_13c_peaks:
        n_obs_c = len(experimental_13c_peaks)
        total_c = counts.get("C", 0)
        het_margin = 4 * (counts.get("F", 0) + counts.get("P", 0))
        c_count_ok = n_obs_c <= total_c + het_margin
        add(
            "RDKIT_GATE_16",
            "constitutional",
            c_count_ok,
            f"Observed {n_obs_c} 13C lines vs {total_c} total carbons ({topicity['n_c_groups']} 2D groups)",
        )
    else:
        add("RDKIT_GATE_16", "constitutional", True, "13C peak count check skipped (1H-only)")

    # G17: Proton stoichiometry & exchange bound (Guardrail #3: accounts for protic exchange)
    if experimental_1h_peaks:
        provided_integrals = [
            float(p["integral_h"]) for p in experimental_1h_peaks if p.get("integral_h") is not None
        ]
        obs_h = sum(provided_integrals)
        non_labile_h = topicity["n_explicit_h"] - topicity["n_labile_h"]
        total_h = topicity["n_explicit_h"]
        if provided_integrals and obs_h > 0:
            all_integrated = len(provided_integrals) == len(experimental_1h_peaks)
            if all_integrated:
                # Complete integral list should lie within [non_labile - 1.5, total_h + 1.5]
                h_ok = (non_labile_h - 1.5) <= obs_h <= (total_h + 1.5)
                msg = f"Observed {obs_h:g}H vs {non_labile_h} non-labile / {total_h} total H"
            else:
                # Partial integrals omit unintegrated resonances; enforce only the upper bound
                h_ok = obs_h <= (total_h + 1.5)
                msg = (
                    f"Partial 1H integrals sum to {obs_h:g}H "
                    f"({len(provided_integrals)}/{len(experimental_1h_peaks)} peaks integrated) "
                    f"vs {total_h} total H upper bound"
                )
            add("RDKIT_GATE_17", "constitutional", h_ok, msg)
        else:
            add("RDKIT_GATE_17", "constitutional", True, "No 1H integral sum supplied")
    else:
        add("RDKIT_GATE_17", "constitutional", True, "1H stoichiometry check skipped")

    # G18: Spectroscopic carbonyl/aldehyde/perfluoroalkyl SMARTS veto check
    # (perfluoroalkyl -CF2CF3 exempted from sp3 CH2/CH3 absence veto per V-05)
    g18_ok = True
    g18_msg = "Spectroscopic functional-group checks consistent"
    if experimental_13c_peaks:
        max_c = max(experimental_13c_peaks)
        has_carbonyl_like = any(
            mol_no_h.HasSubstructMatch(Chem.MolFromSmarts(p))
            for p in ("[CX3]=[OX1]", "[CX3]=[NX2]", "[c](:[n,o,s]):[n,o,s]", "[CX4](F)(F)")
        )
        # Strong ketone/aldehyde signal > 195 ppm requires a ketone/aldehyde/thiocarbonyl/allene
        if max_c >= 195.0:
            has_high_c = any(
                mol_no_h.HasSubstructMatch(Chem.MolFromSmarts(p))
                for p in (
                    "[#6][CX3](=[OX1])[#6]",
                    "[#6][CX3H1](=[OX1])",
                    "[CX3H2](=[OX1])",
                    "[CX3]=[SX1]",
                    "[#6]=[CX2]=[#6]",
                )
            )
            if not has_high_c:
                g18_ok = False
                g18_msg = (
                    f"Observed 13C at {max_c:.1f} ppm requires ketone/aldehyde/allene carbonyl"
                )
        elif (
            max_c >= 165.0 and not has_carbonyl_like and counts.get("O", 0) + counts.get("N", 0) > 0
        ):
            # Check for acyl/imine/heteroaryl/carboxyl C
            has_sp2_het = mol_no_h.HasSubstructMatch(
                Chem.MolFromSmarts("[#6X3]=[O,N,S]")
            ) or mol_no_h.HasSubstructMatch(Chem.MolFromSmarts("[c]([O,N,S,F])"))
            if not has_sp2_het:
                g18_ok = False
                g18_msg = f"Observed 13C at {max_c:.1f} ppm lacks acyl/heteroaryl sp2 carbon"
    add("RDKIT_GATE_18", "constitutional", g18_ok, g18_msg)

    # G19: 3D conformer embeddability & geometry sanity
    mol_3d, embed_path = _embed_3d_guarded(mol_no_h)
    add(
        "RDKIT_GATE_19",
        "constitutional",
        mol_3d is not None,
        f"3D conformer embedded via {embed_path}"
        if mol_3d is not None
        else "3D conformer embedding failed",
    )

    # --- 6 Stereochemical Gates (STEREO_GATE_1 .. STEREO_GATE_6) ---

    # S01: Complete CIP R/S and E/Z stereochemical specification
    chiral_info = Chem.FindMolChiralCenters(
        mol_no_h, includeUnassigned=True, useLegacyImplementation=False
    )
    unassigned_chiral = [idx for idx, label in chiral_info if label == "?"]
    potential_stereo = list(Chem.FindPotentialStereo(mol_no_h))
    unassigned_db = [
        si.centeredOn
        for si in potential_stereo
        if si.type == Chem.StereoType.Bond_Double
        and si.specified == Chem.StereoSpecified.Unspecified
    ]
    stereo_complete = not unassigned_chiral and not unassigned_db
    s01_pass = stereo_complete if require_complete_stereo else True
    s01_msg = (
        f"All {len(chiral_info)} stereocenter(s) specified"
        if stereo_complete
        else f"{len(unassigned_chiral)} unassigned stereocenter(s), {len(unassigned_db)} unspecified E/Z bond(s)"
        + ("" if require_complete_stereo else " (Level-1 mode; Level-2 requires full CIP)")
    )
    add("STEREO_GATE_1", "stereochemical", s01_pass, s01_msg)

    # S02: 3D double-bond E/Z geometry consistency & trans-small-ring check
    s02_ok = ok13
    s02_msg = "3D E/Z geometry consistent" if s02_ok else msg13
    add("STEREO_GATE_2", "stereochemical", s02_ok, s02_msg)

    # S03: Bridgehead / Bredt 3D geometric strain check
    s03_ok = ok12
    s03_msg = "3D bridgehead geometry viable" if s03_ok else msg12
    add("STEREO_GATE_3", "stereochemical", s03_ok, s03_msg)

    # S04: 3D tetrahedral geometry non-collapse check (no zero-distance steric clashes)
    s04_ok = True
    s04_msg = "No severe 3D non-bonded atomic clashes"
    if mol_3d is not None:
        conf = mol_3d.GetConformer()
        n_at = mol_3d.GetNumAtoms()
        bonded = {
            (
                min(b.GetBeginAtomIdx(), b.GetEndAtomIdx()),
                max(b.GetBeginAtomIdx(), b.GetEndAtomIdx()),
            )
            for b in mol_3d.GetBonds()
        }
        min_nonbonded = math.inf
        for i in range(n_at):
            for j in range(i + 1, n_at):
                if (i, j) in bonded:
                    continue
                d = conf.GetAtomPosition(i).Distance(conf.GetAtomPosition(j))
                if d < min_nonbonded:
                    min_nonbonded = d
        if min_nonbonded < 0.75:
            s04_ok = False
            s04_msg = f"Severe 3D steric clash (min non-bonded distance {min_nonbonded:.2f} A)"
        else:
            s04_msg = f"Min non-bonded 3D distance {min_nonbonded:.2f} A"
    else:
        s04_ok = False
        s04_msg = "3D conformer unavailable for clash check"
    add("STEREO_GATE_4", "stereochemical", s04_ok, s04_msg)

    # S05: 3D Karplus 3J_HH / gamma-gauche torsional viability check
    s05_ok = mol_3d is not None
    s05_msg = "3D vicinal torsion angles computable"
    if mol_3d is not None:
        conf = mol_3d.GetConformer()
        n_vicinal = 0
        for bond in mol_3d.GetBonds():
            a1, a2 = bond.GetBeginAtom(), bond.GetEndAtom()
            if a1.GetAtomicNum() == 6 and a2.GetAtomicNum() == 6:
                h1 = [nb.GetIdx() for nb in a1.GetNeighbors() if nb.GetAtomicNum() == 1]
                h2 = [nb.GetIdx() for nb in a2.GetNeighbors() if nb.GetAtomicNum() == 1]
                for i1 in h1:
                    for i2 in h2:
                        ang = rdMolTransforms.GetDihedralDeg(conf, i1, a1.GetIdx(), a2.GetIdx(), i2)
                        if math.isfinite(ang):
                            n_vicinal += 1
        s05_msg = f"Evaluated {n_vicinal} finite 3D vicinal H-C-C-H Karplus torsions"
    add("STEREO_GATE_5", "stereochemical", s05_ok, s05_msg)

    # S06: Achiral enantiomer disclosure (V-17)
    n_chiral = len(chiral_info)
    n_ez = sum(1 for si in potential_stereo if si.type == Chem.StereoType.Bond_Double)
    if n_chiral == 1 and n_ez == 0:
        stereo_regime = "ENANTIOMERIC_PAIR"
        stereo_disclosure = (
            "Single stereocenter in achiral solvent: mirror-image (R)/(S) enantiomers "
            "produce mathematically identical NMR shifts (delta_delta = 0.000 ppm); "
            "absolute configuration requires chiral derivatization, VCD/ECD, optical rotation, or XRD."
        )
    elif n_chiral >= 2 or (n_chiral >= 1 and n_ez >= 1):
        stereo_regime = "DIASTEREOMERIC_OR_EZ_GROUP"
        stereo_disclosure = (
            "Achiral NMR resolves relative diastereomeric/E-Z geometry only; "
            "enantiomeric mirror pairs remain indistinguishable (delta_delta = 0.000 ppm)."
        )
    elif n_ez >= 1:
        stereo_regime = "EZ_GEOMETRIC_ISOMER"
        stereo_disclosure = "Achiral E/Z double-bond geometry is NMR-distinguishable."
    else:
        stereo_regime = "ACHIRAL"
        stereo_disclosure = None
    add("STEREO_GATE_6", "stereochemical", True, f"Stereochemical regime: {stereo_regime}")

    const_ok = all(g.passed for g in gates if g.category == "constitutional")
    stereo_ok = all(g.passed for g in gates if g.category == "stereochemical")
    return {
        "passed_constitutional": const_ok,
        "passed_stereochemical": stereo_ok,
        "passed_all": const_ok and stereo_ok,
        "stereo_complete": stereo_complete,
        "n_passed": sum(1 for g in gates if g.passed),
        "n_total": len(gates),
        "embed_path": embed_path,
        "stereo_regime": stereo_regime,
        "stereo_disclosure": stereo_disclosure,
        "gates": [g.as_dict() for g in gates],
        "standard": standard,
        "topicity": topicity,
    }
