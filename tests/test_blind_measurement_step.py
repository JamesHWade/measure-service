"""One synthetic blind choice: state the odds, check the approval, open one entry."""

import asyncio
import hashlib
import json
import runpy
import sys
import threading
from argparse import Namespace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import UUID

import pytest

EXAMPLES = Path(__file__).parents[1] / "examples"
STEP = runpy.run_path(str(EXAMPLES / "blind_measurement_step.py"))
CID, PID = str(UUID(int=1)), str(UUID(int=2))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def dump(value):
    return json.dumps(value).encode()


@pytest.fixture(scope="module")
def batch():
    return STEP["make_offer"]((EXAMPLES / "batch_identity_case.json").read_bytes())


@pytest.fixture
def planner():
    """A loopback planner that answers one GET from ``state`` and records each request."""
    state = {"status": 200, "row": None, "requests": []}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            state["requests"].append((self.path, self.headers.get("X-API-Key")))
            body = dump(state["row"])
            self.send_response(state["status"])
            if state["status"] == 307:
                self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    state["url"] = f"http://127.0.0.1:{server.server_port}/api/v1/"
    yield state
    server.shutdown()
    server.server_close()


class Case:
    """Write the files of one approved choice and run the reveal command."""

    def __init__(self, folder, planner, offer, name, sealed):
        self.folder, self.planner, self.offer = folder, planner, offer
        folder.mkdir(exist_ok=True)
        belief = dump({"version": "blind-measurement-belief/1"})
        self.choice = self.choose(name, belief_sha256=digest(belief))
        self.review = {
            "version": "reviewed-measurement/1",
            "campaign_id": CID,
            "review_id": "b" * 64,
            "spec_sha256": "a" * 64,
            "base_intent_version": 1,
            "offer_json": offer.decode(),
            "belief_json": belief.decode(),
            "choice_json": self.choice.decode(),
        }
        self.sealed = folder / "sealed.json"
        self.sealed.write_bytes(sealed)
        self.outcomes = folder.parent / "outcomes"
        self.approve()

    def choose(self, name, **changes):
        choice = {
            "version": "blind-measurement-choice/1",
            "offer_sha256": digest(self.offer),
            "belief_sha256": "0" * 64,
            "experiment": name,
            "policy": "test",
            "reason": "test",
        }
        return dump(choice | changes)

    def approve(self):
        review = dump(self.review)
        self.receipt = {
            "version": "reviewed-design-receipt/2",
            "operation": "link_review",
            "campaign_id": CID,
            "campaign_version": 3,
            "intent_version": 1,
            "spec_sha256": "a" * 64,
            "review_id": "b" * 64,
            "receipt_id": PID,
            "review_sha256": digest(review),
        }
        self.planner["row"] = {
            "status": "committed",
            "campaign_id": CID,
            "proposal_id": PID,
            "review_sha256": digest(review),
            "review_receipt": dict(self.receipt),
        }

    def run(self, monkeypatch, capsys, *, drop=None):
        files = {
            "offer": self.offer,
            "choice": self.choice,
            "review": dump(self.review),
            "receipt": dump(self.receipt),
        }
        for name, data in files.items():
            (self.folder / f"{name}.json").write_bytes(data)
        options = {
            "--review": self.folder / "review.json",
            "--receipt": self.folder / "receipt.json",
            "--planner-url": self.planner["url"],
        }
        monkeypatch.setenv("BO_MCP_API_KEY", "member")
        if drop == "BO_MCP_API_KEY":
            monkeypatch.delenv(drop)
        options.pop(drop, None)
        argv = ["step", "reveal", self.folder / "offer.json", self.folder / "choice.json"]
        argv += [self.sealed, self.outcomes, *(part for pair in options.items() for part in pair)]
        monkeypatch.setattr(sys, "argv", [str(part) for part in argv])
        STEP["main"]()
        return capsys.readouterr().out.strip()

    def refused(self, monkeypatch, capsys, message, **options):
        # An unreadable sealed file proves that the refusal came first.
        self.sealed.unlink(missing_ok=True)
        with pytest.raises(SystemExit) as stop:
            self.run(monkeypatch, capsys, **options)
        assert message in str(stop.value)
        assert "member" not in str(stop.value)


