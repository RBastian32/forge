"""forge plan apply --assign hands over beads that are not tasks of the file.

`waiting` is built from every bead that carries the plan's name, not from the
file's tasks. So a task the person took out of the file is handed to the coder,
and so are the tasks of another file that happens to have the same name
(two `tasks.json` in different folders, with no "name").
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from forge import planfile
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


def write(folder: Path, name: str, *tasks: dict[str, Any]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(json.dumps({"tasks": list(tasks)}))
    return path


def test_a_task_taken_out_of_the_file_is_not_assigned(project: Project, tmp_path: Path) -> None:
    path = write(tmp_path, "activity.json", task("count"), task("page"))
    made = planfile.apply(project, path).data["created"]
    # the person decides against "page" and takes it out of the file
    path = write(tmp_path, "activity.json", task("count"))
    result = planfile.apply(project, path, assign=True)
    assert result.data["assigned"] == [made["count"]], result.message
    assert not project.tracker.show(made["page"]).assignee


def test_the_tasks_of_another_file_with_the_same_name_are_not_assigned(
    project: Project, tmp_path: Path
) -> None:
    compass = write(tmp_path / "compass", "tasks.json", task("needle"))
    needle = planfile.apply(project, compass).data["created"]["needle"]  # not assigned yet
    steps = write(tmp_path / "steps", "tasks.json", task("count"))
    result = planfile.apply(project, steps, assign=True)
    assert not project.tracker.show(needle).assignee, result.message
