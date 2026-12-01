"""forge plan apply --assign: an assignment that fails is swallowed.

`apply` keeps only the ids whose `speccheck.assign(...).ok` is true and drops
the Result of the others, so the person is not told that a task was left
unassigned, which one, or why. When every assignment fails the message reads
as if --assign had never been given.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from forge import planfile
from forge.api import Project
from forge.beads import TrackerError


def task(key: str, **more: Any) -> dict[str, Any]:
    return {
        "key": key,
        "title": f"Add {key}",
        "description": f"Add the {key} helper. Supported: ints up to 1000.",
        "acceptance": [f"{key}(2) is 4", f"{key}(0) is 0"],
        "tier": "standard",
        **more,
    }


def write(tmp_path: Path, *tasks: dict[str, Any]) -> Path:
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"tasks": list(tasks)}))
    return path


def failing_update(project: Project, monkeypatch: pytest.MonkeyPatch, fail_on: int) -> None:
    real = project.tracker.update
    calls = {"n": 0}

    def update(bead_id: str, change: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == fail_on:
            raise TrackerError("bd update refused: database is locked")
        return real(bead_id, change)

    monkeypatch.setattr(project.tracker, "update", update)


def test_a_task_that_could_not_be_assigned_is_named(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(tmp_path, task("count"), task("page", depends_on=["count"]))
    failing_update(project, monkeypatch, fail_on=2)  # the second assignment fails
    result = planfile.apply(project, path, assign=True)
    left = [b for b in project.tracker.list() if not b.assignee]
    assert [b.title for b in left] == ["Add page"]  # the situation: one task is not assigned
    said = result.message.lower()
    assert "could not" in said or "not assigned" in said, result.message


def test_when_no_assignment_works_the_message_does_not_read_as_if_none_was_asked(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(tmp_path, task("count"))
    failing_update(project, monkeypatch, fail_on=1)
    result = planfile.apply(project, path, assign=True)
    assert not project.tracker.list()[0].assignee
    assert "this command again with --assign" not in result.message, result.message