@pytest.fixture
def ftir(tmp_path, planner, batch):
    sealed = (EXAMPLES / "batch_identity_sealed.json").read_bytes()
    return Case(tmp_path / "step", planner, batch, "FTIR", sealed)


def test_batch_offer_is_repeatable_and_declares_each_outcome(batch):
    case = (EXAMPLES / "batch_identity_case.json").read_bytes()
    offer = json.loads(batch)
    assert batch == STEP["make_offer"](case)
    assert set(offer) == {
        "version",
        "synthetic",
        "question",
        "hypotheses",
        "experiments",
        "counts",
        "assumptions",
        "commitments",
    }
    for experiment in offer["experiments"]:
        for row in offer["counts"][experiment["id"]].values():
            assert set(row) == set(experiment["outcomes"]) and sum(row.values()) == 1000


def test_a_reader_cannot_guess_a_sealed_entry(batch):
    sealed = json.loads((EXAMPLES / "batch_identity_sealed.json").read_bytes())
    salts = {json.loads(text)["salt"] for text in sealed.values()}
    assert len(salts) == len(sealed) and all(len(bytes.fromhex(salt)) == 16 for salt in salts)
    assert not any(salt in batch.decode() for salt in salts)


@pytest.mark.parametrize(
    "change",
    [
        lambda c: c["counts"]["FTIR"]["acid_isomer"].pop("ester_band"),
        lambda c: c["counts"]["FTIR"]["acid_isomer"].update(ester_band=0.5),
        lambda c: c["counts"].pop("HRMS"),
        lambda c: c["commitments"].pop("answer"),
        lambda c: c["experiments"].append(c["experiments"][0]),
        lambda c: c["assumptions"].update(reading="other"),
        lambda c: c.update(prior={}),
    ],
)
def test_offer_refuses_an_incomplete_or_unknown_case(change):
    case = json.loads((EXAMPLES / "batch_identity_case.json").read_bytes())
    change(case)
    with pytest.raises(ValueError):
        STEP["make_offer"](dump(case))


def test_an_approved_choice_opens_one_entry_and_a_retry_opens_nothing(
    ftir, planner, batch, monkeypatch, capsys
):
    path = Path(ftir.run(monkeypatch, capsys))
    saved = path.read_bytes()
    outcome = json.loads(saved)
    offer = json.loads(batch)
    assert path == ftir.outcomes / f"{digest(batch)}.json"
    assert (outcome["experiment"], outcome["status"]) == ("FTIR", "completed")
    assert outcome["outcome"] in offer["experiments"][1]["outcomes"]
    assert outcome["choice_sha256"] == digest(ftir.choice)
    assert (outcome["review_sha256"], outcome["receipt_id"]) == (
        ftir.receipt["review_sha256"],
        PID,
    )
    assert outcome["opened"]["sha256"] == offer["commitments"]["FTIR"]
    others = json.loads(ftir.sealed.read_bytes())
    others.pop("FTIR")
    assert not any(json.loads(text)["salt"] in saved.decode() for text in others.values())
    assert planner["requests"] == [(f"/api/v1/campaigns/{CID}/reviews/{PID}", "member")]

    ftir.sealed.unlink()
    assert ftir.run(monkeypatch, capsys) == str(path)
    assert path.read_bytes() == saved and list(ftir.outcomes.iterdir()) == [path]
    assert len(planner["requests"]) == 2


def test_a_second_approved_choice_never_opens_another_entry(
    ftir, planner, batch, monkeypatch, capsys
):
    path = Path(ftir.run(monkeypatch, capsys))
    saved = path.read_bytes()
    raman = Case(ftir.folder.parent / "second", planner, batch, "Raman", b"{}")
    raman.refused(monkeypatch, capsys, "already has an outcome for another choice")
    assert path.read_bytes() == saved


