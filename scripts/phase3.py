"""Replay historical Forge tasks in fresh, isolated snapshots. Offline by default."""

from __future__ import annotations

import argparse
import ast
import json
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

import forge_benchmark as bench

from forge import adaptive, config


@dataclass(frozen=True)
class Case(bench.Task):
    tier: str
    kind: str
    suite: str
    public: str
    private: str

    @property
    def files(self):
        return [f"src/forge/{m}" if "." in m else f"src/forge/{m}.py" for m in self.modules.split()]

    def calibration_exclusions(self):
        # Other changes bundled in these commits intentionally broke these
        # old expectations. Candidates still run the entire original suite.
        if self.reference == A and self.regression == "planfile":
            return [
                "two_files_do_not_share_their_keys",
                "the_spec_file_is_named_in_each_task_and_must_exist",
            ]
        if self.reference == C:
            return [
                "steps_of_the_same_kind_become_one_line",
                "the_board_reads_as_sentences_not_states",
            ]
        return []

    def contracts(self):
        source = bench.git("show", f"{self.reference}:tests/test_{self.suite}.py").decode()
        hidden = subset(source, self.private)
        extra = Path(__file__).with_name("phase3_holdouts.py").read_text()
        key = next(k for k, v in CASES.items() if v == self)
        name = "test_" + key.replace("-", "_")
        if name in names(extra):
            hidden += "\n" + subset(extra, name)
        return subset(source, self.public), hidden


def names(source):
    return [
        n.name
        for n in ast.parse(source).body
        if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")
    ]


def subset(source, patterns):
    tree = ast.parse(source)
    tests = names(source)
    keep = set()
    for part in patterns.split():
        (name,) = [part] if part in tests else [t for t in tests if part in t]
        keep.add(name)
    tree.body = [
        n
        for n in tree.body
        if not isinstance(n, ast.FunctionDef) or n.name not in tests or n.name in keep
    ]
    return ast.unparse(tree) + "\n"


def case(ref, tier, modules, regression, suite, public, private, request, kind="fix"):
    return Case(ref + "^", ref, modules, regression, request, tier, kind, suite, public, private)


