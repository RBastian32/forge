"""forge plan apply: the same plan, after its file was moved, is created a second time.

What was created is remembered under the file's path, so a plan that is
renamed or moved (`.forge/plan/a.json` to `docs/plan/a.json`) is taken for a
new plan and every task becomes a second bead.
"""

from __future__ import annotations

import json

from forge import planfile
from forge.api import Project

TASK = {
    "key": "count",
    "title": "Add count",
    "description": "Add the count helper. Supported: ints up to 1000.",
    "acceptance": ["count(2) is 4"],
    "tier": "standard",
}


def test_a_moved_plan_file_creates_nothing_twice(project: Project) -> None:
    primary = project.cfg.primary
    old = primary / ".forge" / "plan" / "activity.json"
    old.parent.mkdir(parents=True)
    old.write_text(json.dumps({"tasks": [TASK]}))
    assert planfile.apply(project, old).data["created"]
    new = primary / "docs" / "plan" / "activity.json"
    new.parent.mkdir(parents=True)
    old.rename(new)
    again = planfile.apply(project, new)
    assert [b.title for b in project.tracker.list()] == ["Add count"], again.message
