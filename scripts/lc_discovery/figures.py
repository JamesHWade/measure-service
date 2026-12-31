"""Draw the study figures from the exported tables.

    python figures.py RESULTS_DIR OUTPUT_DIR

Reads only ``results.json``, ``programs.csv`` and ``declaration.json``.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

BLUE, ORANGE, INK, MUTED, GRID = "#257de0", "#f47230", "#191919", "#666666", "#e4e4e4"
plt.rcParams.update(
    {
        "font.family": "sans-serif",
        "font.size": 9,
        "text.color": INK,
        "axes.edgecolor": GRID,
        "axes.labelcolor": MUTED,
        "xtick.color": MUTED,
        "ytick.color": MUTED,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "svg.hashsalt": "lc-method-discovery",
    }
)


def read(folder):
    rows = list(csv.DictReader(open(folder / "programs.csv")))
    return rows, json.loads((folder / "results.json").read_text())


def cycle(rows, case, arm):
    good = [
        float(r["cycle_min"])
        for r in rows
        if r["case"] == case and r["arm"] == arm and r["accepted"] == "True"
    ]
    return float(np.median(good)) if len(good) >= 2 else None


def name(case):
    return "Sample7C" if case == "sample7c" else case.replace("-", " ").capitalize()


def by_case(rows, path, fixed="fixed-7x", flexible="flexible-7x"):
    cases = sorted({r["case"] for r in rows})
    pairs = [(c, cycle(rows, c, fixed), cycle(rows, c, flexible)) for c in cases]
    pairs = [p for p in pairs if p[1] or p[2]]
    pairs.sort(key=lambda p: (p[1] is None, (p[1] or 0) - (p[2] or 0)))
    fig, ax = plt.subplots(figsize=(6.6, 0.25 * len(pairs) + 1.5))
    for y, (_, a, b) in enumerate(pairs):
        if a and b:
            ax.plot([a, b], [y, y], color="#c9c9c9", lw=2, zorder=1, solid_capstyle="round")
        for x, color in ((a, BLUE), (b, ORANGE)):
            if x:
                ax.scatter(x, y, s=62, color=color, edgecolor="white", lw=1.5, zorder=2)
        if not a:
            ax.text(b + 0.25, y, "no fixed gradient accepted", va="center", color=MUTED)
        if not b:
            ax.text(a + 0.25, y, "no flexible program accepted", va="center", color=MUTED)
    ax.set_yticks(range(len(pairs)), [name(c) for c, _, _ in pairs])
    ax.set_xlabel("Injection-to-injection cycle time, simulated (min)")
    ax.grid(axis="x", color=GRID, lw=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(length=0)
    for color, label in ((BLUE, "Best fixed gradient"), (ORANGE, "Flexible structure")):
        ax.scatter([], [], s=50, color=color, label=label)
    ax.legend(frameon=False, loc="lower left", bbox_to_anchor=(0, 1), ncols=2, borderaxespad=0.2)
    save(fig, path)


def programs(rows, path, case="sample7c"):
    fig, ax = plt.subplots(figsize=(6.6, 3.2))
    for arm, color, label in (
        ("fixed-7x", BLUE, "Best fixed gradient"),
        ("flexible-7x", ORANGE, "Flexible structure"),
    ):
        mine = [r for r in rows if r["case"] == case and r["arm"] == arm and r["time"]]
        best = min(mine, key=lambda r: float(r["cycle_min"]))
        t = [float(x) for x in best["time"].split()]
        b = [100 * float(x) for x in best["B"].split()]
        ax.plot(t, b, color=color, lw=2, marker="o", ms=6, mec="white", mew=1.2, label=label)
    ax.set_xlabel("Programmed time (min)")
    ax.set_ylabel("Acetonitrile (%)")
    ax.set_ylim(0, 105)
    ax.grid(axis="y", color=GRID, lw=0.8)
    ax.tick_params(length=0)
    ax.legend(frameon=False, loc="lower left", bbox_to_anchor=(0, 1), ncols=2, borderaxespad=0.2)
    save(fig, path)


def optimism(rows, path):
    """What the search was promised against what fresh draws returned."""
    arms = [("nominal-only", "1 (nominal fit)"), ("sets-8", "8"), ("flexible-1x", "32")]
    fig, ax = plt.subplots(figsize=(6.6, 2.2))
    for y, (arm, _) in enumerate(arms):
        rate = np.array(
            [
                100 * float(r["quadratic_rate"])
                for r in rows
                if r["arm"] == arm and r["quadratic_rate"]
            ]
        )
        ax.scatter(rate, np.full(len(rate), y), s=26, color=BLUE, alpha=0.25, lw=0)
        ax.scatter(np.median(rate), y, s=90, color=BLUE, edgecolor="white", lw=1.5, zorder=3)
        ax.text(np.median(rate), y + 0.24, f"{np.median(rate):.0f}%", ha="center", color=INK)
    ax.axvline(90, color=MUTED, lw=1.5, ls=(0, (4, 2.7)), zorder=0)
    ax.text(89, 2.62, "Acceptance limit 90%", ha="right", color=MUTED)
    ax.set_yticks(range(len(arms)), [label for _, label in arms])
    ax.set_ylabel("Parameter sets\nused by the search")
    ax.set_xlabel("Sealed parameter sets passed by the program (%); large dot is the median")
    ax.set_xlim(-2, 102)
    ax.set_ylim(-0.5, 2.9)
    ax.tick_params(length=0)
    save(fig, path)


ROWS = {  # comparisons drawn for each group of worlds, top to bottom
    "primary": [
        ("fixed-7x", "fixed-plus-rhrh-7x", "Seven families to seven plus RHRH"),
        ("three-ramp-1x", "rhrh-1x", "Three ramps alone to RHRH alone, 1×"),
        ("fixed-7x", "flexible-7x", "Seven families to flexible"),
        ("flexible-1x", "flexible-warm-1x", "Flexible to warm-started flexible, 1×"),
    ],
    "transfer": [("fixed-7x", "fixed-plus-rhrh-7x", "seven to seven plus RHRH")],
}


def saved_by_case(result, declaration, path, span=2.0):
    """Minutes saved in each case, the median with its interval, and the limit."""
    lines = []
    for group, label in (("primary", ""), ("transfer", "Transfer worlds: ")):
        compared = {(c["from"], c["to"]): c for c in result["groups"][group]["comparisons"]}
        for a, b, text in ROWS[group]:
            lines.append((label + text, compared[a, b], BLUE if group == "primary" else ORANGE))
    fig, ax = plt.subplots(figsize=(7.2, 0.62 * len(lines) + 1.2))
    shift = np.random.default_rng(0)  # vertical jitter only
    for y, (_, c, color) in enumerate(lines):
        x = np.array(list(c["minutes_saved_by_case"].values()))
        at = y + 0.18 + shift.uniform(-0.1, 0.1, len(x))
        inside = np.abs(x) <= span
        ax.scatter(x[inside], at[inside], s=16, color=color, alpha=0.4, lw=0, zorder=2)
        for side, mark in ((x > span, ">"), (x < -span, "<")):
            ax.scatter(np.sign(x[side]) * span, at[side], s=20, color=color, marker=mark, zorder=2)
        ax.plot(c["median_interval"], [y - 0.2] * 2, color=INK, lw=2, solid_capstyle="round")
        ax.scatter(c["median_minutes_saved"], y - 0.2, s=46, color=INK, edgecolor="white", zorder=3)
    limit = declaration["decision_rule"]["cycle_min"]
    ax.axvline(0, color=GRID, lw=1.2, zorder=0)
    ax.axvline(limit, color=MUTED, lw=1.5, ls=(0, (4, 2.7)), zorder=0)
    ax.text(limit + 0.04, -0.62, f"Declared limit, {limit} min", color=MUTED, va="center")
    ax.set_yticks(range(len(lines)), [text for text, _, _ in lines])
    ax.set_ylim(len(lines) - 0.45, -0.85)
    ax.set_xlim(-span - 0.12, span + 0.12)
    ax.set_xlabel(
        "Cycle time saved, simulated (min). Dots are cases; triangles lie beyond the axis."
    )
    ax.tick_params(length=0)
    save(fig, path)


def save(fig, path):
    fig.savefig(path.with_suffix(".svg"), bbox_inches="tight", metadata={"Date": None})
    fig.savefig(path.with_suffix(".png"), bbox_inches="tight", dpi=170)
    plt.close(fig)


def main():
    source, output = Path(sys.argv[1]), Path(sys.argv[2])
    rows, result = read(source)
    if "groups" in result:
        declaration = json.loads((source / "declaration.json").read_text())
        saved_by_case(result, declaration, output / "saved-by-case")
        return
    by_case(rows, output / "cycle-by-case")
    programs(rows, output / "sample7c-programs")
    optimism(rows, output / "optimism")


if __name__ == "__main__":
    main()
