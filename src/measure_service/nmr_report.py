"""Self-contained zero-dependency offline HTML report for NMR verification evidence.

Renders mirror 1D stick spectra (experimental vs zero-offset forward simulation),
diagonal parity plots (delta_pred vs delta_exp with tolerance bands and highlighted
rdFMCS diagnostic outliers), candidate leaderboard, 25-gate badges, abstention
disclosures, and SHA-256 provenance digests without external scripts or CDNs.
"""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any


def _esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def _svg_diagonal_parity(
    matches: list[dict[str, Any]],
    *,
    title: str,
    tolerance_ppm: float,
    diagnostic_atoms: set[int] | None = None,
    atom_key: str = "atom_indices",
) -> str:
    pts = [m for m in matches if m.get("obs_ppm") is not None and m.get("pred_ppm") is not None]
    if not pts:
        return f'<div class="empty-plot">No matched peaks for {_esc(title)}</div>'

    vals = [float(p["obs_ppm"]) for p in pts] + [float(p["pred_ppm"]) for p in pts]
    lo = min(vals) - tolerance_ppm * 1.5
    hi = max(vals) + tolerance_ppm * 1.5
    span = max(hi - lo, 1e-6)

    w, h = 420.0, 320.0
    ml, mr, mt, mb = 56.0, 20.0, 34.0, 44.0
    pw, ph = w - ml - mr, h - mt - mb

    def sx(v: float) -> float:
        return ml + (v - lo) / span * pw

    def sy(v: float) -> float:
        return mt + ph - (v - lo) / span * ph

    # Shaded +/- tolerance diagonal band
    band_pts = [
        (sx(lo), sy(min(hi, lo + tolerance_ppm))),
        (sx(max(lo, hi - tolerance_ppm)), sy(hi)),
        (sx(hi), sy(hi)),
        (sx(hi), sy(max(lo, hi - tolerance_ppm))),
        (sx(min(hi, lo + tolerance_ppm)), sy(lo)),
        (sx(lo), sy(lo)),
    ]
    band_poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in band_pts)

    circles = []
    for p in pts:
        ox, py = float(p["obs_ppm"]), float(p["pred_ppm"])
        atoms = set(p.get(atom_key, []))
        is_diag = bool(diagnostic_atoms and (atoms & diagnostic_atoms))
        color = "#AA4619" if is_diag else "#006A78"
        radius = 4.5 if is_diag else 3.5
        err = py - ox
        tip = f"obs={ox:.2f}, pred={py:.2f}, diff={err:+.2f} ppm"
        circles.append(
            f'<circle cx="{sx(ox):.1f}" cy="{sy(py):.1f}" r="{radius}" '
            f'fill="{color}" fill-opacity="0.88" stroke="#ffffff" stroke-width="0.8">'
            f"<title>{_esc(tip)}</title></circle>"
        )

    return (
        f'<svg viewBox="0 0 {w:.0f} {h:.0f}" class="plot" role="img" '
        f'aria-label="{_esc(title)} diagonal parity plot">'
        f'<rect x="{ml}" y="{mt}" width="{pw}" height="{ph}" fill="#fafbfc" stroke="#d0d7de"/>'
        f'<polygon points="{band_poly}" fill="#b8dcd8" fill-opacity="0.38"/>'
        f'<line x1="{sx(lo):.1f}" y1="{sy(lo):.1f}" x2="{sx(hi):.1f}" y2="{sy(hi):.1f}" '
        f'stroke="#57606a" stroke-dasharray="4 3" stroke-width="1"/>'
        f"{''.join(circles)}"
        f'<text x="{ml + pw / 2:.1f}" y="20" text-anchor="middle" font-size="13" font-weight="600" fill="#1f2328">{_esc(title)}</text>'
        f'<text x="{ml + pw / 2:.1f}" y="{h - 10:.1f}" text-anchor="middle" font-size="11" fill="#57606a">Experimental (ppm)</text>'
        f'<text x="16" y="{mt + ph / 2:.1f}" text-anchor="middle" font-size="11" fill="#57606a" '
        f'transform="rotate(-90 16 {mt + ph / 2:.1f})">Predicted (ppm)</text>'
        f'<text x="{ml}" y="{mt + ph + 14:.1f}" font-size="10" fill="#57606a">{lo:.1f}</text>'
        f'<text x="{ml + pw:.1f}" y="{mt + ph + 14:.1f}" text-anchor="end" font-size="10" fill="#57606a">{hi:.1f}</text>'
        f"</svg>"
    )


