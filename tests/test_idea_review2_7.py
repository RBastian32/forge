"""A `LOOK:` criterion can still block when it is cited in another common form.

`speccheck._CITED` knows "Acceptance 2", "criterion 2", "AC2", "AC #2". A
reviewer who writes "AC-2", "criterion (2)" or "criterion no. 2" and describes
the criterion in his own words is not recognised, so with a judge that rules
`blocks` the bead goes back to the coder for something only the person can judge.
"""

from __future__ import annotations

import pytest
from test_dispatcher import HANDOFF, Harness, code, finding, review_with, rule
from test_dispatcher import h as h  # noqa: F401

from forge import speccheck

ACCEPTANCE = "1. prints hello\n2. LOOK: the greeting reads friendly"


@pytest.mark.parametrize(
    "spec",
    [
        "AC-2: the greeting must read friendly",
        "Acceptance criterion (2)",
        "Criterion no. 2: friendly greeting",
        "Acceptance criteria, item 2",
    ],
)
def test_the_marked_criterion_is_recognised_in_these_forms(spec: str) -> None:
    assert speccheck.cites_look(spec, ACCEPTANCE), spec


def test_such_a_finding_does_not_send_the_bead_back(h: Harness) -> None:  # noqa: F811
    bead = h.bead(acceptance=ACCEPTANCE)
    by_eye = finding(
        title="The greeting does not read friendly",
        problem="'hello' is curt.",
        evidence="UNTESTABLE: a judgment by eye",
        spec="AC-2: the greeting must read friendly",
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