A = "413db2a"
B = "7886103"
C = "b233f86"
D = "1f55c88"
E = "502e6f0"
CASES = {
    "citations": case(
        B,
        "trivial",
        "speccheck",
        "speccheck",
        "idea_review2_7",
        "recognised_in",
        "does_not_send",
        "Recognise AC-2, criterion (2), criterion no. 2 and acceptance criteria item 2 as "
        "LOOK citations. Preserve testable review blockers.",
    ),
    "assign": case(
        A,
        "standard",
        "planfile",
        "planfile",
        "idea_review_1",
        "running_it_again",
        "interrupted",
        "Make apply --assign include previously unassigned tasks on rerun and after partial "
        "creation. Preserve idempotence and dry runs.",
    ),
    "mixed": case(
        B,
        "hard",
        "speccheck",
        "speccheck",
        "idea_review2_1",
        "citation_of",
        "still_sends control_the",
        "Keep findings that cite both manual and testable criteria eligible to block review, "
        "including multi-number citations.",
    ),
    "steps": case(
        C,
        "standard",
        "board inbox usage",
        "board",
        "board_review",
        "reading_the_gate",
        "reading_the_prove lint_run test_run_is",
        "Refactor board step recognition to distinguish executing a configured gate or proof "
        "from reading its script. Distinguish uv lint from tests.",
        "refactor",
    ),
    "paragraph": case(
        B,
        "standard",
        "speccheck",
        "speccheck",
        "idea_review2_2",
        "paragraph_after",
        "is_not_the_persons note_after still_sends",
        "Separate continuation lines of acceptance items from paragraphs after a blank line. "
        "Exclude trailing prose from visual checks, citations and warnings.",
    ),
    "look": case(
        D,
        "trivial",
        "speccheck",
        "speccheck",
        "look",
        "marked_criteria_of",
        "",
        "Add look_items to parse numbered LOOK criteria case insensitively. Return normalized "
        "numbered text without the marker.",
        "feature",
    ),
    "report": case(
        A,
        "trivial",
        "planfile",
        "planfile",
        "idea_review_2",
        "could_not_be",
        "no_assignment",
        "Report failed assignments on plan apply, including partial failures and the case "
        "where none succeeds. Do not advise --assign as though it were omitted.",
    ),
    "commands": case(
        C,
        "standard",
        "board inbox usage",
        "board",
        "board_review",
        "asking_for_help",
        "searching_for listing_findings",
        "Refactor command recognition in board step labels. Searches, help and listing "
        "findings are not actions. Preserve real handoffs, parking and submissions.",
        "refactor",
    ),
    "quoted": case(
        B,
        "hard",
        "speccheck",
        "speccheck",
        "idea_review2_3",
        "whose_words",
        "short_marked itself_speaks still_sends",
        "Resolve quoted criteria by the full testable item. A LOOK item repeating words, a "
        "short substring, or a literal mention of LOOK must not suppress a testable finding.",
    ),
    "visual": case(
        D,
        "standard",
        "speccheck",
        "speccheck",
        "look",
        "judgment_by_eye",
        "no_warning only_marked",
        "Add non-blocking spec warnings for unmarked subjective visual criteria. Avoid false "
        "positives and warn if every item is marked LOOK.",
        "feature",
    ),
    "multiline": case(
        A,
        "trivial",
        "speccheck",
        "speccheck",
        "idea_review_3",
        "whole_marked",
        "inbox_shows",
        "Preserve the entire marked LOOK item across continuation lines when extracting "
        "criteria and displaying merged work.",
    ),
    "stale": case(
        E,
        "hard",
        "planfile",
        "planfile",
        "reliability",
        "stale_plan",
        "closed_promoted",
        "Before creating or assigning anything, detect drift of existing active plan tasks "
        "including description, dependencies and acceptance. Include changed fields in dry "
        "run. Ignore closed promoted tasks.",
    ),
    "scope": case(
        B,
        "standard",
        "planfile",
        "planfile",
        "idea_review2_5",
        "taken_out",
        "another_file",
        "Restrict --assign to tasks still present in this plan. Exclude removed tasks and "
        "unrelated tasks under the same plan name.",
    ),
    "warnings": case(
        A,
        "trivial",
        "planfile",
        "planfile",
        "idea_review_9",
        "person_is_not_sent",
        "",
        "Explain invalid criteria before creating tasks. Refer to the plan input, not tracker "
        "repair commands.",
    ),
    "deferred": case(
        B,
        "trivial",
        "planfile",
        "planfile",
        "idea_review2_4",
        "a_task_set_aside",
        "",
        "Make reapplying a plan idempotent for deferred or blocked tasks as well as existing "
        "open and closed tasks.",
    ),
    "merge": case(
        C,
        "hard",
        "board ui inbox usage",
        "board",
        "board_review",
        "board_is_drawn",
        "apps_page",
        "Make merge jobs visible on the board and in the application snapshot under the forge "
        "identity. Preserve other agent identities.",
    ),
    "mixed-list": case(
        A,
        "standard",
        "planfile speccheck",
        "planfile",
        "idea_review_10",
        "unnumbered",
        "",
        "Preserve explicitly numbered criteria and number subsequent unnumbered entries, "
        "including LOOK items, or refuse the mixed list before creation.",
    ),
    "encoding": case(
        A,
        "trivial",
        "planfile",
        "planfile",
        "idea_review_11",
        "another_encoding",
        "",
        "Refuse malformed UTF-8 in plan files with a clean user-facing error naming the path.",
    ),
    "wrapping": case(
        "32caf0f",
        "hard",
        "board style",
        "style",
        "style",
        "nothing_is_cut",
        "seat_wraps last_column",
        "Refactor terminal layouts for narrow panes. Wrap complete messages in board and seat "
        "views, preserve frame widths and reserve the last terminal column.",
        "refactor",
    ),
    "ack": case(
        E,
        "hard",
        "ui data/ui.html",
        "speccheck",
        "reliability",
        "look_stays",
        "",
        "Keep merged LOOK work visible after the seen action. Show manual criteria in the UI "
        "with an explicit I checked acknowledgement and complete only on done.",
        "feature",
    ),
}


def count(base_code, base_tail, good_code, good_tail):
    if (
        base_code != 1
        or "FAILED tests/test_contract.py" not in base_tail
        or not bench.passed(good_code, re.sub(r", \d+ deselected", "", good_tail))
    ):
        raise ValueError(f"Calibration failed\n{base_tail}\n{good_tail}")
    return int(good_tail.strip().splitlines()[-1].split()[0])


def calibrate(key):
    task = CASES[key]
    patch = {n: bench.git("show", f"{task.reference}:{n}") for n in task.files}
    bad = bench.grade(key, {})
    good = bench.grade(key, patch, control=True)
    checks = count(bad.exit_code, bad.tail, good.exit_code, good.tail) + len(
        task.calibration_exclusions()
    )
    bench.EXPECTED[key] = checks
    return dict(
        case=key,
        tier=task.tier,
        kind=task.kind,
        base=bad.tail.strip().splitlines()[-1],
        checks=checks,
    )