def _svg_mirror_sticks(
    matches: list[dict[str, Any]],
    *,
    title: str,
    predicted_groups: list[dict[str, Any]] | None = None,
) -> str:
    obs_vals = [float(m["obs_ppm"]) for m in matches if m.get("obs_ppm") is not None]
    pred_entries: list[tuple[float, bool]] = []
    if predicted_groups:
        matched_gids = {
            str(m["group_id"])
            for m in matches
            if not m.get("unmatched") and m.get("group_id") is not None
        }
        matched_shifts = [
            float(m["pred_ppm"])
            for m in matches
            if not m.get("unmatched") and m.get("pred_ppm") is not None
        ]
        for grp in predicted_groups:
            if grp.get("exchanged_in_solvent"):
                continue
            shift = grp.get("shift_ppm")
            if shift is None:
                continue
            s_val = float(shift)
            gid = grp.get("group_id")
            if gid is not None and matched_gids:
                is_matched = str(gid) in matched_gids
            else:
                is_matched = any(abs(s_val - ms) <= 1e-3 for ms in matched_shifts)
            pred_entries.append((s_val, is_matched))
    else:
        pred_entries = [
            (float(m["pred_ppm"]), True) for m in matches if m.get("pred_ppm") is not None
        ]

    all_vals = obs_vals + [v for v, _ in pred_entries]
    if not all_vals:
        return f'<div class="empty-plot">No stick peaks for {_esc(title)}</div>'

    lo = min(all_vals) - max(0.5, 0.05 * (max(all_vals) - min(all_vals)))
    hi = max(all_vals) + max(0.5, 0.05 * (max(all_vals) - min(all_vals)))
    span = max(hi - lo, 1e-6)

    w, h = 640.0, 190.0
    ml, mr, mt, mb = 44.0, 20.0, 28.0, 36.0
    pw, ph = w - ml - mr, h - mt - mb
    mid_y = mt + ph / 2.0

    # Reversed NMR ppm axis (high ppm on left, low ppm on right)
    def sx(v: float) -> float:
        return ml + (hi - v) / span * pw

    sticks = []
    for v in obs_vals:
        x = sx(v)
        sticks.append(
            f'<line x1="{x:.1f}" y1="{mid_y:.1f}" x2="{x:.1f}" y2="{mt + 10:.1f}" '
            f'stroke="#006A78" stroke-width="1.6"><title>Exp {v:.2f} ppm</title></line>'
        )
    for v, is_matched in pred_entries:
        x = sx(v)
        if is_matched:
            sticks.append(
                f'<line x1="{x:.1f}" y1="{mid_y:.1f}" x2="{x:.1f}" y2="{mt + ph - 10:.1f}" '
                f'stroke="#AA4619" stroke-width="1.6"><title>Pred {v:.2f} ppm</title></line>'
            )
        else:
            sticks.append(
                f'<line x1="{x:.1f}" y1="{mid_y:.1f}" x2="{x:.1f}" y2="{mt + ph - 10:.1f}" '
                f'stroke="#d97706" stroke-dasharray="3 2" stroke-width="1.6">'
                f"<title>Pred (unmatched) {v:.2f} ppm</title></line>"
            )

    return (
        f'<svg viewBox="0 0 {w:.0f} {h:.0f}" class="plot wide" role="img" '
        f'aria-label="{_esc(title)} mirror stick spectrum">'
        f'<rect x="{ml}" y="{mt}" width="{pw}" height="{ph}" fill="#fafbfc" stroke="#d0d7de"/>'
        f'<line x1="{ml}" y1="{mid_y:.1f}" x2="{ml + pw:.1f}" y2="{mid_y:.1f}" stroke="#57606a" stroke-width="1"/>'
        f"{''.join(sticks)}"
        f'<text x="{ml + pw / 2:.1f}" y="18" text-anchor="middle" font-size="13" font-weight="600" fill="#1f2328">{_esc(title)}</text>'
        f'<text x="{ml + 6}" y="{mt + 14}" font-size="10" fill="#006A78">Experimental (up)</text>'
        f'<text x="{ml + 6}" y="{mt + ph - 6}" font-size="10" fill="#AA4619">Forward simulated (down)</text>'
        f'<text x="{ml}" y="{mt + ph + 14:.1f}" font-size="10" fill="#57606a">{hi:.1f} ppm</text>'
        f'<text x="{ml + pw:.1f}" y="{mt + ph + 14:.1f}" text-anchor="end" font-size="10" fill="#57606a">{lo:.1f} ppm</text>'
        f"</svg>"
    )


