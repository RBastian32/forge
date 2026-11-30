from __future__ import annotations

from pathlib import Path

import pytest

from forge.api import Project
from forge.beads import Bead
from forge.config import load
from forge.speccheck import assign, check

GOOD: dict[str, object] = {
    "description": "Add a double() helper. Supported: ints up to 1000.",
    "acceptance": "1. double(2) is 4\n2. double(0) is 0",
    "labels": ["tier:standard"],
}


def bead(**kw: object) -> Bead:
    fields: dict[str, object] = {"id": "tst-1", "title": "t", **GOOD}
    fields.update(kw)
    if "labels" in fields:
        fields["labels"] = tuple(fields["labels"])  # type: ignore[call-overload]
    return Bead(**fields)  # type: ignore[arg-type]


def test_a_complete_bead_is_ok() -> None:
    report = check(bead())
    assert report.ok
    assert report.problems == []


def test_missing_description_alone() -> None:
    report = check(bead(description="", design="only for ints, in scope"))
    assert len(report.problems) == 1
    assert "description" in report.problems[0]


@pytest.mark.parametrize("acceptance", ["", "double works", "- double(2) is 4", "1.double"])
def test_missing_numbered_criteria_alone(acceptance: str) -> None:
    report = check(bead(acceptance=acceptance))
    assert len(report.problems) == 1
    assert "acceptance criteria" in report.problems[0]


@pytest.mark.parametrize("acceptance", ["1. a", "  2) b", "intro\n3. c"])
def test_numbered_criteria_forms(acceptance: str) -> None:
    assert check(bead(acceptance=acceptance)).ok


def test_missing_tier_alone_and_when_not_required() -> None:
    report = check(bead(labels=[]))
    assert len(report.problems) == 1
    assert "tier" in report.problems[0]
    assert check(bead(labels=[]), require_tier=False).ok
    assert not check(bead(labels=["tier:huge"])).ok


@pytest.mark.parametrize("word", ["Supported", "in scope", "Out of scope", "up to 5", "BETWEEN 1"])
def test_scope_words_are_detected_in_any_text(word: str) -> None:
    assert check(bead(description=f"Add helper. {word}.", design="")).ok
    assert check(bead(description="Add helper.", design=word)).ok
    assert check(bead(description="Add helper.", acceptance=f"1. {word}")).ok


def test_missing_scope_alone_explains_and_gives_an_example() -> None:
    report = check(bead(description="Add a helper."))
    assert len(report.problems) == 1
    text = report.problems[0]
    assert "not blocking in review" in text
    assert "For example" in text


def test_a_trivial_bead_needs_no_scope_statement() -> None:
    # "Add a VERSION constant" has no range of inputs to name.
    trivial = bead(description="Add a constant.", design="", labels=["tier:trivial"])
    assert check(trivial).ok
    assert not check(bead(description="Add a constant.", design="", labels=["tier:hard"])).ok
    # the other rules still apply to it
    assert not check(bead(description="Add a constant.", acceptance="", labels=["tier:trivial"])).ok


def test_all_problems_together() -> None:
    report = check(bead(description="", acceptance="", labels=[]))
    assert not report.ok
    assert len(report.problems) == 4


def test_an_epic_is_checked_for_a_description_only() -> None:
    assert check(bead(issue_type="epic", acceptance="", labels=[], description="Big idea")).ok
    assert not check(bead(issue_type="epic", description="")).ok


# ---- assign ----


def project_with(repo: Path, mode: str) -> Project:
    from forge.testing import MemoryTracker

    toml = (
        (repo / "forge.toml")
        .read_text()
        .replace('[spec]\ncheck = "off"', f'[spec]\ncheck = "{mode}"')
    )
    assert f'check = "{mode}"' in toml
    (repo / "forge.toml").write_text(toml)
    return Project.for_config(load(repo / "forge.toml"), tracker=MemoryTracker())


def make(project: Project, **kw: object) -> str:
    args: dict[str, object] = {
        "description": GOOD["description"],
        "acceptance": GOOD["acceptance"],
        "labels": GOOD["labels"],
    }
    args.update(kw)
    return project.tracker.create("Do it", **args).id  # type: ignore[arg-type]


