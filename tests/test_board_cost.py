"""What one refresh of a terminal view costs the task tracker.

Found by an independent review (2026-11-30).
"""

from __future__ import annotations

import collections
from pathlib import Path

from test_dispatcher import code, harness_with, review_with

from forge import board


def counted(tracker) -> collections.Counter:
    seen: collections.Counter = collections.Counter()
    for name in ("list", "show", "ready_ids"):
        real = getattr(tracker, name)

        def wrapped(*a, _real=real, _name=name, **kw):
            seen[_name] += 1
            return _real(*a, **kw)

        setattr(tracker, name, wrapped)
    return seen


def test_one_refresh_of_the_board_lists_the_beads_once(repo: Path, engines) -> None:
    h = harness_with(repo, engines, "")
    for i in range(3):
        h.bead(f"Task {i}")
    seen = counted(h.project.tracker)
    board.gather(h.project)
    assert seen["list"] <= 2, dict(seen)  # open beads, closed beads


def test_an_idle_seat_does_not_ask_bd_on_every_refresh(repo: Path, engines) -> None:
    h = harness_with(repo, engines, "")
    h.bead()
    h.engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run()
    seen = counted(h.project.tracker)
    for _ in range(5):  # five refreshes of `forge agent coder-1 --watch`, 2 s apart
        assert board.gather_seat(h.project, "coder-1")["title"] == "Add a greeting"
    assert seen["show"] <= 1, dict(seen)
