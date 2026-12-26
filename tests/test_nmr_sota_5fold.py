"""Tests for the pure-PyTorch 3D SE(3)-equivariant sota_5fold NMRNet adapter (#150)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from measure_methods.nmr.forward import simulate_nmr_1d_2d
from measure_methods.nmr.isolation import audit_no_network_or_db_imports
from measure_methods.nmr.nmrnet import (
    NMRNET_MANIFEST_SCHEMA,
    _build_unimat_module,
    inspect_sota_5fold_checkpoints,
    inspect_sota_10fold_checkpoints,
)
from measure_methods.nmr.scoring import verify_candidate_pool
from measure_methods.nmr.solvents import resolve_solvent
from measure_service import nmr_worker


def _write_synthetic_nmrnet_dir(root: Path, *, include_all: bool = False) -> Path:
    """Create a tiny valid 2-fold weights_only=True UniMat checkpoint bundle in tmp_path."""
    import torch

    root.mkdir(parents=True, exist_ok=True)
    vocab = ["[PAD]", "[CLS]", "[SEP]", "[UNK]", "C", "N", "O", "S", "H", "Cl", "F"]
    dict_path = root / "mol_dict.txt"
    dict_path.write_text("\n".join(vocab) + "\n", encoding="utf-8")
    dict_sha = hashlib.sha256(dict_path.read_bytes()).hexdigest()
    vocab_size = len(vocab) + 1  # includes [MASK]

    specs: list[tuple[str, float, float]] = [("H", 4.5, 2.0), ("C", 65.0, 40.0)]
    if include_all:
        specs.append(("All", 40.0, 25.0))

    ensembles: dict[str, dict] = {}
    for nuc, mean_val, scale_val in specs:
        nuc_dir = root / nuc
        nuc_dir.mkdir(parents=True, exist_ok=True)
        folds_meta = {}
        for fold_idx, seed in enumerate((11, 29)):
            torch.manual_seed(seed)
            model = _build_unimat_module(
                torch,
                vocab_size=vocab_size,
                embed_dim=16,
                ffn_embed_dim=32,
                attention_heads=4,
                encoder_layers=2,
                gaussian_k=128,
                node_head_name="nmr_head",
                padding_idx=0,
            )
            sd = {k: v.detach().half() for k, v in model.state_dict().items()}
            pt_file = nuc_dir / f"fold_{fold_idx}.pt"
            torch.save(sd, pt_file)
            folds_meta[str(fold_idx)] = {
                "file": f"{nuc}/fold_{fold_idx}.pt",
                "n_tensors": len(sd),
                "dtype": "float16",
                "encoder_layers": 2,
                "node_head_name": "nmr_head",
                "sha256": hashlib.sha256(pt_file.read_bytes()).hexdigest(),
            }
        ensembles[nuc] = {
            "scaler_file": f"{nuc}/scaler.json",
            "mean": [mean_val],
            "scale": [scale_val],
            "folds": folds_meta,
        }

    manifest = {
        "schema": NMRNET_MANIFEST_SCHEMA,
        "zenodo_record_id": "synthetic-unit-test",
        "zenodo_doi": "10.5281/zenodo.synthetic",
        "dict_file": "mol_dict.txt",
        "dict_sha256": dict_sha,
        "ensembles": ensembles,
    }
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return root


def test_nmrnet_module_preserves_blind_ast_isolation_and_fails_closed_when_unconfigured(
    tmp_path, monkeypatch
):
    assert audit_no_network_or_db_imports() == []

    monkeypatch.delenv("MEASURE_NMR_CHECKPOINT_DIR", raising=False)
    st = inspect_sota_5fold_checkpoints()
    assert st.available is False
    assert "MEASURE_NMR_CHECKPOINT_DIR" in st.reason

    # Non-existent or empty checkpoint directory fails closed (no silent fallback)
    monkeypatch.setenv("MEASURE_NMR_CHECKPOINT_DIR", str(tmp_path / "empty"))
    st2 = inspect_sota_5fold_checkpoints()
    assert st2.available is False
    with pytest.raises(RuntimeError, match="refusing silent fallback"):
        simulate_nmr_1d_2d("CCO", engine="sota_5fold")


@pytest.mark.nmr_backend
def test_pure_pytorch_sota_5fold_forward_and_epistemic_uncertainty(tmp_path, monkeypatch):
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    pytest.importorskip("torch")

    ckpt_dir = _write_synthetic_nmrnet_dir(tmp_path / "nmrnet")
    monkeypatch.setenv("MEASURE_NMR_CHECKPOINT_DIR", str(ckpt_dir))
    monkeypatch.setenv("MEASURE_NMR_DEVICE", "cpu")

    st = inspect_sota_5fold_checkpoints()
    assert st.available is True
    assert st.device == "cpu"
    assert st.ensembles["H"]["n_folds"] == 2
    assert st.ensembles["C"]["n_folds"] == 2

    caps = nmr_worker._capabilities()
    assert caps["sota_5fold_available"] is True
    assert caps["sota_5fold_checkpoints"]["device"] == "cpu"
    assert caps["blind_isolation_audit_clean"] is True

    solv, _ = resolve_solvent("CDCl3")
    sim = simulate_nmr_1d_2d("CCO", solvent=solv, engine="sota_5fold", include_2d=True)
    assert sim["engine"] == "sota_5fold"
    assert sim["neural_metadata"]["n_folds_1h"] == 2
    assert sim["neural_metadata"]["n_folds_13c"] == 2
    assert sim["neural_metadata"]["device"] == "cpu"
    assert len(sim["predicted_1h"]) >= 2
    assert len(sim["predicted_13c"]) == 2
    # 2-fold ensemble produces finite non-negative epistemic uncertainty per resonance
    assert all(
        "epistemic_std_ppm" in g and g["epistemic_std_ppm"] >= 0.0 for g in sim["predicted_1h"]
    )
    assert all(
        "epistemic_std_ppm" in g and g["epistemic_std_ppm"] >= 0.0 for g in sim["predicted_13c"]
    )
    assert sim["correlations_2d"] is not None
    assert len(sim["correlations_2d"]["hsqc"]) >= 2

    # End-to-end blind candidate verification runs cleanly under engine="sota_5fold"
    verdict = verify_candidate_pool(
        formula="C2H6O",
        solvent_name="CDCl3",
        experimental_1h_peaks=[
            {"shift_ppm": 3.70, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 1.24, "multiplicity": "t", "integral_h": 3.0},
        ],
        experimental_13c_peaks=[58.3, 18.4],
        candidates=[
            {"label": "ethanol", "structure": "CCO"},
            {"label": "dme", "structure": "COC"},
        ],
        engine="sota_5fold",
    )
    assert verdict["engine"] == "sota_5fold"
    assert len(verdict["leaderboard"]) == 2


@pytest.mark.nmr_backend
def test_sota_5fold_computes_epistemic_std_after_per_fold_symmetry_pooling(monkeypatch):
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")

    # Benzene has 6 equivalent carbons (0..5) and 6 equivalent hydrogens (6..11).
    # Two folds that permute atom-level shifts across equivalent atoms still agree
    # identically on the symmetry-pooled resonance shift -> epistemic_std_ppm == 0.0.
    fold_h = [
        {6: 6.0, 7: 8.0, 8: 6.0, 9: 8.0, 10: 6.0, 11: 8.0},
        {6: 8.0, 7: 6.0, 8: 8.0, 9: 6.0, 10: 8.0, 11: 6.0},
    ]
    fold_c = [
        {0: 120.0, 1: 136.0, 2: 120.0, 3: 136.0, 4: 120.0, 5: 136.0},
        {0: 136.0, 1: 120.0, 2: 136.0, 3: 120.0, 4: 136.0, 5: 120.0},
    ]

    monkeypatch.setattr(
        "measure_methods.nmr.forward._check_sota_5fold_available", lambda: (True, "mock")
    )
    monkeypatch.setattr(
        "measure_methods.nmr.forward.predict_mol_shifts_sota_5fold",
        lambda _mol_h, _confs: {
            "atom_h_shifts": {i: 7.0 for i in range(6, 12)},
            "atom_h_stds": {i: 1.0 for i in range(6, 12)},
            "fold_h_shifts": fold_h,
            "atom_c_shifts": {i: 128.0 for i in range(6)},
            "atom_c_stds": {i: 8.0 for i in range(6)},
            "fold_c_shifts": fold_c,
            "n_folds_1h": 2,
            "n_folds_13c": 2,
            "device": "cpu",
            "zenodo_doi": "10.5281/zenodo.synthetic",
        },
    )

    sim = simulate_nmr_1d_2d("c1ccccc1", engine="sota_5fold", include_2d=False)
    assert len(sim["predicted_1h"]) == 1
    assert sim["predicted_1h"][0]["shift_ppm"] == pytest.approx(7.0)
    assert sim["predicted_1h"][0]["epistemic_std_ppm"] == pytest.approx(0.0)
    assert len(sim["predicted_13c"]) == 1
    assert sim["predicted_13c"][0]["shift_ppm"] == pytest.approx(128.0)
    assert sim["predicted_13c"][0]["epistemic_std_ppm"] == pytest.approx(0.0)


@pytest.mark.nmr_backend
def test_sota_5fold_rejects_non_finite_neural_outputs_without_fallback(tmp_path, monkeypatch):
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    torch = pytest.importorskip("torch")

    ckpt_dir = _write_synthetic_nmrnet_dir(tmp_path / "nmrnet_nan")
    # Inject NaN into fold 0 of H head output bias and update its manifest digest so
    # digest verification passes and non-finite output rejection is exercised directly.
    pt_file = ckpt_dir / "H" / "fold_0.pt"
    sd = torch.load(pt_file, map_location="cpu", weights_only=True)
    sd["node_classification_heads.nmr_head.out_proj.bias"] = torch.tensor(
        [float("nan")], dtype=torch.float16
    )
    torch.save(sd, pt_file)
    manifest_path = ckpt_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["ensembles"]["H"]["folds"]["0"]["sha256"] = hashlib.sha256(
        pt_file.read_bytes()
    ).hexdigest()
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    monkeypatch.setenv("MEASURE_NMR_CHECKPOINT_DIR", str(ckpt_dir))
    monkeypatch.setenv("MEASURE_NMR_DEVICE", "cpu")

    with pytest.raises(RuntimeError, match="non-finite prediction.*refusing silent fallback"):
        simulate_nmr_1d_2d("CCO", engine="sota_5fold", include_2d=False)


@pytest.mark.nmr_backend
def test_sota_5fold_verifies_checkpoint_and_dict_sha256_before_loading(tmp_path, monkeypatch):
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    torch = pytest.importorskip("torch")

    # 1. Tampering with a checkpoint tensor while leaving manifest.json unchanged fails closed
    ckpt_tampered = _write_synthetic_nmrnet_dir(tmp_path / "nmrnet_tampered_pt")
    pt_file = ckpt_tampered / "H" / "fold_0.pt"
    sd = torch.load(pt_file, map_location="cpu", weights_only=True)
    sd["node_classification_heads.nmr_head.out_proj.bias"] = (
        sd["node_classification_heads.nmr_head.out_proj.bias"] + 1.0
    )
    torch.save(sd, pt_file)
    monkeypatch.setenv("MEASURE_NMR_CHECKPOINT_DIR", str(ckpt_tampered))
    monkeypatch.setenv("MEASURE_NMR_DEVICE", "cpu")

    st_bad_pt = inspect_sota_5fold_checkpoints()
    assert st_bad_pt.available is False
    assert "SHA-256 digest mismatch" in st_bad_pt.reason
    with pytest.raises(RuntimeError, match="SHA-256 digest mismatch"):
        simulate_nmr_1d_2d("CCO", engine="sota_5fold", include_2d=False)

    # 2. Tampering with mol_dict.txt also fails closed
    ckpt_bad_dict = _write_synthetic_nmrnet_dir(tmp_path / "nmrnet_tampered_dict")
    (ckpt_bad_dict / "mol_dict.txt").write_text("[PAD]\n[CLS]\n[SEP]\n[UNK]\nC\n", encoding="utf-8")
    monkeypatch.setenv("MEASURE_NMR_CHECKPOINT_DIR", str(ckpt_bad_dict))

    st_bad_dict = inspect_sota_5fold_checkpoints()
    assert st_bad_dict.available is False
    assert "SHA-256 digest mismatch" in st_bad_dict.reason
    with pytest.raises(RuntimeError, match="SHA-256 digest mismatch"):
        simulate_nmr_1d_2d("CCO", engine="sota_5fold", include_2d=False)

    # 3. Warm multi-candidate inference reuses stat-validated cached digests without
    #    rehashing every checkpoint file on each candidate simulation.
    from measure_methods.nmr import nmrnet as nmrnet_mod

    ckpt_warm = _write_synthetic_nmrnet_dir(tmp_path / "nmrnet_warm_cache")
    monkeypatch.setenv("MEASURE_NMR_CHECKPOINT_DIR", str(ckpt_warm))
    monkeypatch.setenv("MEASURE_NMR_DEVICE", "cpu")
    simulate_nmr_1d_2d("CCO", engine="sota_5fold", include_2d=False)

    hash_calls: list[Path] = []
    orig_hash = nmrnet_mod._hash_file_bytes

    def _counting_hash(path: Path) -> str:
        hash_calls.append(path)
        return orig_hash(path)

    monkeypatch.setattr(nmrnet_mod, "_hash_file_bytes", _counting_hash)
    simulate_nmr_1d_2d("CCCO", engine="sota_5fold", include_2d=False)
    simulate_nmr_1d_2d("CCCCO", engine="sota_5fold", include_2d=False)
    assert hash_calls == []


@pytest.mark.nmr_backend
def test_sota_5fold_persists_neural_checkpoint_identities_in_results_and_provenance(
    tmp_path, monkeypatch
):
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    pytest.importorskip("torch")

    from measure_methods.nmr.multimodal import verify_multimodal_candidate_pool
    from measure_methods.nmr.scoring import compare_isomers_mcs_parity, predict_2d_discriminators
    from measure_service.nmr_report import render_nmr_report_html
    from measure_service.nmr_sessions import (
        NMRVerifyRequest,
        get_nmr_session,
        verify_and_record_nmr_session,
    )

    ckpt_dir = _write_synthetic_nmrnet_dir(tmp_path / "nmrnet_prov")
    manifest_raw = (ckpt_dir / "manifest.json").read_text(encoding="utf-8")
    expected_manifest_sha = hashlib.sha256(manifest_raw.encode("utf-8")).hexdigest()
    manifest_obj = json.loads(manifest_raw)
    expected_dict_sha = manifest_obj["dict_sha256"]
    expected_h0_sha = manifest_obj["ensembles"]["H"]["folds"]["0"]["sha256"]
    expected_c1_sha = manifest_obj["ensembles"]["C"]["folds"]["1"]["sha256"]

    monkeypatch.setenv("MEASURE_NMR_CHECKPOINT_DIR", str(ckpt_dir))
    monkeypatch.setenv("MEASURE_NMR_DEVICE", "cpu")
    monkeypatch.setenv("MEASURE_MCP_DATA_DIR", str(tmp_path / "mcp_data"))

    # 1. Direct verification, pairwise comparison, 2D prediction, and multimodal verification
    verdict = verify_candidate_pool(
        formula="C2H6O",
        solvent_name="CDCl3",
        experimental_1h_peaks=[
            {"shift_ppm": 3.70, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 1.24, "multiplicity": "t", "integral_h": 3.0},
        ],
        experimental_13c_peaks=[58.3, 18.4],
        candidates=[
            {"label": "ethanol", "structure": "CCO"},
            {"label": "dme", "structure": "COC"},
        ],
        engine="sota_5fold",
    )
    nprov = verdict["neural_model_provenance"]
    assert nprov is not None
    assert nprov["manifest_sha256"] == expected_manifest_sha
    assert nprov["dict_sha256"] == expected_dict_sha
    assert nprov["folds_1h"] == [0, 1]
    assert nprov["folds_13c"] == [0, 1]
    assert nprov["checkpoint_sha256"]["H"]["0"] == expected_h0_sha
    assert nprov["checkpoint_sha256"]["C"]["1"] == expected_c1_sha

    cmp_res = compare_isomers_mcs_parity(
        "CCO",
        "COC",
        formula="C2H6O",
        solvent_name="CDCl3",
        experimental_1h_peaks=[{"shift_ppm": 3.70}, {"shift_ppm": 1.24}],
        experimental_13c_peaks=[58.3, 18.4],
        engine="sota_5fold",
    )
    assert cmp_res["neural_model_provenance"]["manifest_sha256"] == expected_manifest_sha

    pred2d = predict_2d_discriminators("CCO", "COC", solvent_name="CDCl3", engine="sota_5fold")
    assert pred2d["neural_model_provenance"]["manifest_sha256"] == expected_manifest_sha

    mm_res = verify_multimodal_candidate_pool(
        formula="C2H6O",
        solvent_name="CDCl3",
        experimental_1h_peaks=[{"shift_ppm": 3.70}, {"shift_ppm": 1.24}],
        experimental_13c_peaks=[58.3, 18.4],
        candidates=[{"label": "ethanol", "structure": "CCO"}],
        engine="sota_5fold",
    )
    assert mm_res["neural_model_provenance"]["manifest_sha256"] == expected_manifest_sha
    assert mm_res["neural_model_provenance"]["checkpoint_sha256"]["H"]["0"] == expected_h0_sha

    # 2. Persisted SQLite session provenance & HTML report include verified checkpoint identities
    req = NMRVerifyRequest(
        title="Neural provenance check",
        formula="C2H6O",
        solvent="CDCl3",
        experimental_1h_peaks=[{"shift_ppm": 3.70}, {"shift_ppm": 1.24}],
        experimental_13c_peaks=[58.3, 18.4],
        candidates=[{"label": "ethanol", "structure": "CCO"}],
        engine="sota_5fold",
    )
    rec = verify_and_record_nmr_session("owner-neural", req)
    assert rec["provenance"]["neural_model"]["manifest_sha256"] == expected_manifest_sha
    assert rec["provenance"]["neural_model"]["folds_1h"] == [0, 1]
    assert rec["provenance"]["neural_model"]["checkpoint_sha256"]["C"]["1"] == expected_c1_sha

    loaded = get_nmr_session("owner-neural", rec["session_id"])
    persisted_nm = loaded["evaluations"][0]["provenance"]["neural_model"]
    assert persisted_nm["manifest_sha256"] == expected_manifest_sha
    assert persisted_nm["dict_sha256"] == expected_dict_sha
    assert persisted_nm["checkpoint_sha256"]["H"]["0"] == expected_h0_sha

    html_doc = render_nmr_report_html(rec)
    assert expected_manifest_sha[:16] in html_doc
    assert expected_h0_sha[:12] in html_doc

    # 3. Physics fallback leaves neural_model_provenance unset
    fb = verify_candidate_pool(
        formula="C2H6O",
        solvent_name="CDCl3",
        experimental_1h_peaks=[{"shift_ppm": 3.70}, {"shift_ppm": 1.24}],
        experimental_13c_peaks=[58.3, 18.4],
        candidates=[{"label": "ethanol", "structure": "CCO"}],
        engine="physics_fallback",
    )
    assert fb["neural_model_provenance"] is None


@pytest.mark.nmr_backend
def test_sota_5fold_all_ensemble_runs_forward_pass_once_for_both_nuclei(tmp_path, monkeypatch):
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    torch = pytest.importorskip("torch")
    from measure_methods.nmr import nmrnet as nmrnet_mod

    root = tmp_path / "nmrnet_all_only"
    root.mkdir(parents=True, exist_ok=True)
    vocab = ["[PAD]", "[CLS]", "[SEP]", "[UNK]", "C", "N", "O", "S", "H"]
    dict_path = root / "mol_dict.txt"
    dict_path.write_text("\n".join(vocab) + "\n", encoding="utf-8")
    dict_sha = hashlib.sha256(dict_path.read_bytes()).hexdigest()

    all_dir = root / "All"
    all_dir.mkdir(parents=True, exist_ok=True)
    torch.manual_seed(7)
    model = _build_unimat_module(
        torch,
        vocab_size=len(vocab) + 1,
        embed_dim=16,
        ffn_embed_dim=32,
        attention_heads=4,
        encoder_layers=2,
        gaussian_k=128,
        node_head_name="nmr_head",
        padding_idx=0,
    )
    sd = {k: v.detach().half() for k, v in model.state_dict().items()}
    pt_file = all_dir / "fold_0.pt"
    torch.save(sd, pt_file)
    manifest = {
        "schema": NMRNET_MANIFEST_SCHEMA,
        "zenodo_record_id": "synthetic-all",
        "zenodo_doi": "10.5281/zenodo.synthetic-all",
        "dict_file": "mol_dict.txt",
        "dict_sha256": dict_sha,
        "ensembles": {
            "All": {
                "scaler_file": "All/scaler.json",
                "mean": [30.0],
                "scale": [20.0],
                "folds": {
                    "0": {
                        "file": "All/fold_0.pt",
                        "n_tensors": len(sd),
                        "dtype": "float16",
                        "encoder_layers": 2,
                        "node_head_name": "nmr_head",
                        "sha256": hashlib.sha256(pt_file.read_bytes()).hexdigest(),
                    }
                },
            }
        },
    }
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    monkeypatch.setenv("MEASURE_NMR_CHECKPOINT_DIR", str(root))
    monkeypatch.setenv("MEASURE_NMR_DEVICE", "cpu")

    ensemble = nmrnet_mod._get_loaded_ensemble()
    calls: list[str] = []
    orig_predict = ensemble.predict_conformers

    def _counting_predict(*args, **kwargs):
        calls.append(str(kwargs.get("nucleus_key")))
        return orig_predict(*args, **kwargs)

    monkeypatch.setattr(ensemble, "predict_conformers", _counting_predict)
    sim = simulate_nmr_1d_2d("CCO", engine="sota_5fold", include_2d=False)
    assert calls == ["All"]
    assert len(sim["predicted_1h"]) >= 2
    assert len(sim["predicted_13c"]) == 2
    assert sim["neural_metadata"]["folds_1h"] == [0]
    assert sim["neural_metadata"]["folds_13c"] == [0]
    assert "All" in sim["neural_metadata"]["checkpoint_sha256"]


@pytest.mark.nmr_backend
def test_sota_10fold_fails_closed_without_all_and_pools_single_plus_multitask(
    tmp_path, monkeypatch
):
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    pytest.importorskip("torch")
    from measure_methods.nmr import nmrnet as nmrnet_mod

    # 1. With only H + C checkpoints, sota_10fold fails closed (no silent fallback to sota_5fold)
    ckpt_5 = _write_synthetic_nmrnet_dir(tmp_path / "nmrnet_5only", include_all=False)
    monkeypatch.setenv("MEASURE_NMR_CHECKPOINT_DIR", str(ckpt_5))
    monkeypatch.setenv("MEASURE_NMR_DEVICE", "cpu")

    st10_missing = inspect_sota_10fold_checkpoints()
    assert st10_missing.available is False
    assert "All" in st10_missing.reason
    with pytest.raises(RuntimeError, match="refusing silent fallback"):
        simulate_nmr_1d_2d("CCO", engine="sota_10fold", include_2d=False)

    # 2. With H + C + All checkpoints, sota_10fold runs All once and pools single + multi-task folds
    ckpt_10 = _write_synthetic_nmrnet_dir(tmp_path / "nmrnet_10full", include_all=True)
    monkeypatch.setenv("MEASURE_NMR_CHECKPOINT_DIR", str(ckpt_10))

    st10_ok = inspect_sota_10fold_checkpoints()
    assert st10_ok.available is True
    caps = nmr_worker._capabilities()
    assert caps["sota_10fold_available"] is True
    assert "sota_10fold" in caps["supported_engines"]

    ensemble = nmrnet_mod._get_loaded_ensemble()
    calls: list[str] = []
    orig_predict = ensemble.predict_conformers

    def _counting_predict(*args, **kwargs):
        calls.append(str(kwargs.get("nucleus_key")))
        return orig_predict(*args, **kwargs)

    monkeypatch.setattr(ensemble, "predict_conformers", _counting_predict)
    solv, _ = resolve_solvent("CDCl3")
    sim = simulate_nmr_1d_2d("CCO", solvent=solv, engine="sota_10fold", include_2d=True)
    assert calls == ["All", "H", "C"]
    assert sim["engine"] == "sota_10fold"
    meta = sim["neural_metadata"]
    assert meta["ensemble_mode"] == "sota_10fold_single_plus_multitask"
    assert meta["n_folds_1h"] == 4
    assert meta["n_folds_13c"] == 4
    assert set(meta["checkpoint_sha256"]) == {"H", "C", "All"}
    assert meta["inter_ensemble_1h_gap_max_ppm"] >= 0.0
    assert meta["inter_ensemble_13c_gap_max_ppm"] >= 0.0
    assert all(g["epistemic_std_ppm"] > 0.0 for g in sim["predicted_13c"])

    verdict = verify_candidate_pool(
        formula="C2H6O",
        solvent_name="CDCl3",
        experimental_1h_peaks=[
            {"shift_ppm": 3.70, "multiplicity": "q", "integral_h": 2.0},
            {"shift_ppm": 1.24, "multiplicity": "t", "integral_h": 3.0},
        ],
        experimental_13c_peaks=[58.3, 18.4],
        candidates=[
            {"label": "ethanol", "structure": "CCO"},
            {"label": "dme", "structure": "COC"},
        ],
        engine="sota_10fold",
    )
    assert verdict["engine"] == "sota_10fold"
    assert (
        verdict["neural_model_provenance"]["ensemble_mode"] == "sota_10fold_single_plus_multitask"
    )
