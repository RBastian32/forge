"""Run the two fictional Discovery samples and grade the reports.

    .venv/bin/python scripts/discovery_demo.py [--out DIR] [--answers FILE]

The investigation never sees the answers. They are in
``tests/fixtures/discovery/answers.json``, outside the package, and are read
here only after each report has been written. The grader asks four things of a
report: did it find every item and invent none, is the recommendation the right
one, did it rule out exactly the approaches that are wrong for this sample, and
does every claim rest on an observation.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
ANSWERS = ROOT / "tests" / "fixtures" / "discovery" / "answers.json"


def grade(record: dict[str, Any], answer: dict[str, Any]) -> list[tuple[str, bool, str]]:
    """(what was asked, whether it holds, what the report said) for one report."""
    analysis = record["analysis"]
    status = {o["check"]: o["status"] for o in record["observations"]}
    ways = {w["id"]: w for w in analysis["alternatives"]}
    pick = analysis["recommendation"]["alternative"]
    ruled_out = sorted(k for k, w in ways.items() if w["status"] == "ruled_out")
    refuted = sorted(a["id"] for a in analysis["assumptions"] if a["status"] == "refuted")
    truth = sorted(answer["items"])
    unsupported = [
        f["text"]
        for f in analysis["findings"]
        if not f["checks"]
        or (f["kind"] == "observed" and any(status.get(c) != "observed" for c in f["checks"]))
    ]
    if pick is not None and ways[pick]["seen"] != truth:
        unsupported.append(f"{pick} is recommended but reached {ways[pick]['seen']}")
    # Citing a check is not enough: the whole analysis has to be exactly what
    # follows from the plan and the recorded observations.
    from forge.discovery import compare

    again = compare.analyse(record["plan"], record["checks"], record["observations"])
    for part in sorted(set(again) | set(analysis)):
        if again.get(part) != analysis.get(part):
            unsupported.append(f"{part} does not follow from the recorded observations")
    return [
        ("found every item and invented none", analysis["known"] == truth, str(analysis["known"])),
        ("recommended the right approach", pick == answer["recommend"], str(pick)),
        ("ruled out what is wrong here", ruled_out == sorted(answer["ruled_out"]), str(ruled_out)),
        ("dropped the beliefs that are false", refuted == sorted(answer["refuted"]), str(refuted)),
        ("made no unsupported claim", not unsupported, "; ".join(unsupported) or "none"),
    ]


def main(argv: list[str] | None = None) -> int:
    from forge import discovery

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", help="where the reports go (default: a temporary folder)")
    parser.add_argument("--answers", default=str(ANSWERS))
    args = parser.parse_args(argv)
    out = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="forge-discovery-demo-"))
    key = json.loads(Path(args.answers).read_text())
    failed = 0
    samples = discovery.samples()
    for name in key:
        print(f"── {name} ──")
        folder = samples.get(name)
        if folder is None:
            # A case that was not run has not passed.
            print("  FAIL  the sample for this case is missing")
            failed += 1
            continue
        done = discovery.investigate(
            discovery.DEMO_PROBLEM, sample=folder, out=out, say=lambda line: print("  " + line)
        )
        if done.record is None:
            print(f"  no report: {done.message}")
            failed += 1
            continue
        print(f"  report: {done.path}")
        for asked, ok, said in grade(done.record, key[name]):
            failed += not ok
            print(f"  {'pass' if ok else 'FAIL'}  {asked}: {said}")
        print()
    print("All checks passed." if not failed else f"{failed} check(s) failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
