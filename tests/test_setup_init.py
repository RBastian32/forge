"""forge init: all checks first, then idempotent steps."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from setup_fakes import commits, install, install_gh, log_lines, snapshot

from forge import config as config_mod
from forge.setup import interactive as ix
from forge.setup.cli import register
from forge.setup.init import init

from conftest import git


@pytest.fixture
def tools(fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    install(fake_bin)
    monkeypatch.setenv("FAKE_UV_LOG", str(tmp_path / "uv.log"))
    monkeypatch.setenv("FAKE_BD_LOG", str(tmp_path / "bd.log"))
    return fake_bin


def go(directory: Path, **kw):
    args = {"name": "demo", "prefix": "dm", "human": "sam", "mode": "local", "gate": "true"}
    args.update(kw)
    return init(directory, **args)


def statuses(result) -> dict[str, str]:
    return {s["step"]: s["status"] for s in result.data["steps"]}


def test_a_fresh_directory_ends_fully_set_up(tools: Path, tmp_path: Path) -> None:
    root = tmp_path / "proj"
    result = go(root)
    assert result.ok, result.message
    cfg = config_mod.load(root / "forge.toml")
    assert cfg.project.bead_prefix == "dm" and cfg.ship.mode == "local"
    assert (root / ".git").exists() and (root / ".beads").is_dir()
    assert (root / "tests" / "test_smoke.py").exists()
    assert "[tool.ruff.lint]" in (root / "pyproject.toml").read_text()
    # tests can import a module at the project root (a bare uv project has no package)
    assert 'pythonpath = ["."]' in (root / "pyproject.toml").read_text()
    for name in ("CLAUDE.md", "AGENTS.md"):
        assert ix.is_current(root / name, cfg)
    gitignore = (root / ".gitignore").read_text()
    assert ".forge/state/" in gitignore and ".forge/logs/" in gitignore
    assert cfg.precedents_path.exists()
    for path in [*cfg.coder_worktrees(), cfg.reviewer_worktree(), cfg.merge_worktree()]:
        assert (path / ".git").exists()
        assert git(path, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"  # detached
    stamp = json.loads((root / ".forge" / "version.json").read_text())
    import forge

    assert stamp["forge"] == forge.__version__
    assert stamp["interactive_sha"] == ix.sha(ix.render(cfg))
    assert commits(root) == 1
    assert result.data["gate"]["passed"] is True
    assert ["init", "--bare"] in log_lines(tmp_path / "uv.log")
    assert ["init", "--prefix", "dm"] in log_lines(tmp_path / "bd.log")


def test_running_init_twice_changes_nothing_the_second_time(tools: Path, tmp_path: Path) -> None:
    root = tmp_path / "proj"
    assert go(root).ok
    before = snapshot(root)
    worktrees = snapshot(tmp_path / "proj-forge")
    second = go(root, force=True)
    assert second.ok, second.message
    assert snapshot(root) == before
    assert snapshot(tmp_path / "proj-forge") == worktrees
    assert not [s for s in second.data["steps"] if s["status"] == "done"]
    assert commits(root) == 1


def test_an_existing_forge_toml_is_refused_without_force(tools: Path, tmp_path: Path) -> None:
    root = tmp_path / "proj"
    assert go(root).ok
    before = snapshot(root)
    refused = go(root)
    assert not refused.ok and "already exists" in refused.message
    assert snapshot(root) == before


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"prefix": "Bad Prefix"}, "bead_prefix"),
        ({"prefix": "1abc"}, "bead_prefix"),
        ({"coder": "two words"}, "agents.coder"),
        ({"coder": "sam"}, "different"),
        ({"reviewer": "Ralph"}, "different"),
        ({"mode": "both"}, "mode"),
        ({"mode": "pr"}, "github_account"),
        ({"slots": 0}, "slots.coder"),
    ],
)
def test_each_failed_check_leaves_the_directory_unchanged(
    tools: Path, tmp_path: Path, kwargs: dict, expected: str
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "notes.txt").write_text("keep me\n")
    before = snapshot(root)
    result = go(root, **{"coder": "Ralph", **kwargs} if "coder" not in kwargs else kwargs)
    assert not result.ok and result.code == 2
    assert expected in result.message
    assert snapshot(root) == before
    assert not (tmp_path / "proj-forge").exists()


def test_a_missing_tool_is_reported_and_nothing_is_created(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tools / "bd").unlink()
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")
    root = tmp_path / "proj"
    result = go(root)
    assert not result.ok and "bd is not installed" in result.message
    assert not root.exists()


def test_a_missing_gh_stops_pr_mode_only(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")
    pr = go(tmp_path / "a", mode="pr", github_account="octo")
    assert not pr.ok and "gh is not installed" in pr.message
    assert not (tmp_path / "a").exists()
    assert go(tmp_path / "b").ok


def test_pr_mode_without_an_account_is_refused(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_gh(tools, tmp_path / "gh", monkeypatch)
    result = go(tmp_path / "proj", mode="pr")
    assert not result.ok and "github_account" in result.message
    assert not (tmp_path / "proj").exists()


def test_pr_mode_with_an_origin_pushes_the_first_commit(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_gh(tools, tmp_path / "gh", monkeypatch)
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    root = tmp_path / "proj"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "remote", "add", "origin", str(bare))
    result = go(root, mode="pr", github_account="octo")
    assert result.ok, result.message
    assert statuses(result)["push"] == "done"
    assert git(bare, "rev-parse", "main") == git(root, "rev-parse", "main")


def test_with_github_off_no_repository_is_created(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_gh(tools, tmp_path / "gh", monkeypatch)
    root = tmp_path / "proj"
    result = go(root, mode="pr", github_account="octo", github="off")
    assert result.ok, result.message
    assert statuses(result)["push"] == "skipped" and "github" not in statuses(result)
    assert git(root, "remote") == ""


def test_a_new_project_gets_its_own_private_repository(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_gh(tools, tmp_path / "gh", monkeypatch)
    root = tmp_path / "proj"
    result = go(root)  # local mode: it merges on its own and pushes what it merges
    assert result.ok, result.message
    steps = statuses(result)
    assert steps["github"] == "done" and steps["push"] == "done"
    bare = tmp_path / "gh" / "repos" / "demo.git"
    assert git(root, "remote", "get-url", "origin") == str(bare)
    assert git(bare, "rev-parse", "main") == git(root, "rev-parse", "main")
    calls = (tmp_path / "gh" / "calls.jsonl").read_text()
    assert '"repo", "create", "demo", "--private"' in calls and "--public" not in calls


def test_without_a_gh_login_the_project_is_set_up_and_says_how_to_add_the_repository(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_gh(tools, tmp_path / "gh", monkeypatch, accounts="")
    root = tmp_path / "proj"
    result = go(root)
    assert result.ok, result.message
    detail = next(s for s in result.data["steps"] if s["step"] == "github")
    assert detail["status"] == "skipped" and "forge github" in detail["detail"]
    assert git(root, "remote") == ""


def test_an_existing_remote_is_left_alone(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_gh(tools, tmp_path / "gh", monkeypatch)
    root = tmp_path / "proj"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "remote", "add", "origin", "https://example.invalid/mine.git")
    result = go(root)
    assert result.ok, result.message
    assert "github" not in statuses(result)
    assert (
        "repo" not in (tmp_path / "gh" / "calls.jsonl").read_text()
        if (tmp_path / "gh" / "calls.jsonl").exists()
        else True
    )


def test_an_existing_project_keeps_its_files_and_history(tools: Path, tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "pyproject.toml").write_text('[project]\nname = "p"\ndev = ["ruff", "pytest"]\n')
    (root / "tests").mkdir()
    (root / "tests" / "test_a.py").write_text("def test_a():\n    pass\n")
    (root / "CLAUDE.md").write_text("# Mine\n\nkeep\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "mine")
    (root / "notes.txt").write_text("my own uncommitted work\n")
    result = go(root)
    assert result.ok, result.message
    steps = statuses(result)
    assert steps["uv"] == "skipped" and steps["dev tools"] == "skipped"
    assert steps["smoke test"] == "skipped" and steps["commit"] == "done"
    assert not (root / "tests" / "test_smoke.py").exists()
    assert "pytest config" not in steps  # an existing project keeps its own layout
    assert "pythonpath" not in (root / "pyproject.toml").read_text()
    # one commit with what init wrote; the person's own uncommitted file is not in it
    assert commits(root) == 2
    assert git(root, "log", "-1", "--format=%s") == "Set up forge"
    committed = git(root, "show", "--name-only", "--format=", "HEAD").split()
    assert "forge.toml" in committed and "notes.txt" not in committed
    assert "?? notes.txt" in git(root, "status", "--porcelain")
    assert (root / "CLAUDE.md").read_text().startswith("# Mine")
    assert "keep" in (root / "CLAUDE.md").read_text()
    # the worktrees were made from that commit, so they have the project's files
    cfg_root = root.parent / "proj-forge" / "coder-1"
    assert (cfg_root / "forge.toml").exists() and (cfg_root / "pyproject.toml").exists()


def test_a_failing_bd_setup_is_tolerated(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from setup_fakes import install as install_more

    install_more(tools, "claude")
    monkeypatch.setenv("FAKE_BD_SETUP_FAILS", "1")
    result = go(tmp_path / "proj")
    assert result.ok, result.message
    assert "failed (ignored)" in result.message
    assert ["setup", "claude"] in log_lines(tmp_path / "bd.log")


def test_a_failing_gate_is_reported_not_fatal(tools: Path, tmp_path: Path) -> None:
    result = go(tmp_path / "proj", gate="false")
    assert result.ok and result.data["gate"]["passed"] is False


def test_no_bd_and_no_uv_skip_those_steps_and_tools(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tools / "uv").unlink()
    (tools / "bd").unlink()
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")
    result = go(tmp_path / "proj", use_bd=False, use_uv=False)
    assert result.ok, result.message
    assert statuses(result)["bd"] == "skipped" and statuses(result)["uv"] == "skipped"


def test_the_cli_handler_runs_without_a_forge_toml(tools: Path, tmp_path: Path) -> None:
    import argparse

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers()

    def add(name, handler, help):
        p = sub.add_parser(name)
        p.add_argument("--json", action="store_true")
        p.add_argument("--project")
        p.set_defaults(handler=handler)
        return p

    register(add)
    root = tmp_path / "viacli"
    args = parser.parse_args(
        ["init", str(root), "--prefix", "vc", "--human", "sam", "--mode", "local", "--gate", "true"]
    )
    result = args.handler(args)
    assert result.ok, result.message
    assert (root / "forge.toml").exists()


def test_register_adds_three_commands() -> None:
    names: list[str] = []

    class P:
        def add_argument(self, *a, **k) -> None:
            pass

    def add(name, handler, help):
        names.append(name)
        return P()

    register(add)
    assert names == ["init", "update", "doctor"]


def test_a_project_without_uv_gets_no_uv_set_up_command(tools: Path, tmp_path: Path) -> None:
    # Found on the first C++ project: every work folder's set-up failed with
    # "No pyproject.toml found", because the default set-up command is `uv sync`.
    root = tmp_path / "firmware"
    result = go(root, use_uv=False, github="off")
    assert result.ok, result.message
    cfg = config_mod.load(root / "forge.toml")
    assert cfg.project.setup == ""
    assert statuses(result)["worktrees"] == "done"
