"""Offline LC method-discovery study. Nothing here contacts an instrument.

    python study.py worlds  DECLARATION WORK [--development]
    Rscript export_models.R WORK/cases WORK/models.json
    python study.py laws    DECLARATION WORK
    python study.py search  DECLARATION WORK [--development] [--part I/N] [--resume]
    python study.py verify  DECLARATION WORK
    python study.py report  DECLARATION WORK OUTPUT

DECLARATION fixes cases, seeds, rules, budgets, arms and the decision rule.
Every stage writes the declaration's SHA-256 next to its output, and later
stages refuse a different one.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path

os.environ.setdefault(
    "XLA_FLAGS", "--xla_cpu_multi_thread_eigen=false intra_op_parallelism_threads=1"
)
os.environ.setdefault("NPROC", "1")  # XLA sizes its thread pool from this

import families  # noqa: E402
import numpy as np  # noqa: E402
import problem as pb  # noqa: E402
import search as se  # noqa: E402
import worlds as wd  # noqa: E402
from families import FAMILIES, FIXED, GROUPS  # noqa: E402

WORKERS = int(os.environ.get("LC_STUDY_WORKERS", "8"))


def load(path):
    raw = Path(path).read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def rules_of(d) -> pb.Rules:
    return pb.Rules(**d["rules"])


def space_of(d) -> families.Space:
    s = d["space"]
    return families.Space(
        tuple(s["fraction"]), tuple(s["runtime_min"]), s["min_segment_min"], s["max_slope_per_min"]
    )


def world_names(d, development: bool):
    """Drawn worlds by name. Transfer worlds, if declared, follow the others."""
    if development:
        return d["cases"]["development"]
    return d["cases"]["verification"] | d["cases"].get("transfer", {})


# worlds ------------------------------------------------------------------


def _world(job):
    return wd.make_world(*job)


def make_worlds(d, work: Path, development: bool):
    programs, peaks = wd.read_case(work / "cases" / d["cases"]["anchor"])
    analytes = sorted({a for _, a in peaks})
    base = [wd.fit_law("jandera", programs, peaks, a, 0.5, 1.0) for a in analytes]
    train = {r: p for r, p in programs.items() if p["split"] == "train"}
    jobs = []
    for name, seed in world_names(d, development).items():
        wide = not development and name in d["cases"].get("transfer", {})
        jobs.append((name, seed, base, train, d["transfer_recipe" if wide else "world_recipe"]))
    truths = {}
    with ProcessPoolExecutor(WORKERS) as pool:
        for (name, *_), (truth, rows) in zip(jobs, pool.map(_world, jobs), strict=True):
            wd.write_case(work / "cases" / name, train, rows)
            truths[name] = truth
    path = work / "truth.json"
    known = json.loads(path.read_text()) if path.exists() else {}
    path.write_text(json.dumps(known | truths, indent=1))


def _laws(args):
    folder, clocks = args
    programs, peaks = wd.read_case(folder)
    analytes = sorted({a for _, a in peaks})
    out = {}
    for law in ("neue-kuss", "jandera"):
        out[law] = []
        for clock in clocks:
            fits = [
                wd.fit_law(law, programs, peaks, a, clock["hold_up"], clock["dwell"])
                for a in analytes
            ]
            out[law].append({**clock, "fits": fits})
    return folder.name, out


def fit_laws(work: Path):
    models = json.loads((work / "models.json").read_text())["cases"]
    jobs = []
    for name, clocks in models.items():
        if modelable(clocks):
            jobs.append(
                (
                    work / "cases" / name,
                    [{k: c[k] for k in ("hold_up", "dwell")} for c in usable(clocks)],
                )
            )
    with ProcessPoolExecutor(WORKERS) as pool:
        (work / "laws.json").write_text(json.dumps(dict(pool.map(_laws, jobs))))


def usable(clocks) -> list:
    """Clocks at which every analyte could be calibrated, nominal clock first."""
    return [c for c in clocks if all("error" not in f for f in c["fits"])]


def modelable(clocks) -> bool:
    """Search needs the nominal clock and two alternatives. Uses scouting only."""
    good = usable(clocks)
    return len(good) >= 3 and good[0] is clocks[0]


# search ------------------------------------------------------------------


@lru_cache(maxsize=2)
def _models(path):
    return json.loads(Path(path).read_text())


def problem_for(d, work, case, budget, sets, constrained=True, coarse=False):
    clocks = usable(_models(str(work / "models.json"))["cases"][case])
    seed = d["seeds"]["development_draws"]
    params = pb.ensemble(clocks, "quadratic", sets, seed, d["rules"]["dwell_sd_min"], True)
    support = pb.support_of(clocks[0]["fits"], constrained)
    return pb.Problem(space_of(d), rules_of(d), params, support, budget, coarse)


def pack(problem, best, removed=0):
    if best is None or best.u is None:
        return None
    times, phi = se.rounded(problem, best)
    return {
        "time": times.tolist(),
        "B": phi.tolist(),
        "holds": list(best.structure.holds),
        "monotone": best.structure.monotone,
        "parameters": best.structure.parameters,
        "family": best.family,
        "removed": removed,
    }


def for_arm(d, arm):
    """Apply an arm's declared rule changes to its search and its checks."""
    spec = d["arms"].get(arm, {})
    changes = {k: {**d[k], **spec[k]} for k in ("rules", "acceptance") if k in spec}
    return {**d, **changes} if changes else d