def test_a_concurrent_second_choice_is_refused_before_reading_the_sealed_file(
    ftir, planner, batch, monkeypatch, capsys
):
    for name, data in (
        ("offer", ftir.offer),
        ("choice", ftir.choice),
        ("review", dump(ftir.review)),
        ("receipt", dump(ftir.receipt)),
    ):
        (ftir.folder / f"{name}.json").write_bytes(data)

    entered, release = threading.Event(), threading.Event()
    original_open = STEP["open_entry"]

    def paused_open(offer, chosen, sealed_bytes):
        entered.set()
        assert release.wait(timeout=5)
        return original_open(offer, chosen, sealed_bytes)

    monkeypatch.setitem(STEP["reveal"].__globals__, "open_entry", paused_open)
    result: dict[str, object] = {}

    def run_first():
        args = Namespace(
            offer=ftir.folder / "offer.json",
            choice=ftir.folder / "choice.json",
            sealed=ftir.sealed,
            folder=ftir.outcomes,
            review=ftir.folder / "review.json",
            receipt=ftir.folder / "receipt.json",
            planner_url=planner["url"],
        )
        try:
            result["path"] = asyncio.run(STEP["reveal_from"](args, "member"))
        except BaseException as exc:
            result["error"] = exc

    worker = threading.Thread(target=run_first)
    worker.start()
    try:
        assert entered.wait(timeout=5)
        raman = Case(ftir.folder.parent / "second", planner, batch, "Raman", b"{}")
        raman.refused(monkeypatch, capsys, "already has a reveal in progress")
    finally:
        release.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert "error" not in result
    path = result["path"]
    assert path == ftir.outcomes / f"{digest(batch)}.json"
    assert json.loads(path.read_bytes())["experiment"] == "FTIR"
    assert list(ftir.outcomes.iterdir()) == [path]


def test_an_approved_none_opens_nothing(tmp_path, planner, batch, monkeypatch, capsys):
    case = Case(tmp_path / "step", planner, batch, "none", b"")
    case.sealed.unlink()
    assert case.run(monkeypatch, capsys) == "No experiment was chosen. Nothing was opened."
    assert len(planner["requests"]) == 1 and not case.outcomes.exists()


@pytest.mark.parametrize("missing", ["--review", "--receipt", "--planner-url", "BO_MCP_API_KEY"])
def test_reveal_needs_every_part_of_the_approval(ftir, planner, monkeypatch, capsys, missing):
    ftir.refused(monkeypatch, capsys, "Approval verification requires", drop=missing)
    assert not planner["requests"] and not ftir.outcomes.exists()


@pytest.mark.parametrize("status", ["pending", "declined", "expired", "forged"])
def test_reveal_needs_a_committed_review(ftir, planner, monkeypatch, capsys, status):
    if status == "forged":
        planner["row"]["review_receipt"]["campaign_version"] = 9
    else:
        planner["row"]["status"] = status
        del planner["row"]["review_receipt"]
    ftir.refused(monkeypatch, capsys, "not committed or differs from the supplied receipt")
    assert not ftir.outcomes.exists()


@pytest.mark.parametrize("status", [307, 401, 403, 404, 500])
def test_reveal_stops_when_the_planner_refuses(ftir, planner, monkeypatch, capsys, status):
    planner["status"] = status
    ftir.refused(monkeypatch, capsys, f"BO-MCP read refused (HTTP {status})")
    assert len(planner["requests"]) == 1 and not ftir.outcomes.exists()


def test_reveal_stops_when_the_planner_is_unreachable(ftir, planner, monkeypatch, capsys):
    planner["url"] = "http://127.0.0.1:1/api/v1/"
    ftir.refused(monkeypatch, capsys, "BO-MCP transport failed")


def swap_choice(case):
    case.choice = case.choose("Raman", belief_sha256=json.loads(case.choice)["belief_sha256"])


def swap_offer(case):
    case.offer += b"\n"


