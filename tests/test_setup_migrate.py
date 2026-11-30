from __future__ import annotations

import os
import pwd
import types
from pathlib import Path

import pytest

from forge import config as config_mod
from forge.setup import migrate
from forge.testing import MemoryTracker

from conftest import git

PROJECT_MD = """# Project

## What the project is

Demo is a small tool for one developer.

Do not change `.loop/`.

## Roles

```bash
CODER=Ralph
REVIEWER=Alice
HUMAN=sam
CODER_ENGINE={coder_engine}
CODER_MODEL={coder_model}
REVIEWER_ENGINE=codex
REVIEWER_MODEL=
BEAD_PREFIX=old
```

## Ship mode

```bash
SHIP_MODE=local
GITHUB_ACCOUNT=
```

## Paths

```bash
PRIMARY={primary}
CODER_WORKTREE={coder_tree}
REVIEWER_WORKTREE={reviewer_tree}
```

## Tech stack

- Python 3.13, run through `uv`.

## Format commands and gate

The gate:

```bash
uv run ruff check . && uv run pytest -q
```

## External services

None.

## Review method (for the reviewer)

The reviewer always runs the default method for its engine. List here only extras.

Check the CLI help text when `cli.py` changes.
"""

OLD_BLOCK = (
    "# Claude\n\nIntro.\n\n<!-- BEGIN LOOP INTERACTIVE -->\nold text\n"
    "<!-- END LOOP INTERACTIVE -->\n"
)

LOOP_TOML = """[project]
primary = "{primary}"
bead_prefix = "old"
human = "sam"

[ship]
mode = "local"

[coder]
name = "Ralph"
engine = "claude"
model = ""
effort = "high"
worktree = "{coder_tree}"

[reviewer]
name = "Alice"
engine = "agy"
model = "gemini-x"
worktree = "{reviewer_tree}"
"""


