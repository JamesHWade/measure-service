"""One synthetic blind choice: state the odds, take a choice, open one plane."""

import hashlib
import json
import runpy
from pathlib import Path

import pytest

pytest.importorskip("rdkit")
pytest.importorskip("scipy")

from measure_methods.nmr.outcomes import (  # noqa: E402
    UNRESOLVED,
    count_readings,
    read_plane,
)

pytestmark = pytest.mark.nmr_backend
EXAMPLES = Path(__file__).parents[1] / "examples"
STEP = runpy.run_path(str(EXAMPLES / "nmr_blind_step.py"))
SEALED = (EXAMPLES / "nmr_blind_step_sealed.json").read_bytes()
CLEAN = {"sd_1h_ppm": 0.0, "sd_13c_ppm": 0.0, "margin": 2.0, "n_planes": 5, "seed": 1}


@pytest.fixture(scope="module")
def case():
    value = json.loads((EXAMPLES / "nmr_blind_step_case.json").read_bytes())
    value["assumptions"]["n_planes"] = 40
    return value


@pytest.fixture(scope="module")
def offer(case):
    return STEP["make_offer"](json.dumps(case).encode())


@pytest.fixture(scope="module")
def predictions(case):
    return STEP["predict"](case["hypotheses"], case["assumptions"]["solvent"])


def choose(offer, name, changes=None):
    choice = {
        "version": "nmr-blind-choice/1",
        "offer_sha256": hashlib.sha256(offer).hexdigest(),
        "belief_sha256": "0" * 64,
        "experiment": name,
        "policy": "test",
        "reason": "test",
    }
    return json.dumps(choice | (changes or {})).encode()


def test_offer_states_repeatable_odds_without_a_recommendation(case, offer):
    value = json.loads(offer)
    assert offer == STEP["make_offer"](json.dumps(case).encode())
    assert value["synthetic"] is True
    for table in value["counts"].values():
        for row in table.values():
            assert list(row) and set(row) == set(value["outcomes"])
            assert sum(row.values()) == 40
    salts = [json.loads(text)["salt"] for text in json.loads(SEALED).values()]
    assert not any(salt in offer.decode() for salt in salts)
    # Readers refuse any other top-level field, so nothing can hint at the answer.
    assert set(value) == {
        "version",
        "synthetic",
        "hypotheses",
        "experiments",
        "assumptions",
        "outcomes",
        "counts",
        "commitments",
    }


def test_perfect_planes_never_name_the_wrong_structure(predictions):
    perfect = {name: {"detection": 1.0, "false_peaks": 0.0} for name in ("HSQC", "HMBC", "NOESY")}
    for table in count_readings(predictions, perfect, **CLEAN).values():
        for truth, row in table.items():
            assert row[truth] + row[UNRESOLVED] == 5


def test_a_plane_without_peaks_is_unresolved(predictions):
    blank = {"HMBC": {"detection": 0.0, "false_peaks": 0.0}}
    for row in count_readings(predictions, blank, **CLEAN)["HMBC"].values():
        assert row[UNRESOLVED] == 5
    assert read_plane(predictions, "HMBC", [], margin=2.0)[0] == UNRESOLVED


def test_reveal_opens_only_the_chosen_plane(offer):
    result = STEP["reveal"](offer, choose(offer, "HMBC"), SEALED)
    assert result["status"] == "completed"
    assert result["outcome"] in json.loads(offer)["outcomes"]
    opened = result["opened"]
    assert hashlib.sha256(opened["json"].encode()).hexdigest() == opened["sha256"]
    assert opened["sha256"] == json.loads(offer)["commitments"]["HMBC"]
    others = [text for name, text in json.loads(SEALED).items() if name != "HMBC"]
    assert not any(json.loads(text)["salt"] in json.dumps(result) for text in others)
    assert STEP["reveal"](offer, choose(offer, "none"), SEALED) is None


def test_a_failed_run_has_no_reading(case):
    text = json.dumps({"salt": "x", "status": "failed"})
    digest = hashlib.sha256(text.encode()).hexdigest()
    changed = case | {"commitments": case["commitments"] | {"HMBC": digest}}
    offer = STEP["make_offer"](json.dumps(changed).encode())
    sealed = json.dumps({"HMBC": text}).encode()
    result = STEP["reveal"](offer, choose(offer, "HMBC"), sealed)
    assert (result["status"], result["outcome"]) == ("failed", None)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"offer_sha256": "1" * 64}, "different offer"),
        ({"belief_sha256": None}, "beliefs"),
        ({"experiment": "COSY"}, "not offered"),
        ({"extra": 1}, "Expected nmr-blind-choice/1"),
    ],
)
def test_reveal_refuses_a_choice_that_does_not_match(offer, changes, message):
    with pytest.raises(ValueError, match=message):
        STEP["reveal"](offer, choose(offer, "HMBC", changes), SEALED)


def test_reveal_refuses_a_plane_changed_after_the_offer(offer):
    sealed = json.loads(SEALED)
    sealed["HMBC"] = sealed["HMBC"].replace("147.2", "148.2")
    with pytest.raises(ValueError, match="commitment"):
        STEP["reveal"](offer, choose(offer, "HMBC"), json.dumps(sealed).encode())


def test_one_offer_keeps_one_outcome(offer, tmp_path):
    first = STEP["reveal"](offer, choose(offer, "HMBC"), SEALED)
    path = STEP["save_once"](first, tmp_path)
    saved = path.read_bytes()
    assert STEP["save_once"](first, tmp_path) == path
    with pytest.raises(ValueError, match="another choice"):
        STEP["save_once"](STEP["reveal"](offer, choose(offer, "HSQC"), SEALED), tmp_path)
    assert path.read_bytes() == saved
    assert list(tmp_path.iterdir()) == [path]