def _svg_measured_window_deconvolution(inspection_record: dict[str, Any]) -> str:
    """Render an owned measured 1D ppm window alongside its Lorentzian deconvolution fit."""
    res = inspection_record.get("result", {})
    pts = res.get("points", [])
    if not pts:
        return '<div class="empty-plot">No measured window points</div>'
    xs = [float(p["ppm"]) for p in pts]
    ys_raw = [p["intensity"] for p in pts]
    valid_ys = [float(v) for v in ys_raw if v is not None]
    if not valid_ys:
        return '<div class="empty-plot">All points in this window are masked</div>'

    lo_x, hi_x = min(xs), max(xs)
    span_x = max(hi_x - lo_x, 1e-6)
    deconv = res.get("deconvolution")
    all_y = list(valid_ys)
    if deconv:
        all_y.extend(float(v) for v in deconv.get("fitted", []))
    lo_y, hi_y = min(all_y), max(all_y)
    raw_span_y = hi_y - lo_y
    pad_y = 0.08 * raw_span_y if raw_span_y > 0.0 else 1.0
    lo_y -= pad_y
    hi_y += pad_y
    span_y = hi_y - lo_y

    w, h = 640.0, 230.0
    ml, mr, mt, mb = 52.0, 20.0, 30.0, 38.0
    pw, ph = w - ml - mr, h - mt - mb

    # Reversed NMR ppm axis (high ppm left, low ppm right)
    def sx(v: float) -> float:
        return ml + (hi_x - v) / span_x * pw

    def sy(v: float) -> float:
        return mt + ph - (v - lo_y) / span_y * ph

    # Shaded masked excluded intervals
    excl_rects = []
    for iv in res.get("overlapped_exclusions", []):
        x_left = sx(min(hi_x, float(iv["hi_ppm"])))
        x_right = sx(max(lo_x, float(iv["lo_ppm"])))
        excl_rects.append(
            f'<rect x="{x_left:.1f}" y="{mt:.1f}" width="{max(1.0, x_right - x_left):.1f}" '
            f'height="{ph:.1f}" fill="#fde68a" fill-opacity="0.45"/>'
        )

    # Break polyline across None (masked) gaps so we never visually bridge gaps
    segments: list[str] = []
    cur: list[str] = []
    for x, y in zip(xs, ys_raw):
        if y is None:
            if len(cur) >= 2:
                segments.append(
                    f'<polyline fill="none" stroke="#0f172a" stroke-width="1.6" points="{" ".join(cur)}"/>'
                )
            cur = []
        else:
            cur.append(f"{sx(x):.1f},{sy(float(y)):.1f}")
    if len(cur) >= 2:
        segments.append(
            f'<polyline fill="none" stroke="#0f172a" stroke-width="1.6" points="{" ".join(cur)}"/>'
        )

    fit_svg = ""
    comp_markers = ""
    if deconv and deconv.get("ppm") and deconv.get("fitted"):
        fit_pts = " ".join(
            f"{sx(float(x)):.1f},{sy(float(f)):.1f}"
            for x, f in zip(deconv["ppm"], deconv["fitted"])
        )
        fit_svg = (
            f'<polyline fill="none" stroke="#AA4619" stroke-width="1.4" '
            f'stroke-dasharray="4 2" points="{fit_pts}"/>'
        )
        markers = []
        for comp in deconv.get("components", []):
            cx = sx(float(comp["center_ppm"]))
            markers.append(
                f'<line x1="{cx:.1f}" y1="{mt:.1f}" x2="{cx:.1f}" y2="{mt + ph:.1f}" '
                f'stroke="#006A78" stroke-dasharray="2 3" stroke-width="1"/>'
            )
        comp_markers = "".join(markers)

    title_txt = (
        f"Measured {inspection_record.get('nucleus', '1H')} Window [{lo_x:.3f}, {hi_x:.3f}] ppm"
    )
    subtitle_txt = (
        f"Lorentzian fit R2={deconv['r_squared']:.4f} ({deconv['n_components']} comp)"
        if deconv
        else "Measured trace (deconvolution skipped or masked)"
    )

    return (
        f'<svg viewBox="0 0 {w:.0f} {h:.0f}" class="plot wide" role="img" '
        f'aria-label="{_esc(title_txt)}">'
        f'<rect x="{ml}" y="{mt}" width="{pw}" height="{ph}" fill="#fafbfc" stroke="#d0d7de"/>'
        f"{''.join(excl_rects)}"
        f"{comp_markers}"
        f"{''.join(segments)}"
        f"{fit_svg}"
        f'<text x="{ml + pw / 2:.1f}" y="18" text-anchor="middle" font-size="13" font-weight="600" fill="#1f2328">{_esc(title_txt)}</text>'
        f'<text x="{ml + 6}" y="{mt + 13}" font-size="10" fill="#0f172a">Measured curve (solid) vs Lorentzian fit (dashed): {_esc(subtitle_txt)}</text>'
        f'<text x="{ml}" y="{mt + ph + 14:.1f}" font-size="10" fill="#57606a">{hi_x:.3f} ppm</text>'
        f'<text x="{ml + pw:.1f}" y="{mt + ph + 14:.1f}" text-anchor="end" font-size="10" fill="#57606a">{lo_x:.3f} ppm</text>'
        f"</svg>"
    )


