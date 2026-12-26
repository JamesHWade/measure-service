#!/usr/bin/env python3
"""Download and strip liquid-state NMRNet 5-fold weights from Zenodo 19142375 via HTTP Range.

Streams only the selected liquid-state NMR checkpoints (H, C, and/or All nuclei)
from the 38 GB Zenodo archive (DOI: 10.5281/zenodo.19142375, CC-BY-4.0) using ZIP64
HTTP Range requests, strips Adam optimizer state into safe ``weights_only=True``
PyTorch inference tensors, converts ``target_scaler.ss`` into plain ``scaler.json``,
and writes a SHA-256 ``manifest.json`` for offline blind verification.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import io
import json
import os
import struct
import sys
import tempfile
import urllib.request
import zlib
from pathlib import Path
from typing import Any

ZENODO_RECORD_ID = "19142375"
ZENODO_DOI = "10.5281/zenodo.19142375"
ZENODO_WEIGHTS_URL = f"https://zenodo.org/api/records/{ZENODO_RECORD_ID}/files/weights.zip/content"

LIQUID_ROOT = "weights/finetune/liquid"
DICT_MEMBER = f"{LIQUID_ROOT}/mol_dict.txt"

NUCLEUS_DIRS: dict[str, str] = {
    "H": (
        f"{LIQUID_ROOT}/"
        "H_mol_pre_all_h_220816_global_0_kener_gauss_atomdes_0_unimol_large_atom_regloss_mae_lr_5e-3_bs_16_0.06_400"
    ),
    "C": (
        f"{LIQUID_ROOT}/"
        "C_mol_pre_all_h_220816_global_0_kener_gauss_atomdes_0_unimol_large_atom_regloss_mae_lr_1e-3_bs_16_0.06_200"
    ),
    "All": (
        f"{LIQUID_ROOT}/"
        "All_mol_pre_all_h_220816_global_0_kener_gauss_atomdes_0_unimol_large_atom_regloss_mae_lr_1e-4_bs_8_0.06_50"
    ),
}


def _http_range_get(url: str, start: int, end: int) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "Range": f"bytes={start}-{end}",
            "User-Agent": "measure-service-nmrnet-downloader/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def _parse_zip64_directory(url: str) -> dict[str, tuple[int, int, int, int]]:
    """Read ZIP64 central directory via HTTP Range without downloading the archive."""
    req = urllib.request.Request(
        url,
        method="HEAD",
        headers={"User-Agent": "measure-service-nmrnet-downloader/1.0"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        size = int(resp.headers["Content-Length"])

    tail_len = min(size, 65536)
    tail = _http_range_get(url, size - tail_len, size - 1)
    eocd = tail.rfind(b"PK\x05\x06")
    if eocd < 0:
        raise RuntimeError("ZIP end-of-central-directory record not found")
    cd_size, cd_off = struct.unpack_from("<II", tail, eocd + 12)
    if cd_off == 0xFFFFFFFF or cd_size == 0xFFFFFFFF:
        loc = tail.rfind(b"PK\x06\x07")
        if loc < 0:
            raise RuntimeError("ZIP64 EOCD locator not found")
        z64_off = struct.unpack_from("<Q", tail, loc + 8)[0]
        z64 = _http_range_get(url, z64_off, z64_off + 55)
        cd_size, cd_off = struct.unpack_from("<QQ", z64, 40)

    cd = _http_range_get(url, cd_off, cd_off + cd_size - 1)
    entries: dict[str, tuple[int, int, int, int]] = {}
    pos = 0
    while pos + 46 <= len(cd) and cd[pos : pos + 4] == b"PK\x01\x02":
        comp_method = struct.unpack_from("<H", cd, pos + 10)[0]
        csize, usize, nlen, elen, clen = struct.unpack_from("<IIHHH", cd, pos + 20)
        lhoff = struct.unpack_from("<I", cd, pos + 42)[0]
        name = cd[pos + 46 : pos + 46 + nlen].decode("utf-8", "replace")
        extra = cd[pos + 46 + nlen : pos + 46 + nlen + elen]
        ep = 0
        while ep + 4 <= len(extra):
            hid, hsz = struct.unpack_from("<HH", extra, ep)
            if hid == 1:
                vals = extra[ep + 4 : ep + 4 + hsz]
                vp = 0
                if usize == 0xFFFFFFFF:
                    usize = struct.unpack_from("<Q", vals, vp)[0]
                    vp += 8
                if csize == 0xFFFFFFFF:
                    csize = struct.unpack_from("<Q", vals, vp)[0]
                    vp += 8
                if lhoff == 0xFFFFFFFF:
                    lhoff = struct.unpack_from("<Q", vals, vp)[0]
                    vp += 8
            ep += 4 + hsz
        entries[name] = (comp_method, csize, usize, lhoff)
        pos += 46 + nlen + elen + clen
    return entries


def _stream_zip_member(
    url: str,
    entry: tuple[int, int, int, int],
    dest_path: Path,
    *,
    chunk_bytes: int = 4 * 1024 * 1024,
) -> None:
    """Stream and inflate a single ZIP member directly to disk using Range requests."""
    comp_method, csize, _usize, lhoff = entry
    lh = _http_range_get(url, lhoff, lhoff + 29)
    lnlen, lelen = struct.unpack_from("<HH", lh, 26)
    data_off = lhoff + 30 + lnlen + lelen
    data_end = data_off + csize - 1

    req = urllib.request.Request(
        url,
        headers={
            "Range": f"bytes={data_off}-{data_end}",
            "User-Agent": "measure-service-nmrnet-downloader/1.0",
        },
    )
    decomp = zlib.decompressobj(-zlib.MAX_WBITS) if comp_method == 8 else None
    with urllib.request.urlopen(req, timeout=300) as resp, dest_path.open("wb") as out:
        while True:
            buf = resp.read(chunk_bytes)
            if not buf:
                break
            if decomp is not None:
                out.write(decomp.decompress(buf))
            else:
                out.write(buf)
        if decomp is not None:
            out.write(decomp.flush())


def _parse_joblib_scaler_bytes(raw: bytes) -> dict[str, Any]:
    """Decode sklearn StandardScaler saved by joblib without requiring joblib/sklearn."""
    resolved: dict[str, list[float]] = {}
    for key in (b"mean_", b"var_", b"scale_"):
        idx = raw.find(key)
        if idx < 0:
            continue
        marker = b"K\x10ub"
        m_pos = raw.find(marker, idx)
        if m_pos < 0:
            continue
        ub_end = m_pos + len(marker)
        pad_len = raw[ub_end]
        val_off = ub_end + 1 + pad_len
        val = struct.unpack_from("<d", raw, val_off)[0]
        resolved[key.decode("ascii")] = [float(val)]

    if "mean_" not in resolved or "scale_" not in resolved:
        # Optional fallback if joblib/sklearn is installed and layout differs
        import joblib  # type: ignore[import-not-found]

        obj = joblib.load(io.BytesIO(raw))
        resolved["mean_"] = [float(x) for x in obj.mean_.ravel()]
        resolved["scale_"] = [float(x) for x in obj.scale_.ravel()]
    elif "var_" in resolved:
        # Sanity-check binary alignment: sqrt(var_) must match scale_ to machine precision
        if abs((resolved["var_"][0] ** 0.5) - resolved["scale_"][0]) > 1e-6:
            raise RuntimeError(
                f"Scaler binary verification failed: sqrt(var) != scale ({resolved})"
            )

    return {
        "mean": resolved["mean_"],
        "scale": resolved["scale_"],
        "source": "target_scaler.ss",
    }


def _extract_model_state_dict(
    raw_pt_path: Path, out_pt_path: Path, *, fp16: bool
) -> dict[str, Any]:
    """Strip training optimizer/unicore objects into a safe weights_only=True inference tensor dict."""
    import torch

    # Raw upstream training checkpoints contain argparse.Namespace / unicore metadata
    # alongside the model state_dict; we extract strictly Tensor values and re-save
    # them as a pure dict[str, Tensor] loadable with weights_only=True.
    raw_ckpt = torch.load(raw_pt_path, map_location="cpu", weights_only=False)
    model_sd = raw_ckpt.get("model", raw_ckpt)
    clean_sd: dict[str, torch.Tensor] = {}
    for key, tensor in model_sd.items():
        if not isinstance(tensor, torch.Tensor):
            continue
        t = tensor.detach().cpu()
        if fp16 and t.is_floating_point():
            t = t.to(torch.float16)
        else:
            t = t.contiguous()
        clean_sd[str(key)] = t

    out_pt_path.parent.mkdir(parents=True, exist_ok=True)
    torch.save(clean_sd, out_pt_path)

    # Verify the stripped checkpoint loads cleanly with weights_only=True
    reloaded = torch.load(out_pt_path, map_location="cpu", weights_only=True)
    assert len(reloaded) == len(clean_sd)

    # Infer architecture config cleanly from tensor shapes
    vocab_size, embed_dim = clean_sd["embed_tokens.weight"].shape
    ffn_dim = clean_sd["encoder.layers.0.fc1.weight"].shape[0]
    n_heads = clean_sd["gbf_proj.linear2.weight"].shape[0]
    n_layers = sum(
        1 for k in clean_sd if k.startswith("encoder.layers.") and k.endswith(".fc1.weight")
    )
    head_keys = [
        k.split(".")[1]
        for k in clean_sd
        if k.startswith("node_classification_heads.") and k.endswith(".out_proj.weight")
    ]
    return {
        "n_tensors": len(clean_sd),
        "dtype": "float16" if fp16 else "float32",
        "vocab_size": int(vocab_size),
        "embed_dim": int(embed_dim),
        "ffn_embed_dim": int(ffn_dim),
        "attention_heads": int(n_heads),
        "encoder_layers": int(n_layers),
        "node_head_name": head_keys[0] if head_keys else "nmr_head",
        "size_mb": round(out_pt_path.stat().st_size / 1e6, 2),
        "sha256": hashlib.sha256(out_pt_path.read_bytes()).hexdigest(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download & strip liquid-state NMRNet 5-fold weights from Zenodo 19142375"
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(
            os.environ.get("MEASURE_NMR_CHECKPOINT_DIR")
            or Path.home() / ".cache" / "measure-nmr" / "nmrnet"
        ),
        help="Destination directory for stripped weights_only checkpoints and manifest.json",
    )
    parser.add_argument(
        "--nuclei",
        nargs="+",
        choices=["H", "C", "All"],
        default=["H", "C"],
        help="Liquid-state ensembles to fetch (default: H C dedicated 5-fold models)",
    )
    parser.add_argument(
        "--folds",
        nargs="+",
        type=int,
        default=[0, 1, 2, 3, 4],
        help="Fold indices to fetch (default: 0 1 2 3 4)",
    )
    parser.add_argument(
        "--fp32",
        action="store_true",
        help="Store stripped inference tensors in float32 instead of float16",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Concurrent fold download workers (default: 4)",
    )
    args = parser.parse_args()

    out_dir: Path = args.out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    fp16 = not args.fp32

    print(f"Indexing Zenodo {ZENODO_RECORD_ID} weights.zip via HTTP Range...")
    entries = _parse_zip64_directory(ZENODO_WEIGHTS_URL)

    # 1. Fetch mol_dict.txt
    dict_dest = out_dir / "mol_dict.txt"
    _stream_zip_member(ZENODO_WEIGHTS_URL, entries[DICT_MEMBER], dict_dest)
    dict_sha = hashlib.sha256(dict_dest.read_bytes()).hexdigest()
    print(f"Saved {dict_dest.name} (sha256={dict_sha[:16]})")

    manifest_path = out_dir / "manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    else:
        manifest = {
            "schema": "measure-nmrnet-manifest/1",
            "zenodo_record_id": ZENODO_RECORD_ID,
            "zenodo_doi": ZENODO_DOI,
            "license": "CC-BY-4.0 (weights) / MIT (architecture)",
            "dict_file": "mol_dict.txt",
            "dict_sha256": dict_sha,
            "ensembles": {},
        }
    manifest["dict_sha256"] = dict_sha

    for nuc in args.nuclei:
        nuc_dir_remote = NUCLEUS_DIRS[nuc]
        nuc_dir_local = out_dir / nuc
        nuc_dir_local.mkdir(parents=True, exist_ok=True)

        # Fetch and decode target_scaler.ss -> scaler.json
        with tempfile.NamedTemporaryFile(suffix=".ss") as tmp_ss:
            _stream_zip_member(
                ZENODO_WEIGHTS_URL,
                entries[f"{nuc_dir_remote}/target_scaler.ss"],
                Path(tmp_ss.name),
            )
            scaler_data = _parse_joblib_scaler_bytes(Path(tmp_ss.name).read_bytes())
        scaler_path = nuc_dir_local / "scaler.json"
        scaler_path.write_text(json.dumps(scaler_data, indent=2) + "\n", encoding="utf-8")
        print(f"[{nuc}] scaler.json: mean={scaler_data['mean']}, scale={scaler_data['scale']}")

        ens_entry = manifest["ensembles"].setdefault(
            nuc,
            {
                "scaler_file": f"{nuc}/scaler.json",
                "mean": scaler_data["mean"],
                "scale": scaler_data["scale"],
                "folds": {},
            },
        )
        ens_entry["mean"] = scaler_data["mean"]
        ens_entry["scale"] = scaler_data["scale"]

        pending_jobs: list[tuple[int, str, Path]] = []
        for fold in args.folds:
            remote_pt = f"{nuc_dir_remote}/cv_seed_42_fold_{fold}/checkpoint_best.pt"
            local_pt = nuc_dir_local / f"fold_{fold}.pt"
            if local_pt.exists() and str(fold) in ens_entry["folds"]:
                print(f"[{nuc} fold {fold}] already present at {local_pt.name}, skipping download")
                continue
            pending_jobs.append((fold, remote_pt, local_pt))

        def _fetch_one(job: tuple[int, str, Path]) -> tuple[int, Path, dict[str, Any]]:
            fold_idx, rem_pt, loc_pt = job
            print(
                f"[{nuc} fold {fold_idx}] streaming {entries[rem_pt][1] / 1e6:.1f} MB from Zenodo...",
                flush=True,
            )
            with tempfile.NamedTemporaryFile(suffix=".pt") as tmp_pt:
                _stream_zip_member(ZENODO_WEIGHTS_URL, entries[rem_pt], Path(tmp_pt.name))
                meta = _extract_model_state_dict(Path(tmp_pt.name), loc_pt, fp16=fp16)
            return fold_idx, loc_pt, meta

        if pending_jobs:
            max_w = max(1, min(int(args.workers), len(pending_jobs)))
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_w) as pool:
                for fold_idx, loc_pt, meta in pool.map(_fetch_one, pending_jobs):
                    ens_entry["folds"][str(fold_idx)] = {
                        "file": f"{nuc}/fold_{fold_idx}.pt",
                        **meta,
                    }
                    print(
                        f"[{nuc} fold {fold_idx}] saved safe weights_only {loc_pt.name} "
                        f"({meta['size_mb']} MB {meta['dtype']}, layers={meta['encoder_layers']}, "
                        f"sha256={meta['sha256'][:16]})",
                        flush=True,
                    )
                    manifest_path.write_text(
                        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
                    )

    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote manifest: {manifest_path}")
    print(
        f"Set MEASURE_NMR_CHECKPOINT_DIR={out_dir} to activate engine='sota_5fold' "
        "(and engine='sota_10fold' when H, C, and All ensembles are downloaded)."
    )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