def swap_approved_offer(case):
    case.review["offer_json"] += "\n"
    case.approve()


def swap_belief(case):
    case.review["belief_json"] += " "
    case.approve()


def edit_review(case):
    case.review["reviewer"] = "someone else"


def other_scope(case):
    case.review["base_intent_version"] = 2
    case.approve()


def old_receipt(case):
    case.receipt["version"] = "reviewed-design-receipt/1"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (swap_choice, "The approved review does not match this choice"),
        (swap_offer, "The choice names a different offer"),
        (swap_approved_offer, "The approved review does not match this offer"),
        (swap_belief, "The choice names different starting beliefs"),
        (edit_review, "The saved review differs from its receipt"),
        (other_scope, "The receipt does not describe this reviewed-measurement/1"),
        (old_receipt, "Expected a reviewed-design-receipt/2"),
    ],
)
def test_reveal_refuses_files_the_owner_did_not_approve(ftir, monkeypatch, capsys, change, message):
    change(ftir)
    ftir.refused(monkeypatch, capsys, message)
    assert not ftir.outcomes.exists()


@pytest.mark.parametrize("name", ["COSY", "answer"])
def test_reveal_refuses_an_experiment_that_was_not_offered(
    tmp_path, planner, batch, monkeypatch, capsys, name
):
    case = Case(tmp_path / "step", planner, batch, name, b"{}")
    case.refused(monkeypatch, capsys, "not offered as feasible")


def with_entry(batch, entry):
    """Seal another FTIR entry in the same menu."""
    text = json.dumps(entry)
    offer = json.loads(batch)
    offer["commitments"]["FTIR"] = digest(text.encode())
    return dump(offer), dump({"FTIR": text})


def test_a_failed_run_has_no_outcome(tmp_path, planner, batch, monkeypatch, capsys):
    offer, sealed = with_entry(batch, {"salt": "x", "status": "failed"})
    case = Case(tmp_path / "step", planner, offer, "FTIR", sealed)
    outcome = json.loads(Path(case.run(monkeypatch, capsys)).read_bytes())
    assert (outcome["status"], outcome["outcome"]) == ("failed", None)


def test_reveal_refuses_a_changed_or_unoffered_reading(
    tmp_path, planner, batch, monkeypatch, capsys
):
    offer, sealed = with_entry(batch, {"salt": "x", "status": "acquired", "reading": "mass_F1"})
    for data, message in (
        (sealed, "not offered"),
        (sealed.replace(b"mass_F1", b"mass_F2"), "does not match its commitment"),
    ):
        case = Case(tmp_path / "step", planner, offer, "FTIR", data)
        with pytest.raises(SystemExit, match=message):
            case.run(monkeypatch, capsys)
        assert not case.outcomes.exists()


@pytest.mark.nmr_backend
def test_the_nmr_case_runs_through_the_same_files(tmp_path, planner, monkeypatch, capsys):
    pytest.importorskip("rdkit")
    pytest.importorskip("scipy")
    case = json.loads((EXAMPLES / "nmr_blind_step_case.json").read_bytes())
    case["assumptions"]["n_planes"] = 40
    offer = STEP["make_offer"](dump(case))
    menu = json.loads(offer)
    assert offer == STEP["make_offer"](dump(case))
    for experiment in menu["experiments"]:
        assert experiment["outcomes"] == ["H1", "H2", "H3", "H4", "unresolved"]
        assert experiment["feasible"] is True and set(experiment["resources"]) == {"minutes"}
        for row in menu["counts"][experiment["id"]].values():
            assert sum(row.values()) == 40
    sealed = (EXAMPLES / "nmr_blind_step_sealed.json").read_bytes()
    step = Case(tmp_path / "step", planner, offer, "HMBC", sealed)
    outcome = json.loads(Path(step.run(monkeypatch, capsys)).read_bytes())
    assert outcome["status"] == "completed" and set(outcome["details"]["scores"]) == {
        "H1",
        "H2",
        "H3",
        "H4",
    }
