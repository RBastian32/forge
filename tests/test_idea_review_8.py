"""forge plan apply accepts a spec file that the agents will never see.

The forge-spec skill writes `docs/spec/<name>.md` into the primary checkout
and never says to commit it; `apply` only checks that the file is on disk and
then writes "The specification this task belongs to: `docs/spec/<name>.md`"
into every bead. Sessions work in worktrees made from the base branch, where
an uncommitted file does not exist.
"""

from __future__ import annotations

import json
from pathlib import Path

from forge import planfile, speccheck
from forge.api import Project

from conftest import git

TASK = {
    "key": "count",
    "title": "Add count",
    "description": "Add the count helper. Supported: ints up to 1000.",
    "acceptance": ["count(2) is 4"],
    "tier": "standard",
}


def test_a_spec_that_is_not_committed_is_refused_or_warned_about(
    project: Project, tmp_path: Path
) -> None:
    primary = project.cfg.primary
    spec = primary / "docs" / "spec" / "count.md"
    spec.parent.mkdir(parents=True)
    spec.write_text("# Counting\n")  # written by the skill, not committed
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"spec": "docs/spec/count.md", "tasks": [TASK]}))
    result = planfile.apply(project, path)
    # what a session's worktree would hold: the base branch, without the file
    tree = tmp_path / "wt"
    git(primary, "worktree", "add", "-q", "--detach", str(tree), "main")
    assert not (tree / "docs" / "spec" / "count.md").exists()
    assert not result.ok or "commit" in result.message.lower(), result.message


def test_the_skill_says_to_commit_the_spec() -> None:
    text = (Path(speccheck.__file__).parent / "skills" / "forge-spec" / "SKILL.md").read_text()
    assert "commit" in text.lower()
