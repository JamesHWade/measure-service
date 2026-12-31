"""Report which optional NMR tests ran, and fail when a selected one did not.

Reads the JUnit XML from ``pytest -m nmr_backend``. Those tests skip when an NMR
package is missing, so a green run alone does not show that anything executed.
"""

import argparse
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

# Each file below must run at least one test. Other files are listed as they appear.
PATHS = {
    "test_nmr_verifier_backend": "Structure gates, conformers, 1D scoring and the sidecar",
    "test_nmr_carbon_count": "13C line counts in scoring",
    "test_nmr_1d_closed_loop": "Observed 1D spectra to diagnosis",
    "test_nmr_multimodal": "Observed 2D planes and multimodal scoring",
    "test_nmr_bundle_and_report": "Evidence bundles, NOESY averaging and reports",
    "test_nmr_critic_elucidator": "Residual diagnosis and structure refinement",
    "test_nmr_consensus": "Consensus ranking",
    "test_nmr_dft_calibration": "Computed-shift calibration",
    "test_nmr_outcomes": "Simulated experiment outcomes",
    "test_nmr_sota_5fold": "CPU neural path with synthetic checkpoints",
}
NOT_RUN = (
    "Not run here: accuracy with the published NMRNet weights. The neural tests write small "
    "synthetic checkpoints. `scripts/evaluate_nmr_20compound_benchmark.py` checks the real ones "
    "after a download."
)


def report(xml: Path) -> tuple[str, list[str]]:
    """Return a Markdown summary and the reasons this run is incomplete."""
    ran, other, problems = Counter(), Counter(), []
    for case in ET.parse(xml).iter("testcase"):
        # A module skipped during collection has no classname, only its dotted name.
        name = case.get("classname") or case.get("name", "")
        file = next((part for part in name.split(".") if part.startswith("test_")), name)
        skipped = case.find("skipped")
        if skipped is not None:
            other[file] += 1
            problems.append(f"{file}: {case.get('name')} skipped: {skipped.get('message')}")
        elif case.find("failure") is not None or case.find("error") is not None:
            other[file] += 1
            problems.append(f"{file}: {case.get('name')} failed")
        else:
            ran[file] += 1
    problems.extend(f"{file}: no test passed" for file in PATHS if not ran[file])

    rows = [
        f"| {PATHS.get(file, 'Other')} | `{file}` | {ran[file]} | {other[file]} |"
        for file in [*PATHS, *sorted((set(ran) | set(other)) - set(PATHS))]
    ]
    lines = [
        "### Optional NMR tests",
        "",
        "| Path | File | Passed | Skipped or failed |",
        "| --- | --- | ---: | ---: |",
        *rows,
        "",
        NOT_RUN,
    ]
    return "\n".join(lines) + "\n", problems


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("junit_xml", type=Path)
    summary, problems = report(parser.parse_args().junit_xml)
    print(summary)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
