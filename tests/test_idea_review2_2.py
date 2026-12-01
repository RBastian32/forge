"""Text after the list of criteria becomes part of the last criterion.

`speccheck.criteria` lets a criterion run until the next numbered line, also
across a blank line. A paragraph after the list (the supported range, a note)
is therefore read as part of the last criterion. When that one is marked
`LOOK:`, the paragraph is listed for the person as something to look at, and a
blocking finding that quotes the paragraph is taken for "the person's to judge".
"""

from __future__ import annotations

from test_dispatcher import HANDOFF, Harness, code, finding, review_with, rule
from test_dispatcher import h as h  # noqa: F401

from forge import speccheck

ACCEPTANCE = (
    "1. prints hello, world\n"
    "2. LOOK: the greeting reads friendly\n"
    "\n"
    "Supported: names up to 40 characters; a longer name raises ValueError."
)


def test_the_paragraph_after_the_list_is_not_part_of_the_marked_criterion() -> None:
    assert speccheck.look_items(ACCEPTANCE) == ["2. the greeting reads friendly"]


def test_a_finding_on_the_supported_range_is_not_the_persons() -> None:
    assert not speccheck.cites_look("a longer name raises ValueError", ACCEPTANCE)


def test_a_note_after_the_list_is_not_judged_as_a_criterion() -> None:
    text = "1. parse('a') is 1\n2. parse('b') is 2\n\nNote: the output looks like the v1 format."
    assert speccheck.by_eye(text) == []


def test_a_finding_on_the_supported_range_still_sends_the_bead_back(h: Harness) -> None:  # noqa: F811
    bead = h.bead(acceptance=ACCEPTANCE)
    wrong = finding(
        title="A name of 41 characters is accepted",
        problem="greet('x' * 41) returns a greeting; the spec says it raises ValueError.",
        spec="Supported: names up to 40 characters; a longer name raises ValueError.",
    )
    h.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": code()},
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(wrong)},
        {"match": {"role": "judge", "n": 1}, "steps": rule(("r1-1", "blocks"))},
        {"match": {"role": "coder", "n": 2}, "steps": [{"run": HANDOFF}]},
    )
    h.run(max_sessions=3)
    got = h.show(bead.id)
    assert "Returned to" in got.notes, (got.loop, got.notes.splitlines()[-1])
