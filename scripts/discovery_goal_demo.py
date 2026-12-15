"""Investigate two goals in two subjects from the request alone, and grade the reports.

    .venv/bin/python scripts/discovery_goal_demo.py [--out DIR] [--answers FILE] [--show CASE]

Each case is a request in plain words, a folder of saved documents and a folder
of tables. Forge is given nothing else: no plan, no kit for the subject, no
hint which document matters. It searches the documents, takes a first look at
the tables, drafts its own checks, runs them and reports.

All pages and tables are fictional. No model is used. The last step, a planning
helper that plans from the findings, is shown as the data it is handed
(``handoff``); the helper itself is a model session and is not run here.

The answers are in ``tests/fixtures/discovery/goal-answers.json``, outside the
package, and are read only after each report is written.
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
FIXTURES = ROOT / "tests" / "fixtures" / "discovery"
ANSWERS = FIXTURES / "goal-answers.json"


def grade(
    record: dict[str, Any], answer: dict[str, Any], docs: Path
) -> list[tuple[str, bool, str]]:
    """(what was asked of the report, whether it holds, what the report said)."""
    from forge.discovery import compare, research

    analysis = record["analysis"]
    status = {o["check"]: o["status"] for o in record["observations"]}
    ways = {w["id"]: w["status"] for w in analysis["alternatives"]}
    pick = analysis["recommendation"]["alternative"]
    result = analysis.get("result") or {}
    beliefs = analysis["assumptions"]
    refuted = sorted(b["id"] for b in beliefs if b["status"] == "refuted" and not b["source"])
    by_doc: dict[str, set[str]] = {}
    for belief in beliefs:
        if belief["source"]:
            by_doc.setdefault(belief["status"], set()).add(belief["source"]["doc"])
    unsupported = [a["ask"] for a in record["asks"] if not a["sources"] and not a["fields"]]
    missing = {word for ask in record["asks"] for word in ask["missing"]}
    disagree = any("disagree" in f["text"] for f in analysis["findings"])
    # No claim without support: an observation names checks that observed, a
    # quote is in the document word for word (looked up again here), and the
    # whole analysis is what follows from what was recorded.
    loose = []
    copies = research.read(docs)
    for finding in analysis["findings"]:
        if finding["kind"] == "source":
            source = finding["source"]
            if not research.locate(copies, source["doc"], source["quote"])["checked"]:
                loose.append(f"a quote is not in {source['doc']}")
        elif (
            not finding["checks"]
            or not set(finding["checks"]) <= set(status)
            or (
                finding["kind"] == "observed"
                and any(status[c] != "observed" for c in finding["checks"])
            )
        ):
            loose.append(finding["text"])
    context = {k: record[k] for k in ("research", "asks", "citations")}
    again = compare.analyse(record["plan"], record["checks"], record["observations"], context)
    if again != analysis:
        loose.append("the analysis does not follow from the recorded observations")
    if sorted(d["file"] for d in record["research"]["docs"]) != sorted(copies):
        loose.append("a document in the folder is not accounted for")
    return [
        ("recommended the right approach", pick == answer["recommend"], str(pick)),
        (
            "named the lower option",
            result.get("lowest") == answer["lower"],
            str(result.get("lowest")),
        ),
        (
            "ruled out what is wrong here",
            sorted(k for k, s in ways.items() if s == "ruled_out") == sorted(answer["ruled_out"]),
            str(sorted(k for k, s in ways.items() if s == "ruled_out")),
        ),
        ("dropped the beliefs that are false", refuted == sorted(answer["refuted"]), str(refuted)),
        (
            "held the documents against the sample",
            sorted(by_doc.get("refuted", ())) == sorted(answer["source_refuted"])
            and sorted(by_doc.get("supported", ())) == sorted(answer["source_supported"]),
            f"refuted {sorted(by_doc.get('refuted', ()))}, "
            f"supported {sorted(by_doc.get('supported', ()))}",
        ),
        ("saw where the documents disagree", disagree == answer["disagree"], str(disagree)),
        ("said what nothing speaks to", unsupported == answer["unsupported"], str(unsupported)),
        (
            "named the missing source",
            set(answer.get("missing", [])) <= missing,
            ", ".join(sorted(missing)) or "none",
        ),
        ("made no unsupported claim", not loose, "; ".join(loose) or "none"),
    ]


def main(argv: list[str] | None = None) -> int:
    from forge import discovery

    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", help="where the reports go (default: a temporary folder)")
    parser.add_argument("--answers", default=str(ANSWERS))
    parser.add_argument("--show", metavar="CASE", help="print this case's whole report")
    args = parser.parse_args(argv)
    out = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="forge-goal-demo-"))
    key = json.loads(Path(args.answers).read_text())
    failed = 0
    for name, answer in key["cases"].items():
        goal = key["goals"][answer["goal"]]
        docs, sample = FIXTURES / "goal" / answer["docs"], FIXTURES / "goal" / answer["sample"]
        print(f"── {name} ──")
        print(f"  goal: {goal[:96]}{'…' if len(goal) > 96 else ''}")
        if not docs.is_dir() or not sample.is_dir():
            # A case that was not run has not passed.
            print("  FAIL  the documents or the sample for this case are missing")
            failed += 1
            continue
        done = discovery.investigate(
            goal, sample=sample, docs=docs, out=out, say=lambda line: print("  " + line)
        )
        if done.record is None:
            print(f"  no report: {done.message}")
            failed += 1
            continue
        hand = done.record["handoff"]
        print(f"  report: {done.path}")
        print("  what the planning helper is handed:")
        print(f"    approach     {hand['approach']['name'] if hand['approach'] else 'none'}")
        for way in hand["rejected"]:
            print(f"    rejected     {way['name']}")
        print(f"    unsupported  {len(hand['unsupported'])} of {len(done.record['asks'])} asks")
        print(f"    next check   {hand['next_check'][:110]}")
        for asked, ok, said in grade(done.record, answer, docs):
            failed += not ok
            print(f"  {'pass' if ok else 'FAIL'}  {asked}: {said}")
        if args.show == name:
            print("\n" + done.message)
        print()
    print("All checks passed." if not failed else f"{failed} check(s) failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
