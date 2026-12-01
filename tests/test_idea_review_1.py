"""forge plan apply: `--assign` only reaches tasks created in that very run.

The first run's own message tells the person to run "this command again with
--assign"; doing so assigns nothing. And a run with --assign that is
interrupted halfway leaves the tasks made before the interruption unassigned
for good, while the second run reports success.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from forge import planfile
from forge.api import Project
from forge.beads import TrackerBusy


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


def test_running_it_again_with_assign_assigns_as_the_message_says(
    project: Project, tmp_path: Path
) -> None:
    path = write(tmp_path, task("count"), task("page", depends_on=["count"]))
    first = planfile.apply(project, path)
    assert "this command again with --assign" in first.message  # what the person is told
    again = planfile.apply(project, path, assign=True)
    assert again.ok
    coder = project.cfg.agents.coder
    assert [b.assignee for b in project.tracker.list()] == [coder, coder], again.message


def test_an_interrupted_run_with_assign_leaves_no_task_unassigned(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(tmp_path, task("count"), task("page", depends_on=["count"]))
    real_create = project.tracker.create
    calls = {"n": 0}

    def create(*args: Any, **kw: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            raise TrackerBusy("bd create failed after 4 tries: database is locked")
        return real_create(*args, **kw)

    monkeypatch.setattr(project.tracker, "create", create)
    with pytest.raises(TrackerBusy):
        planfile.apply(project, path, assign=True)
    again = planfile.apply(project, path, assign=True)  # the person runs it again
    assert again.ok and list(again.data["created"]) == ["page"]
    coder = project.cfg.agents.coder
    by_title = {b.title: b.assignee for b in project.tracker.list()}
    assert by_title == {"Add count": coder, "Add page": coder}, again.message