def for_search(d, arm):
    """Rules a search works to. They may be stricter than the rules that judge it."""
    changes = d["arms"][arm].get("search_rules", d.get("search_rules"))
    return {**d, "rules": {**d["rules"], **changes}} if changes else d


def search_one(args):
    d, work, case, arm, seed = args
    started = time.perf_counter()
    spec = d["arms"][arm]
    sets = spec.get("sets", d["budget"]["sets"])
    # Fewer sets keep the number of program evaluations, so cost falls with them.
    total = d["budget"]["units"] * spec["budget"] * sets / d["budget"]["sets"]
    tune = total * (1 - d["budget"]["simplify_share"])
    key = [
        d["seeds"]["search"],
        seed,
        int(hashlib.sha256(f"{case}/{arm}".encode()).hexdigest()[:8], 16),
    ]
    rng = np.random.default_rng(key)
    d = for_search(for_arm(d, arm), arm)
    base = problem_for(
        d, work, case, total, sets, spec.get("constrained", True), spec.get("coarse", False)
    )
    names = GROUPS.get(spec["structures"], [spec["structures"]])
    used, calls, best, each = 0.0, 0, pb.Best(), {}
    warm = spec.get("warm_share")
    pool = tune * (warm if warm else 1.0)
    for name in names if not warm else FIXED:
        part = base.fork(pool / (len(FIXED) if warm else len(names)))
        found = se.run(part, FAMILIES[name], spec["strategy"], rng)
        found.family = name
        used, calls = used + part.used, calls + part.calls
        each[name] = found.minutes if np.isfinite(found.minutes) else None
        if (found.minutes, found.score) < (best.minutes, best.score):
            best = found
    if warm:
        part = base.fork(tune - pool)
        target = FAMILIES[names[0]]
        if spec.get("warm_refine") == "same":  # the arm's own optimizer, seeded
            start = se.embed(part, target, best)
            grown = se.run(part, target, spec["strategy"], rng, start=start)
        else:
            grown = se.grow(part, target, best, rng)
        grown.family = names[0]
        used, calls = used + part.used, calls + part.calls
        if grown.minutes < best.minutes:
            best = grown
    raw = pack(base, best)
    after = base.fork(total - tune)
    reduced, removed = best, 0
    if best.u is not None:
        reduced, removed = se.simplify(after, best, d["budget"]["simplify_tolerance_min"])
    return {
        "case": case,
        "arm": arm,
        "seed": seed,
        "found": best.u is not None,
        "raw": raw,
        "final": pack(base, reduced, removed),
        "family_minutes": each,
        "units": used + after.used,
        "programs": calls + after.calls,
        "seconds": time.perf_counter() - started,
    }


def finished(path, digest):
    """Complete rows an interrupted search wrote under this declaration."""
    rows = []
    for line in path.read_text().splitlines() if path.exists() else []:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:  # the row being written when it stopped
            continue
        if row["declaration"] == digest:
            rows.append(row)
    return rows


def run_search(d, digest, work: Path, development: bool, part: str, only=None, resume=False):
    models = _models(str(work / "models.json"))["cases"]
    cases = [*world_names(d, development)]
    if not development:
        cases = [d["cases"]["anchor"], *cases]
    cases = [c for c in cases if modelable(models[c])]
    print(len(cases), "modelable cases")
    seeds = range(d["seeds"]["repeats"])
    jobs = [
        (d, work, c, a, s) for c in cases for s in seeds for a in d["arms"] if not only or a in only
    ]
    index, count = map(int, part.split("/"))
    jobs = jobs[index - 1 :: count]
    kind = "development" if development else "verification"
    path = work / f"search-{kind}-{index}of{count}.jsonl"
    done = finished(path, digest) if resume else []
    known = {(r["case"], r["arm"], r["seed"]) for r in done}
    jobs = [j for j in jobs if (j[2], j[3], j[4]) not in known]
    with ProcessPoolExecutor(WORKERS) as pool, open(path, "w") as stream:
        for row in done:
            stream.write(json.dumps(row) + "\n")
        for row in pool.map(search_one, jobs, chunksize=2):
            stream.write(json.dumps({"declaration": digest, **row}) + "\n")
            stream.flush()
    print(path.name, len(done), "kept,", len(jobs), "run")


# verification ------------------------------------------------------------


