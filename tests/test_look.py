"""Criteria and decisions that only a person can check.

On the first lead-steered run a criterion that said "no text overlaps" was
checked by nobody, and a layout decision of the lead put two things on top of
each other on a screen. A criterion can now be marked ``LOOK:`` (no test, no
review block, listed for the person after the merge), and the lead marks a
decision the person should look at.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_dispatcher import Harness, code, harness_with, review_with
from test_lead import ASK, ON, decide
from test_speccheck import bead

from forge import actions, board, inbox, lead, speccheck, style
from forge.api import Project
from forge.beads import Update
from forge.speccheck import assign, check

from conftest import FakeEngines

PROMPTS = Path(speccheck.__file__).parent / "prompts"


# ---- the mark on a criterion ----------------------------------------------------------


def test_the_marked_criteria_of_a_bead_are_found() -> None:
    text = "1. double(2) is 4\n2. LOOK: the page reads well at arm's length\n3) look:  no flicker"
    assert speccheck.look_items(text) == [
        "2. the page reads well at arm's length",
        "3. no flicker",
    ]
    assert speccheck.look_items("1. double(2) is 4") == []
    assert speccheck.look_items("") == []


def test_a_criterion_that_reads_like_a_judgment_by_eye_is_a_warning_not_a_problem() -> None:
    report = check(bead(acceptance="1. double(2) is 4\n2. The page looks neat and is readable"))
    assert report.ok and report.problems == []
    (warning,) = report.warnings
    assert "Criterion 2" in warning and "LOOK:" in warning and "measurable" in warning


@pytest.mark.parametrize(
    "acceptance",
    [
        "1. double(2) is 4\n2. LOOK: the page looks neat",  # marked: it is the person's
        "1. double(2) is 4\n2. lookup('a') is 1",  # a word that only starts the same
        "1. The overlook() helper returns 3\n2. clean(' a ') is 'a'",
    ],
)
def test_no_warning_for_a_marked_criterion_or_for_ordinary_words(acceptance: str) -> None:
    assert check(bead(acceptance=acceptance)).warnings == []


def test_a_bead_with_only_marked_criteria_is_warned_about() -> None:
    report = check(bead(acceptance="1. LOOK: the page reads well\n2. LOOK: the colours fit"))
    assert report.ok
    assert any("no test" in w for w in report.warnings)


def test_a_warning_never_stops_an_assignment_and_is_shown(repo: Path) -> None:
    from test_speccheck import project_with

    project = project_with(repo, "require")  # the strictest setting still assigns
    made = project.tracker.create(
        "Add a page",
        description="Add a page. Supported: one page.",
        acceptance="1. page() is 1\n2. The page looks tidy",
        labels=["tier:standard"],
    )
    result = assign(project, made.id)
    assert result.ok
    assert project.tracker.show(made.id).assignee
    assert "Criterion 2" in result.message and "LOOK:" in result.message


# ---- the agents are told ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "words"),
    [
        ("tester", "write no test"),
        ("reviewer", "cannot block"),
        ("coder", "still yours to build"),
    ],
)
def test_each_role_is_told_what_a_marked_criterion_means(role: str, words: str) -> None:
    text = " ".join((PROMPTS / f"{role}.md").read_text().split())
    assert "`LOOK:`" in text and words in text, role


# ---- after the merge: what to look at ---------------------------------------------------


def _merged(project: Project, acceptance: str) -> str:
    made = project.tracker.create("A page", acceptance=acceptance, labels=["loop:accept"])
    project.tracker.update(made.id, Update(status="closed"))
    return made.id


def test_merged_work_lists_what_only_the_person_can_check(project: Project) -> None:
    with_look = _merged(project, "1. page() is 1\n2. LOOK: nothing overlaps on the home page")
    without = _merged(project, "1. page() is 1")
    items = {i.bead: i for i in inbox.collect(project)}
    assert "Look at: 2. nothing overlaps on the home page" in items[with_look].why
    assert items[with_look].extra["look"] == ["2. nothing overlaps on the home page"]
    assert "Look at" not in items[without].why and items[without].extra["look"] == []
    assert "Look at: 2. nothing overlaps" in inbox.render(list(items.values()))


# ---- the lead marks a decision to look at -------------------------------------------------


@pytest.fixture
def hl(repo: Path, engines: FakeEngines) -> Harness:
    return harness_with(repo, engines, "", replace=ON)


def _decided(hl: Harness, **data: object) -> dict:
    made = hl.bead()
    actions.transition(hl.project, made.id, "claim", "forge")
    actions.park(hl.project, made.id, "Where does it go?", role="coder", options=["Top", "Strip"])
    stop = lead.stop_of(hl.project, hl.show(made.id))
    assert stop is not None
    lead.apply(hl.project, hl.show(made.id), stop, {"decision": "pick", "choice": 2, **data})
    return lead.decisions(hl.project)[-1]


def test_the_lead_can_say_what_the_person_should_look_at(hl: Harness) -> None:
    assert "look" in lead.LEAD_SCHEMA["properties"]
    assert "look" not in lead.LEAD_SCHEMA["required"]
    row = _decided(hl, reason="it fits", look="  The home page: the strip\nmay cover the clock. ")
    assert row["look"] == "The home page: the strip may cover the clock."
    text = lead.render(lead.decisions(hl.project), "sam")
    assert "look at: The home page: the strip may cover the clock." in text
    assert hl.events("lead")[-1]["look"] == row["look"]


def test_a_decision_without_it_is_recorded_as_before(hl: Harness) -> None:
    row = _decided(hl, reason="it fits")
    assert not row.get("look")
    assert "look at:" not in lead.render(lead.decisions(hl.project), "sam")
    row = _decided(hl, reason="it fits", look=True)  # not a sentence: ignored, never a crash
    assert not row.get("look")


ROWS = [
    {
        "ts": "2026-11-30T22:57:00-0500",
        "bead": "bp-358",
        "title": "screen: the phone on the screen",
        "kind": "question",
        "asked": "Parked by Tess: where does the security panel go?",
        "decision": "pick",
        "text": "A full-width strip",
        "reason": "It keeps the grid.",
        "look": "The home page: the strip may cover the clock.",
    },
    {
        "ts": "2026-11-30T23:13:00-0500",
        "bead": "bp-9x0",
        "title": "The Bluetooth link",
        "kind": "stopped",
        "asked": "Parked by forge: budget: bp-9x0 has used $4.17",
        "decision": "pick",
        "text": "Allow $4 more for this bead",
        "reason": "It is nearly done.",
    },
]


def test_the_decisions_view_shows_it_and_counts_it() -> None:
    lines = lead.render_decisions(ROWS, "Lead", "sam", True, width=68, height=40)
    flat = " ".join("\n".join(lines).split())
    assert "2 decided · 0 passed to you · 1 to look at" in flat
    assert "Look at this: The home page: the strip may cover the clock." in flat
    assert flat.count("Look at this:") == 1
    painted = style.paint_decisions(lines, 70)
    marked = [row for row in painted if "Look at this" in row]
    assert marked and all(style.YELLOW in row for row in marked)
    # without any, the count line is as it was
    plain = " ".join(
        "\n".join(lead.render_decisions(ROWS[1:], "Lead", "sam", True, 68, 40)).split()
    )
    assert "1 decided · 0 passed to you" in plain and "to look at" not in plain


def test_the_board_marks_such_a_decision() -> None:
    from test_board import NOW, sample

    data = sample()
    data["decided"] = ROWS
    text = " ".join("\n".join(board.render_board(data, 110, now=NOW)).split())
    assert "Look at this: The home page: the strip may cover the clock." in text


def test_the_lead_is_asked_for_it_and_the_spec_check_looks_for_such_criteria() -> None:
    told = " ".join((PROMPTS / "lead.md").read_text().split())
    assert "`look`" in told and "no test" in told
    check_prompt = " ".join(lead.CHECK_PROMPT.split())
    assert "no automated test can decide" in check_prompt and "LOOK:" in check_prompt


# ---- the closing notice ---------------------------------------------------------------


def test_the_closing_notice_says_what_there_is_to_look_at(hl: Harness) -> None:
    made = hl.bead()
    hl.project.tracker.update(
        made.id, Update(acceptance="1. greet() is 'hi'\n2. LOOK: the greeting reads friendly")
    )
    hl.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": [{"run": [*ASK, "--pick", "2"]}]},
        {
            "match": {"role": "lead"},
            "steps": decide(decision="pick", choice=1, look="Mars is greeted, not the world."),
        },
        {"match": {"role": "coder", "n": 2}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    d = hl.run(merge=True)
    d.tick()
    (text,) = [t for t, _ in hl.notes if t.startswith("forge has finished")]
    assert text == (
        "forge has finished in demo: everything that was assigned is merged. "
        "To look at: 1 merged task(s) with something only you can check (forge inbox), "
        "1 decision(s) of the lead (forge decisions)."
    )


def test_the_closing_notice_is_unchanged_when_there_is_nothing_to_look_at(hl: Harness) -> None:
    hl.bead()
    hl.engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    d = hl.run(merge=True)
    d.tick()
    assert ("forge has finished in demo: everything that was assigned is merged.", True) in hl.notes


def test_closing_notice_counts_only_decisions_after_start_in_same_second(hl, monkeypatch):
    import time

    made = hl.bead()
    start = int(time.time()) + 0.5
    stop = lead.Stop("question", "greeting", [])
    monkeypatch.setattr(time, "time", lambda: start - 0.25)
    lead._log(hl.project, made, stop, "pick", "before", "", look="earlier check")
    d = hl.dispatcher(clock=lambda: start)
    monkeypatch.setattr(time, "time", lambda: start + 0.25)
    lead._log(hl.project, made, stop, "pick", "after", "", look="current check")
    assert "1 decision(s)" in d._to_look_at([])
