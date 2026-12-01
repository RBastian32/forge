"""The Claude Code skills and `forge skill install`, into a temporary HOME only."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from forge import cli, skillcli

SKILLS = ("forge-init", "forge-layout", "forge-refine", "forge-spec", "forge-status")


def skill_text(name: str) -> str:
    return (skillcli.source_dir() / name / "SKILL.md").read_text()


def test_the_skills_ship_with_forge() -> None:
    assert tuple(skillcli.available()) == SKILLS


@pytest.mark.parametrize("name", SKILLS)
def test_each_skill_is_short_and_has_a_name_and_a_description(name: str) -> None:
    text = skill_text(name)
    assert len(text.encode()) < 4096, f"{name} is {len(text.encode())} bytes"
    head = text.split("---")[1]
    assert f"name: {name}" in head
    description = re.search(r"description: (.+)", head)
    assert description and 80 < len(description.group(1)) < 700
    assert "Use it" in description.group(1)  # says when to reach for it


@pytest.mark.parametrize("name", SKILLS)
def test_skills_only_name_forge_commands_that_exist(name: str) -> None:
    parser = cli.build_parser()
    sub = next(a for a in parser._actions if a.dest == "command")
    used = set(re.findall(r"`forge ([a-z]+)", skill_text(name)))
    assert used, name
    assert used <= set(sub.choices), f"{name} names unknown commands: {used - set(sub.choices)}"


def test_the_refine_skill_asks_for_what_review_needs_and_never_implements() -> None:
    text = skill_text("forge-refine")
    for needle in (
        "numbered",
        "supported ranges",
        "out of scope",
        "tier",
        "dependencies",
        "forge assign",
        "You do not implement",
        "Ask the person every design question",
        "forge plan",
    ):
        assert needle in text, needle


def test_the_spec_skill_goes_from_an_idea_to_checked_tasks_and_never_implements() -> None:
    text = skill_text("forge-spec")
    for needle in (
        "at most 5 questions",  # the limit that keeps the step short
        "one at a time",
        "recommended",
        "docs/spec/",
        "Not included",
        "Supported",
        "Defaults taken",
        "LOOK:",
        "docs/reference/",  # outside facts: forge's agents have no web access
        "one page",
        "forge plan apply",
        "--dry-run",
        "forge lead check",
        "forge assign",
        "forge-refine",  # a single task goes there, with no spec file
        "You do not implement",
        "forge run",
    ):
        assert needle in text, needle
    # the person starts a run; this skill never does
    assert "never start `forge run`" in " ".join(text.split())


def test_the_layout_skill_says_what_it_builds_and_how_to_build_it_again() -> None:
    text = skill_text("forge-layout")
    for needle in (
        "forge layout --dry-run",
        "forge layout --rebuild",
        "forge layout --restart",
        "status",
        "agents",
        "forge run",
        "herdr-app",
        "never close",
    ):
        assert needle in text, needle


def test_install_links_into_the_temporary_home(tmp_path: Path) -> None:
    home = Path(os.environ["HOME"])
    result = skillcli.install()
    assert result.ok, result.message
    for name in SKILLS:
        link = home / ".claude" / "skills" / name
        assert link.is_symlink() and (link / "SKILL.md").is_file()
        assert link.resolve() == (skillcli.source_dir() / name).resolve()
    again = skillcli.install()
    assert again.ok and set(again.data["skills"].values()) == {"already linked"}
    assert skillcli.status().data["skills"]["forge-init"] == "installed"


def test_a_folder_of_the_same_name_is_never_replaced_or_removed(tmp_path: Path) -> None:
    target = tmp_path / "skills"
    mine = target / "forge-init"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("my own skill\n")
    result = skillcli.install(target)
    assert not result.ok and "is not a link made by forge" in result.message
    assert (mine / "SKILL.md").read_text() == "my own skill\n"
    assert (target / "forge-refine").is_symlink()  # the others were still installed
    assert skillcli.status(target).data["skills"]["forge-init"] == "another skill has this name"
    removed = skillcli.uninstall(target)
    assert sorted(removed.data["removed"]) == [
        "forge-layout",
        "forge-refine",
        "forge-spec",
        "forge-status",
    ]
    assert removed.data["kept"] == ["forge-init"] and mine.is_dir()


def test_a_foreign_link_is_replaced_only_with_force(tmp_path: Path) -> None:
    target = tmp_path / "skills"
    target.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (target / "forge-status").symlink_to(elsewhere)
    assert not skillcli.install(target).ok
    assert (target / "forge-status").resolve() == elsewhere.resolve()
    assert skillcli.install(target, force=True).ok
    assert (target / "forge-status").resolve() == (skillcli.source_dir() / "forge-status").resolve()


def test_the_command_line(tmp_path: Path, repo: Path) -> None:
    target = str(tmp_path / "skills")
    assert cli.main(["skill", "install", "--dir", target]) == 0
    assert cli.main(["skill", "status", "--dir", target, "--json"]) == 0
    assert cli.main(["skill", "uninstall", "--dir", target]) == 0
    assert not (tmp_path / "skills" / "forge-init").exists()
