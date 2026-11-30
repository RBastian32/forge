"""The role prompts: short, goal-first, and naming the commands that exist."""

from __future__ import annotations

import re

import pytest

from forge import brief, cli, precedents
from forge.api import Project

ROLES = ("coder", "reviewer", "judge", "classifier")


@pytest.mark.parametrize("role", ROLES)
def test_each_role_prompt_is_under_six_kilobytes(role: str) -> None:
    size = len(brief.role_prompt(role).encode())
    assert size < brief.MAX_PROMPT_BYTES, f"{role}.md is {size} bytes"


@pytest.mark.parametrize("role", ROLES)
def test_prompts_only_name_forge_commands_that_exist(role: str) -> None:
    parser = cli.build_parser()
    sub = next(a for a in parser._actions if a.dest == "command")
    known = set(sub.choices)
    used = set(re.findall(r"`forge ([a-z]+)", brief.role_prompt(role)))
    assert used <= known, f"{role}.md names unknown commands: {used - known}"


def test_prompts_have_no_phase_checklists_or_bd_state_commands() -> None:
    for role in ROLES:
        text = brief.role_prompt(role)
        assert not re.search(r"(?i)\bphase \d", text), role
        assert "bd set-state" not in text and "bd update" not in text, role
        assert "/simplify" not in text, role


def test_the_coder_prompt_keeps_the_rules_that_matter() -> None:
    text = brief.role_prompt("coder")
    for needle in (
        "Tests first",
        "Only what the bead asks",
        "Never write in the primary checkout",
        "by the process id you recorded",
        "Never weaken, skip or delete a test",
        "Review your own diff once",
        "Do not start subagents",
        "forge handoff",
        "forge park",
        "forge block",
        "forge dispute",
    ):
        assert needle in text, needle


def test_the_reviewer_prompt_states_the_severity_and_round_rules() -> None:
    text = brief.role_prompt("reviewer")
    for needle in (
        "**P0**",
        "**P1**",
        "**P2**",
        "Only P0 can block",
        "From the second round on",
        "unfixed",
        "regression",
        "never edit code",
        "forge findings submit",
    ):
        assert needle in text, needle


def test_the_judge_prompt_names_the_four_rulings() -> None:
    text = brief.role_prompt("judge")
    for needle in (
        "**blocks**",
        "**not_blocking**",
        "**follow_up**",
        "**spec_question**",
        "precedents",
        "forge rulings submit",
    ):
        assert needle in text, needle


def test_names_are_filled_in(project: Project) -> None:
    bead = project.tracker.create("T", assignee="Ralph")
    text = brief.build(project, bead, brief.Context(role="coder"))
    assert "You are Ralph." in text and "{coder}" not in text and "{human}" not in text
    assert f"`[{bead.id}]`" in text
    judge = brief.build(project, bead, brief.Context(role="judge"))
    assert "reach sam" in judge and "{human}" not in judge


def test_the_reviewer_reads_the_precedents_and_the_confirmed_lessons(project: Project) -> None:
    from forge import lessons

    bead = project.tracker.create("T", assignee="Alice", acceptance="1. a")
    plain = brief.build(project, bead, brief.Context(role="reviewer"))
    assert "has ruled on earlier findings" not in plain  # nothing to show yet
    precedents.ensure(project.cfg, seed=False)
    precedents.append(project.cfg, "Unusual canvas sizes are not blocking.")
    lessons.add(project.cfg, "Check the countdown against the panel width, not 32.")
    text = brief.build(project, bead, brief.Context(role="reviewer"))
    assert "## How sam has ruled on earlier findings" in text
    assert "- Unusual canvas sizes are not blocking." in text
    assert "Still report it." in text  # the rules set severity; they do not silence findings
    assert "- Check the countdown against the panel width, not 32." in text
    assert text.index("has ruled on earlier findings") < text.index("## The bead")


def test_the_whole_coder_prompt_is_a_fraction_of_the_old_one(project: Project) -> None:
    """CODER.md alone was 24.5 KB, plus a 5.3 KB project.md."""
    bead = project.tracker.create(
        "T", assignee="Ralph", description="d " * 200, acceptance="1. a\n2. b"
    )
    text = brief.build(project, bead, brief.Context(role="coder"))
    assert len(text.encode()) < 8 * 1024


def test_precedents_seed_append_and_load(project: Project) -> None:
    cfg = project.cfg
    assert precedents.load(cfg) == ""
    path = precedents.ensure(cfg)
    assert "Rulings by sam" in path.read_text()
    seeded = precedents.rules(cfg)
    assert len(seeded) >= 8 and any("outside the range the spec names" in r for r in seeded)
    line = precedents.append(cfg, "Unusual canvas sizes  are not blocking.", bead="tst-9")
    assert line == "- Unusual canvas sizes are not blocking. (tst-9)"
    assert precedents.append(cfg, "Unusual canvas sizes are not blocking.") == ""  # no duplicates
    assert precedents.rules(cfg)[-1] == "Unusual canvas sizes are not blocking. (tst-9)"
    long = precedents.as_rule("First sentence is the rule. " + "x" * 600)
    assert len(long) <= 401
