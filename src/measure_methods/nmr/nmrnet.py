"""Pure-PyTorch 3D SE(3)-equivariant NMRNet (Uni-Mol / UniMat) inference engine (#150).

Zero ``unicore``, ``sklearn``, ``ase``, CUDA, network, or SQLite dependencies:
loads stripped ``weights_only=True`` liquid-state 5-fold NMRNet checkpoints
(Zenodo 19142375, CC-BY-4.0 weights / MIT architecture) from
``MEASURE_NMR_CHECKPOINT_DIR`` and runs natively on Apple Silicon MPS, CUDA, or CPU.

Kept strictly inside ``measure_methods.nmr`` so ``audit_no_network_or_db_imports()``
verifies complete offline blind isolation.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Default manifest schema written by scripts/download_nmrnet_weights.py
NMRNET_MANIFEST_SCHEMA = "measure-nmrnet-manifest/1"
_SHA256_HEX_CHARS = frozenset("0123456789abcdef")
_DIGEST_CACHE: dict[tuple[str, int, int, int], str] = {}


def _hash_file_bytes(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_file(path: Path, *, use_cache: bool = True) -> str:
    st = path.stat()
    stat_key = (str(path), st.st_ino, st.st_size, st.st_mtime_ns)
    if use_cache:
        cached = _DIGEST_CACHE.get(stat_key)
        if cached is not None:
            return cached
    digest = _hash_file_bytes(path)
    _DIGEST_CACHE[stat_key] = digest
    return digest


def _resolve_within_root(root: Path, rel: str, label: str) -> Path:
    candidate = (root / rel).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise RuntimeError(f"NMRNet {label} path {rel!r} escapes checkpoint root {root}") from exc
    return candidate


def _verify_file_digest(
    path: Path,
    expected_sha256: Any,
    label: str,
    *,
    use_cache: bool = True,
) -> str:
    if not isinstance(expected_sha256, str):
        raise RuntimeError(
            f"NMRNet {label} is missing a recorded SHA-256 digest in manifest.json; "
            "refusing to load unverified weights"
        )
    expected = expected_sha256.strip().lower()
    if len(expected) != 64 or any(ch not in _SHA256_HEX_CHARS for ch in expected):
        raise RuntimeError(
            f"NMRNet {label} has a malformed SHA-256 digest in manifest.json; "
            "refusing to load unverified weights"
        )
    actual = _sha256_file(path, use_cache=use_cache)
    if actual != expected:
        raise RuntimeError(
            f"NMRNet {label} SHA-256 digest mismatch (expected {expected[:16]}, got {actual[:16]}); "
            "refusing to load modified or corrupted file"
        )
    return actual


@dataclass(frozen=True)
class CheckpointStatus:
    available: bool
    reason: str
    checkpoint_dir: str | None
    device: str | None
    manifest_schema: str | None
    zenodo_doi: str | None
    ensembles: dict[str, dict[str, Any]]

    def as_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "reason": self.reason,
            "checkpoint_dir": self.checkpoint_dir,
            "device": self.device,
            "manifest_schema": self.manifest_schema,
            "zenodo_doi": self.zenodo_doi,
            "ensembles": self.ensembles,
        }


def _select_device(torch_mod: Any) -> str:
    override = os.environ.get("MEASURE_NMR_DEVICE", "").strip().lower()
    if override in {"cpu", "mps", "cuda"}:
        return override
    if (
        getattr(torch_mod.backends, "mps", None) is not None
        and torch_mod.backends.mps.is_available()
    ):
        return "mps"
    if torch_mod.cuda.is_available():
        return "cuda"
    return "cpu"


def inspect_sota_5fold_checkpoints(checkpoint_dir: str | Path | None = None) -> CheckpointStatus:
    """Inspect whether PyTorch and local weights_only NMRNet checkpoints are ready."""
    raw_dir = (
        str(checkpoint_dir)
        if checkpoint_dir is not None
        else os.environ.get("MEASURE_NMR_CHECKPOINT_DIR", "").strip()
    )
    if not raw_dir:
        return CheckpointStatus(
            available=False,
            reason=(
                "MEASURE_NMR_CHECKPOINT_DIR is not configured; download stripped liquid-state "
                "NMRNet weights with scripts/download_nmrnet_weights.py or use engine='physics_fallback'"
            ),
            checkpoint_dir=None,
            device=None,
            manifest_schema=None,
            zenodo_doi=None,
            ensembles={},
        )

    root = Path(raw_dir).expanduser().resolve()
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        return CheckpointStatus(
            available=False,
            reason=(
                f"NMRNet manifest.json not found under {root}; run "
                "scripts/download_nmrnet_weights.py to populate safe weights_only checkpoints"
            ),
            checkpoint_dir=str(root),
            device=None,
            manifest_schema=None,
            zenodo_doi=None,
            ensembles={},
        )

    try:
        import torch
    except ImportError:
        return CheckpointStatus(
            available=False,
            reason=(
                "PyTorch is not installed; install the optional 'nmr-neural' extra "
                "(pip install 'measure-service[nmr,nmr-neural]') or use engine='physics_fallback'"
            ),
            checkpoint_dir=str(root),
            device=None,
            manifest_schema=None,
            zenodo_doi=None,
            ensembles={},
        )

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return CheckpointStatus(
            available=False,
            reason=f"Invalid NMRNet manifest.json at {manifest_path}: {exc}",
            checkpoint_dir=str(root),
            device=None,
            manifest_schema=None,
            zenodo_doi=None,
            ensembles={},
        )

    dict_rel = manifest.get("dict_file", "mol_dict.txt")
    try:
        dict_path = _resolve_within_root(root, str(dict_rel), f"dictionary {dict_rel!r}")
    except RuntimeError as exc:
        return CheckpointStatus(
            available=False,
            reason=str(exc),
            checkpoint_dir=str(root),
            device=None,
            manifest_schema=manifest.get("schema"),
            zenodo_doi=manifest.get("zenodo_doi"),
            ensembles={},
        )
    if not dict_path.is_file():
        return CheckpointStatus(
            available=False,
            reason=f"Dictionary file {dict_rel!r} missing under {root}",
            checkpoint_dir=str(root),
            device=None,
            manifest_schema=manifest.get("schema"),
            zenodo_doi=manifest.get("zenodo_doi"),
            ensembles={},
        )
    if "dict_sha256" in manifest:
        try:
            _verify_file_digest(dict_path, manifest.get("dict_sha256"), f"dictionary {dict_rel!r}")
        except RuntimeError as exc:
            return CheckpointStatus(
                available=False,
                reason=str(exc),
                checkpoint_dir=str(root),
                device=None,
                manifest_schema=manifest.get("schema"),
                zenodo_doi=manifest.get("zenodo_doi"),
                ensembles={},
            )

    ensembles_raw = manifest.get("ensembles", {})
    summary: dict[str, dict[str, Any]] = {}
    for nuc in ("H", "C", "All"):
        ens = ensembles_raw.get(nuc)
        if not isinstance(ens, dict):
            continue
        folds_map = ens.get("folds", {})
        present_folds: list[int] = []
        fold_digests: dict[str, str] = {}
        for fold_key, fmeta in sorted(folds_map.items(), key=lambda kv: int(kv[0])):
            rel = fmeta.get("file")
            if not rel:
                continue
            try:
                pt_path = _resolve_within_root(root, str(rel), f"checkpoint {rel!r}")
                if not pt_path.is_file():
                    raise RuntimeError(
                        f"NMRNet checkpoint {rel!r} listed in manifest.json is missing under {root}"
                    )
                verified_sha = _verify_file_digest(
                    pt_path, fmeta.get("sha256"), f"checkpoint {rel!r}"
                )
            except RuntimeError as exc:
                return CheckpointStatus(
                    available=False,
                    reason=str(exc),
                    checkpoint_dir=str(root),
                    device=_select_device(torch),
                    manifest_schema=manifest.get("schema"),
                    zenodo_doi=manifest.get("zenodo_doi"),
                    ensembles={},
                )
            present_folds.append(int(fold_key))
            fold_digests[str(fold_key)] = verified_sha[:16]
        if present_folds:
            summary[nuc] = {
                "n_folds": len(present_folds),
                "folds": present_folds,
                "mean": ens.get("mean"),
                "scale": ens.get("scale"),
                "fold_sha256_prefixes": fold_digests,
            }

    has_h = "H" in summary or "All" in summary
    has_c = "C" in summary or "All" in summary
    if not (has_h and has_c):
        return CheckpointStatus(
            available=False,
            reason=(
                f"Incomplete NMRNet checkpoints in {root}: need both H and C (or All) folds; "
                f"found ensembles {sorted(summary)}"
            ),
            checkpoint_dir=str(root),
            device=_select_device(torch),
            manifest_schema=manifest.get("schema"),
            zenodo_doi=manifest.get("zenodo_doi"),
            ensembles=summary,
        )

    dev = _select_device(torch)
    h_n = summary.get("H", summary.get("All", {})).get("n_folds", 0)
    c_n = summary.get("C", summary.get("All", {})).get("n_folds", 0)
    return CheckpointStatus(
        available=True,
        reason=(
            f"NMRNet 3D SE(3)-equivariant neural engine ready on {dev} "
            f"(1H folds={h_n}, 13C folds={c_n})"
        ),
        checkpoint_dir=str(root),
        device=dev,
        manifest_schema=manifest.get("schema"),
        zenodo_doi=manifest.get("zenodo_doi"),
        ensembles=summary,
    )


def inspect_sota_10fold_checkpoints(checkpoint_dir: str | Path | None = None) -> CheckpointStatus:
    """Inspect whether dedicated H, C, and multi-task All checkpoints are ready for sota_10fold."""
    base = inspect_sota_5fold_checkpoints(checkpoint_dir)
    if not base.available:
        return base
    missing = [nuc for nuc in ("H", "C", "All") if nuc not in base.ensembles]
    if missing:
        return CheckpointStatus(
            available=False,
            reason=(
                f"Expanded sota_10fold engine requires H, C, and All ensembles (missing {missing}); "
                "run scripts/download_nmrnet_weights.py --nuclei H C All or use engine='sota_5fold'"
            ),
            checkpoint_dir=base.checkpoint_dir,
            device=base.device,
            manifest_schema=base.manifest_schema,
            zenodo_doi=base.zenodo_doi,
            ensembles=base.ensembles,
        )
    h_n = base.ensembles["H"]["n_folds"] + base.ensembles["All"]["n_folds"]
    c_n = base.ensembles["C"]["n_folds"] + base.ensembles["All"]["n_folds"]
    return CheckpointStatus(
        available=True,
        reason=(
            f"NMRNet expanded 10-fold (single-task + multi-task All) engine ready on {base.device} "
            f"(1H folds={h_n}, 13C folds={c_n})"
        ),
        checkpoint_dir=base.checkpoint_dir,
        device=base.device,
        manifest_schema=base.manifest_schema,
        zenodo_doi=base.zenodo_doi,
        ensembles=base.ensembles,
    )


def _build_unimat_module(
    torch_mod: Any,
    *,
    vocab_size: int,
    embed_dim: int = 512,
    ffn_embed_dim: int = 2048,
    attention_heads: int = 64,
    encoder_layers: int = 15,
    gaussian_k: int = 128,
    node_head_name: str = "nmr_head",
    num_classes: int = 1,
    padding_idx: int = 0,
) -> Any:
    """Construct pure-PyTorch UniMat 3D pair-bias transformer matching NMRNet state_dicts."""
    nn = torch_mod.nn
    F = torch_mod.nn.functional

    class _GaussianLayer(nn.Module):
        def __init__(self, k_dim: int, edge_types: int) -> None:
            super().__init__()
            self.K = k_dim
            self.means = nn.Embedding(1, k_dim)
            self.stds = nn.Embedding(1, k_dim)
            self.mul = nn.Embedding(edge_types, 1)
            self.bias = nn.Embedding(edge_types, 1)

        def forward(self, x: Any, edge_type: Any) -> Any:
            mul = self.mul(edge_type).type_as(x)
            bias = self.bias(edge_type).type_as(x)
            x_aff = (mul * x.unsqueeze(-1) + bias).expand(-1, -1, -1, self.K)
            mean = self.means.weight.float().view(-1)
            std = self.stds.weight.float().view(-1).abs() + 1e-5
            # Match upstream unimat.py constant (pi = 3.14159)
            norm = (2.0 * 3.14159) ** 0.5
            return torch_mod.exp(-0.5 * (((x_aff.float() - mean) / std) ** 2)) / (norm * std)

    class _NonLinearHead(nn.Module):
        def __init__(self, in_dim: int, out_dim: int) -> None:
            super().__init__()
            self.linear1 = nn.Linear(in_dim, in_dim)
            self.linear2 = nn.Linear(in_dim, out_dim)

        def forward(self, x: Any) -> Any:
            return self.linear2(F.gelu(self.linear1(x)))

    class _NodeRegressionHead(nn.Module):
        def __init__(self, in_dim: int, inner_dim: int, out_dim: int) -> None:
            super().__init__()
            self.dense = nn.Linear(in_dim, inner_dim)
            self.out_proj = nn.Linear(inner_dim, out_dim)

        def forward(self, x: Any) -> Any:
            return self.out_proj(torch_mod.tanh(self.dense(x)))

    class _SelfMultiheadAttention(nn.Module):
        def __init__(self, d_model: int, n_heads: int) -> None:
            super().__init__()
            self.embed_dim = d_model
            self.num_heads = n_heads
            self.head_dim = d_model // n_heads
            self.scaling = self.head_dim**-0.5
            self.in_proj = nn.Linear(d_model, d_model * 3)
            self.out_proj = nn.Linear(d_model, d_model)

        def forward(self, query: Any, attn_bias: Any) -> tuple[Any, Any]:
            bsz, seq_len, d_model = query.size()
            q, k, v = self.in_proj(query).chunk(3, dim=-1)
            q = (
                q.view(bsz, seq_len, self.num_heads, self.head_dim)
                .transpose(1, 2)
                .contiguous()
                .view(bsz * self.num_heads, seq_len, self.head_dim)
                * self.scaling
            )
            k = (
                k.view(bsz, seq_len, self.num_heads, self.head_dim)
                .transpose(1, 2)
                .contiguous()
                .view(bsz * self.num_heads, seq_len, self.head_dim)
            )
            v = (
                v.view(bsz, seq_len, self.num_heads, self.head_dim)
                .transpose(1, 2)
                .contiguous()
                .view(bsz * self.num_heads, seq_len, self.head_dim)
            )
            attn_weights = torch_mod.bmm(q, k.transpose(1, 2)) + attn_bias
            attn_probs = F.softmax(attn_weights, dim=-1)
            o = torch_mod.bmm(attn_probs, v)
            o = (
                o.view(bsz, self.num_heads, seq_len, self.head_dim)
                .transpose(1, 2)
                .contiguous()
                .view(bsz, seq_len, d_model)
            )
            return self.out_proj(o), attn_weights

    class _TransformerEncoderLayer(nn.Module):
        def __init__(self, d_model: int, d_ffn: int, n_heads: int) -> None:
            super().__init__()
            self.self_attn = _SelfMultiheadAttention(d_model, n_heads)
            self.self_attn_layer_norm = nn.LayerNorm(d_model)
            self.fc1 = nn.Linear(d_model, d_ffn)
            self.fc2 = nn.Linear(d_ffn, d_model)
            self.final_layer_norm = nn.LayerNorm(d_model)

        def forward(self, x: Any, attn_bias: Any) -> tuple[Any, Any]:
            res = x
            x_norm = self.self_attn_layer_norm(x)
            attn_out, attn_weights = self.self_attn(x_norm, attn_bias)
            x = res + attn_out

            res = x
            x_norm = self.final_layer_norm(x)
            x = res + self.fc2(F.gelu(self.fc1(x_norm)))
            return x, attn_weights

    class _TransformerEncoderWithPair(nn.Module):
        def __init__(self, n_layers: int, d_model: int, d_ffn: int, n_heads: int) -> None:
            super().__init__()
            self.emb_layer_norm = nn.LayerNorm(d_model)
            self.final_layer_norm = nn.LayerNorm(d_model)
            self.layers = nn.ModuleList(
                [_TransformerEncoderLayer(d_model, d_ffn, n_heads) for _ in range(n_layers)]
            )

        def forward(self, emb: Any, attn_mask: Any, padding_mask: Any = None) -> Any:
            x = self.emb_layer_norm(emb)
            seq_len = x.size(1)
            if padding_mask is not None:
                x = x * (1.0 - padding_mask.unsqueeze(-1).type_as(x))
                attn_mask = attn_mask.view(x.size(0), -1, seq_len, seq_len)
                attn_mask = attn_mask.masked_fill(
                    padding_mask.unsqueeze(1).unsqueeze(2).to(torch_mod.bool),
                    float("-inf"),
                )
                attn_mask = attn_mask.view(-1, seq_len, seq_len)
            for layer in self.layers:
                x, attn_mask = layer(x, attn_mask)
            return self.final_layer_norm(x)

    class _UniMatNMRNet(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.padding_idx = padding_idx
            self.embed_tokens = nn.Embedding(vocab_size, embed_dim, padding_idx=padding_idx)
            self.gbf = _GaussianLayer(gaussian_k, vocab_size * vocab_size)
            self.gbf_proj = _NonLinearHead(gaussian_k, attention_heads)
            self.encoder = _TransformerEncoderWithPair(
                encoder_layers, embed_dim, ffn_embed_dim, attention_heads
            )
            self.node_classification_heads = nn.ModuleDict(
                {node_head_name: _NodeRegressionHead(embed_dim, embed_dim, num_classes)}
            )
            self._head_name = node_head_name

        def forward(
            self,
            src_tokens: Any,
            src_distance: Any,
            src_edge_type: Any,
        ) -> Any:
            padding_mask = src_tokens.eq(self.padding_idx)
            if not bool(padding_mask.any()):
                padding_mask = None
            x = self.embed_tokens(src_tokens)
            n_node = src_edge_type.size(-1)
            gbf_feat = self.gbf(src_distance, src_edge_type)
            attn_bias = self.gbf_proj(gbf_feat).permute(0, 3, 1, 2).contiguous()
            attn_bias = attn_bias.view(-1, n_node, n_node)
            enc_rep = self.encoder(x, attn_bias, padding_mask=padding_mask)
            return self.node_classification_heads[self._head_name](enc_rep).squeeze(-1)

    return _UniMatNMRNet()


class _LoadedEnsemble:
    """In-memory cache of loaded pure-PyTorch NMRNet folds for one checkpoint directory."""

    def __init__(
        self,
        root: Path,
        manifest: dict[str, Any],
        device: str,
        *,
        manifest_sha256: str,
    ) -> None:
        import torch

        self.root = root
        self.manifest = manifest
        self.manifest_sha256 = manifest_sha256
        self.device = device
        self.torch = torch

        dict_rel = str(manifest.get("dict_file", "mol_dict.txt"))
        dict_path = _resolve_within_root(root, dict_rel, f"dictionary {dict_rel!r}")
        if not dict_path.is_file():
            raise RuntimeError(f"NMRNet dictionary file {dict_rel!r} missing under {root}")
        if "dict_sha256" in manifest:
            self.dict_sha256 = _verify_file_digest(
                dict_path,
                manifest.get("dict_sha256"),
                f"dictionary {dict_rel!r}",
                use_cache=False,
            )
        else:
            self.dict_sha256 = _sha256_file(dict_path, use_cache=False)
        dict_lines = [
            line.strip().split()[0]
            for line in dict_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if "[MASK]" not in dict_lines:
            dict_lines.append("[MASK]")
        self.token_to_id: dict[str, int] = {tok: idx for idx, tok in enumerate(dict_lines)}
        self.pad_id = self.token_to_id.get("[PAD]", 0)
        self.bos_id = self.token_to_id.get("[CLS]", 1)
        self.eos_id = self.token_to_id.get("[SEP]", 2)
        self.unk_id = self.token_to_id.get("[UNK]", 3)
        self.vocab_size = len(dict_lines)

        self.models: dict[str, list[Any]] = {}
        self.scalers: dict[str, tuple[float, float]] = {}
        self.fold_ids: dict[str, list[int]] = {}
        self.fold_sha256: dict[str, dict[str, str]] = {}

        for nuc, ens in manifest.get("ensembles", {}).items():
            mean_val = float(ens["mean"][0])
            scale_val = float(ens["scale"][0])
            fold_models: list[Any] = []
            fold_nums: list[int] = []
            fold_digests: dict[str, str] = {}
            for fold_key, fmeta in sorted(ens.get("folds", {}).items(), key=lambda kv: int(kv[0])):
                rel = str(fmeta["file"])
                pt_path = _resolve_within_root(root, rel, f"checkpoint {rel!r}")
                if not pt_path.is_file():
                    raise RuntimeError(
                        f"NMRNet checkpoint {rel!r} listed in manifest.json is missing under {root}"
                    )
                verified_sha = _verify_file_digest(
                    pt_path, fmeta.get("sha256"), f"checkpoint {rel!r}", use_cache=False
                )
                sd = torch.load(pt_path, map_location="cpu", weights_only=True)
                # Promote float16 storage weights to float32 for numerically exact MPS/CPU inference
                sd_f32 = {k: (v.float() if v.is_floating_point() else v) for k, v in sd.items()}
                v_sz, emb_d = sd_f32["embed_tokens.weight"].shape
                ffn_d = sd_f32["encoder.layers.0.fc1.weight"].shape[0]
                n_heads = sd_f32["gbf_proj.linear2.weight"].shape[0]
                n_layers = sum(
                    1
                    for k in sd_f32
                    if k.startswith("encoder.layers.") and k.endswith(".fc1.weight")
                )
                head_name = str(fmeta.get("node_head_name", "nmr_head"))
                model = _build_unimat_module(
                    torch,
                    vocab_size=int(v_sz),
                    embed_dim=int(emb_d),
                    ffn_embed_dim=int(ffn_d),
                    attention_heads=int(n_heads),
                    encoder_layers=int(n_layers),
                    node_head_name=head_name,
                    padding_idx=self.pad_id,
                )
                missing, _unexpected = model.load_state_dict(sd_f32, strict=False)
                if missing:
                    raise RuntimeError(
                        f"NMRNet checkpoint {pt_path.name} is missing required inference keys: {missing[:8]}"
                    )
                model.eval()
                model.to(device)
                fold_models.append(model)
                fold_nums.append(int(fold_key))
                fold_digests[str(fold_key)] = verified_sha
            if fold_models:
                self.models[nuc] = fold_models
                self.scalers[nuc] = (mean_val, scale_val)
                self.fold_ids[nuc] = fold_nums
                self.fold_sha256[nuc] = fold_digests

    def predict_conformers(
        self,
        atom_symbols: list[str],
        conformer_coords: list[list[tuple[float, float, float]]],
        conformer_weights: list[float],
        *,
        nucleus_key: str,
    ) -> tuple[list[float], list[float], int, list[list[float]]]:
        """Run batched Boltzmann + multi-fold 3D inference; return (mean, std, n_folds, per_fold)."""
        import numpy as np

        torch = self.torch
        if nucleus_key not in self.models:
            if "All" in self.models:
                nucleus_key = "All"
            else:
                raise RuntimeError(
                    f"No loaded NMRNet ensemble available for nucleus {nucleus_key!r}"
                )

        fold_models = self.models[nucleus_key]
        mean_val, scale_val = self.scalers[nucleus_key]

        n_atoms = len(atom_symbols)
        seq_len = n_atoms + 2
        tok_ids = (
            [self.bos_id]
            + [self.token_to_id.get(sym, self.unk_id) for sym in atom_symbols]
            + [self.eos_id]
        )
        tok_arr = np.asarray(tok_ids, dtype=np.int64)
        edge_arr = tok_arr[:, None] * self.vocab_size + tok_arr[None, :]

        n_confs = len(conformer_coords)
        dist_batch = np.zeros((n_confs, seq_len, seq_len), dtype=np.float32)
        for c_idx, coords in enumerate(conformer_coords):
            xyz = np.asarray(coords, dtype=np.float32)
            xyz = xyz - xyz.mean(axis=0, keepdims=True)
            diff = xyz[:, None, :] - xyz[None, :, :]
            dmat = np.sqrt(np.maximum(0.0, np.sum(diff * diff, axis=-1)))
            dist_batch[c_idx, 1:-1, 1:-1] = dmat

        tok_t = torch.from_numpy(np.broadcast_to(tok_arr[None, :], (n_confs, seq_len)).copy()).to(
            self.device
        )
        edge_t = torch.from_numpy(
            np.broadcast_to(edge_arr[None, :, :], (n_confs, seq_len, seq_len)).copy()
        ).to(self.device)
        dist_t = torch.from_numpy(dist_batch).to(self.device)
        w_arr = np.asarray(conformer_weights, dtype=np.float64)
        w_arr = w_arr / max(float(w_arr.sum()), 1e-12)

        fold_atom_preds: list[np.ndarray] = []
        with torch.no_grad():
            for model in fold_models:
                raw = (
                    model(tok_t, dist_t, edge_t)[:, 1:-1].detach().cpu().numpy().astype(np.float64)
                )
                ppm = raw * scale_val + mean_val
                boltz_ppm = np.sum(ppm * w_arr[:, None], axis=0)
                fold_atom_preds.append(boltz_ppm)

        stacked = np.stack(fold_atom_preds, axis=0)  # (n_folds, n_atoms)
        mean_ppm = stacked.mean(axis=0)
        std_ppm = stacked.std(axis=0, ddof=0) if len(fold_models) > 1 else np.zeros(n_atoms)
        per_fold = [[float(v) for v in row] for row in stacked]
        return (
            [float(v) for v in mean_ppm],
            [float(v) for v in std_ppm],
            len(fold_models),
            per_fold,
        )


_ENSEMBLE_CACHE: dict[tuple[str, str, str], _LoadedEnsemble] = {}


def _get_loaded_ensemble(checkpoint_dir: str | Path | None = None) -> _LoadedEnsemble:
    status = inspect_sota_5fold_checkpoints(checkpoint_dir)
    if not status.available or status.checkpoint_dir is None or status.device is None:
        raise RuntimeError(
            f"Forward engine 'sota_5fold' is unavailable ({status.reason}); "
            "refusing silent fallback to physics_fallback"
        )
    root = Path(status.checkpoint_dir)
    manifest_text = (root / "manifest.json").read_text(encoding="utf-8")
    manifest = json.loads(manifest_text)
    manifest_sha = hashlib.sha256(manifest_text.encode("utf-8")).hexdigest()
    cache_key = (str(root), status.device, manifest_sha)
    cached = _ENSEMBLE_CACHE.get(cache_key)
    if cached is not None:
        return cached
    loaded = _LoadedEnsemble(root, manifest, status.device, manifest_sha256=manifest_sha)
    _ENSEMBLE_CACHE[cache_key] = loaded
    return loaded


def predict_mol_shifts_sota_5fold(
    mol_h: Any,
    weighted_confs: list[tuple[int, float]],
    *,
    checkpoint_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Predict Boltzmann-averaged per-atom 1H and 13C shifts + 5-fold epistemic std."""
    ensemble = _get_loaded_ensemble(checkpoint_dir)
    atom_symbols = [atom.GetSymbol() for atom in mol_h.GetAtoms()]
    conformer_coords: list[list[tuple[float, float, float]]] = []
    conformer_weights: list[float] = []
    n_atoms = mol_h.GetNumAtoms()

    for cid, weight in weighted_confs:
        conf = mol_h.GetConformer(cid)
        coords = []
        for idx in range(n_atoms):
            pos = conf.GetAtomPosition(idx)
            coords.append((float(pos.x), float(pos.y), float(pos.z)))
        conformer_coords.append(coords)
        conformer_weights.append(float(weight))

    h_indices = [i for i, sym in enumerate(atom_symbols) if sym == "H"]
    c_indices = [i for i, sym in enumerate(atom_symbols) if sym == "C"]

    atom_h_shifts: dict[int, float] = {}
    atom_h_stds: dict[int, float] = {}
    fold_h_shifts: list[dict[int, float]] = []
    atom_c_shifts: dict[int, float] = {}
    atom_c_stds: dict[int, float] = {}
    fold_c_shifts: list[dict[int, float]] = []
    n_folds_h = 0
    n_folds_c = 0
    folds_h: list[int] = []
    folds_c: list[int] = []
    checkpoint_sha256: dict[str, dict[str, str]] = {}
    ensemble_outputs: dict[str, tuple[list[float], list[float], int, list[list[float]]]] = {}

    def _run_ensemble(ens_key: str) -> tuple[list[float], list[float], int, list[list[float]]]:
        if ens_key not in ensemble_outputs:
            ensemble_outputs[ens_key] = ensemble.predict_conformers(
                atom_symbols, conformer_coords, conformer_weights, nucleus_key=ens_key
            )
        return ensemble_outputs[ens_key]

    if h_indices:
        h_key = "H" if "H" in ensemble.models else "All"
        _h_mean, _h_std, n_folds_h, h_per_fold = _run_ensemble(h_key)
        folds_h = list(ensemble.fold_ids.get(h_key, []))
        checkpoint_sha256[h_key] = dict(ensemble.fold_sha256.get(h_key, {}))
        fold_h_shifts = [{} for _ in range(n_folds_h)]
        for f_idx, fold_vals in enumerate(h_per_fold):
            for i in h_indices:
                val = fold_vals[i]
                if not math.isfinite(val):
                    raise RuntimeError(
                        f"NMRNet 1H fold {f_idx} produced non-finite prediction for atom {i}; "
                        "refusing silent fallback to physics_fallback"
                    )
                fold_h_shifts[f_idx][i] = float(max(-5.0, min(25.0, val)))
        for i in h_indices:
            vals = [f_map[i] for f_map in fold_h_shifts]
            mean_v = sum(vals) / len(vals)
            atom_h_shifts[i] = float(mean_v)
            atom_h_stds[i] = (
                float(math.sqrt(sum((v - mean_v) ** 2 for v in vals) / len(vals)))
                if len(vals) > 1
                else 0.0
            )

    if c_indices:
        c_key = "C" if "C" in ensemble.models else "All"
        _c_mean, _c_std, n_folds_c, c_per_fold = _run_ensemble(c_key)
        folds_c = list(ensemble.fold_ids.get(c_key, []))
        checkpoint_sha256[c_key] = dict(ensemble.fold_sha256.get(c_key, {}))
        fold_c_shifts = [{} for _ in range(n_folds_c)]
        for f_idx, fold_vals in enumerate(c_per_fold):
            for i in c_indices:
                val = fold_vals[i]
                if not math.isfinite(val):
                    raise RuntimeError(
                        f"NMRNet 13C fold {f_idx} produced non-finite prediction for atom {i}; "
                        "refusing silent fallback to physics_fallback"
                    )
                fold_c_shifts[f_idx][i] = float(max(-20.0, min(250.0, val)))
        for i in c_indices:
            vals = [f_map[i] for f_map in fold_c_shifts]
            mean_v = sum(vals) / len(vals)
            atom_c_shifts[i] = float(mean_v)
            atom_c_stds[i] = (
                float(math.sqrt(sum((v - mean_v) ** 2 for v in vals) / len(vals)))
                if len(vals) > 1
                else 0.0
            )

    return {
        "atom_h_shifts": atom_h_shifts,
        "atom_h_stds": atom_h_stds,
        "fold_h_shifts": fold_h_shifts,
        "atom_c_shifts": atom_c_shifts,
        "atom_c_stds": atom_c_stds,
        "fold_c_shifts": fold_c_shifts,
        "n_folds_1h": n_folds_h,
        "n_folds_13c": n_folds_c,
        "folds_1h": folds_h,
        "folds_13c": folds_c,
        "device": ensemble.device,
        "zenodo_doi": ensemble.manifest.get("zenodo_doi"),
        "manifest_sha256": ensemble.manifest_sha256,
        "dict_sha256": ensemble.dict_sha256,
        "checkpoint_sha256": checkpoint_sha256,
    }


