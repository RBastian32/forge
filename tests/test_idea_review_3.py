"""A `LOOK:` criterion written over two lines is cut off for the person.

`speccheck._NUMBERED` takes one line per criterion, so what `forge inbox`
lists under merged work is only the first line of the criterion.
"""

from __future__ import annotations

from forge import inbox, speccheck
from forge.api import Project
from forge.beads import Update

ACCEPTANCE = (
    "1. page() is 1\n"
    "2. LOOK: on the home page nothing overlaps\n"
    "   and the clock is not covered by the strip\n"
    "3. page(2) is 2"
)


def test_the_whole_marked_criterion_is_listed() -> None:
    (item,) = speccheck.look_items(ACCEPTANCE)
    assert "the clock is not covered by the strip" in item, item


def test_forge_inbox_shows_the_whole_criterion_under_merged_work(project: Project) -> None:
    made = project.tracker.create("A page", acceptance=ACCEPTANCE, labels=["loop:accept"])
    project.tracker.update(made.id, Update(status="closed"))
    text = inbox.render(inbox.collect(project))
    assert "the clock is not covered by the strip" in text, text
