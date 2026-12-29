"""Run one synthetic blind NMR choice through three JSON files.

    python examples/nmr_blind_step.py offer case.json > offer.json
    # Others read offer.json, record starting beliefs and write choice.json.
    python examples/nmr_blind_step.py reveal offer.json choice.json sealed.json outcomes/

The service side states what each experiment could show. It gives no prior, loss
or recommendation. Every spectrum and assumption in this example is synthetic.
Each file is hashed as its exact bytes, so no reader has to rewrite the JSON.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

from measure_methods.nmr.forward import simulate_nmr_1d_2d
from measure_methods.nmr.outcomes import UNRESOLVED, count_readings, read_plane
from measure_methods.nmr.solvents import resolve_solvent
from measure_service.storage import canonical

CASE, OFFER = "nmr-blind-case/1", "nmr-blind-offer/1"
CHOICE, OUTCOME = "nmr-blind-choice/1", "nmr-blind-outcome/1"
ENGINE = "physics_fallback"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load(data: bytes, version: str, keys: set[str]) -> dict[str, Any]:
    value = json.loads(data)
    if not isinstance(value, dict) or value.get("version") != version or set(value) != keys:
        raise ValueError(f"Expected {version} with fields {', '.join(sorted(keys))}")
    return value


def predict(hypotheses: list[dict[str, str]], solvent_name: str) -> dict[str, Any]:
    solvent, _ = resolve_solvent(solvent_name)
    if solvent is None:
        raise ValueError(f"Unsupported solvent {solvent_name!r}")
    return {
        h["id"]: simulate_nmr_1d_2d(h["structure"], solvent=solvent, engine=ENGINE)[
            "correlations_2d"
        ]
        for h in hypotheses
    }


def make_offer(case_bytes: bytes) -> bytes:
    """State P(reading | structure, experiment) as counts, before any choice exists."""
    case = load(
        case_bytes,
        CASE,
        {"version", "hypotheses", "experiments", "assumptions", "commitments"},
    )
    names = [e["id"] for e in case["experiments"]]
    ids = [h["id"] for h in case["hypotheses"]]
    if len(set(names)) != len(names) or len(set(ids)) != len(ids) or "none" in names:
        raise ValueError("Expected distinct structure and experiment IDs")
    if set(case["commitments"]) != {*names, "answer"}:
        raise ValueError("Expected one commitment per experiment and one for the answer")
    assumed = case["assumptions"]
    predictions = predict(case["hypotheses"], assumed["solvent"])
    counts = count_readings(
        predictions,
        {e["id"]: e for e in case["experiments"]},
        sd_1h_ppm=assumed["sd_1h_ppm"],
        sd_13c_ppm=assumed["sd_13c_ppm"],
        margin=assumed["margin"],
        n_planes=assumed["n_planes"],
        seed=assumed["seed"],
    )
    offer = {
        **case,
        "version": OFFER,
        "synthetic": True,
        "outcomes": [*ids, UNRESOLVED],
        "counts": counts,
        "assumptions": {
            **assumed,
            "conditioned_on": [],
            "engine": ENGINE,
            "predictions_sha256": sha256(canonical(predictions).encode()),
        },
    }
    return canonical(offer).encode()


def reveal(offer_bytes: bytes, choice_bytes: bytes, sealed_bytes: bytes) -> dict[str, Any] | None:
    """Open only the chosen plane and read it with the rule used to build the offer.

    Choosing none opens nothing and has no outcome.
    """
    offer = json.loads(offer_bytes)
    if offer.get("version") != OFFER or offer.get("synthetic") is not True:
        raise ValueError(f"Expected a synthetic {OFFER}")
    choice = load(
        choice_bytes,
        CHOICE,
        {"version", "offer_sha256", "belief_sha256", "experiment", "policy", "reason"},
    )
    if choice["offer_sha256"] != sha256(offer_bytes):
        raise ValueError("The choice names a different offer")
    if not re.fullmatch(r"[0-9a-f]{64}", str(choice["belief_sha256"])):
        raise ValueError("The choice must name the beliefs recorded before it")
    chosen = choice["experiment"]
    if chosen == "none":
        return None
    if chosen not in offer["counts"]:
        raise ValueError("The chosen experiment was not offered")
    text = json.loads(sealed_bytes)[chosen]
    if sha256(text.encode()) != offer["commitments"][chosen]:
        raise ValueError("The sealed plane does not match its commitment")
    plane = json.loads(text)
    result = {
        "version": OUTCOME,
        "synthetic": True,
        "offer_sha256": choice["offer_sha256"],
        "choice_sha256": sha256(choice_bytes),
        "experiment": chosen,
        "status": "failed",
        "outcome": None,
        "scores": None,
        "opened": {"json": text, "sha256": offer["commitments"][chosen]},
    }
    if plane["status"] == "failed":
        # A failed run is outside the table. It says nothing about the structures.
        return result
    if plane["status"] != "acquired":
        raise ValueError("Expected an acquired or failed plane")
    assumed = offer["assumptions"]
    predictions = predict(offer["hypotheses"], assumed["solvent"])
    if sha256(canonical(predictions).encode()) != assumed["predictions_sha256"]:
        raise ValueError("This installation does not reproduce the predictions in the offer")
    outcome, scores = read_plane(
        predictions,
        chosen,
        plane["cross_peaks"],
        margin=assumed["margin"],
        sign_convention=plane["sign_convention"],
    )
    return {**result, "status": "completed", "outcome": outcome, "scores": scores}


def save_once(result: dict[str, Any], folder: Path) -> Path:
    """Keep one outcome per offer. An exact retry returns it; a second choice fails."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{result['offer_sha256']}.json"
    handle, draft = tempfile.mkstemp(dir=folder)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(canonical(result))
        os.link(draft, target)
    except FileExistsError:
        saved = json.loads(target.read_text(encoding="utf-8"))
        if saved["choice_sha256"] != result["choice_sha256"]:
            raise ValueError("This offer already has an outcome for another choice") from None
    finally:
        os.unlink(draft)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("offer").add_argument("case", type=Path)
    step = commands.add_parser("reveal")
    for name in ("offer", "choice", "sealed", "folder"):
        step.add_argument(name, type=Path)
    args = parser.parse_args()
    if args.command == "offer":
        sys.stdout.buffer.write(make_offer(args.case.read_bytes()))
        return
    result = reveal(args.offer.read_bytes(), args.choice.read_bytes(), args.sealed.read_bytes())
    if result is None:
        print("No experiment was chosen. Nothing was opened.")
    else:
        print(save_once(result, args.folder))


if __name__ == "__main__":
    main()
