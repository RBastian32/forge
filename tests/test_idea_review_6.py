"""A `LOOK:` criterion can still block a review.

"Cannot block a review" rests on one sentence in the reviewer's instructions.
forge's own code does not look at which criterion a blocking finding cites,
and the judge, who makes the ruling, is not told about `LOOK:` at all: its
instructions still say "When a finding shows the change does not do what an
acceptance criterion says, rule blocks."
"""

from __future__ import annotations

from pathlib import Path

from test_dispatcher import HANDOFF, Harness, code, finding, review_with, rule
from test_dispatcher import h as h  # noqa: F401

from forge import speccheck

PROMPTS = Path(speccheck.__file__).parent / "prompts"


def test_the_judge_is_told_what_a_marked_criterion_means() -> None:
    text = (PROMPTS / "judge.md").read_text()
    assert "LOOK:" in text


def test_a_finding_on_a_marked_criterion_does_not_send_the_bead_back(h: Harness) -> None:  # noqa: F811
    bead = h.bead(acceptance="1. prints hello\n2. LOOK: the greeting reads friendly")
    by_eye = finding(
        title="The greeting does not read friendly",
        problem="'hello' is curt.",
        evidence="UNTESTABLE: a judgment by eye",
        spec="Acceptance 2: LOOK: the greeting reads friendly",
        repro_file="",
    )
    h.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": code()},
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(by_eye)},
        {"match": {"role": "judge", "n": 1}, "steps": rule(("r1-1", "blocks"))},
        {"match": {"role": "coder", "n": 2}, "steps": [{"run": HANDOFF}]},
    )
    h.run(max_sessions=3)
    got = h.show(bead.id)
    assert "Returned to" not in got.notes, got.notes.splitlines()[-1]
    assert got.loop == "merge-wait"