def test_require_assigns_a_good_bead_and_notes_it(repo: Path) -> None:
    project = project_with(repo, "require")
    bead_id = make(project)
    res = assign(project, bead_id)
    assert res.ok
    shown = project.tracker.show(bead_id)
    assert shown.assignee == project.cfg.agent_name("coder")
    assert "spec check passed" in shown.notes
    assert "sam" in shown.notes


def test_require_refuses_a_bad_bead(repo: Path) -> None:
    project = project_with(repo, "require")
    bead_id = make(project, acceptance="", labels=[])
    res = assign(project, bead_id)
    assert not res.ok
    assert res.code == 2
    assert "acceptance criteria" in res.message
    assert "tier" in res.message
    assert project.tracker.show(bead_id).assignee == ""


def test_force_overrides_and_says_so(repo: Path) -> None:
    project = project_with(repo, "require")
    bead_id = make(project, acceptance="")
    res = assign(project, bead_id, force=True)
    assert res.ok
    shown = project.tracker.show(bead_id)
    assert shown.assignee == project.cfg.agent_name("coder")
    assert "overridden" in shown.notes


def test_warn_assigns_and_lists_the_problems(repo: Path) -> None:
    project = project_with(repo, "warn")
    bead_id = make(project, acceptance="")
    res = assign(project, bead_id)
    assert res.ok
    assert "acceptance criteria" in res.message
    assert project.tracker.show(bead_id).assignee == project.cfg.agent_name("coder")


def test_off_just_assigns(repo: Path) -> None:
    project = project_with(repo, "off")
    bead_id = make(project, description="", acceptance="", labels=[])
    res = assign(project, bead_id)
    assert res.ok
    assert "skipped" in project.tracker.show(bead_id).notes


def test_an_epic_is_refused_with_the_plan_hint(repo: Path) -> None:
    project = project_with(repo, "off")
    epic = project.tracker.create("Big", issue_type="epic", description="x").id
    res = assign(project, epic)
    assert not res.ok
    assert f"forge plan {epic}" in res.message


def test_only_the_coder_is_supported(repo: Path) -> None:
    project = project_with(repo, "off")
    res = assign(project, make(project), to="reviewer")
    assert not res.ok
    assert res.code == 2


def test_a_stale_assignee_fails_cleanly(repo: Path) -> None:
    project = project_with(repo, "off")
    bead_id = make(project)
    real_show = project.tracker.show

    def racing(bid: str) -> Bead:
        got = real_show(bid)
        from forge.beads import Update

        project.tracker.update(bid, Update(assignee="someone"))
        return got

    project.tracker.show = racing  # type: ignore[method-assign]
    res = assign(project, bead_id)
    assert not res.ok
    assert "changed" in res.message
    project.tracker.show = real_show  # type: ignore[method-assign]
    assert project.tracker.show(bead_id).assignee == "someone"


# ---- the commands ----


@pytest.fixture
def spec_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    import argparse
    from collections.abc import Callable
    from typing import Any

    from forge import cli_more, speccheck

    original = cli_more.register

    def register(add: Callable[..., Any]) -> None:
        original(add)

        def tolerant(name: str, handler: Any, help: str) -> argparse.ArgumentParser:
            try:
                return add(name, handler, help)  # type: ignore[no-any-return]
            except argparse.ArgumentError:
                return argparse.ArgumentParser()

        speccheck.register(tolerant)

    monkeypatch.setattr(cli_more, "register", register)


def test_cli_spec_and_assign(
    spec_cli: None,
    repo: Path,
    fast_project: Project,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from forge import cli

    good = make(fast_project)
    bad = make(fast_project, acceptance="")
    # the test project turns the check off; this test is about "require"
    toml = (repo / "forge.toml").read_text().replace('check = "off"', 'check = "require"')
    (repo / "forge.toml").write_text(toml)
    base = ["--project", str(repo)]
    assert cli.main(["spec", good, *base]) == 0
    assert cli.main(["spec", bad, *base]) == 1
    assert "acceptance criteria" in capsys.readouterr().err
    assert cli.main(["assign", bad, *base]) == 2
    assert cli.main(["assign", good, *base]) == 0
    assert cli.main(["assign", bad, "--force", *base]) == 0


def test_cli_assign_is_human_only(
    spec_cli: None, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from forge import cli

    monkeypatch.setenv("FORGE_SESSION", "s1")
    monkeypatch.setenv("FORGE_ROLE", "coder")
    assert cli.main(["assign", "tst-1", "--project", str(repo)]) == 2
