"""forge plan apply creates a task a second time when the person set its bead aside.

`planfile._existing` lists beads in the statuses open, in_progress and closed.
bd has two more a person can set (`bd defer <id>`, `bd update --status
blocked`); a bead in one of them is not found, so the next run of the same file
creates the task again.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from forge import planfile
from forge.api import Project
from forge.beads import BdTracker, Update

from conftest import REAL_BD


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
    path = tmp_path / "activity.json"
    path.write_text(json.dumps({"tasks": list(tasks)}))
    return path


@pytest.mark.parametrize("status", ["deferred", "blocked"])
def test_a_task_set_aside_is_not_created_again(
    project: Project, tmp_path: Path, status: str
) -> None:
    path = write(tmp_path, task("count"))
    first = planfile.apply(project, path).data["created"]["count"]
    project.tracker.update(first, Update(status=status))
    path = write(tmp_path, task("count"), task("page", depends_on=["count"]))
    again = planfile.apply(project, path)
    assert list(again.data["created"]) == ["page"], again.message


@pytest.mark.realbd
@pytest.mark.skipif(not REAL_BD, reason="bd is not installed")
def test_with_the_real_bd_a_deferred_task_is_not_created_again(
    project: Project, tmp_path: Path
) -> None:
    root = tmp_path / "realbd"
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    subprocess.run([REAL_BD, "init", "--prefix", "tst"], cwd=root, check=True, capture_output=True)
    project.tracker = BdTracker(root, bd=REAL_BD, actor="forge-test")
    path = write(tmp_path, task("count"))
    first = planfile.apply(project, path).data["created"]["count"]
    subprocess.run([REAL_BD, "defer", first], cwd=root, check=True, capture_output=True)
    again = planfile.apply(project, path)
    assert again.data["created"] == {}, again.message
