"""forge plan apply: mistakes in the file that are not found, or not explained.

A misspelt field of a task is ignored without a word: with "depends" in place
of "depends_on" the tasks are created with nothing to wait for, so the coder
may start the second before the first exists. And a slip in the JSON itself
(a comma after the last task) is reported as "not a plan: expected a JSON
object with a list "tasks"", for a file that is one, with no place to look.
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


def test_a_misspelt_depends_on_does_not_create_tasks_without_their_blockers(
    project: Project, tmp_path: Path
) -> None:
    path = tmp_path / "activity.json"
    path.write_text(json.dumps({"tasks": [task("count"), task("page", depends=["count"])]}))
    result = planfile.apply(project, path)
    if result.ok:
        made = {b.title: b for b in project.tracker.list()}
        assert made["Add page"].open_blockers, "page was created with nothing to wait for"
    else:
        assert "depends" in result.message and project.tracker.list() == []


def test_a_slip_in_the_json_is_explained_with_its_place(project: Project, tmp_path: Path) -> None:
    path = tmp_path / "activity.json"
    text = json.dumps({"tasks": [task("count"), task("page")]}, indent=2)
    path.write_text(text.replace("\n  ]", ",\n  ]"))  # a comma after the last task
    result = planfile.apply(project, path)
    assert not result.ok
    assert "line" in result.message.lower(), result.message
