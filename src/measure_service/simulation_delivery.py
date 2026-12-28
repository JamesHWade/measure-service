"""One-shot local simulation worker for an external planner.

The parent is the trusted authorizer, not a network client. Its fixed command
arguments scope the journal to a campaign and an authenticated owner. No
instrument, campaign registry or optimizer is opened here.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

VERSION = "simulation/1"
CAPABILITIES = {
    "version": VERSION,
    "actions": ["coating", "chromatography", "blocks"],
    "operations": ["inspect", "execute", "deliver", "confirm", "correct"],
    "physical": False,
}


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class Setting(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    temperature_C: float = Field(ge=140, le=160, allow_inf_nan=False)
    duration_min: Literal[60]
    preparations: int = Field(ge=1, le=6)


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal["simulation/1"]
    campaign_id: str = Field(min_length=1)
    action_id: str = Field(min_length=1)
    owner_id: str = Field(min_length=1)
    request_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    intent_revision: int = Field(ge=1)
    revision: int = Field(ge=1)
    profile: Literal["coating", "chromatography", "blocks"]
    settings: list[Setting] = Field(max_length=2)
    reserved: int = Field(ge=1, le=12)

    @model_validator(mode="after")
    def check_reservation(self):
        if self.profile == "coating":
            if (
                not self.settings
                or len({r.temperature_C for r in self.settings}) != len(self.settings)
                or sum(r.preparations for r in self.settings) != self.reserved
                or self.reserved > 6
            ):
                raise ValueError("Review independent preparation counts.")
        elif self.settings or self.reserved != (9 if self.profile == "chromatography" else 12):
            raise ValueError("Unexpected simulator method or reservation.")
        return self


def simulate(a: Approval) -> tuple[int, dict]:
    """Fixed synthetic observations. Nothing here is measured lab evidence."""
    if a.profile == "chromatography":
        return 9, {
            "planned_minutes": 8,
            "method_minutes": 9,
            "actual_minutes": 9,
            "limit_minutes": 10,
            "preferred_minutes": 5,
            "resolution_minimum": 1.5,
            "A": "assigned",
            "B_resolution": 1.6,
            "C": None,
            "acceptance": "unknown",
        }
    if a.profile == "blocks":
        return 10, {"shared_setup_minutes": 2, "blocks_minutes": [4, 4]}
    readings = []
    for setting in a.settings:
        for _ in range(setting.preparations):
            index = len(readings)
            readings.append(
                {
                    "preparation": f"P{index + 1:02d}",
                    "temperature_C": setting.temperature_C,
                    "duration_min": 60,
                    "strength_MPa": round(
                        49
                        + 0.4 * (setting.temperature_C - 140)
                        + (0.2, 0.5, -0.1, 0.1, -0.3, 0.4)[index],
                        3,
                    ),
                    "uncertainty_MPa": None,
                }
            )
    return len(readings), {"readings": readings}


class Journal:
    """Only the original authenticated owner can advance an accepted action."""

    def __init__(self, path: Path, campaign: str, owner: str):
        self.path, self.campaign, self.owner = path, campaign, owner
        with self.transaction() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS attempts (action TEXT PRIMARY KEY, data TEXT NOT NULL)"
            )

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def snapshot(row, data, previous=None):
        item = {
            "origin": "simulator",
            "attempt_id": row["attempt_id"],
            "attempt_revision": 1,
            "action_id": row["approval"]["action_id"],
            "campaign_id": row["approval"]["campaign_id"],
            "analysis_revision": len(row["snapshots"]) + 1,
            "supersedes": previous,
            "data": data,
        }
        item["sha256"] = digest(item)
        row["snapshots"].append(item)

    @staticmethod
    def prepare(row):
        snapshot = row["snapshots"][0]
        body = {"approval": row["approval"], "snapshot": snapshot, "spent": row["spent"]}
        delivery = {"key": row["attempt_id"] + "/1", "payload_sha256": digest(body), "body": body}
        row["delivery"] = delivery
        if not row.get("receipt"):
            row["status"] = "delivery_pending"

    @staticmethod
    def confirm(row, receipt):
        delivery = row["delivery"]
        expected = {
            "kind": "consumption",
            "action_id": row["approval"]["action_id"],
            "campaign_id": row["approval"]["campaign_id"],
            "key": delivery["key"],
            "payload_sha256": delivery["payload_sha256"],
            "spent": row["spent"],
        }
        if (
            not isinstance(receipt, dict)
            or not receipt.get("receipt_id")
            or canonical(receipt) != canonical(dict(expected, receipt_id=receipt["receipt_id"]))
            or row.get("receipt", receipt) != receipt
        ):
            raise ValueError("The planner receipt does not match this delivery.")
        row["receipt"] = receipt
        row["status"] = "consumed"

    def handle(self, command, approval, receipt=None):
        a = Approval.model_validate(approval)
        if a.campaign_id != self.campaign or a.owner_id != self.owner:
            raise ValueError("Action unavailable.")
        with self.transaction() as db:
            stored = db.execute(
                "SELECT data FROM attempts WHERE action=?", (a.action_id,)
            ).fetchone()
            if stored:
                row = json.loads(stored[0])
                if row["approval"] != a.model_dump():
                    raise ValueError("Changed approval under the same action.")
                if command in ("inspect", "execute"):
                    return row
                if row["status"] in ("execution_unknown", "failed"):
                    raise ValueError("No completed attempt.")
                if command == "deliver":
                    self.prepare(row)
                elif command == "confirm" and row.get("delivery"):
                    self.confirm(row, receipt)
                elif command == "correct" and a.profile == "chromatography" and row.get("receipt"):
                    if len(row["snapshots"]) == 1:
                        original = row["snapshots"][0]
                        self.snapshot(
                            row,
                            dict(original["data"], B_resolution=0, acceptance="not_accepted"),
                            original["sha256"],
                        )
                else:
                    raise ValueError("Operation unavailable for this attempt.")
                self.save(db, row)
                return row
            if command != "execute":
                raise ValueError("No recorded attempt. Check with the operator.")
            row = {
                "approval": a.model_dump(),
                "attempt_id": str(uuid4()),
                "status": "execution_unknown",
                "snapshots": [],
            }
            db.execute("INSERT INTO attempts VALUES(?,?)", (a.action_id, canonical(row)))
        # Claim before execution. A crash here leaves an unknown attempt,
        # including when a second worker arrives before the first finishes.
        spent, data = simulate(a)
        if type(spent) is not int or not 0 <= spent <= a.reserved:
            raise ValueError("Check the simulated spend.")
        row["spent"] = spent
        if data.get("failure"):
            row.update(status="failed", failure=data["failure"])
        else:
            self.snapshot(row, data)
            row["status"] = "completed"
        with self.transaction() as db:
            self.save(db, row)
        return row

    @staticmethod
    def save(db, row):
        db.execute(
            "UPDATE attempts SET data=? WHERE action=?",
            (canonical(row), row["approval"]["action_id"]),
        )


def main():
    """Accept one JSON operation on stdin. Credentials never enter the file."""
    path, campaign, owner = sys.argv[1:]
    message = json.load(sys.stdin)
    if message == {"command": "capabilities"}:
        print(canonical(CAPABILITIES))
        return
    print(canonical(Journal(Path(path), campaign, owner).handle(**message)))


if __name__ == "__main__":
    main()