@lru_cache(maxsize=4)
def _judges(declaration, work, case):
    d = json.loads(declaration)
    work = Path(work)
    clocks = usable(_models(str(work / "models.json"))["cases"][case])
    laws = _models(str(work / "laws.json"))[case]
    size, seed, sd = (
        d["acceptance"]["draws"],
        d["seeds"]["sealed_draws"],
        d["rules"]["dwell_sd_min"],
    )
    open_support = pb.support_of(clocks[0]["fits"], False)
    out = {
        "support": pb.support_of(clocks[0]["fits"]),
        "open": open_support,
        "quadratic": pb.ensemble(clocks, "quadratic", size, seed, sd, False),
        "neue-kuss": pb.ensemble(laws["neue-kuss"], "neue-kuss", size, seed + 1, sd, False),
        "nominal": pb.ensemble(clocks, "quadratic", 1, 0, sd, True),
        "nominal-nk": pb.ensemble(laws["neue-kuss"], "neue-kuss", 1, 0, sd, True),
    }
    truth = json.loads((work / "truth.json").read_text()).get(case)
    if truth:
        out["truth"] = wd.true_runs(truth, size, seed + 2)
    return out


def meets(row, accept) -> bool:
    return bool(
        row["quadratic_rate"] >= accept["quadratic_rate"]
        and row["neue_kuss_rate"] >= accept["neue_kuss_rate"]
        and row["supported"]
    )


def judge(d, work, case, program):
    """Every check of one decoded program. ``truth`` exists for worlds only."""
    j = _judges(json.dumps(d, sort_keys=True), str(work), case)
    rules, accept = rules_of(d), d["acceptance"]
    dur, phi = pb.pad(np.diff(program["time"]), program["B"])
    q = pb.check(dur, phi, j["quadratic"], j["support"], rules)
    n = pb.check(dur, phi, j["neue-kuss"], j["open"], rules, "neue-kuss")
    nominal = pb.check(dur, phi, j["nominal"], j["support"], rules)
    cross = pb.check(dur, phi, j["nominal-nk"], j["open"], rules, "neue-kuss")
    minutes = float(program["time"][-1])
    row = {
        "gradient_min": minutes,
        "cycle_min": minutes + rules.overhead_min,
        "segments": len(program["time"]) - 1,
        "quadratic_rate": float(q["passes"].mean()),
        "neue_kuss_rate": float(n["passes"].mean()),
        "supported": nominal["supported"],
        "nominal_resolution": float(nominal["resolution"][0]),
        "neue_kuss_resolution": float(cross["resolution"][0]),
        "resolution_p10": float(np.quantile(q["resolution"], 0.1)),
    }
    row["accepted"] = meets(row, accept)
    for name, rule in d.get("acceptance_rules", {}).items():
        row[f"accepted_{name}"] = meets(row, rule)
    if "truth" in j:
        t = pb.check(dur, phi, j["truth"], j["open"], rules, "jandera")
        row["true_rate"] = float(t["passes"].mean())
        row["true_pass"] = row["true_rate"] >= accept["true_rate"]
        row["true_resolution"] = float(np.median(t["resolution"]))
    return row


def _verify(args):
    d, work, row = args
    out = {k: row[k] for k in ("case", "arm", "seed", "units", "programs", "seconds")}
    out["found"] = row["found"]
    for stage in ("raw", "final"):
        if row["found"]:
            p = row[stage]
            out[stage] = {
                **judge(for_arm(d, row["arm"]), work, row["case"], p),
                **{k: p[k] for k in ("parameters", "family", "removed", "time", "B")},
            }
    return out


def run_verify(d, digest, work: Path, kind: str):
    rows = []
    for path in sorted(work.glob(f"search-{kind}-*.jsonl")):
        for line in open(path):
            row = json.loads(line)
            if row["declaration"] != digest:
                sys.exit(f"{path.name} was produced under another declaration")
            rows.append(row)
    rows.sort(key=lambda r: (r["case"], r["arm"], r["seed"]))
    with ProcessPoolExecutor(WORKERS) as pool:
        out = list(pool.map(_verify, [(d, work, r) for r in rows], chunksize=16))
    (work / f"verified-{kind}.json").write_text(json.dumps({"declaration": digest, "rows": out}))
    print(len(out), "verified")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["worlds", "laws", "search", "verify"])
    parser.add_argument("declaration")
    parser.add_argument("work", type=Path)
    parser.add_argument("--development", action="store_true")
    parser.add_argument("--part", default="1/1")
    parser.add_argument("--arms", nargs="*")
    parser.add_argument("--resume", action="store_true")
    a = parser.parse_args()
    d, digest = load(a.declaration)
    kind = "development" if a.development else "verification"
    if a.stage == "worlds":
        make_worlds(d, a.work, a.development)
    elif a.stage == "laws":
        fit_laws(a.work)
    elif a.stage == "search":
        run_search(d, digest, a.work, a.development, a.part, a.arms, a.resume)
    else:
        run_verify(d, digest, a.work, kind)


if __name__ == "__main__":
    main()
