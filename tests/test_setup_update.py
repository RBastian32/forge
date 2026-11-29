"""forge update and drift detection."""

from __future__ import annotations

import argparse
import fcntl
import json
import subprocess
from pathlib import Path

import pytest
from setup_fakes import commits, install, snapshot

import forge
from forge import config as config_mod
from forge.config import Config
from forge.setup import interactive as ix
from forge.setup import update as upd
from forge.setup.cli import register
from forge.setup.init import init


@pytest.fixture
def made(fake_bin: Path, tmp_path: Path) -> Config:
    """A project that forge init just set up."""
    install(fake_bin)
    root = tmp_path / "proj"
    result = init(
        root, name="demo", prefix="dm", human="sam", mode="local", gate="true", force=False
    )
    assert result.ok, result.message
    return config_mod.load(root / "forge.toml")


def test_a_fresh_setup_has_no_drift(made: Config) -> None:
    assert upd.drift(made) == []
    assert upd.drift_line(made) == ""
    result = upd.update(made)
    assert result.ok and result.data["changed"] == []
    assert "up to date" in result.message


def test_a_newer_forge_reports_drift_and_update_restamps(
    made: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(forge, "__version__", "9.9.9")
    found = upd.drift(made)
    assert any("9.9.9" in line for line in found)
    assert upd.drift_line(made) == "forge is newer than this project's setup; run forge update"
    before = commits(made.primary)
    result = upd.update(made)
    assert result.ok and any("version stamp" in c for c in result.data["changed"])
    assert json.loads(upd.stamp_path(made).read_text())["forge"] == "9.9.9"
    assert upd.drift(made) == []
    assert commits(made.primary) == before
    assert (
        subprocess.run(
            ["git", "log", "-1", "--format=%s"], cwd=made.primary, capture_output=True, text=True
        ).stdout.strip()
        == "Set up forge"
    )


def test_a_missing_stamp_is_drift(made: Config) -> None:
    upd.stamp_path(made).unlink()
    assert any("stamp" in line for line in upd.drift(made))
    assert upd.update(made).ok
    assert upd.stamp_path(made).exists()


def test_update_refuses_while_forge_run_holds_the_lock(made: Config) -> None:
    lock = made.state_dir / "run.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    fh = lock.open("a+")
    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        (made.primary / "CLAUDE.md").write_text("# edited, no section\n")
        before = snapshot(made.primary)
        result = upd.update(made)
        assert not result.ok and "forge run is running" in result.message
        assert snapshot(made.primary) == before
    finally:
        fh.close()
    assert upd.update(made).ok


def test_update_refuses_on_broken_markers_and_changes_nothing(made: Config) -> None:
    (made.primary / "AGENTS.md").write_text(f"# A\n\n{ix.BEGIN}\nno end marker\n")
    wt = made.coder_worktrees()[0]
    wt_before = snapshot(wt)
    # something that update would otherwise fix, so that "nothing changed" means something
    (made.primary / ".gitignore").write_text("")
    before = snapshot(made.primary)
    result = upd.update(made)
    assert not result.ok and "AGENTS.md" in result.message and "markers" in result.message
    assert snapshot(made.primary) == before
    assert snapshot(wt) == wt_before


def test_update_refuses_on_an_invalid_forge_toml(made: Config) -> None:
    (made.primary / "forge.toml").write_text("[project]\nbogus = 1\n")
    before = snapshot(made.primary)
    result = upd.update(made.primary)
    assert not result.ok and "forge.toml" in result.message
    assert snapshot(made.primary) == before


def test_a_locally_edited_section_is_kept_unless_forced(made: Config) -> None:
    path = made.primary / "CLAUDE.md"
    path.write_text(path.read_text().replace("Orientation", "My own orientation"))
    result = upd.update(made)
    assert result.ok and result.data["kept"] == ["CLAUDE.md"]
    assert "My own orientation" in path.read_text()
    assert "Run forge update --force" in result.message
    again = upd.update(made)  # still kept the second time
    assert again.data["kept"] == ["CLAUDE.md"]
    forced = upd.update(made, force=True)
    assert forced.ok and forced.data["kept"] == []
    assert "My own orientation" not in path.read_text()
    assert upd.drift(made) == []


def test_an_unedited_old_section_is_replaced_without_force(made: Config) -> None:
    path = made.primary / "AGENTS.md"
    old = f"{ix.BEGIN}\nthe old text\n{ix.END}"
    path.write_text(f"# A\n\n{old}\n\nafter\n")
    stamp = json.loads(upd.stamp_path(made).read_text())
    stamp["interactive_sha"] = ix.sha(old)  # what the old forge installed
    upd.stamp_path(made).write_text(json.dumps(stamp))
    result = upd.update(made)
    assert result.ok and result.data["kept"] == []
    assert ix.is_current(path, made) and path.read_text().rstrip().endswith("after")


def test_update_creates_missing_worktrees_gitignore_and_sections(made: Config) -> None:
    gone = made.coder_worktrees()[1]
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(gone)], cwd=made.primary, check=True
    )
    (made.primary / ".gitignore").write_text("*.pyc\n")
    (made.primary / "CLAUDE.md").unlink()
    made.precedents_path.unlink()
    found = upd.drift(made)
    assert len(found) >= 4
    result = upd.update(made)
    assert result.ok, result.message
    assert gone.exists() and (made.primary / "CLAUDE.md").exists()
    assert ".forge/state/" in (made.primary / ".gitignore").read_text()
    assert "*.pyc" in (made.primary / ".gitignore").read_text()
    assert made.precedents_path.exists()
    assert upd.drift(made) == []


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers()

    def add(name, handler, help):
        p = sub.add_parser(name)
        p.add_argument("--json", action="store_true")
        p.add_argument("--project")
        p.set_defaults(handler=handler)
        return p

    register(add)
    return parser


def test_update_check_exits_nonzero_on_drift(made: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    parser = _parser()
    args = parser.parse_args(["update", "--check", "--project", str(made.primary)])
    assert args.handler(args).ok
    monkeypatch.setattr(forge, "__version__", "9.9.9")
    result = args.handler(args)
    assert not result.ok and result.code == 1 and result.data["drift"]
    assert "9.9.9" in result.message
