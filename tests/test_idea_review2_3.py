"""A finding that quotes a testable criterion is taken for a `LOOK:` one by its words.

Without a criterion number, `cites_look` falls back to comparing text: the
finding is "the person's" when its `spec` is contained in a marked criterion,
when a marked criterion is contained in it, or when it contains "look:" at all.
Each of these also matches findings about criteria a test can decide.
"""

from __future__ import annotations

from test_dispatcher import HANDOFF, Harness, code, finding, review_with, rule
from test_dispatcher import h as h  # noqa: F401

from forge import speccheck


def test_a_testable_criterion_whose_words_a_marked_one_repeats() -> None:
    acceptance = (
        "1. The count is shown on the board\n"
        "2. LOOK: the count is shown on the board in a tidy column"
    )
    assert not speccheck.cites_look("The count is shown on the board", acceptance)


def test_a_short_marked_criterion_inside_a_sentence_of_the_description() -> None:
    acceptance = "1. render() returns the page as HTML\n2. LOOK: the page"
    assert not speccheck.cites_look("render() returns the page as HTML", acceptance)


def test_a_testable_criterion_that_itself_speaks_of_the_mark() -> None:
    acceptance = (
        "1. look_items() returns each criterion that starts with LOOK: and no other\n"
        "2. LOOK: the inbox reads well"
    )
    said = "look_items() returns each criterion that starts with LOOK: and no other"
    assert not speccheck.cites_look(said, acceptance)


def test_the_quoted_testable_criterion_still_sends_the_bead_back(h: Harness) -> None:  # noqa: F811
    bead = h.bead(
        acceptance="1. prints hello, world\n2. LOOK: where it prints hello, world the line is tidy"
    )
    wrong = finding(spec="prints hello, world")
    h.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": code()},
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(wrong)},
        {"match": {"role": "judge", "n": 1}, "steps": rule(("r1-1", "blocks"))},
        {"match": {"role": "coder", "n": 2}, "steps": [{"run": HANDOFF}]},
    )
    h.run(max_sessions=3)
    got = h.show(bead.id)
    assert "Returned to" in got.notes, (got.loop, got.notes.splitlines()[-1])
