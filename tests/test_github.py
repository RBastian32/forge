"""A GitHub repository per project, and a push after every merge."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from setup_fakes import install_gh
from test_dispatcher import Harness, code, review_with
from test_dispatcher import h as h  # noqa: F401

from forge import github

from conftest import git


@pytest.fixture
def remote(h: Harness, tmp_path: Path) -> Path:
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(h.project.cfg.primary, "remote", "add", "origin", str(bare))
    return bare


def test_a_merge_is_pushed_to_the_projects_repository(h: Harness, remote: Path) -> None:
    bead = h.bead()
    h.engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run(merge=True)
    primary = h.project.cfg.primary
    assert h.show(bead.id).loop == "accept", h.log()
    assert git(remote, "rev-parse", "main") == git(primary, "rev-parse", "main")
    (event,) = h.events("push")
    assert event["ok"] is True and event["base"] == "main"


def test_a_push_that_fails_never_holds_the_merge(h: Harness, tmp_path: Path) -> None:
    git(h.project.cfg.primary, "remote", "add", "origin", str(tmp_path / "nowhere.git"))
    bead = h.bead()
    h.engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run(merge=True)
    assert h.show(bead.id).loop == "accept"  # merged all the same
    (event,) = h.events("push")
    assert event["ok"] is False and event["detail"]


def test_without_a_remote_nothing_is_pushed(h: Harness) -> None:
    bead = h.bead()
    h.engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run(merge=True)
    assert h.show(bead.id).loop == "accept" and h.events("push") == []
    assert github.push_base(h.project.cfg.primary, "main") == (True, "")


def test_forge_github_gives_an_existing_project_its_repository(
    h: Harness, fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_gh(fake_bin, tmp_path / "gh", monkeypatch)
    primary = h.project.cfg.primary
    made = github.create(h.project)
    assert made.ok and "Created a private repository named demo" in made.message
    bare = tmp_path / "gh" / "repos" / "demo.git"
    assert git(bare, "rev-parse", "main") == git(primary, "rev-parse", "main")
    again = github.create(h.project)
    assert again.ok and again.data["status"] == "exists"


def test_no_login_is_said_plainly(
    h: Harness, fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_gh(fake_bin, tmp_path / "gh", monkeypatch, accounts="")
    result = github.create(h.project)
    assert not result.ok and "gh is not logged in" in result.message
    assert (
        subprocess.run(
            ["git", "remote"], cwd=h.project.cfg.primary, capture_output=True, text=True
        ).stdout
        == ""
    )
