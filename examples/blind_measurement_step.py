"""Run one synthetic blind measurement choice through JSON files.

    python examples/blind_measurement_step.py offer case.json > offer.json
    # Others freeze starting beliefs, write choice.json and get it approved.
    BO_MCP_API_KEY=... python examples/blind_measurement_step.py reveal \\
        offer.json choice.json sealed.json outcomes/ \\
        --review review.json --receipt receipt.json --planner-url http://127.0.0.1:8010/api/v1/

The service side states what each experiment could show. It gives no prior, loss
or recommendation. It reads the sealed file only after the planner confirms that
an owner approved these exact offer and choice bytes. Every reading and
assumption is synthetic. An approval here opens one synthetic file. It does not
authorize an instrument run or reserve any specimen.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from measure_service.bo_campaign_client import inspect_bo_review
from measure_service.storage import canonical

CASE, OFFER = "blind-measurement-case/1", "blind-measurement-offer/1"
CHOICE, OUTCOME = "blind-measurement-choice/1", "blind-measurement-outcome/1"
REVIEW, RECEIPT = "reviewed-measurement/1", "reviewed-design-receipt/2"
ENGINE = "physics_fallback"
# How a sealed entry becomes an outcome, declared in the case as assumptions.reading.
DECLARED, NMR_PLANE = "declared_label", "nmr_2d_plane"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load(data: bytes, version: str, keys: set[str]) -> dict[str, Any]:
    value = json.loads(data)
    if not isinstance(value, dict) or value.get("version") != version or set(value) != keys:
        raise ValueError(f"Expected {version} with fields {', '.join(sorted(keys))}")
    return value


def predict(hypotheses: list[dict[str, Any]], solvent_name: str) -> dict[str, Any]:
    # Imported here so that a case with declared counts needs no NMR dependencies.
    from measure_methods.nmr.forward import simulate_nmr_1d_2d
    from measure_methods.nmr.solvents import resolve_solvent

    solvent, _ = resolve_solvent(solvent_name)
    if solvent is None:
        raise ValueError(f"Unsupported solvent {solvent_name!r}")
    return {
        h["id"]: simulate_nmr_1d_2d(h["structure"], solvent=solvent, engine=ENGINE)[
            "correlations_2d"
        ]
        for h in hypotheses
    }


def simulate_nmr(case: dict[str, Any]) -> dict[str, Any]:
    """Count how the 2D scorer reads simulated planes of each candidate structure."""
    from measure_methods.nmr.outcomes import UNRESOLVED, count_readings

    assumed = case["assumptions"]
    predictions = predict(case["hypotheses"], assumed["solvent"])
    counts = count_readings(
        predictions,
        {e["id"]: e["details"] for e in case["experiments"]},
        sd_1h_ppm=assumed["sd_1h_ppm"],
        sd_13c_ppm=assumed["sd_13c_ppm"],
        margin=assumed["margin"],
        n_planes=assumed["n_planes"],
        seed=assumed["seed"],
    )
    outcomes = [*predictions, UNRESOLVED]
    return {
        "experiments": [{**e, "outcomes": outcomes} for e in case["experiments"]],
        "counts": counts,
        "assumptions": {
            **assumed,
            "conditioned_on": [],
            "engine": ENGINE,
            "predictions_sha256": sha256(canonical(predictions).encode()),
        },
    }


def check_menu(offer: dict[str, Any]) -> None:
    """Every experiment needs a whole count of each of its outcomes under each hypothesis."""
    ids = [h["id"] for h in offer["hypotheses"]]
    menu = {e["id"]: e["outcomes"] for e in offer["experiments"]}
    if (
        len(menu) != len(offer["experiments"])
        or len(set(ids)) != len(ids)
        or {"none", "answer"} & set(menu)
    ):
        raise ValueError("Expected distinct hypothesis and experiment IDs")
    if set(offer["commitments"]) != {*menu, "answer"}:
        raise ValueError("Expected one commitment per experiment and one for the answer")
    if set(offer["counts"]) != set(menu):
        raise ValueError("Expected counts for every experiment")
    for name, outcomes in menu.items():
        rows = offer["counts"][name]
        if set(rows) != set(ids) or any(
            len(set(outcomes)) != len(outcomes)
            or set(row) != set(outcomes)
            or any(type(n) is not int or n < 0 for n in row.values())
            or not sum(row.values())
            for row in rows.values()
        ):
            raise ValueError(f"{name} needs a count of each outcome under each hypothesis")


def make_offer(case_bytes: bytes) -> bytes:
    """State P(outcome | hypothesis, experiment) as counts, before any choice exists."""
    reading = json.loads(case_bytes)["assumptions"]["reading"]
    if reading not in (DECLARED, NMR_PLANE):
        raise ValueError(f"Expected a reading of {DECLARED} or {NMR_PLANE}")
    fields = {"version", "question", "hypotheses", "experiments", "assumptions", "commitments"}
    case = load(case_bytes, CASE, fields | ({"counts"} if reading == DECLARED else set()))
    offer = {**case, "version": OFFER, "synthetic": True}
    if reading == NMR_PLANE:
        offer |= simulate_nmr(case)
    check_menu(offer)
    return canonical(offer).encode()


def check_choice(offer_bytes: bytes, choice_bytes: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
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
    feasible = {e["id"] for e in offer["experiments"] if e["feasible"] is True}
    if choice["experiment"] not in feasible | {"none"}:
        raise ValueError("The chosen experiment was not offered as feasible")
    return offer, choice


async def check_approval(
    client: httpx.AsyncClient,
    offer_bytes: bytes,
    choice_bytes: bytes,
    review_bytes: bytes,
    receipt_bytes: bytes,
) -> dict[str, Any]:
    """Confirm with the planner that an owner approved these exact files."""
    receipt = json.loads(receipt_bytes)
    if not isinstance(receipt, dict) or receipt.get("version") != RECEIPT:
        raise ValueError(f"Expected a {RECEIPT}")
    if sha256(review_bytes) != receipt.get("review_sha256"):
        raise ValueError("The saved review differs from its receipt")
    receipt = await inspect_bo_review(client, receipt)
    review = json.loads(review_bytes)
    scope = ("campaign_id", "review_id", "spec_sha256")
    if (
        review.get("version") != REVIEW
        or any(review.get(name) != receipt[name] for name in scope)
        or review.get("base_intent_version") != receipt["intent_version"]
    ):
        raise ValueError(f"The receipt does not describe this {REVIEW}")
    if review["offer_json"].encode() != offer_bytes:
        raise ValueError("The approved review does not match this offer")
    if review["choice_json"].encode() != choice_bytes:
        raise ValueError("The approved review does not match this choice")
    if sha256(review["belief_json"].encode()) != json.loads(choice_bytes)["belief_sha256"]:
        raise ValueError("The choice names different starting beliefs")
    return receipt


def read_nmr(
    offer: dict[str, Any], chosen: str, entry: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """Read a hidden plane with the rule used to build the offer."""
    from measure_methods.nmr.outcomes import read_plane

    assumed = offer["assumptions"]
    predictions = predict(offer["hypotheses"], assumed["solvent"])
    if sha256(canonical(predictions).encode()) != assumed["predictions_sha256"]:
        raise ValueError("This installation does not reproduce the predictions in the offer")
    outcome, scores = read_plane(
        predictions,
        chosen,
        entry["cross_peaks"],
        margin=assumed["margin"],
        sign_convention=entry["sign_convention"],
    )
    return outcome, {"scores": scores}


def open_entry(offer: dict[str, Any], chosen: str, sealed_bytes: bytes) -> dict[str, Any]:
    """Open only the chosen entry and turn it into one of the offered outcomes."""
    text = json.loads(sealed_bytes)[chosen]
    digest = offer["commitments"][chosen]
    if sha256(text.encode()) != digest:
        raise ValueError("The sealed entry does not match its commitment")
    entry = json.loads(text)
    result = {
        "status": "failed",
        "outcome": None,
        "details": None,
        "opened": {"json": text, "sha256": digest},
    }
    if entry["status"] == "failed":
        # A failed run is outside the counts. It says nothing about the hypotheses.
        return result
    if entry["status"] != "acquired":
        raise ValueError("Expected an acquired or failed entry")
    if offer["assumptions"]["reading"] == NMR_PLANE:
        outcome, details = read_nmr(offer, chosen, entry)
    else:
        outcome, details = entry["reading"], None
    (offered,) = (e["outcomes"] for e in offer["experiments"] if e["id"] == chosen)
    if outcome not in offered:
        raise ValueError("The sealed entry holds a reading that was not offered")
    return {**result, "status": "completed", "outcome": outcome, "details": details}


def saved_outcome(target: Path, choice_sha256: str) -> bool:
    """Whether this choice already has its outcome. Another choice for the offer fails."""
    if not target.exists():
        return False
    if json.loads(target.read_bytes())["choice_sha256"] != choice_sha256:
        raise ValueError("This offer already has an outcome for another choice")
    return True


def save_once(result: dict[str, Any], target: Path) -> None:
    """Keep one outcome per offer, even if two callers finish together."""
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, draft = tempfile.mkstemp(dir=target.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(canonical(result))
        os.link(draft, target)
    except FileExistsError:
        saved_outcome(target, result["choice_sha256"])
    finally:
        os.unlink(draft)


@contextmanager
def reserve_offer(folder: Path, offer_sha256: str, choice_sha256: str) -> Iterator[None]:
    """Serialize reveal for one offer so a concurrent second choice never reads the sealed file."""
    target = folder / f"{offer_sha256}.json"
    claim = folder / f".{offer_sha256}.claim"
    created_dir = not folder.exists()
    folder.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    try:
        fd = os.open(claim, flags, 0o600)
    except FileExistsError:
        if saved_outcome(target, choice_sha256):
            yield
            return
        raise ValueError("This offer already has a reveal in progress") from None
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(choice_sha256)
        yield
    finally:
        claim.unlink(missing_ok=True)
        if created_dir and not target.exists():
            try:
                folder.rmdir()
            except OSError:
                pass


async def reveal(
    client: httpx.AsyncClient,
    offer_path: Path,
    choice_path: Path,
    sealed_path: Path,
    folder: Path,
    *,
    review_path: Path,
    receipt_path: Path,
) -> Path | None:
    """Open the approved entry once. An approved choice of none opens nothing."""
    offer_bytes, choice_bytes = offer_path.read_bytes(), choice_path.read_bytes()
    offer, choice = check_choice(offer_bytes, choice_bytes)
    receipt = await check_approval(
        client, offer_bytes, choice_bytes, review_path.read_bytes(), receipt_path.read_bytes()
    )
    chosen = choice["experiment"]
    if chosen == "none":
        return None
    choice_sha256 = sha256(choice_bytes)
    target = folder / f"{choice['offer_sha256']}.json"
    if saved_outcome(target, choice_sha256):
        return target
    # Reserve the offer across the existing-outcome check, sealed read and save so a
    # concurrent competing choice is refused before reading the sealed file.
    with reserve_offer(folder, choice["offer_sha256"], choice_sha256):
        if not saved_outcome(target, choice_sha256):
            result = {
                "version": OUTCOME,
                "synthetic": True,
                "offer_sha256": choice["offer_sha256"],
                "choice_sha256": choice_sha256,
                "review_sha256": receipt["review_sha256"],
                "receipt_id": receipt["receipt_id"],
                "experiment": chosen,
                **open_entry(offer, chosen, sealed_path.read_bytes()),
            }
            save_once(result, target)
    return target


async def reveal_from(args: argparse.Namespace, key: str) -> Path | None:
    async with httpx.AsyncClient(
        base_url=args.planner_url, headers={"X-API-Key": key}, trust_env=False, timeout=10
    ) as client:
        return await reveal(
            client,
            args.offer,
            args.choice,
            args.sealed,
            args.folder,
            review_path=args.review,
            receipt_path=args.receipt,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("offer").add_argument("case", type=Path)
    step = commands.add_parser("reveal")
    for name in ("offer", "choice", "sealed", "folder"):
        step.add_argument(name, type=Path)
    step.add_argument("--review", type=Path)
    step.add_argument("--receipt", type=Path)
    step.add_argument("--planner-url")
    args = parser.parse_args()
    try:
        if args.command == "offer":
            sys.stdout.buffer.write(make_offer(args.case.read_bytes()))
            return
        key = os.environ.get("BO_MCP_API_KEY")
        if not (args.review and args.receipt and args.planner_url and key):
            raise ValueError(
                "Approval verification requires --review, --receipt, --planner-url "
                "and BO_MCP_API_KEY"
            )
        target = asyncio.run(reveal_from(args, key))
    except ValueError as exc:
        sys.exit(str(exc))
    print(target or "No experiment was chosen. Nothing was opened.")


if __name__ == "__main__":
    main()