bench.TASKS.update(CASES)


def sample(rows):
    valid = [
        r
        for r in rows
        if r["status"] in {"accepted", "returned", "timeout", "turn_limit", "budget"}
    ]
    accepted = len({r["case"] for r in valid if r["status"] == "accepted"})
    costs = [r.get("cost_usd") for r in valid]
    return adaptive.Sample(
        len({r["case"] for r in valid}),
        len(valid),
        accepted,
        sum(r["seconds"] + r["gate_seconds"] for r in valid) / accepted if accepted else None,
        sum(costs) / accepted if accepted and None not in costs else None,
    )


def report(rows, engines=("codex", "freehand"), *, by_type=False):
    """Score only predictions based on earlier cases in the declared order."""
    grouped = {e: [r for r in rows if r["engine"] == e] for e in engines}
    routes = {
        e: config.Route(e, "claude-sonnet-5-5" if e == "claude" else bench.MODEL, "low")
        for e in engines
    }
    predictions = []
    paired = []
    history = {e: [] for e in engines}
    keys = list(dict.fromkeys([*CASES, *(r["case"] for r in rows)]))
    for k in keys:
        current = {e: [r for r in group if r["case"] == k] for e, group in grouped.items()}
        if not all(current.values()) or any(
            any(r["status"] in ("limit", "engine_error") for r in runs) for runs in current.values()
        ):
            continue
        tier = current[engines[0]][0]["tier"]
        stats = {
            routes[e]: sample([r for r in past if r["tier"] == tier]) for e, past in history.items()
        }
        scope = "tier"
        kind = current[engines[0]][0].get("kind")
        if by_type and kind:
            specific = {
                routes[e]: sample([r for r in past if r["tier"] == tier and r.get("kind") == kind])
                for e, past in history.items()
            }
            if min(s.tasks for s in specific.values()) >= 5:
                stats = specific
                scope = kind
        outcome = {e: sample(runs) for e, runs in current.items()}
        if all(s.accepted for s in outcome.values()):
            paired.append(k)
        if min(s.tasks for s in stats.values()) >= 5 and any(s.accepted for s in outcome.values()):
            best, _ = adaptive.recommend(stats, 5, lambda _: "")
            winner = max(
                outcome, key=lambda e: (outcome[e].quality, -(outcome[e].seconds_per_accept or 0))
            )
            predictions.append(
                dict(case=k, tier=tier, scope=scope, predicted=best.engine, winner=winner)
            )
        for e in engines:
            history[e].extend(current[e])
    return dict(
        routes={e: vars(sample(group)) for e, group in grouped.items()},
        common={e: vars(sample(group)) for e, group in history.items()},
        matched={
            e: vars(sample([r for r in group if r["case"] in paired]))
            for e, group in grouped.items()
        },
        paired=paired,
        scored=len(predictions),
        correct=sum(p["predicted"] == p["winner"] for p in predictions),
        predictions=predictions,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument(
        "--by-type", action="store_true", help="Compare within tier and work type when available"
    )
    parser.add_argument("--case", choices=CASES)
    parser.add_argument("--against", choices=["claude", "freehand"], default="claude")
    parser.add_argument("--report", type=Path, help="Read existing attempt records offline")
    args = parser.parse_args()
    engines = ("codex", args.against)
    if args.report:
        rows = [json.loads(line) for line in args.report.read_text().splitlines() if line.strip()]
        print(json.dumps(report(rows, engines, by_type=args.by_type), indent=2))
        return
    keys = [args.case] if args.case else list(CASES)
    for key in keys:
        print(json.dumps(calibrate(key)), flush=True)
    if not args.live:
        return
    out = Path(tempfile.mkdtemp(prefix="forge-phase3-", dir="/private/tmp"))
    print("Private results", out, flush=True)
    stopped = set()
    for i, k in enumerate(keys):
        for e in engines[:: 1 if i % 2 == 0 else -1]:
            if e not in stopped and bench.trial(out, k, e) in {"limit", "engine_error", "timeout"}:
                stopped.add(e)
    rows = [json.loads(line) for line in (out / "results.jsonl").read_text().splitlines()]
    print(json.dumps(report(rows, engines, by_type=args.by_type), indent=2))


if __name__ == "__main__":
    main()