def _svg_2d_verification_map(plane_report: dict[str, Any]) -> str:
    """Render an inline SVG 2D cross-peak verification map (observed vs candidate predicted)."""
    matches = plane_report.get("peak_matches", [])
    if not matches:
        return '<div class="empty-plot">No observed 2D cross-peaks in plane</div>'

    f2s = [float(m["obs_f2_ppm"]) for m in matches] + [
        float(m["pred_f2_ppm"]) for m in matches if m.get("pred_f2_ppm") is not None
    ]
    f1s = [float(m["obs_f1_ppm"]) for m in matches] + [
        float(m["pred_f1_ppm"]) for m in matches if m.get("pred_f1_ppm") is not None
    ]
    lo2, hi2 = min(f2s) - 0.6, max(f2s) + 0.6
    lo1, hi1 = min(f1s) - 8.0, max(f1s) + 8.0
    span2 = max(hi2 - lo2, 1e-6)
    span1 = max(hi1 - lo1, 1e-6)

    w, h = 540.0, 340.0
    ml, mr, mt, mb = 56.0, 22.0, 34.0, 42.0
    pw, ph = w - ml - mr, h - mt - mb

    # Reversed IUPAC axes (high ppm left / top)
    def sx(v: float) -> float:
        return ml + (hi2 - v) / span2 * pw

    def sy(v: float) -> float:
        return mt + (v - lo1) / span1 * ph

    elems = []
    for m in matches:
        ox, oy = sx(float(m["obs_f2_ppm"])), sy(float(m["obs_f1_ppm"]))
        if m.get("matched") and m.get("pred_f2_ppm") is not None:
            px, py = sx(float(m["pred_f2_ppm"])), sy(float(m["pred_f1_ppm"]))
            elems.append(
                f'<line x1="{ox:.1f}" y1="{oy:.1f}" x2="{px:.1f}" y2="{py:.1f}" '
                'stroke="#94a3b8" stroke-dasharray="2 2" stroke-width="1"/>'
            )
            elems.append(
                f'<rect x="{px - 3.5:.1f}" y="{py - 3.5:.1f}" width="7" height="7" '
                'fill="none" stroke="#AA4619" stroke-width="1.3"/>'
            )
        color = "#dc2626" if m.get("obs_sign") == 1 else "#1d4ed8"
        stroke = "#116329" if m.get("matched") else "#cf222e"
        elems.append(
            f'<circle cx="{ox:.1f}" cy="{oy:.1f}" r="4.5" fill="{color}" '
            f'fill-opacity="0.82" stroke="{stroke}" stroke-width="1.4">'
            f"<title>Obs ({m['obs_f2_ppm']}, {m['obs_f1_ppm']}) matched={m['matched']}</title></circle>"
        )

    title_txt = (
        f"Measured 2D {plane_report.get('experiment', 'HSQC')} Verification "
        f"(recall {plane_report.get('n_matched_obs')}/{plane_report.get('n_observed_peaks')})"
    )
    return (
        f'<svg viewBox="0 0 {w:.0f} {h:.0f}" class="plot wide" role="img" '
        f'aria-label="{_esc(title_txt)}">'
        f'<rect x="{ml}" y="{mt}" width="{pw}" height="{ph}" fill="#fafbfc" stroke="#d0d7de"/>'
        f"{''.join(elems)}"
        f'<text x="{ml + pw / 2:.1f}" y="20" text-anchor="middle" font-size="13" font-weight="600" fill="#1f2328">{_esc(title_txt)}</text>'
        f'<text x="{ml + pw / 2:.1f}" y="{h - 10:.1f}" text-anchor="middle" font-size="11" fill="#57606a">F2 1H (ppm, reversed)</text>'
        f'<text x="16" y="{mt + ph / 2:.1f}" text-anchor="middle" font-size="11" fill="#57606a" '
        f'transform="rotate(-90 16 {mt + ph / 2:.1f})">F1 (ppm)</text>'
        f'<text x="{ml}" y="{mt + ph + 14:.1f}" font-size="10" fill="#57606a">{hi2:.1f}</text>'
        f'<text x="{ml + pw:.1f}" y="{mt + ph + 14:.1f}" text-anchor="end" font-size="10" fill="#57606a">{lo2:.1f}</text>'
        f"</svg>"
    )


