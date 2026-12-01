"""forge plan apply: a criteria list in which some items carry a number loses the others.

`planfile._text` numbers a list only when no item is numbered. With
["1. ...", "2. ...", "LOOK: ..."] the list is joined as written, the third
item is no numbered criterion any more, and so it is counted nowhere: the dry
run says "2 criteria" with nothing to look at, no warning is given, and after
the merge `forge inbox` does not list it for the person.
"""

from __future__ import annotations

import json
from pathlib import Path

from forge import planfile, speccheck
from forge.api import Project


def test_an_unnumbered_item_beside_numbered_ones_is_still_a_criterion(
    project: Project, tmp_path: Path
) -> None:
    path = tmp_path / "plan.json"
    task = {
        "key": "page",
        "title": "Add page",
        "description": "Add the page. Supported: one page.",
        "acceptance": ["1. page() is 1", "2. page(2) is 2", "LOOK: nothing overlaps on the page"],
        "tier": "standard",
    }
    path.write_text(json.dumps({"tasks": [task]}))
    dry = planfile.apply(project, path, dry_run=True)
    result = planfile.apply(project, path)
    if not result.ok:
        return  # refusing the mixed list would be fine too
    (made,) = project.tracker.list()
    assert speccheck.count_criteria(made.acceptance) == 3, (dry.message, made.acceptance)
    assert speccheck.look_items(made.acceptance) == ["3. nothing overlaps on the page"]
