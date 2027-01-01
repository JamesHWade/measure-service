"""The NMR job selects tests by marker and must notice the ones that did not run."""

from __future__ import annotations

import ast
import runpy
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
REPORT = runpy.run_path(str(TESTS.parent / "scripts" / "report_nmr_tests.py"))
PACKAGES = {"rdkit", "scipy", "torch"}


def _belongs_in_the_nmr_job(node: ast.AST) -> bool:
    needed = {
        str(call.args[0].value).split(".")[0]
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
        and getattr(call.func, "attr", getattr(call.func, "id", ""))
        in {"importorskip", "__import__"}
        and isinstance(call.args[0], ast.Constant)
    }
    # The NMR job does not install JAX, so a test that needs it would skip there.
    return bool(needed & PACKAGES) and "jax" not in needed


def test_every_test_that_needs_an_nmr_package_carries_the_marker():
    unmarked = []
    for path in sorted(TESTS.glob("test_*.py")):
        source = path.read_text(encoding="utf-8")
        if "pytestmark = pytest.mark.nmr_backend" in source:
            continue
        for node in ast.parse(source).body:
            marks = " ".join(ast.unparse(mark) for mark in getattr(node, "decorator_list", []))
            if _belongs_in_the_nmr_job(node) and "nmr_backend" not in marks:
                unmarked.append(f"{path.name}:{node.lineno}")
    assert not unmarked


def _junit(tmp_path: Path, extra: str = "", omit: str = "") -> Path:
    cases = "".join(
        f'<testcase classname="tests.{file}" name="test_a"/>'
        for file in REPORT["PATHS"]
        if file != omit
    )
    path = tmp_path / "nmr.xml"
    path.write_text(f"<testsuites><testsuite>{cases}{extra}</testsuite></testsuites>")
    return path


def test_a_complete_run_is_reported_without_problems(tmp_path):
    summary, problems = REPORT["report"](_junit(tmp_path))
    assert problems == []
    assert "`test_nmr_sota_5fold` | 1 | 0 |" in summary
    assert "published NMRNet weights" in summary


@pytest.mark.parametrize(
    ("extra", "omit", "message"),
    [
        ("", "test_nmr_multimodal", "test_nmr_multimodal: no test passed"),
        (
            '<testcase classname="" name="tests.test_nmr_outcomes"><skipped message="no rdkit"/>'
            "</testcase>",
            "test_nmr_outcomes",
            "tests.test_nmr_outcomes skipped: no rdkit",
        ),
        (
            '<testcase classname="tests.test_nmr_consensus" name="test_b">'
            '<failure message="1.2 != 1.3"/></testcase>',
            "",
            "test_nmr_consensus: test_b failed",
        ),
    ],
)
def test_missing_skipped_and_failed_checks_are_problems(tmp_path, extra, omit, message):
    _, problems = REPORT["report"](_junit(tmp_path, extra, omit))
    assert any(message in problem for problem in problems)
