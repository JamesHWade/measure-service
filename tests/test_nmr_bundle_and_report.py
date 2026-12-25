"""Tests for atomic NMR evidence bundle import, HTML report export MCP tools, Boltzmann NOESY, and stereoisomer critic (#154)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from measure_service import nmr_sessions, server
from measure_service.storage import connect


def _synthetic_1d_entry(
    nucleus: str, specimen_id: str, peak_ppms: list[float], solvent: str = "CDCl3"
) -> dict:
    lo = min(peak_ppms) - 1.0
    hi = max(peak_ppms) + 1.0
    n = 201
    ppm = [hi - (hi - lo) * i / (n - 1) for i in range(n)]
    gamma = 0.03 if nucleus == "1H" else 0.15
    intensity = [sum(1.0 / (1.0 + ((x - c) / gamma) ** 2) for c in peak_ppms) for x in ppm]
    return {
        "title": f"Synthetic {specimen_id} {nucleus}",
        "specimen_id": specimen_id,
        "nucleus": nucleus,
        "solvent": solvent,
        "frequency_mhz": 600.0 if nucleus == "1H" else 150.9,
        "ppm": ppm,
        "intensity": intensity,
        "excluded_intervals": [],
        "processing_settings": {"source_package": "measure"},
        "source_sha256": ("a" if nucleus == "1H" else "b") * 64,
        "parser_declaration": {"parser": "measure_read_bruker_fid", "version": "0.1.0"},
    }


def _synthetic_2d_entry(specimen_id: str, solvent: str = "CDCl3") -> dict:
    return {
        "title": f"Synthetic {specimen_id} 2D HSQC",
        "specimen_id": specimen_id,
        "aliquot_id": "aliquot-01",
        "material_label": "Ethyl Acetate",
        "experiment": "HSQC",
        "f2_nucleus": "1H",
        "f1_nucleus": "13C",
        "sign_convention": "edited_ch_pos_ch2_neg",
        "solvent": solvent,
        "f2_freq_mhz": 600.0,
        "f1_freq_mhz": 150.9,
        "status": "acquired",
        "cross_peaks": [
            {"f2_ppm": 4.12, "f1_ppm": 60.4, "sign": -1},
            {"f2_ppm": 2.05, "f1_ppm": 21.0, "sign": +1},
            {"f2_ppm": 1.26, "f1_ppm": 14.2, "sign": +1},
        ],
        "source_sha256": "c" * 64,
        "parser_declaration": {"parser": "measure_read_bruker_2d"},
    }


def test_import_evidence_bundle_validation_and_atomicity(tmp_path, monkeypatch):
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "data"))
    connect().close()
    owner = "local"

    # Reject empty bundle
    with pytest.raises(ValidationError, match="at least one 1D spectrum or 2D plane"):
        nmr_sessions.NMRImportEvidenceBundleRequest(specimen_id="spec-empty")

    # Reject simulated flag
    with pytest.raises(ValidationError):
        nmr_sessions.NMRImportEvidenceBundleRequest.model_validate(
            {
                "schema": "measure-nmr-evidence/1",
                "observed_measurement": False,
                "specimen_id": "spec-1",
                "planes_2d": [_synthetic_2d_entry("spec-1")],
            }
        )

    # Reject invalid bundle_sha256
    with pytest.raises(ValidationError):
        nmr_sessions.NMRImportEvidenceBundleRequest.model_validate(
            {
                "schema": "measure-nmr-evidence/1",
                "observed_measurement": True,
                "specimen_id": "spec-1",
                "planes_2d": [_synthetic_2d_entry("spec-1")],
                "bundle_sha256": "not-a-sha256",
            }
        )

    # Reject nucleus key mismatch ("1H" holding a "13C" spectrum)
    bad_nuc = _synthetic_1d_entry("13C", "spec-1", [60.4, 21.0])
    with pytest.raises(ValidationError, match="mismatched nucleus"):
        nmr_sessions.NMRImportEvidenceBundleRequest.model_validate(
            {
                "schema": "measure-nmr-evidence/1",
                "observed_measurement": True,
                "specimen_id": "spec-1",
                "spectra_1d": {"1H": bad_nuc},
            }
        )

    # Reject nested specimen_id mismatch on 1D or 2D entries
    with pytest.raises(ValidationError, match="specimen_id"):
        nmr_sessions.NMRImportEvidenceBundleRequest.model_validate(
            {
                "schema": "measure-nmr-evidence/1",
                "observed_measurement": True,
                "specimen_id": "spec-A",
                "spectra_1d": {"1H": _synthetic_1d_entry("1H", "spec-B", [2.05])},
            }
        )
    with pytest.raises(ValidationError, match="specimen_id"):
        nmr_sessions.NMRImportEvidenceBundleRequest.model_validate(
            {
                "schema": "measure-nmr-evidence/1",
                "observed_measurement": True,
                "specimen_id": "spec-A",
                "planes_2d": [_synthetic_2d_entry("spec-B")],
            }
        )

    # Atomicity: if 13C automatic peak extraction exceeds MAX_13C_PEAKS=256, NEITHER
    # the valid 2D plane NOR any 1D spectrum may be persisted in SQLite.
    n_pts = 1501
    ppm_crowded = [150.0 - 0.1 * i for i in range(n_pts)]
    int_crowded = [1.0 if (i % 5 == 2 and i < 1400) else 0.0 for i in range(n_pts)]
    bad_bundle = nmr_sessions.NMRImportEvidenceBundleRequest.model_validate(
        {
            "schema": "measure-nmr-evidence/1",
            "observed_measurement": True,
            "specimen_id": "spec-atomic",
            "spectra_1d": {
                "13C": {
                    "title": "Crowded 13C",
                    "specimen_id": "spec-atomic",
                    "nucleus": "13C",
                    "solvent": "CDCl3",
                    "frequency_mhz": 150.9,
                    "ppm": ppm_crowded,
                    "intensity": int_crowded,
                }
            },
            "planes_2d": [_synthetic_2d_entry("spec-atomic")],
        }
    )
    with pytest.raises(ValueError, match="exceeding"):
        nmr_sessions.import_nmr_evidence_bundle(owner, bad_bundle)

    with connect() as con:
        tbls = {
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "nmr_2d_planes" in tbls:
            assert con.execute("SELECT COUNT(*) FROM nmr_2d_planes").fetchone()[0] == 0
        if "nmr_1d_spectra" in tbls:
            assert con.execute("SELECT COUNT(*) FROM nmr_1d_spectra").fetchone()[0] == 0


@pytest.mark.nmr_backend
def test_mcp_bundle_import_verify_and_export_report_end_to_end(tmp_path, monkeypatch):
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")

    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "data"))
    connect().close()
    ctx_local = SimpleNamespace(request_context=SimpleNamespace(request=None))

    bundle_dict = {
        "schema": "measure-nmr-evidence/1",
        "observed_measurement": True,
        "specimen_id": "spec-ea-bundle",
        "material_label": "Ethyl Acetate Lot 7",
        "spectra_1d": {
            "1H": _synthetic_1d_entry("1H", "spec-ea-bundle", [4.12, 2.05, 1.26]),
            "13C": _synthetic_1d_entry("13C", "spec-ea-bundle", [171.1, 60.4, 21.0, 14.2]),
        },
        "planes_2d": [_synthetic_2d_entry("spec-ea-bundle")],
        "bundle_sha256": "d" * 64,
    }

    imported = asyncio.run(
        server.measurement_nmr_import_evidence_bundle(
            nmr_sessions.NMRImportEvidenceBundleRequest.model_validate(bundle_dict),
            ctx_local,
        )
    )
    assert imported["evidence_kind"] == "nmr_evidence_bundle_import"
    assert imported["observed_measurement"] is True
    assert imported["source_bundle_sha256"] == "d" * 64
    assert imported["n_spectra_1d"] == 2
    assert imported["n_planes_2d"] == 1
    spec_1h_id = imported["spectra_1d"]["1H"]["spectrum_id"]
    spec_13c_id = imported["spectra_1d"]["13C"]["spectrum_id"]
    plane_id = imported["planes_2d"][0]["plane_id"]

    # Inspect a 1D window on the imported 1H spectrum
    win = asyncio.run(
        server.measurement_nmr_inspect_window(
            nmr_sessions.NMRInspectWindowRequest(
                spectrum_id=spec_1h_id, ppm_lo=3.9, ppm_hi=4.3, deconvolve=True, max_components=2
            ),
            ctx_local,
        )
    )
    win_id = win["inspection_id"]

    # Run 1D verification + pairwise comparison linked to the imported spectra
    ev_1d = asyncio.run(
        server.measurement_nmr_verify_candidates(
            nmr_sessions.NMRVerifyRequest(
                title="EA Bundle 1D Verification",
                formula="C4H8O2",
                solvent="CDCl3",
                spectrum_1h_id=spec_1h_id,
                spectrum_13c_id=spec_13c_id,
                candidates=[
                    nmr_sessions.NMRCandidateInput(label="ethyl_acetate", structure="CCOC(=O)C"),
                    nmr_sessions.NMRCandidateInput(
                        label="methyl_propionate", structure="CCC(=O)OC"
                    ),
                ],
                engine="physics_fallback",
            ),
            ctx_local,
        )
    )
    cmp_rec = asyncio.run(
        server.measurement_nmr_compare_isomers(
            nmr_sessions.NMRCompareRequest(
                structure_a="CCOC(=O)C",
                structure_b="CCC(=O)OC",
                formula="C4H8O2",
                solvent="CDCl3",
                experimental_1h_peaks=[
                    nmr_sessions.NMR1HPeak(shift_ppm=4.12),
                    nmr_sessions.NMR1HPeak(shift_ppm=2.05),
                    nmr_sessions.NMR1HPeak(shift_ppm=1.26),
                ],
                experimental_13c_peaks=[171.1, 60.4, 21.0, 14.2],
                session_id=ev_1d["session_id"],
            ),
            ctx_local,
        )
    )

    # Export offline HTML report via MCP tool for the 1D evaluation + comparison + window
    rep_1d = asyncio.run(
        server.measurement_nmr_export_report(
            nmr_sessions.NMRExportReportRequest(
                evaluation_id=ev_1d["evaluation_id"],
                comparison_id=cmp_rec["comparison_id"],
                window_inspection_ids=[win_id],
                title="EA 1D Bundle Audit Report",
            ),
            ctx_local,
        )
    )
    assert rep_1d["evidence_kind"] == "nmr_verification_report"
    assert rep_1d["observed_measurement"] is False
    assert rep_1d["evaluation_kind"] == "nmr_verification"
    assert rep_1d["report_sha256"] == hashlib.sha256(rep_1d["html"].encode("utf-8")).hexdigest()
    assert rep_1d["html_bytes"] == len(rep_1d["html"].encode("utf-8"))
    assert "EA 1D Bundle Audit Report" in rep_1d["html"]
    assert "Measured 1H Window" in rep_1d["html"]
    assert "Pairwise rdFMCS Localized Divergence Audit" in rep_1d["html"]
    assert spec_1h_id in rep_1d["html"]
    assert "http://" not in rep_1d["html"] and "https://" not in rep_1d["html"]

    # Run multimodal verification using the imported 1H + 13C + 2D plane and export its HTML report
    ev_mm = asyncio.run(
        server.measurement_nmr_verify_multimodal(
            nmr_sessions.NMRVerifyMultimodalRequest(
                specimen_id="spec-ea-bundle",
                formula="C4H8O2",
                solvent="CDCl3",
                spectrum_1h_id=spec_1h_id,
                spectrum_13c_id=spec_13c_id,
                plane_2d_ids=[plane_id],
                candidates=[
                    nmr_sessions.NMRCandidateInput(label="ethyl_acetate", structure="CCOC(=O)C"),
                    nmr_sessions.NMRCandidateInput(
                        label="methyl_propionate", structure="CCC(=O)OC"
                    ),
                ],
                engine="physics_fallback",
            ),
            ctx_local,
        )
    )
    rep_mm = asyncio.run(
        server.measurement_nmr_export_report(
            nmr_sessions.NMRExportReportRequest(
                evaluation_id=ev_mm["evaluation_id"],
                window_inspection_ids=[win_id],
                title="EA Multimodal Audit Report",
            ),
            ctx_local,
        )
    )
    assert rep_mm["evaluation_kind"] == "nmr_multimodal_verification"
    assert rep_mm["specimen_id"] == "spec-ea-bundle"
    assert "Measured 2D HSQC Verification" in rep_mm["html"]
    assert plane_id in rep_mm["html"]
    assert json.dumps(rep_mm)

    # Security & lineage guards:
    # 1. Duplicate window_inspection_ids rejected
    with pytest.raises(ValidationError, match="duplicate"):
        nmr_sessions.NMRExportReportRequest(
            evaluation_id=ev_1d["evaluation_id"],
            window_inspection_ids=[win_id, win_id],
        )

    # 2. Another owner cannot export local's evaluation
    with pytest.raises(ValueError, match="not found"):
        nmr_sessions.export_nmr_report(
            "other-user",
            nmr_sessions.NMRExportReportRequest(evaluation_id=ev_1d["evaluation_id"]),
        )

    # 3. Unlinked spectrum window inspection rejected
    other_spec = nmr_sessions.register_1d_nmr_spectrum(
        "local",
        nmr_sessions.NMRRegister1DSpectrumRequest.model_validate(
            _synthetic_1d_entry("1H", "spec-other", [7.26])
        ),
    )
    other_win = nmr_sessions.inspect_1d_nmr_window(
        "local",
        nmr_sessions.NMRInspectWindowRequest(
            spectrum_id=other_spec["spectrum_id"], ppm_lo=7.0, ppm_hi=7.5
        ),
    )
    with pytest.raises(ValueError, match="not linked to this evaluation"):
        nmr_sessions.export_nmr_report(
            "local",
            nmr_sessions.NMRExportReportRequest(
                evaluation_id=ev_1d["evaluation_id"],
                window_inspection_ids=[other_win["inspection_id"]],
            ),
        )

    # 4. Inline-only evaluation (no linked spectra) rejects attaching a measured window
    ev_inline = nmr_sessions.verify_and_record_nmr_session(
        "local",
        nmr_sessions.NMRVerifyRequest(
            formula="C4H8O2",
            solvent="CDCl3",
            experimental_13c_peaks=[171.1, 60.4, 21.0, 14.2],
            candidates=[
                nmr_sessions.NMRCandidateInput(label="ethyl_acetate", structure="CCOC(=O)C")
            ],
        ),
    )
    with pytest.raises(ValueError, match="without linked 1D spectrum"):
        nmr_sessions.export_nmr_report(
            "local",
            nmr_sessions.NMRExportReportRequest(
                evaluation_id=ev_inline["evaluation_id"],
                window_inspection_ids=[win_id],
            ),
        )

    # 5. Comparison linkage checks across 1D and multimodal evaluations:
    #    - Session-bound comparison from session A cannot be attached to a multimodal export
    with pytest.raises(ValueError, match="bound to 1D session"):
        nmr_sessions.export_nmr_report(
            "local",
            nmr_sessions.NMRExportReportRequest(
                evaluation_id=ev_mm["evaluation_id"],
                comparison_id=cmp_rec["comparison_id"],
            ),
        )

    #    - Standalone comparison (session_id=None) cannot be attached to a 1D session export
    cmp_standalone_match = nmr_sessions.compare_and_record_nmr_isomers(
        "local",
        nmr_sessions.NMRCompareRequest(
            structure_a="CCOC(=O)C",
            structure_b="CCC(=O)OC",
            formula="C4H8O2",
            solvent="CDCl3",
            experimental_1h_peaks=[
                nmr_sessions.NMR1HPeak(shift_ppm=p["shift_ppm"])
                for p in imported["spectra_1d"]["1H"]["initial_revision"]["peaks"]
            ],
            experimental_13c_peaks=list(imported["spectra_1d"]["13C"]["initial_revision"]["peaks"]),
        ),
    )
    with pytest.raises(ValueError, match="belongs to session"):
        nmr_sessions.export_nmr_report(
            "local",
            nmr_sessions.NMRExportReportRequest(
                evaluation_id=ev_1d["evaluation_id"],
                comparison_id=cmp_standalone_match["comparison_id"],
            ),
        )

    #    - Standalone comparison with unrelated candidates/peaks is rejected for multimodal export
    cmp_unrelated = nmr_sessions.compare_and_record_nmr_isomers(
        "local",
        nmr_sessions.NMRCompareRequest(
            structure_a="CC(=O)Oc1ccccc1C(=O)O",
            structure_b="CC(=O)Oc1ccc(C(=O)O)cc1",
            formula="C9H8O4",
            solvent="CDCl3",
            experimental_13c_peaks=[170.2, 169.8, 151.1],
        ),
    )
    with pytest.raises(ValueError, match="not present in the multimodal evaluation leaderboard"):
        nmr_sessions.export_nmr_report(
            "local",
            nmr_sessions.NMRExportReportRequest(
                evaluation_id=ev_mm["evaluation_id"],
                comparison_id=cmp_unrelated["comparison_id"],
            ),
        )

    #    - Matching standalone comparison (same engine, solvent, 1D peaks, and candidates) succeeds
    rep_mm_cmp = nmr_sessions.export_nmr_report(
        "local",
        nmr_sessions.NMRExportReportRequest(
            evaluation_id=ev_mm["evaluation_id"],
            comparison_id=cmp_standalone_match["comparison_id"],
        ),
    )
    assert "Pairwise rdFMCS Localized Divergence Audit" in rep_mm_cmp["html"]


@pytest.mark.nmr_backend
def test_boltzmann_r6_noesy_and_stereoisomer_critic_prioritization():
    Chem = pytest.importorskip("rdkit.Chem")
    from rdkit.Geometry import Point3D

    from measure_methods.nmr.elucidator import (
        diagnose_candidate_residuals,
        propose_structural_refinements,
    )
    from measure_methods.nmr.forward import _synthesize_2d_correlations
    from measure_methods.nmr.gates import perceive_topicity

    # 1. Exact <r^-6>^(-1/6) Boltzmann NOESY averaging across two conformers:
    #    Two non-equivalent protons separated by 2.0 A in conf 0 (w=0.5) and 6.0 A in conf 1 (w=0.5)
    #    yield r_eff = (0.5 * 2^-6 + 0.5 * 6^-6)^(-1/6) ~= 2.244 A (well below 4.0 A cutoff),
    #    whereas an unweighted arithmetic average would be 4.0 A and conf 1 alone is 6.0 A.
    mol = Chem.AddHs(Chem.MolFromSmiles("C=CCl"))
    mol_no_h = Chem.RemoveHs(mol)
    top = perceive_topicity(mol_no_h, solvent=None)
    h_idxs = [a.GetIdx() for a in mol.GetAtoms() if a.GetAtomicNum() == 1]
    assert len(h_idxs) == 3

    c0 = Chem.Conformer(mol.GetNumAtoms())
    c1 = Chem.Conformer(mol.GetNumAtoms())
    for idx in range(mol.GetNumAtoms()):
        c0.SetAtomPosition(idx, Point3D(0.0, 0.0, 0.0))
        c1.SetAtomPosition(idx, Point3D(0.0, 0.0, 0.0))
    # Place H0 at origin, H1 at x=2.0 (conf 0) / x=6.0 (conf 1), H2 far away at y=10.0
    c0.SetAtomPosition(h_idxs[0], Point3D(0.0, 0.0, 0.0))
    c0.SetAtomPosition(h_idxs[1], Point3D(2.0, 0.0, 0.0))
    c0.SetAtomPosition(h_idxs[2], Point3D(0.0, 10.0, 0.0))
    c1.SetAtomPosition(h_idxs[0], Point3D(0.0, 0.0, 0.0))
    c1.SetAtomPosition(h_idxs[1], Point3D(6.0, 0.0, 0.0))
    c1.SetAtomPosition(h_idxs[2], Point3D(0.0, 10.0, 0.0))
    cid0 = mol.AddConformer(c0, assignId=True)
    cid1 = mol.AddConformer(c1, assignId=True)

    h_shift_by_atom = {h_idxs[0]: 6.2, h_idxs[1]: 5.5, h_idxs[2]: 5.3}
    h_group_by_atom = {h_idxs[0]: "H_0", h_idxs[1]: "H_1", h_idxs[2]: "H_2"}
    c_idxs = [a.GetIdx() for a in mol.GetAtoms() if a.GetAtomicNum() == 6]
    c_shift_by_atom = {c_idxs[0]: 125.0, c_idxs[1]: 117.0}
    c_group_by_atom = {c_idxs[0]: "C_0", c_idxs[1]: "C_1"}

    corr = _synthesize_2d_correlations(
        mol,
        top,
        h_shift_by_atom,
        c_shift_by_atom,
        h_group_by_atom,
        c_group_by_atom,
        None,
        weighted_confs=[(cid0, 0.5), (cid1, 0.5)],
    )
    expected_r = (0.5 * (2.0**-6) + 0.5 * (6.0**-6)) ** (-1.0 / 6.0)
    assert len(corr["noesy"]) == 1
    assert math.isclose(corr["noesy"][0]["distance_angstrom"], expected_r, abs_tol=1e-3)

    # 2. Diastereomers of (-)-menthol are proposed strictly ahead of its mirror-image enantiomer
    menthol = "C[C@@H]1CC[C@@H](C(C)C)[C@H](O)C1"
    enantiomer_menthol = "C[C@H]1CC[C@H](C(C)C)[C@@H](O)C1"
    neomenthol = "C[C@@H]1CC[C@@H](C(C)C)[C@@H](O)C1"
    diag_m = diagnose_candidate_residuals(
        menthol,
        solvent_name="CDCl3",
        formula="C10H20O",
        experimental_1h_peaks=[{"shift_ppm": 3.41, "multiplicity": "m"}],
        experimental_13c_peaks=[71.5, 50.1, 45.1, 34.6, 31.6, 25.8, 23.2, 22.2, 21.0, 16.1],
        measured_2d_planes=[
            {
                "plane_id": "noesy_conflict",
                "experiment": "NOESY",
                "sign_convention": "phase_sensitive",
                "status": "acquired",
                "cross_peaks": [{"f2_ppm": 3.41, "f1_ppm": 9.80}],  # unmatched NOESY peak
            }
        ],
    )
    assert diag_m["actionable_hypotheses"][0]["operator"] == "stereoisomer_enumeration"
    assert diag_m["actionable_hypotheses"][0]["priority"] == 0

    props = propose_structural_refinements(
        menthol, formula="C10H20O", diagnosis=diag_m, max_proposals=16
    )
    stereo_props = [p for p in props if p["mutation_operator"] == "stereoisomer_enumeration"]
    assert len(stereo_props) >= 4
    ik_neo = Chem.MolToInchiKey(Chem.MolFromSmiles(neomenthol))
    ik_enant = Chem.MolToInchiKey(Chem.MolFromSmiles(enantiomer_menthol))
    neo_pos = next(i for i, p in enumerate(stereo_props) if p["inchikey_27"] == ik_neo)
    enant_pos = next(i for i, p in enumerate(stereo_props) if p["inchikey_27"] == ik_enant)
    assert neo_pos < enant_pos

    # 3. Cyclic ketone carbonyl slide proposes camphor from epicamphor in one step
    epicamphor = "CC1(C)[C@@H]2CC[C@@]1(C)CC2=O"
    camphor_ik14 = Chem.MolToInchiKey(Chem.MolFromSmiles("CC1(C)[C@@H]2CC[C@@]1(C)C(=O)C2")).split(
        "-"
    )[0]
    cam_props = propose_structural_refinements(epicamphor, formula="C10H16O", max_proposals=24)
    assert any(p["inchikey_14"] == camphor_ik14 for p in cam_props)

    # 4. Mislow-Raban point-group topicity splits diastereotopic geminal methyls in chiral
    #    molecules (menthol, camphor, borneol, valine) while merging enantiotopic mirror
    #    pairs across symmetric rings (1,4-disubstituted cyclohexanes, cis-1,2-dimethyl-
    #    cyclohexane, meso-2,3-butanediol) and keeping 3-fold rotating tert-butyl pooled.
    assert perceive_topicity(Chem.MolFromSmiles(menthol))["n_c_groups"] == 10
    assert (
        perceive_topicity(Chem.MolFromSmiles("CC1(C)[C@@H]2CC[C@@]1(C)C(=O)C2"))["n_c_groups"] == 10
    )
    assert (
        perceive_topicity(Chem.MolFromSmiles("CC1(C)[C@@H]2CC[C@@]1(C)[C@@H](O)C2"))["n_c_groups"]
        == 10
    )
    assert perceive_topicity(Chem.MolFromSmiles("CC(C)[C@@H](N)C(=O)O"))["n_c_groups"] == 5
    assert perceive_topicity(Chem.MolFromSmiles("CC(C)O"))["n_c_groups"] == 2
    assert perceive_topicity(Chem.MolFromSmiles("CC(C)(C)[C@H]1CC[C@H](O)CC1"))["n_c_groups"] == 6
    assert perceive_topicity(Chem.MolFromSmiles("CC(C)(C)[C@H]1CC[C@@H](O)CC1"))["n_c_groups"] == 6
    assert perceive_topicity(Chem.MolFromSmiles("C[C@H]1CC[C@@H](C)CC1"))["n_c_groups"] == 3
    assert perceive_topicity(Chem.MolFromSmiles("C[C@H]1CCCC[C@@H]1C"))["n_c_groups"] == 4
    assert perceive_topicity(Chem.MolFromSmiles("C[C@@H](O)[C@H](O)C"))["n_c_groups"] == 2

    # 3D CIP mirror pairing on trans-4-tert-butylcyclohexanol pairs axial-with-axial
    # and equatorial-with-equatorial across symmetry-equivalent C2/C6 and C3/C5 carbons.
    import numpy as np

    from measure_methods.nmr.forward import generate_boltzmann_conformers

    tbu_mol = Chem.MolFromSmiles("CC(C)(C)[C@H]1CC[C@H](O)CC1")
    tbu_mh, tbu_confs, _ = generate_boltzmann_conformers(tbu_mol, n_conformers=4)
    tbu_top = perceive_topicity(tbu_mol, mol_h_3d=tbu_mh, conf_id=tbu_confs[0][0])
    assert tbu_top["n_c_groups"] == 6
    tbu_conf = tbu_mh.GetConformer(tbu_confs[0][0])
    ring_atoms = tbu_mh.GetRingInfo().AtomRings()[0]
    ring_pts = np.array([list(tbu_conf.GetAtomPosition(i)) for i in ring_atoms])
    _, _, vh = np.linalg.svd(ring_pts - ring_pts.mean(axis=0))
    ring_normal = vh[-1]
    diast_groups = [g for g in tbu_top["h_groups"] if g["diastereotopic"]]
    assert len(diast_groups) == 4
    for grp in diast_groups:
        orientations = set()
        for h_i in grp["atom_indices"]:
            p_i = tbu_mh.GetAtomWithIdx(h_i).GetNeighbors()[0].GetIdx()
            vec = np.array(list(tbu_conf.GetAtomPosition(h_i))) - np.array(
                list(tbu_conf.GetAtomPosition(p_i))
            )
            cos_ang = abs(float(np.dot(vec, ring_normal)) / float(np.linalg.norm(vec)))
            orientations.add("AX" if cos_ang > 0.6 else "EQ")
        assert len(orientations) == 1

    # 5. Stereochemically complete seeds never emit flat stereo-erased E/Z duplicates,
    #    while achiral seeds (CCCCO) still generate chiral constitutional isomers (CCC(C)O).
    cis_anethole = "C/C=C\\c1ccc(OC)cc1"
    an_props = propose_structural_refinements(cis_anethole, formula="C10H12O", max_proposals=24)
    an_smiles = {p["structure"] for p in an_props}
    assert "CC=Cc1ccc(OC)cc1" not in an_smiles
    assert "C/C=C/c1ccc(OC)cc1" in an_smiles
    but_props = propose_structural_refinements("CCCCO", formula="C4H10O", max_proposals=24)
    assert any(p["structure"] == "CCC(C)O" for p in but_props)

    # 6. Moving a substituent off a bracketed chiral ring carbon clears explicit-H/radical
    #    flags so carvone is cleanly proposed from its C4-isopropenyl regioisomer.
    carv_seed = "C=C(C)[C@@H]1C=C(C)C(=O)CC1"
    carv_ik14 = Chem.MolToInchiKey(Chem.MolFromSmiles("C=C(C)[C@@H]1CC=C(C)C(=O)C1")).split("-")[0]
    carv_props = propose_structural_refinements(carv_seed, formula="C10H14O", max_proposals=32)
    assert any(p["inchikey_14"] == carv_ik14 for p in carv_props)


@pytest.mark.nmr_backend
def test_live_r_measure_export_bundle_imports_into_mcp_atomically(tmp_path, monkeypatch):
    """Cross-repo contract test: real R measure::measure_export_nmr_evidence() -> Python MCP import."""
    import shutil
    import subprocess
    from pathlib import Path

    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    rscript = shutil.which("Rscript")
    measure_repo = Path(__file__).resolve().parents[2] / "measure"
    if rscript is None or not (measure_repo / "DESCRIPTION").is_file():
        pytest.skip("Rscript or sibling measure repo not available in this environment")

    bundle_path = tmp_path / "live_ibuprofen_hsqc.json"
    r_code = (
        f"pkgload::load_all({str(measure_repo)!r}, quiet = TRUE); "
        "hsqc_dir <- system.file('extdata', 'ibuprofen-bruker-hsqc', package = 'measure'); "
        "pl <- measure_read_bruker_2d(hsqc_dir, sample_id = 'ibu', injection_id = 'e1', "
        "source_id = 'bruker-hsqc', experiment = 'HSQC', sign_convention = 'edited_ch_neg_ch2_pos'); "
        f"measure_export_nmr_evidence(specimen_id = 'spec-r-ibu', planes_2d = pl, "
        f"aliquot_id = 'aliquot-r', material_label = 'Ibuprofen Bruker', path = {str(bundle_path)!r})"
    )
    proc = subprocess.run([rscript, "-e", r_code], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        pytest.skip(f"Sibling R measure package could not be loaded: {proc.stderr.strip()[:200]}")

    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "data"))
    connect().close()

    raw_bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    imported = nmr_sessions.import_nmr_evidence_bundle(
        "local",
        nmr_sessions.NMRImportEvidenceBundleRequest.model_validate(raw_bundle),
    )
    assert imported["schema"] == "measure-nmr-evidence/1"
    assert imported["specimen_id"] == "spec-r-ibu"
    assert imported["source_bundle_sha256"] == raw_bundle["bundle_sha256"]
    assert imported["n_planes_2d"] == 1
    assert imported["planes_2d"][0]["sign_convention"] == "edited_ch_neg_ch2_pos"
    assert imported["planes_2d"][0]["n_cross_peaks"] >= 5
