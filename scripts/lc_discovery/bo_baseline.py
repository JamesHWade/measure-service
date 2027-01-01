"""Bayesian optimization baseline through the public BO-MCP engine.

    python bo_baseline.py DECLARATION WORK [--development] [--part I/N]

Uses ``bo_engine.botorch_backend.BoTorchBackend`` exactly as the service's
optimizer sidecar does: one single-task GP, expected improvement, full replay
of the history on every call. The study never copies that optimizer.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import time
import warnings
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    os.environ.setdefault(name, "1")
os.environ.setdefault("BO_ENGINE_DEVICE", "cpu")

import families  # noqa: E402
import numpy as np  # noqa: E402
import study  # noqa: E402
from families import DIMENSION, FAMILIES  # noqa: E402
from problem import Best  # noqa: E402


def field(record, name):
    return record[name] if isinstance(record, dict) else getattr(record, name)


def one(args):
    d, digest, work, case, family, seed = args
    warnings.simplefilter("ignore")
    logging.disable(logging.WARNING)
    from bo_engine.botorch_backend import BoTorchBackend
    from bo_engine.types import (
        AcquisitionMethod,
        ObjectiveSpec,
        ObservationData,
        OptimizationSpec,
        ParameterSpec,
        ParameterType,
    )

    bo, sets = d["bo"], d["budget"]["sets"]
    structure = FAMILIES[family]
    problem = study.problem_for(d, work, case, bo["programs"] * sets, sets)
    names = [f"x{i:02d}" for i in structure.free]
    entropy = int(hashlib.sha256(f"bo/{case}/{family}".encode()).hexdigest()[:8], 16)
    rng = np.random.default_rng([d["seeds"]["search"], seed, entropy])
    spec = OptimizationSpec(
        parameters=[
            ParameterSpec(name=n, type=ParameterType.CONTINUOUS, bounds=(0.0, 1.0)) for n in names
        ],
        objectives=[ObjectiveSpec(name="log_score", minimize=True)],
        batch_size=1,
        initial_design_size=bo["initial"],
        random_seed=int(rng.integers(2**31)),
        acquisition_method=AcquisitionMethod.EXPECTED_IMPROVEMENT,
    )
    started, simulator, history = time.perf_counter(), 0.0, []
    backend = BoTorchBackend()
    start = [families.sample(structure, problem.space, rng) for _ in range(bo["initial"])]
    for step in range(bo["programs"]):
        if step < bo["initial"]:
            u = start[step]
        else:
            batch = backend.generate_suggestions(
                spec, history, batch_size=1, iteration=step, backend_state=None, pending_points=[]
            )
            u = np.full(DIMENSION, 0.5)
            chosen = field(field(batch, "suggestions")[0], "parameter_values")
            u[structure.free] = [chosen[n] for n in names]
        before = time.perf_counter()
        score = float(problem.values(u, structure)[0])
        simulator += time.perf_counter() - before
        history.append(
            ObservationData(
                parameter_values=dict(zip(names, map(float, u[structure.free]), strict=True)),
                objective_values={"log_score": float(np.log(score))},
                result_id=f"program-{step:04d}",
            )
        )
    best: Best = problem.best
    best.family = family
    packed = study.pack(problem, best)
    return {
        "declaration": digest,
        "case": case,
        "arm": f"bo-128:{family}",
        "seed": seed,
        "found": best.u is not None,
        "raw": packed,
        "final": packed,
        "family_minutes": {family: best.minutes if best.u is not None else None},
        "units": problem.used,
        "programs": problem.calls,
        "seconds": time.perf_counter() - started,
        "simulator_seconds": simulator,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("declaration")
    parser.add_argument("work", type=Path)
    parser.add_argument("--development", action="store_true")
    parser.add_argument("--part", default="1/1")
    a = parser.parse_args()
    d, digest = study.load(a.declaration)
    models = json.loads((a.work / "models.json").read_text())["cases"]
    cases = [*study.world_names(d, a.development)]
    if not a.development:
        cases = [d["cases"]["anchor"], *cases]
    cases = [c for c in cases if study.modelable(models[c])][: d["bo"]["cases"]]
    jobs = [
        (d, digest, a.work, c, f, s)
        for s in range(d["bo"]["repeats"])
        for c in cases
        for f in d["bo"]["families"]
    ]
    index, count = map(int, a.part.split("/"))
    kind = "development" if a.development else "verification"
    path = a.work / f"search-{kind}-bo-{index}of{count}.jsonl"
    with ProcessPoolExecutor(study.WORKERS) as pool, open(path, "w") as stream:
        for row in pool.map(one, jobs[index - 1 :: count]):
            stream.write(json.dumps(row) + "\n")
            stream.flush()
    print(path.name, len(jobs[index - 1 :: count]), "runs")


if __name__ == "__main__":
    main()
