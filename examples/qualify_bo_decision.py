"""Replay one synthetic decision against an installed planner on loopback.

Only the setup command may write planner records. The disposable planner owns
its seed, authentication and state inspection. No URL or existing store is accepted.
"""

import argparse
import asyncio
import json
import os
import socket
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

import httpx
from decision_history import history_report, prepare_history
from measurement_replay import client_session

from measure_service.bo_campaign_client import BOReadRefused, collect_bo_decision_evidence
from measure_service.decision_client import DecisionMismatch, DecisionReceipt
from measure_service.storage import canonical, sha256


@contextmanager
def serve(command, env):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        fd = listener.fileno()
        with subprocess.Popen(
            [*command, "--fd", str(fd)],
            pass_fds=(fd,),
            env=env,
            cwd=env["HOME"],
            stdout=subprocess.DEVNULL,
        ) as child:
            port = listener.getsockname()[1]
            listener.close()  # Only the child should accept connections or keep the port open.
            try:
                yield f"http://127.0.0.1:{port}/api/v1/"
            finally:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()


async def refused(client, receipt, expected):
    # No measurement session should be needed to reject these requests.
    try:
        await collect_bo_decision_evidence(client, None, receipt)
    except BOReadRefused as error:
        if error.status_code in expected:
            return error.status_code
        raise
    raise RuntimeError("Expected a refused history read")


async def check_receipt(member, receipt):
    scope = receipt["scope"]
    changed = dict(scope, intent_revision=scope["intent_revision"] + 1)
    await refused(member, dict(receipt, scope=changed), {403, 404})
    try:
        await collect_bo_decision_evidence(member, None, dict(receipt, decision_sha256="0" * 64))
    except DecisionMismatch:
        return
    raise RuntimeError("Accepted a changed decision digest")


async def run(root, directory):
    planner = directory / "planner"
    receipt = directory / "receipt.json"
    store = directory / "measure.sqlite3"
    env = {"HOME": str(directory), "PATH": os.environ["PATH"], "BO_MCP_LOG_LEVEL": "WARNING"}

    def command(operation):
        return [
            root / ".venv/bin/python",
            "-I",
            "-B",
            root / "scripts/decision_history.py",
            operation,
            planner,
        ]

    def invoke(operation, data=None):
        return json.loads(
            subprocess.check_output(
                command(operation), cwd=directory, env=env, input=data, timeout=90
            )
        )

    def publish(decision):
        # The seed command creates a real campaign. Only these four selectors
        # come from setup. Check the full decision before saving a separate copy.
        saved = DecisionReceipt.model_validate(invoke("seed", canonical(decision).encode()))
        fields = {"planner", "campaign_id", "campaign_revision", "intent_revision"}
        decision["scope"].update(saved.scope.model_dump(include=fields))
        expected = {"scope": decision["scope"], "decision_sha256": sha256(decision)}
        if saved.model_dump() != expected:
            raise ValueError("Planner retained a different decision")
        return expected

    correction = await prepare_history(directory, publish)
    keys = json.loads((planner / "keys.json").read_text())
    before = invoke("state")
    retained = receipt.read_bytes(), store.read_bytes()
    pending = sum(status == "PENDING" for _, status in before["pending"])
    drafts = sum(status == "pending" for _, status, _ in before["drafts"])
    ((_, budget, used, status),) = before["budget"]
    if (pending, drafts, budget, used, status) != (1, 1, 6, 0, "active"):
        raise RuntimeError("Expected one pending suggestion, one draft and six unused evaluations")
    reports, denials = [], []
    for _ in range(2):
        locator = json.loads(receipt.read_bytes())
        with serve(command("serve"), env) as base:

            def client(key):
                return httpx.AsyncClient(
                    base_url=base, headers={"X-API-Key": key}, trust_env=False, timeout=60
                )

            async with (
                client(keys["member"]) as member,
                client(keys["outsider"]) as outsider,
                client("invalid") as invalid,
                client_session(
                    str(directory), ["methods", "experiments", "observations"]
                ) as measurements,
            ):
                original = await collect_bo_decision_evidence(member, measurements, locator)
                reports.append(await history_report(measurements, original, correction))
                # The second account must authenticate, unlike an unknown key.
                await refused(invalid, locator, {401})
                denials.append(await refused(outsider, locator, {403, 404}))
                await check_receipt(member, locator)
        if (
            canonical(invoke("state")) != canonical(before)
            or (receipt.read_bytes(), store.read_bytes()) != retained
        ):
            raise RuntimeError(
                "Inspection or restart changed planner state, receipt or measurements"
            )
    if canonical(reports[0]) != canonical(reports[1]):
        raise RuntimeError("Decision or correction changed after restart")
    return {
        "foreign_read_statuses": denials,
        "unchanged_after_restart": True,
        "pending_suggestions": pending,
        "pending_drafts": drafts,
        "unused_evaluations": budget - used,
        "report": reports[0],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, help="New directory for the receipt and report")
    args = parser.parse_args()
    if not os.environ.get("MEASURE_BO_HISTORY_ROOT"):
        parser.error("Set MEASURE_BO_HISTORY_ROOT to a planner checkout with decision history")
    root = Path(os.environ["MEASURE_BO_HISTORY_ROOT"]).resolve()
    if not (root / "scripts/decision_history.py").is_file():
        parser.error("History check unavailable. This planner lacks scripts/decision_history.py")
    if not (root / ".venv/bin/python").is_file():
        parser.error("Install the planner in its own .venv before running this check")
    with tempfile.TemporaryDirectory(prefix="bo-decision-") as path:
        directory = Path(path).resolve()
        result = asyncio.run(run(root, directory))
        if args.output_dir:
            args.output_dir.mkdir()
            (args.output_dir / "receipt.json").write_bytes(
                (directory / "receipt.json").read_bytes()
            )
            (args.output_dir / "decision-history.json").write_text(
                json.dumps(result["report"], indent=2) + "\n", encoding="utf-8"
            )
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
