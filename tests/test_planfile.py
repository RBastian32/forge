"""``forge plan apply <file>``: the tasks of a spec, created from one file.

The file is checked as a whole before anything is created, so a mistake in the
fifth task does not leave four beads behind, and running it again creates
nothing twice.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from forge import cli, planfile
from forge.api import Project


def task(key: str, **more: Any) -> dict[str, Any]:
    return {
        "key": key,
        "title": f"Add {key}",
        "description": f"Add the {key} helper. Supported: ints up to 1000.",
        "acceptance": [f"{key}(2) is 4", f"{key}(0) is 0"],
        "tier": "standard",
        **more,
    }


def write(tmp_path: Path, *tasks: dict[str, Any], **top: Any) -> Path:
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"tasks": list(tasks), **top}))
    return path


def test_the_tasks_are_created_in_order_with_what_each_waits_for(
    project: Project, tmp_path: Path
) -> None:
    path = write(tmp_path, task("page", depends_on=["count"]), task("count"))
    result = planfile.apply(project, path)
    assert result.ok, result.message
    made = {b.title: b for b in project.tracker.list()}
    count, page = made["Add count"], made["Add page"]
    assert result.data["created"] == {"count": count.id, "page": page.id}
    assert [d.id for d in page.open_blockers] == [count.id] and not count.open_blockers
    assert count.acceptance == "1. count(2) is 4\n2. count(0) is 0"  # a list is numbered
    assert count.tier == "standard" and not count.assignee  # not handed to the team yet
    assert count.id in result.message and "forge lead check" in result.message


def test_criteria_that_are_numbered_already_stay_as_written(
    project: Project, tmp_path: Path
) -> None:
    text = "1. a(2) is 4\n2. LOOK: the page reads well"
    path = write(tmp_path, task("a", acceptance=text), task("b", acceptance=["2) b() is 1"]))
    assert planfile.apply(project, path).ok
    made = {b.title: b for b in project.tracker.list()}
    assert made["Add a"].acceptance == text
    assert made["Add b"].acceptance == "2) b() is 1"


@pytest.mark.parametrize(
    ("tasks", "words"),
    [
        ([task("a"), task("b", acceptance=[])], "b: acceptance"),
        ([task("a"), task("b", acceptance="b works")], "b: acceptance: no numbered criteria"),
        ([task("a"), task("b", depends_on=["zz"])], "'zz'"),
        ([task("a", depends_on=["b"]), task("b", depends_on=["a"])], "circle"),
        ([task("a"), task("a")], "used twice"),
        ([task("a"), task("b", tier="huge")], "b: tier"),
        ([task("a"), task("b", title="")], "b: title"),
        # the spec check every bead gets: this one names no supported range
        ([task("a"), task("b", description="Add b.")], "b: The bead does not say which inputs"),
        ([], "no tasks"),
    ],
)
def test_a_file_with_a_mistake_creates_nothing(
    project: Project, tmp_path: Path, tasks: list[dict[str, Any]], words: str
) -> None:
    result = planfile.apply(project, write(tmp_path, *tasks))
    assert not result.ok and words in result.message, result.message
    assert project.tracker.list() == []


def test_every_mistake_is_listed_at_once(project: Project, tmp_path: Path) -> None:
    path = write(tmp_path, task("a", description="Add a."), task("b", description="Add b."))
    result = planfile.apply(project, path)
    assert "a: The bead does not say" in result.message
    assert "b: The bead does not say" in result.message


@pytest.mark.parametrize("content", ["", "not json", "[1, 2]", '{"tasks": "x"}'])
def test_a_file_that_is_not_a_plan_is_refused_in_plain_words(
    project: Project, tmp_path: Path, content: str
) -> None:
    path = tmp_path / "plan.json"
    path.write_text(content)
    result = planfile.apply(project, path)
    assert not result.ok and "plan.json" in result.message
    assert not planfile.apply(project, tmp_path / "missing.json").ok


def test_a_second_run_creates_nothing_twice_and_adds_only_what_is_new(
    project: Project, tmp_path: Path
) -> None:
    path = write(tmp_path, task("count"))
    first = planfile.apply(project, path)
    again = planfile.apply(project, path)
    assert again.ok and again.data["created"] == {}
    assert again.data["existing"] == first.data["created"]
    assert len(project.tracker.list()) == 1
    assert "nothing new" in again.message
    # a task added to the file later is created, waiting for the one that exists
    path = write(tmp_path, task("count"), task("page", depends_on=["count"]))
    third = planfile.apply(project, path)
    assert list(third.data["created"]) == ["page"]
    page = project.tracker.show(third.data["created"]["page"])
    assert [d.id for d in page.open_blockers] == [first.data["created"]["count"]]


def test_a_plan_is_known_by_its_name_not_by_where_its_file_is(
    project: Project, tmp_path: Path
) -> None:
    """Two plans may use the same key; one plan moved to another folder is
    still the same plan (review: a moved file created every task again)."""
    one = write(tmp_path, task("count"), name="activity")
    (tmp_path / "other").mkdir()
    two = write(tmp_path / "other", task("count"), name="compass")
    assert planfile.apply(project, one).data["created"]
    assert planfile.apply(project, two).data["created"]
    assert len(project.tracker.list()) == 2
    moved = write(tmp_path / "other", task("count"), name="activity")
    assert planfile.apply(project, moved).data["created"] == {}
    assert len(project.tracker.list()) == 2
    made = project.tracker.list()[0]
    assert made.metadata["forge.plan"] == "activity" and made.metadata["forge.plan_key"] == "count"


def test_a_dry_run_says_what_it_would_create_and_creates_nothing(
    project: Project, tmp_path: Path
) -> None:
    path = write(
        tmp_path,
        task("page", depends_on=["count"], acceptance=["page() is 1", "LOOK: it reads well"]),
        task("count", tier="hard"),
    )
    result = planfile.apply(project, path, dry_run=True)
    assert result.ok and project.tracker.list() == []
    lines = result.message.splitlines()
    assert "Would create 2 task(s)" in lines[0]
    count = next(n for n, line in enumerate(lines) if "Add count" in line)
    page = next(n for n, line in enumerate(lines) if "Add page" in line)
    assert count < page  # in the order they can be built
    assert "hard" in lines[count] and "2 criteria" in lines[count]
    assert "after count" in lines[page] and "1 for you to look at" in lines[page]
    # and a later real run still creates both
    assert len(planfile.apply(project, path).data["created"]) == 2


def test_a_judgment_by_eye_is_a_warning_and_does_not_stop_it(
    project: Project, tmp_path: Path
) -> None:
    path = write(tmp_path, task("page", acceptance=["page() is 1", "The page looks neat"]))
    result = planfile.apply(project, path)
    assert result.ok and len(project.tracker.list()) == 1
    assert "page: Criterion 2" in result.message and "LOOK:" in result.message


def test_assign_hands_the_new_tasks_to_the_coder(project: Project, tmp_path: Path) -> None:
    result = planfile.apply(project, write(tmp_path, task("count")), assign=True)
    (made,) = project.tracker.list()
    assert made.assignee == project.cfg.agents.coder
    assert "assigned" in result.message.lower()


def test_the_spec_file_is_named_in_each_task_and_must_exist(
    project: Project, tmp_path: Path
) -> None:
    missing = planfile.apply(project, write(tmp_path, task("count"), spec="docs/spec/nope.md"))
    assert not missing.ok and "docs/spec/nope.md" in missing.message
    assert project.tracker.list() == []
    from conftest import commit_file

    primary = project.cfg.primary
    path = write(tmp_path, task("count"), spec="docs/spec/count.md")
    (primary / "docs" / "spec").mkdir(parents=True)
    (primary / "docs" / "spec" / "count.md").write_text("# Counting\n")
    # written but not committed: the agents' checkouts would not have it
    not_yet = planfile.apply(project, path)
    assert not not_yet.ok and "not committed" in not_yet.message
    commit_file(primary, "docs/spec/count.md", "# Counting\n", "spec")
    (primary / "docs" / "spec" / "count.md").write_text("# Counting, changed\n")
    changed = planfile.apply(project, path)
    assert not changed.ok and "changes that are not committed" in changed.message
    assert project.tracker.list() == []
    commit_file(primary, "docs/spec/count.md", "# Counting, changed\n", "spec again")
    assert planfile.apply(project, path).ok
    (made,) = project.tracker.list()
    assert "docs/spec/count.md" in made.description


def test_a_task_that_was_deleted_is_created_again(project: Project, tmp_path: Path) -> None:
    path = write(tmp_path, task("count"))
    first = planfile.apply(project, path).data["created"]["count"]
    del project.tracker._beads[first]  # type: ignore[attr-defined]
    again = planfile.apply(project, path)
    assert list(again.data["created"]) == ["count"] and again.data["created"]["count"] != first


# ---- the command --------------------------------------------------------------------


def test_forge_plan_apply_is_the_persons_command(
    fake_bd: Path,
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = write(tmp_path, task("count"))
    monkeypatch.chdir(repo)
    assert cli.main(["plan", "apply", str(path), "--dry-run"]) == 0
    assert "Would create 1 task(s)" in capsys.readouterr().out
    assert cli.main(["plan", "apply"]) != 0  # no file named
    monkeypatch.setenv("FORGE_SESSION", "s1")
    monkeypatch.setenv("FORGE_ROLE", "coder")
    assert cli.main(["plan", "apply", str(path)]) != 0