def predict_mol_shifts_sota_10fold(
    mol_h: Any,
    weighted_confs: list[tuple[int, float]],
    *,
    checkpoint_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Predict 1H/13C shifts by pooling dedicated (H/C) and multi-task (All) 5-fold ensembles.

    Combines 5 single-nucleus folds with 5 multi-task All-nuclei folds (equal 10-fold
    statistical pooling) so per-atom epistemic std captures both within-ensemble variance
    and cross-task model disagreement on OOD heterocycles and functional groups.
    """
    status = inspect_sota_10fold_checkpoints(checkpoint_dir)
    if not status.available:
        raise RuntimeError(
            f"Forward engine 'sota_10fold' is unavailable ({status.reason}); "
            "refusing silent fallback to sota_5fold or physics_fallback"
        )
    ensemble = _get_loaded_ensemble(checkpoint_dir)
    for req in ("H", "C", "All"):
        if req not in ensemble.models:
            raise RuntimeError(
                f"Forward engine 'sota_10fold' requires loaded {req!r} ensemble; "
                "refusing silent fallback"
            )

    atom_symbols = [atom.GetSymbol() for atom in mol_h.GetAtoms()]
    conformer_coords: list[list[tuple[float, float, float]]] = []
    conformer_weights: list[float] = []
    n_atoms = mol_h.GetNumAtoms()

    for cid, weight in weighted_confs:
        conf = mol_h.GetConformer(cid)
        coords = []
        for idx in range(n_atoms):
            pos = conf.GetAtomPosition(idx)
            coords.append((float(pos.x), float(pos.y), float(pos.z)))
        conformer_coords.append(coords)
        conformer_weights.append(float(weight))

    h_indices = [i for i, sym in enumerate(atom_symbols) if sym == "H"]
    c_indices = [i for i, sym in enumerate(atom_symbols) if sym == "C"]

    atom_h_shifts: dict[int, float] = {}
    atom_h_stds: dict[int, float] = {}
    fold_h_shifts: list[dict[int, float]] = []
    atom_c_shifts: dict[int, float] = {}
    atom_c_stds: dict[int, float] = {}
    fold_c_shifts: list[dict[int, float]] = []
    n_folds_h = 0
    n_folds_c = 0
    folds_h: list[int] = []
    folds_c: list[int] = []
    checkpoint_sha256: dict[str, dict[str, str]] = {}
    inter_gap_h_max: float | None = None
    inter_gap_c_max: float | None = None

    all_per_fold: list[list[float]] | None = None
    if h_indices or c_indices:
        _a_mean, _a_std, _n_all, all_per_fold = ensemble.predict_conformers(
            atom_symbols, conformer_coords, conformer_weights, nucleus_key="All"
        )
        checkpoint_sha256["All"] = dict(ensemble.fold_sha256.get("All", {}))

    if h_indices and all_per_fold is not None:
        _h_mean, _h_std, _n_h, h_per_fold = ensemble.predict_conformers(
            atom_symbols, conformer_coords, conformer_weights, nucleus_key="H"
        )
        checkpoint_sha256["H"] = dict(ensemble.fold_sha256.get("H", {}))
        combined_h = list(h_per_fold) + list(all_per_fold)
        n_folds_h = len(combined_h)
        folds_h = list(ensemble.fold_ids.get("H", [])) + list(ensemble.fold_ids.get("All", []))
        fold_h_shifts = [{} for _ in range(n_folds_h)]
        for f_idx, fold_vals in enumerate(combined_h):
            for i in h_indices:
                val = fold_vals[i]
                if not math.isfinite(val):
                    raise RuntimeError(
                        f"NMRNet 10-fold 1H model {f_idx} produced non-finite prediction for atom {i}"
                    )
                fold_h_shifts[f_idx][i] = float(max(-5.0, min(25.0, val)))
        n_single_h = len(h_per_fold)
        gaps_h: list[float] = []
        for i in h_indices:
            vals = [f_map[i] for f_map in fold_h_shifts]
            mean_v = sum(vals) / len(vals)
            atom_h_shifts[i] = float(mean_v)
            atom_h_stds[i] = (
                float(math.sqrt(sum((v - mean_v) ** 2 for v in vals) / len(vals)))
                if len(vals) > 1
                else 0.0
            )
            m_single = sum(vals[:n_single_h]) / max(1, n_single_h)
            m_all = sum(vals[n_single_h:]) / max(1, len(vals) - n_single_h)
            gaps_h.append(abs(m_single - m_all))
        inter_gap_h_max = round(max(gaps_h), 4) if gaps_h else 0.0

    if c_indices and all_per_fold is not None:
        _c_mean, _c_std, _n_c, c_per_fold = ensemble.predict_conformers(
            atom_symbols, conformer_coords, conformer_weights, nucleus_key="C"
        )
        checkpoint_sha256["C"] = dict(ensemble.fold_sha256.get("C", {}))
        combined_c = list(c_per_fold) + list(all_per_fold)
        n_folds_c = len(combined_c)
        folds_c = list(ensemble.fold_ids.get("C", [])) + list(ensemble.fold_ids.get("All", []))
        fold_c_shifts = [{} for _ in range(n_folds_c)]
        for f_idx, fold_vals in enumerate(combined_c):
            for i in c_indices:
                val = fold_vals[i]
                if not math.isfinite(val):
                    raise RuntimeError(
                        f"NMRNet 10-fold 13C model {f_idx} produced non-finite prediction for atom {i}"
                    )
                fold_c_shifts[f_idx][i] = float(max(-20.0, min(250.0, val)))
        n_single_c = len(c_per_fold)
        gaps_c: list[float] = []
        for i in c_indices:
            vals = [f_map[i] for f_map in fold_c_shifts]
            mean_v = sum(vals) / len(vals)
            atom_c_shifts[i] = float(mean_v)
            atom_c_stds[i] = (
                float(math.sqrt(sum((v - mean_v) ** 2 for v in vals) / len(vals)))
                if len(vals) > 1
                else 0.0
            )
            m_single = sum(vals[:n_single_c]) / max(1, n_single_c)
            m_all = sum(vals[n_single_c:]) / max(1, len(vals) - n_single_c)
            gaps_c.append(abs(m_single - m_all))
        inter_gap_c_max = round(max(gaps_c), 3) if gaps_c else 0.0

    return {
        "ensemble_mode": "sota_10fold_single_plus_multitask",
        "atom_h_shifts": atom_h_shifts,
        "atom_h_stds": atom_h_stds,
        "fold_h_shifts": fold_h_shifts,
        "atom_c_shifts": atom_c_shifts,
        "atom_c_stds": atom_c_stds,
        "fold_c_shifts": fold_c_shifts,
        "n_folds_1h": n_folds_h,
        "n_folds_13c": n_folds_c,
        "folds_1h": folds_h,
        "folds_13c": folds_c,
        "inter_ensemble_1h_gap_max_ppm": inter_gap_h_max,
        "inter_ensemble_13c_gap_max_ppm": inter_gap_c_max,
        "device": ensemble.device,
        "zenodo_doi": ensemble.manifest.get("zenodo_doi"),
        "manifest_sha256": ensemble.manifest_sha256,
        "dict_sha256": ensemble.dict_sha256,
        "checkpoint_sha256": checkpoint_sha256,
    }