def render_nmr_report_html(
    evaluation_record: dict[str, Any],
    *,
    comparison_record: dict[str, Any] | None = None,
    window_inspections: list[dict[str, Any]] | None = None,
    title: str = "NMR Structure Verification Report",
) -> str:
    """Render a self-contained offline HTML report from persisted verification evidence."""
    result = evaluation_record["result"]
    provenance = evaluation_record["provenance"]
    leaderboard = result.get("leaderboard", [])
    top = leaderboard[0] if leaderboard else None

    rows_html = []
    for cand in leaderboard:
        gate_badge = "PASS" if cand.get("passed_all_gates") else "FAIL"
        badge_cls = "badge-pass" if cand.get("passed_all_gates") else "badge-fail"
        rows_html.append(
            "<tr>"
            f"<td>#{_esc(cand.get('rank'))}</td>"
            f"<td>{_esc(cand.get('label'))}</td>"
            f"<td><code>{_esc(cand.get('inchikey_14') or 'invalid')}</code></td>"
            f"<td><code>{_esc(cand.get('level1_smiles') or cand.get('input_structure'))}</code></td>"
            f"<td>{_esc(cand.get('score'))}</td>"
            f"<td>{_esc(cand.get('posterior_probability'))}</td>"
            f"<td>{_esc(cand.get('mae_13c_ppm'))}</td>"
            f"<td>{_esc(cand.get('mae_1h_ppm'))}</td>"
            f'<td><span class="badge {badge_cls}">{_esc(cand.get("n_gates_passed"))}/{_esc(cand.get("n_gates_total"))} {gate_badge}</span></td>'
            f"<td>{_esc(cand.get('stereo_regime'))}</td>"
            "</tr>"
        )

    abstention_html = ""
    if result.get("abstain") or result.get("abstention_reasons"):
        reasons = "".join(f"<li>{_esc(r)}</li>" for r in result.get("abstention_reasons", []))
        abstention_html = (
            '<section class="banner-warn">'
            f"<strong>Confidence tier: {_esc(result.get('confidence_tier'))} "
            f"(abstain={_esc(result.get('abstain'))}, H0 reserve={_esc(result.get('reserve_h0_probability'))})</strong>"
            f"<ul>{reasons}</ul></section>"
        )

    def _solvent_token(obj: Any) -> str | None:
        if isinstance(obj, dict):
            val = obj.get("canonical_name") or obj.get("raw_name")
            return str(val).strip().lower() if val else None
        if isinstance(obj, str) and obj.strip():
            return obj.strip().lower()
        return None

    def _obs_13c_sig(match_list: list[dict[str, Any]]) -> list[float]:
        return sorted(
            round(float(m["obs_ppm"]), 4) for m in match_list if m.get("obs_ppm") is not None
        )

    def _obs_1h_sig(
        match_list: list[dict[str, Any]],
    ) -> list[tuple[float, bool, str, bool, float]]:
        return sorted(
            (
                round(float(m["obs_ppm"]), 4),
                m.get("obs_multiplicity") is not None,
                "" if m.get("obs_multiplicity") is None else str(m.get("obs_multiplicity")),
                m.get("obs_integral_h") is not None,
                0.0 if m.get("obs_integral_h") is None else round(float(m["obs_integral_h"]), 4),
            )
            for m in match_list
            if m.get("obs_ppm") is not None
        )

    plots_html = ""
    comparison_evidence_mismatch = False
    if top is not None:
        m13 = top.get("alignment_13c", {}).get("matches", [])
        m1h = top.get("alignment_1h", {}).get("matches", [])
        pred_13c = top.get("predicted_13c") or []
        pred_1h = top.get("predicted_1h") or []
        diag_atoms: set[int] | None = None
        if comparison_record is not None:
            cmp_res = comparison_record.get("result", {})
            top_ik = top.get("inchikey_27")
            top_smi = top.get("level2_smiles")
            matched_cmp: dict[str, Any] | None = None
            for cand_key in ("candidate_a", "candidate_b"):
                c_block = cmp_res.get(cand_key) or {}
                c_std = c_block.get("standard") or {}
                if (top_ik and c_std.get("inchikey_27") == top_ik) or (
                    top_smi and c_std.get("level2_smiles") == top_smi
                ):
                    matched_cmp = c_block
                    break
            if matched_cmp is not None:
                cmp_m13 = (matched_cmp.get("alignment_13c") or {}).get("matches") or []
                cmp_m1h = (matched_cmp.get("alignment_1h") or {}).get("matches") or []
                same_engine = cmp_res.get("engine") == result.get("engine")
                cmp_solv = _solvent_token(cmp_res.get("solvent"))
                eval_solv = _solvent_token(result.get("solvent"))
                same_solvent = cmp_solv is not None and cmp_solv == eval_solv
                same_obs = _obs_13c_sig(cmp_m13) == _obs_13c_sig(m13) and _obs_1h_sig(
                    cmp_m1h
                ) == _obs_1h_sig(m1h)
                if same_engine and same_solvent and same_obs:
                    diag_atoms = set(matched_cmp.get("diagnostic_heavy_atom_indices", []))
                    # Evidence and simulation conditions match identically; use the matched
                    # comparison candidate's alignment so atom indices match diag_atoms.
                    if cmp_m13:
                        m13 = cmp_m13
                    if cmp_m1h:
                        m1h = cmp_m1h
                else:
                    comparison_evidence_mismatch = True
        plots_html = (
            '<section class="plots">'
            f"{_svg_mirror_sticks(m13, title='Rank #1 13C Mirror Spectrum (zero-offset)', predicted_groups=pred_13c)}"
            f"{_svg_mirror_sticks(m1h, title='Rank #1 1H Mirror Spectrum (zero-offset)', predicted_groups=pred_1h)}"
            '<div class="parity-grid">'
            f"{_svg_diagonal_parity(m13, title='Rank #1 13C Diagonal Parity (+/- 3.0 ppm)', tolerance_ppm=3.0, diagnostic_atoms=diag_atoms, atom_key='atom_indices')}"
            f"{_svg_diagonal_parity(m1h, title='Rank #1 1H Diagonal Parity (+/- 0.25 ppm)', tolerance_ppm=0.25, diagnostic_atoms=diag_atoms, atom_key='parent_atom_indices')}"
            "</div></section>"
        )

    cmp_html = ""
    if comparison_record is not None:
        cmp_res = comparison_record["result"]
        judge = cmp_res.get("six_part_judge", {})
        mismatch_note = (
            '<p class="notice"><strong>Note:</strong> Comparison record used different '
            "experimental peaks or simulation conditions from the primary evaluation; "
            "the primary evaluation plots above were preserved unchanged.</p>"
            if comparison_evidence_mismatch
            else ""
        )
        cmp_html = (
            "<section><h2>Pairwise rdFMCS Localized Divergence Audit</h2>"
            f"{mismatch_note}"
            f"<p><strong>Winner:</strong> {_esc(cmp_res.get('winner'))} "
            f"(margin {_esc(cmp_res.get('score_margin'))} pts; "
            f"MCS {_esc(round(float(cmp_res.get('mcs_fraction', 0.0)) * 100, 1))}%, "
            f"Morgan Tanimoto {_esc(cmp_res.get('morgan_tanimoto'))})</p>"
            "<ul>"
            f"<li><strong>Divergence mapping:</strong> {_esc(judge.get('1_divergence_mapping'))}</li>"
            f"<li><strong>Electronic/steric trends:</strong> {_esc(judge.get('2_electronic_steric_trends'))}</li>"
            f"<li><strong>Coupling topology:</strong> {_esc(judge.get('3_coupling_topology'))}</li>"
            f"<li><strong>Verdict:</strong> {_esc(judge.get('6_verdict'))}</li>"
            "</ul></section>"
        )

    win_html = ""
    if window_inspections:
        blocks = []
        for insp in window_inspections:
            res_w = insp.get("result", {})
            comp_rows = ""
            deconv = res_w.get("deconvolution")
            if deconv:
                comp_rows = "".join(
                    f"<tr><td>#{_esc(c['component_index'])}</td>"
                    f"<td>{_esc(c['center_ppm'])}</td>"
                    f"<td>{_esc(c['hwhm_ppm'])}</td>"
                    f"<td>{_esc(c.get('fwhm_hz'))}</td>"
                    f"<td>{_esc(c['area_fraction'])}</td></tr>"
                    for c in deconv.get("components", [])
                )
            blocks.append(
                '<div class="window-card">'
                f"<p><strong>Observed measured window</strong> (<code>observed_measurement: true</code>) | "
                f"Spectrum: <code>{_esc(insp.get('spectrum_id'))}</code> | "
                f"Inspection: <code>{_esc(insp.get('inspection_id'))}</code> | "
                f"Digest: <code>{_esc(str(insp.get('result_sha256', ''))[:16])}</code></p>"
                f"{_svg_measured_window_deconvolution(insp)}"
                + (
                    "<table><thead><tr><th>Component</th><th>Center (ppm)</th><th>HWHM (ppm)</th><th>FWHM (Hz)</th><th>Area fraction</th></tr></thead>"
                    f"<tbody>{comp_rows}</tbody></table>"
                    if comp_rows
                    else ""
                )
                + "</div>"
            )
        win_html = (
            "<section><h2>Inspected Measured 1D Trace Windows (Observed Evidence)</h2>"
            + "".join(blocks)
            + "</section>"
        )

    mm_html = ""
    if top is not None and (
        top.get("evidence_2d") or top.get("evidence_ms") or top.get("evidence_ir")
    ):
        mm_parts = ["<section><h2>Multimodal 2D NMR, MS/HRMS, and Vibrational Evidence</h2>"]
        ev_2d = top.get("evidence_2d") or {}
        for pl_rep in ev_2d.get("planes", []):
            if pl_rep.get("applied"):
                mm_parts.append(_svg_2d_verification_map(pl_rep))
        ev_ms = top.get("evidence_ms") or {}
        ev_ir = top.get("evidence_ir") or {}
        ms_summary = (
            f"obs={ev_ms.get('observed_mz')} vs theo={ev_ms.get('theoretical_mz')} "
            f"({ev_ms.get('mass_error_ppm')} ppm)"
            if ev_ms.get("applied")
            else str(ev_ms.get("message", "Neutral"))
        )
        ir_summary = (
            f"{len(ev_ir.get('checks', []))} functional-group gate(s)"
            if ev_ir.get("applied")
            else str(ev_ir.get("message", "Neutral"))
        )
        mm_parts.append(
            "<table><thead><tr><th>Modality</th><th>Status</th><th>Consistent</th><th>Score delta</th><th>Summary</th></tr></thead><tbody>"
            f"<tr><td>Measured 2D NMR</td><td>{_esc('applied' if ev_2d.get('applied') else 'none')}</td>"
            f"<td>{_esc(ev_2d.get('n_active_planes', 0))} active plane(s)</td>"
            f"<td>{_esc(ev_2d.get('score_delta', 0.0))}</td>"
            f"<td>2D cross-peak coordinate and sign audit</td></tr>"
            f"<tr><td>HRMS / LC-MS</td><td>{_esc(ev_ms.get('status', 'missing'))}</td>"
            f"<td>{_esc(ev_ms.get('consistent'))}</td>"
            f"<td>{_esc(ev_ms.get('score_delta', 0.0))}</td>"
            f"<td>{_esc(ms_summary)}</td></tr>"
            f"<tr><td>FTIR / Raman</td><td>{_esc(ev_ir.get('status', 'missing'))}</td>"
            f"<td>{_esc(ev_ir.get('consistent'))}</td>"
            f"<td>{_esc(ev_ir.get('score_delta', 0.0))}</td>"
            f"<td>{_esc(ir_summary)}</td></tr>"
            "</tbody></table></section>"
        )
        mm_html = "".join(mm_parts)

    linked_rows = ""
    neural_model = provenance.get("neural_model") or result.get("neural_model_provenance")
    if isinstance(neural_model, dict):
        ckpt_map = neural_model.get("checkpoint_sha256") or {}
        ckpt_summary = ", ".join(
            f"{nuc}[{','.join(f'{k}:{str(v)[:12]}' for k, v in sorted(d.items(), key=lambda kv: int(kv[0])))}]"
            for nuc, d in sorted(ckpt_map.items())
            if isinstance(d, dict) and d
        )
        linked_rows += (
            "<tr><th>Neural Model Checkpoints</th>"
            f"<td>manifest <code>{_esc(str(neural_model.get('manifest_sha256') or '')[:16])}</code>, "
            f"dict <code>{_esc(str(neural_model.get('dict_sha256') or '')[:16])}</code>, "
            f"device <code>{_esc(neural_model.get('device'))}</code>, "
            f"1H folds <code>{_esc(neural_model.get('folds_1h'))}</code>, "
            f"13C folds <code>{_esc(neural_model.get('folds_13c'))}</code>"
            + (f", weights <code>{_esc(ckpt_summary)}</code>" if ckpt_summary else "")
            + "</td></tr>"
        )

    linked_spectra = provenance.get("linked_spectra") or {}
    for nuc, info in linked_spectra.items():
        linked_rows += (
            f"<tr><th>Linked {nuc} Spectrum / Revision</th>"
            f"<td><code>{_esc(info.get('spectrum_id'))}</code> (rev {_esc(info.get('revision_number'))}, "
            f"<code>{_esc(info.get('revision_id'))}</code>, peaks SHA-256 <code>{_esc(str(info.get('peaks_sha256', ''))[:16])}</code>)</td></tr>"
        )

    linked_evidence = provenance.get("linked_evidence") or {}
    if linked_evidence:
        spec_val = linked_evidence.get("specimen_id") or evaluation_record.get("specimen_id")
        if spec_val:
            linked_rows += f"<tr><th>Specimen ID</th><td><code>{_esc(spec_val)}</code></td></tr>"
        for key, label in (("spectrum_1h", "1H"), ("spectrum_13c", "13C")):
            sinfo = linked_evidence.get(key)
            if sinfo:
                rev_num = sinfo.get("revision_number")
                rev_txt = f"rev {_esc(rev_num)}, " if rev_num is not None else ""
                src_sha = str(sinfo.get("source_sha256", ""))[:16]
                src_txt = f", source SHA-256 <code>{_esc(src_sha)}</code>" if src_sha else ""
                linked_rows += (
                    f"<tr><th>Linked {label} Spectrum / Revision</th>"
                    f"<td><code>{_esc(sinfo.get('spectrum_id'))}</code> ({rev_txt}"
                    f"<code>{_esc(sinfo.get('revision_id'))}</code>, "
                    f"curve SHA-256 <code>{_esc(str(sinfo.get('curve_sha256', ''))[:16])}</code>, "
                    f"peaks SHA-256 <code>{_esc(str(sinfo.get('peaks_sha256', ''))[:16])}</code>{src_txt})</td></tr>"
                )
        for pinfo in linked_evidence.get("planes_2d") or []:
            aliquot_txt = (
                f", aliquot <code>{_esc(pinfo.get('aliquot_id'))}</code>"
                if pinfo.get("aliquot_id")
                else ""
            )
            linked_rows += (
                f"<tr><th>Linked 2D Plane ({_esc(pinfo.get('experiment'))})</th>"
                f"<td><code>{_esc(pinfo.get('plane_id'))}</code> "
                f"(status <code>{_esc(pinfo.get('status'))}</code>, "
                f"sign <code>{_esc(pinfo.get('sign_convention'))}</code>{aliquot_txt}, "
                f"source SHA-256 <code>{_esc(str(pinfo.get('source_sha256', ''))[:16])}</code>, "
                f"plane SHA-256 <code>{_esc(str(pinfo.get('plane_sha256', ''))[:16])}</code>)</td></tr>"
            )
        for mkey, mtitle in (
            ("ms_hrms", "Linked MS/HRMS Evidence"),
            ("vibrational_ir", "Linked Vibrational Evidence"),
        ):
            minfo = linked_evidence.get(mkey)
            if minfo:
                mod_txt = f" ({_esc(minfo.get('modality'))})" if minfo.get("modality") else ""
                aliquot_txt = (
                    f", aliquot <code>{_esc(minfo.get('aliquot_id'))}</code>"
                    if minfo.get("aliquot_id")
                    else ""
                )
                linked_rows += (
                    f"<tr><th>{mtitle}{mod_txt}</th>"
                    f"<td><code>{_esc(minfo.get('evidence_id'))}</code> "
                    f"(status <code>{_esc(minfo.get('status'))}</code>{aliquot_txt}, "
                    f"source SHA-256 <code>{_esc(str(minfo.get('source_sha256', ''))[:16])}</code>, "
                    f"evidence SHA-256 <code>{_esc(str(minfo.get('evidence_sha256', ''))[:16])}</code>)</td></tr>"
                )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{_esc(title)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 24px auto; max-width: 1040px; color: #1f2328; line-height: 1.45; padding: 0 16px; }}
  h1, h2 {{ border-bottom: 1px solid #d0d7de; padding-bottom: 6px; }}
  .notice {{ background: #f6f8fa; border-left: 4px solid #006A78; padding: 10px 14px; margin: 12px 0; }}
  .banner-warn {{ background: #fff8c5; border-left: 4px solid #d97706; padding: 10px 14px; margin: 12px 0; }}
  table {{ width: 100%; border-collapse: collapse; margin: 14px 0; font-size: 13px; }}
  th, td {{ border: 1px solid #d0d7de; padding: 6px 8px; text-align: left; vertical-align: top; }}
  th {{ background: #f6f8fa; }}
  code {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }}
  .badge {{ padding: 2px 6px; border-radius: 4px; font-weight: 600; font-size: 11px; }}
  .badge-pass {{ background: #dafbe1; color: #116329; }}
  .badge-fail {{ background: #ffebe9; color: #cf222e; }}
  .parity-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 16px; margin-top: 12px; }}
  .plot {{ width: 100%; height: auto; }}
  .plot.wide {{ max-width: 720px; display: block; margin: 10px 0; }}
  .empty-plot {{ padding: 16px; background: #f6f8fa; border: 1px dashed #d0d7de; color: #57606a; }}
</style>
</head>
<body>
<h1>{_esc(title)}</h1>
<div class="notice">
  <strong>Simulated verification evidence (not an observed physical measurement).</strong>
  Engine: <code>{_esc(result.get("engine"))}</code> |
  Blind isolation: <code>{_esc(result.get("blind_isolation"))}</code> |
  Calibration applied: <code>{_esc(result.get("apply_calibration"))}</code> |
  Formula: <code>{_esc((result.get("stoichiometry") or {}).get("normalized_formula") or "unspecified (inferred jointly)")}</code> |
  Solvent: <code>{_esc(result.get("solvent", {}).get("canonical_name") or result.get("solvent", {}).get("raw_name"))}</code>
</div>
{abstention_html}
<section>
<h2>Ranked Candidate Leaderboard</h2>
<table>
  <thead>
    <tr><th>Rank</th><th>Label</th><th>InChIKey-14</th><th>Level-1 SMILES</th><th>Score</th><th>Posterior</th><th>13C MAE</th><th>1H MAE</th><th>25 Gates</th><th>Stereo Regime</th></tr>
  </thead>
  <tbody>{"".join(rows_html)}</tbody>
</table>
</section>
{plots_html}
{win_html}
{mm_html}
{cmp_html}
<section>
<h2>Provenance</h2>
<table>
  <tr><th>Session ID</th><td><code>{_esc(evaluation_record.get("session_id"))}</code></td></tr>
  <tr><th>Evaluation ID</th><td><code>{_esc(evaluation_record.get("evaluation_id"))}</code></td></tr>
  <tr><th>Request SHA-256</th><td><code>{_esc(provenance.get("request_sha256"))}</code></td></tr>
  <tr><th>Response SHA-256</th><td><code>{_esc(provenance.get("response_sha256"))}</code></td></tr>
  <tr><th>Sidecar elapsed (s)</th><td>{_esc(provenance.get("subprocess_elapsed_seconds"))}</td></tr>
  {linked_rows}
</table>
</section>
</body>
</html>
"""


def write_nmr_report(
    output_path: str | Path,
    evaluation_record: dict[str, Any],
    *,
    comparison_record: dict[str, Any] | None = None,
    window_inspections: list[dict[str, Any]] | None = None,
    title: str = "NMR Structure Verification Report",
) -> Path:
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(
        render_nmr_report_html(
            evaluation_record,
            comparison_record=comparison_record,
            window_inspections=window_inspections,
            title=title,
        ),
        encoding="utf-8",
    )
    return dest