def make_old(
    root: Path, *, coder_engine: str = "claude", coder_model: str = "", toml: bool = False
) -> Path:
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    coder_tree = root.parent / f"{root.name}-ralph"
    reviewer_tree = root.parent / f"{root.name}-alice"
    (root / "README.md").write_text("demo\n")
    (root / "CLAUDE.md").write_text(OLD_BLOCK)
    (root / ".gitignore").write_text(".beads/\n")
    (root / ".loop").mkdir()
    fields = {
        "primary": str(root),
        "coder_tree": str(coder_tree),
        "reviewer_tree": str(reviewer_tree),
        "coder_engine": coder_engine,
        "coder_model": coder_model,
    }
    if toml:
        (root / ".loop" / "loop.toml").write_text(LOOP_TOML.format(**fields))
    else:
        (root / ".loop" / "project.md").write_text(PROJECT_MD.format(**fields))
    (root / ".loop" / "run.sh").write_text("#!/bin/bash\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    git(root, "worktree", "add", "-q", "--detach", str(coder_tree), "main")
    git(root, "worktree", "add", "-q", "--detach", str(reviewer_tree), "main")
    return root


def listing(root: Path) -> dict[str, tuple[int, int]]:
    out = {}
    for base, dirs, files in os.walk(root):
        for name in [*dirs, *files]:
            p = Path(base) / name
            st = p.lstat()
            if ".beads" in p.relative_to(root).parts:  # bd notes even a read in its own folder
                continue
            out[str(p.relative_to(root))] = (st.st_size if p.is_file() else 0, st.st_mtime_ns)
    return out


def no_processes() -> list[str]:
    return []


@pytest.fixture
def old(tmp_path: Path) -> Path:
    return make_old(tmp_path / "olddemo")


def add_beads(root: Path) -> None:
    (root / ".beads").mkdir(exist_ok=True)
    t = MemoryTracker(prefix="old", path=root / ".beads" / "fake.json")
    t.create("one", labels=["loop:coding", "round:1", "tier:standard"], assignee="Ralph")
    t.create("two", labels=["loop:merge-wait", "tier:hard"], assignee="Alice")
    t.create("three", labels=["loop:rebased"], assignee="Ralph")
    t.create("four", labels=["loop:review", "tier:trivial"], assignee="Bob")
    t.create("five", labels=[], assignee="")


def test_dry_run_changes_nothing(old: Path, fake_bd: Path) -> None:
    add_beads(old)
    before = listing(old)
    result = migrate.migrate(old, processes=no_processes)
    assert result.ok, result.message
    assert result.data["dry_run"] is True
    assert listing(old) == before
    assert "Dry run" in result.message and "forge doctor" in result.message


def test_apply_writes_a_forge_toml_that_reuses_both_worktrees(old: Path, fake_bd: Path) -> None:
    result = migrate.migrate(old, dry_run=False, processes=no_processes)
    assert result.ok, result.message
    cfg = config_mod.load(old / "forge.toml")
    assert cfg.project.bead_prefix == "old" and cfg.project.human == "sam"
    assert cfg.ship.mode == "local" and cfg.slots.coder == 1
    assert cfg.coder_worktrees() == [old.parent / "olddemo-ralph"]
    assert cfg.reviewer_worktree() == old.parent / "olddemo-alice"
    assert cfg.routing.standard.coder.engine == "claude"
    assert cfg.routing.standard.coder.model == "claude-opus-5-5"
    assert cfg.routing.standard.reviewer.engine == "codex"
    assert cfg.project.gate == "uv run ruff check . && uv run pytest -q"
    assert "Python 3.13" in cfg.project.facts and "Check the CLI help text" in cfg.project.facts
    assert "None" not in cfg.project.facts and "always runs the default" not in cfg.project.facts
    assert "trivial beads on the local model, hard beads on Opus" in result.message


def test_apply_ignores_state_installs_precedents_and_keeps_loop(old: Path, fake_bd: Path) -> None:
    loop_before = listing(old / ".loop")
    result = migrate.migrate(old, dry_run=False, processes=no_processes)
    assert result.ok
    lines = (old / ".gitignore").read_text().splitlines()
    assert ".forge/state/" in lines and ".forge/logs/" in lines and ".beads/" in lines
    assert (old / ".forge" / "precedents.md").is_file()
    assert listing(old / ".loop") == loop_before
    assert ".loop/ was left in place" in result.message
    # run again with --force: the gitignore lines are not duplicated
    migrate.migrate(old, dry_run=False, force=True, processes=no_processes)
    assert (old / ".gitignore").read_text().count(".forge/state/") == 1


def test_a_loop_toml_install_is_read_too(tmp_path: Path, fake_bd: Path) -> None:
    root = make_old(tmp_path / "tomldemo", toml=True)
    result = migrate.migrate(root, dry_run=False, processes=no_processes)
    assert result.ok, result.message
    cfg = config_mod.load(root / "forge.toml")
    assert cfg.routing.standard.coder.effort == "high"
    assert cfg.routing.standard.reviewer.engine == "agy"
    assert cfg.routing.standard.reviewer.model == "gemini-x"
    assert cfg.reviewer_worktree() == tmp_path / "tomldemo-alice"


def test_missing_keys_are_named(old: Path) -> None:
    md = old / ".loop" / "project.md"
    text = (
        md.read_text()
        .replace("HUMAN=sam\n", "")
        .replace("BEAD_PREFIX=old\n", "BEAD_PREFIX={{X}}\n")
    )
    md.write_text(text)
    result = migrate.migrate(old, processes=no_processes)
    assert not result.ok
    assert "HUMAN" in result.message and "BEAD_PREFIX" in result.message


def test_missing_loop_toml_keys_are_named(tmp_path: Path) -> None:
    root = make_old(tmp_path / "t2", toml=True)
    path = root / ".loop" / "loop.toml"
    path.write_text(path.read_text().replace('human = "sam"\n', ""))
    result = migrate.migrate(root, processes=no_processes)
    assert not result.ok and "project.human" in result.message


def test_fw_without_a_model_is_refused(tmp_path: Path) -> None:
    root = make_old(tmp_path / "fwdemo", coder_engine="fw", coder_model="")
    result = migrate.migrate(root, dry_run=False, processes=no_processes)
    assert not result.ok and "fw" in result.message and "model" in result.message
    assert not (root / "forge.toml").exists()


def test_fw_with_a_model_is_accepted(tmp_path: Path) -> None:
    root = make_old(tmp_path / "fwok", coder_engine="fw", coder_model="deepseek-flash-latest[1m]")
    assert migrate.migrate(root, dry_run=False, processes=no_processes).ok
    cfg = config_mod.load(root / "forge.toml")
    assert cfg.routing.standard.coder.model == "deepseek-flash-latest[1m]"


def test_a_running_loop_refuses(old: Path) -> None:
    line = f"/bin/bash {old}/.loop/run.sh coder"
    result = migrate.migrate(old, dry_run=False, processes=lambda: ["other", line])
    assert not result.ok and "run.sh" in result.message
    assert not (old / "forge.toml").exists()


def test_another_projects_loop_does_not_refuse(old: Path) -> None:
    other = "/bin/bash /elsewhere/.loop/run.sh coder"
    assert migrate.migrate(old, processes=lambda: [other]).ok


def test_an_existing_forge_toml_refuses_without_force(old: Path) -> None:
    (old / "forge.toml").write_text("# mine\n")
    result = migrate.migrate(old, dry_run=False, processes=no_processes)
    assert not result.ok and "--force" in result.message
    assert (old / "forge.toml").read_text() == "# mine\n"
    assert migrate.migrate(old, dry_run=False, force=True, processes=no_processes).ok


def test_a_directory_that_is_not_a_git_checkout_refuses(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    (plain / ".loop").mkdir(parents=True)
    result = migrate.migrate(plain, processes=no_processes)
    assert not result.ok and "git checkout" in result.message


def test_the_bead_report_counts_states_and_flags_attention(old: Path, fake_bd: Path) -> None:
    add_beads(old)
    result = migrate.migrate(old, processes=no_processes)
    beads = result.data["beads"]
    assert beads["open"] == 5
    assert beads["by_state"] == {"coding": 1, "merge-wait": 1, "new": 1, "rebased": 1, "review": 1}
    assert len(beads["without_tier"]) == 2
    assert (
        len(beads["merge_queue"]["merge-wait"]) == 1 and len(beads["merge_queue"]["rebased"]) == 1
    )
    assert list(beads["unknown_assignee"].values()) == ["Bob"]
    assert "without a tier label" in result.message and "Bob" in result.message


def test_without_bd_the_dry_run_warns_and_goes_on(
    old: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = migrate.migrate(old, processes=no_processes, bd=str(tmp_path / "no-such-bd"))
    assert result.ok
    assert any("bead report is skipped" in w for w in result.data["warnings"])


def test_precedents_are_appended_from_a_file(old: Path, tmp_path: Path) -> None:
    rules = tmp_path / "rules.md"
    rules.write_text("# Rules\n- Never mock the database.\nprose line\n- Keep CLI output plain.\n")
    result = migrate.migrate(old, dry_run=False, precedents_file=rules, processes=no_processes)
    assert result.ok
    text = (old / ".forge" / "precedents.md").read_text()
    assert "- Never mock the database." in text and "- Keep CLI output plain." in text
    assert "prose line" not in text


def test_the_interactive_section_is_installed_when_the_module_exists(old: Path) -> None:
    seen: list[Path] = []
    stub = types.SimpleNamespace(install=lambda path, cfg: seen.append(path) or "replaced")
    result = migrate.migrate(old, dry_run=False, processes=no_processes, interactive=lambda: stub)
    assert [p.name for p in seen] == ["CLAUDE.md", "AGENTS.md"]
    assert result.data["manual"] == []


def test_the_interactive_section_is_a_manual_step_when_the_module_is_missing(old: Path) -> None:
    result = migrate.migrate(old, processes=no_processes, interactive=lambda: None)
    assert result.data["manual"] and "LOOP INTERACTIVE" in result.data["manual"][0]
    assert "Needs you" in result.message


def test_the_real_install_project_md_parses_without_missing_keys(
    tmp_path: Path, fake_bd: Path
) -> None:
    real = Path(pwd.getpwuid(os.getuid()).pw_dir) / "projects/sandbox/.loop/project.md"
    if not real.is_file():
        pytest.skip("no real install on this machine")
    try:
        text = real.read_text()
    except OSError:
        pytest.skip("the real project.md is not readable")
    root = tmp_path / "copy"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / ".loop").mkdir()
    (root / ".loop" / "project.md").write_text(text)
    (root / ".beads").mkdir()
    before = listing(root)
    result = migrate.migrate(root, processes=no_processes, interactive=lambda: None)
    assert result.ok, result.message
    assert listing(root) == before
    assert "forge_toml" in result.data
    cfg = config_mod.from_dict(__import__("tomllib").loads(result.data["forge_toml"]), root)
    assert cfg.project.bead_prefix


def test_the_cli_defaults_to_a_dry_run(old: Path, fake_bd: Path) -> None:
    import argparse

    from forge.setup import layoutcli

    seen: dict[str, object] = {}

    def add(name: str, handler: object, help: str) -> argparse.ArgumentParser:
        p = argparse.ArgumentParser(prog=name)
        seen[name] = p
        return p

    layoutcli.register(add)
    assert {"layout", "migrate"} <= set(seen)
    ns = seen["migrate"].parse_args([str(old)])  # type: ignore[attr-defined]
    assert ns.apply is False
    result = layoutcli.cmd_migrate(types.SimpleNamespace(**vars(ns), project=None))
    assert result.ok and result.data["dry_run"] is True and not (old / "forge.toml").exists()
