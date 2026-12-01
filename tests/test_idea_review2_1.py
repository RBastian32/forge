"""A finding that cites a testable criterion together with a `LOOK:` one cannot block.

`speccheck._CITED` reads only the number that directly follows the word
("criteria 1 and 2" -> {"1"}), so when the first number is the marked one,
`cites_look` says "every criterion it names is the person's" and the finding
on the testable criterion is taken out of the judge's hands.
"""

from __future__ import annotations

import pytest
from test_dispatcher import HANDOFF, Harness, code, finding, review_with, rule
from test_dispatcher import h as h  # noqa: F401

from forge import speccheck

ACCEPTANCE = "1. LOOK: the greeting reads friendly\n2. prints hello, world"


@pytest.mark.parametrize(
    "spec",
    [
        "Acceptance criteria 1 and 2",
        "Criteria 1, 2: prints hello, world",
        "AC 1 & 2",
        "criteria 1-2",
    ],
)
def test_a_citation_of_a_marked_and_a_testable_criterion_is_not_the_persons(spec: str) -> None:
    assert not speccheck.cites_look(spec, ACCEPTANCE), spec


def test_such_a_finding_still_sends_the_bead_back(h: Harness) -> None:  # noqa: F811
    bead = h.bead(acceptance=ACCEPTANCE)
    wrong = finding(spec="Acceptance criteria 1 and 2: prints hello, world")
    h.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": code()},
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(wrong)},
        {"match": {"role": "judge", "n": 1}, "steps": rule(("r1-1", "blocks"))},
        {"match": {"role": "coder", "n": 2}, "steps": [{"run": HANDOFF}]},
    )
    h.run(max_sessions=3)
    got = h.show(bead.id)
    assert "Returned to" in got.notes, (got.loop, got.notes.splitlines()[-1])


def test_control_the_same_finding_citing_only_the_testable_criterion_is_sent_back(
    h: Harness,  # noqa: F811
) -> None:
    """Passes today: shows that the test above fails for the citation alone."""
    bead = h.bead(acceptance=ACCEPTANCE)
    wrong = finding(spec="Acceptance criterion 2: prints hello, world")
    h.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": code()},
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(wrong)},
        {"match": {"role": "judge", "n": 1}, "steps": rule(("r1-1", "blocks"))},
        {"match": {"role": "coder", "n": 2}, "steps": [{"run": HANDOFF}]},
    )
    h.run(max_sessions=3)
    assert "Returned to" in h.show(bead.id).notes
