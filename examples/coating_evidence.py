"""Create synthetic measured-table deliveries in a disposable local registry."""

import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path

from measure_service import experiments as registry

SETTINGS = [
    {"name": "temperature", "value": 140, "unit": "degC"},
    {"name": "duration", "value": 60, "unit": "minutes"},
]
PROTOCOL = "Synthetic coating strength / 1"
SCOPE = (
    "review_id",
    "record_id",
    "claim_id",
    "claim_revision",
    "regression_id",
    "fit_id",
    "choice",
)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def snapshot(rows):
    """Keep the exact member bytes. The ordered digest is independent of JSON formatting."""
    members = []
    for row in rows:
        text = json.dumps(row, sort_keys=True, allow_nan=False, separators=(",", ":"))
        members.append({"json": text, "sha256": digest(text)})
    return {
        "version": "coating-evidence/1",
        "snapshot_id": digest("".join(m["sha256"] for m in members)),
        "members": members,
    }


def export_reading(owner, scope, result_id, specimens):
    """Resolve all links as the same owner. The specimen register is local to the demo."""
    result = registry.get_result(owner, result_id)
    attempt = registry.get_attempt(owner, result["attempt_id"], result["attempt_revision"])
    experiment = registry.get_experiment(owner, attempt["experiment_id"])
    spec = attempt["spec"]
    out = result["outcome"]
    specimen = spec["external_reference"]
    if (
        experiment["spec"]["proposal_reference"] != scope["review_id"]
        or spec["status"] != "completed"
        or spec["evaluator_kind"] != "manual"
        or spec["method_reference"] != PROTOCOL
        or spec["replicate_kind"] != "independent"
        or specimens.get(specimen) != spec["replicate_group"]
        or not spec["replicate_group"]
        or out["metric"] != "strength"
        or out["unit"] != "kPa"
    ):
        raise ValueError("The source, method or specimen does not match this review")
    prior = out["supersedes_result_id"]
    if prior:
        old = registry.get_result(owner, prior)
        if (
            old["attempt_id"] != attempt["attempt_id"]
            or old["attempt_revision"] != attempt["revision"]
            or old["superseded_by_result_id"] != result_id
            or old["outcome"]["metric"] != out["metric"]
        ):
            raise ValueError("Correction does not belong to this reading")
    # One acquisition per attempt in this example. Reprocessing keeps its raw input.
    return {
        "scope": scope,
        "source": "synthetic:coating-lab",
        "origin": spec["evaluator_kind"],
        "experiment_id": attempt["experiment_id"],
        "protocol": spec["method_reference"],
        "planned": experiment["spec"]["intended_conditions"],
        "actual": spec["actual_conditions"],
        "attempt_id": attempt["attempt_id"],
        "attempt_revision": attempt["revision"],
        "raw_sha256": spec["evaluator_reference"],
        "specimen": specimen,
        "preparation": spec["replicate_group"],
        "reading": spec["replicate_index"],
        "measurement_id": f"{specimen}/{spec['replicate_index']}/strength",
        "observed_at": spec["ended_at"],
        "result_id": result_id,
        "result_sha256": result["input_sha256"],
        "observation_id": "obs-" + result_id,
        "processing_revision": result_id,
        "supersedes": prior,
        "metric": out["metric"],
        "status": out["status"],
        "value": out["value"],
        "unit": out["unit"],
        "lower_bound": out["lower_bound"],
        "upper_bound": out["upper_bound"],
        "explanation": out["explanation"],
        "uncertainty": {
            "standard": 200,
            "unit": "kPa",
            "method": "Illustrative repeatability SD",
            "assumptions": "Constant spread under this protocol",
        },
    }


def replay(review, owner="local-example"):
    scope = {field: review[field] for field in SCOPE}
    if review["choice"] != "low-6" or review["outcome_unit"] != "MPa":
        raise ValueError("Use the six-preparation cooler coating review")
    design = registry.create_experiment(
        owner,
        registry.ExperimentSpec(
            title="Synthetic coating measurement table",
            source="manual",
            proposal_reference=scope["review_id"],
            intended_conditions=SETTINGS,
        ),
        "coating-design",
    )
    specimens = {"S01": "P01", "S02": "P02", "S03": "P03"}

    def acquire(specimen, index, value):
        raw = json.dumps([specimen, index, value])
        return registry.record_attempt(
            owner,
            design["experiment_id"],
            registry.AttemptSpec(
                status="completed",
                actual_conditions=SETTINGS,
                method_reference=PROTOCOL,
                evaluator_reference=digest(raw),
                external_reference=specimen,
                replicate_group=specimens[specimen],
                replicate_kind="independent",
                replicate_index=index,
                ended_at=f"2026-11-0{specimen[-1]}T10:0{index}:00Z",
            ),
            f"attempt-{specimen}-{index}",
        )

    def report(attempt, key, **values):
        spec = registry.ResultSpec(metric="strength", unit="kPa", **values)
        stored = registry.record_results(
            owner, attempt["attempt_id"], attempt["revision"], [spec], key
        )
        return export_reading(owner, scope, stored["results"][0]["result_id"], specimens)

    first = acquire("S01", 1, 50000)
    original = report(first, "first", status="observed", value=50000)
    retry = report(first, "first", status="observed", value=50000)
    corrected = report(
        first,
        "correct",
        status="observed",
        value=49200,
        supersedes_result_id=original["result_id"],
        explanation="Reprocessed with corrected calibration",
    )
    repeat = report(acquire("S01", 2, 49300), "repeat", status="observed", value=49300)
    fresh = report(acquire("S02", 1, 50100), "fresh", status="observed", value=50100)
    limit = report(
        acquire("S03", 1, "<5000"),
        "limit",
        status="below_limit",
        upper_bound=5000,
        explanation="Below the reporting limit",
    )
    if original != export_reading(owner, scope, original["result_id"], specimens):
        raise RuntimeError("Original evidence changed after correction")
    return {
        "01-first": snapshot([original]),
        "02-retry": snapshot([retry]),
        "03-correction": snapshot([corrected]),
        "04-repeat": snapshot([repeat]),
        "05-fresh": snapshot([fresh]),
        "06-mixed": snapshot([fresh, limit]),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as store:
        os.environ["MEASURE_MCP_DATA_DIR"] = store
        deliveries = replay(json.loads(args.review.read_text(encoding="utf-8")))
        args.output.mkdir(parents=True, exist_ok=True)
        for name, packet in deliveries.items():
            (args.output / f"{name}.json").write_text(json.dumps(packet), encoding="utf-8")
