"""forge plan apply: a mistake in the file was explained with a command for a bead that
does not exist.

Criteria written as one text without numbers are refused (right), but the
person is told to run `bd update <id> --acceptance ...`. Nothing was created,
so there is no bead and no id: the fix belongs in the file.
"""

from __future__ import annotations

import json
from pathlib import Path

from forge import planfile
from forge.api import Project


def test_the_person_is_not_sent_to_bd_for_a_mistake_in_the_file(
    project: Project, tmp_path: Path
) -> None:
    path = tmp_path / "plan.json"
    task = {
        "key": "count",
        "title": "Add count",
        "description": "Add the count helper. Supported: ints up to 1000.",
        "acceptance": "count(2) is 4 and count(0) is 0",
        "tier": "standard",
    }
    path.write_text(json.dumps({"tasks": [task]}))
    result = planfile.apply(project, path)
    assert not result.ok and project.tracker.list() == []
    assert "bd update" not in result.message, result.message
