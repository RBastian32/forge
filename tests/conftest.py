"""Shared fixtures: scratch git projects, trackers, and fake tools on PATH."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from forge import config as config_mod
from forge.api import Project
from forge.beads import BdTracker
from forge.config import Config
from forge.testing import MemoryTracker

TESTS = Path(__file__).parent
GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
}

BLOCKED_TOOLS = ("claude", "codex", "agy", "fw", "gh", "herdr-app", "hc", "launchctl", "ollama")

BASE_TOML = """
[project]
name = "demo"
bead_prefix = "tst"
human = "sam"
gate = "test ! -f FAIL"
gate_main = false
setup = ""

[ship]
mode = "local"

[slots]
coder = 2

# Checks that have their own tests are off here, so that the other tests see
# only what they are about.
[tests]
first = "off"
tester = []

[spec]
check = "off"

[context]
pack = false

[session]
keep_awake = false
kill_grace = "2s"

[review]
require_repro = "off"
promote_after = 1

[schedule]
balance = false
cross_check = false

[lead]
enabled = false

[sandbox]
env_pass = ["FAKE_*"]
"""


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No test sees the developer's forge session, tokens or git identity."""
    for name in list(os.environ):
        if name.startswith(("FORGE_", "TELEGRAM_", "BEADS_", "FAKE_")) or name in (
            "GH_TOKEN",
            "GITHUB_TOKEN",
        ):
            monkeypatch.delenv(name, raising=False)
    for key, value in GIT_ENV.items():
        monkeypatch.setenv(key, value)
    # No test may put a notification on the screen of whoever runs the suite.
    monkeypatch.setenv("FORGE_DESKTOP_NOTICES", "0")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    # No test may reach a real model CLI or the user's desktop tools, whatever
    # is installed on this machine. A test that needs one puts a fake in front
    # (the ``fake_bin`` fixture); anything else that tries gets exit code 97.
    guard = tmp_path / "blocked-bin"
    guard.mkdir()
    for name in BLOCKED_TOOLS:
        script = guard / name
        script.write_text(f"#!/bin/sh\necho 'tests must not run the real {name}' >&2\nexit 97\n")
        script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{guard}{os.pathsep}{os.environ['PATH']}")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def write_script(path: Path, body: str) -> Path:
    """An executable Python script that can import forge and the test helpers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    src = TESTS.parent / "src"
    path.write_text(
        f"#!{sys.executable}\nimport sys\nsys.path[:0] = [{str(src)!r}, {str(TESTS)!r}]\n{body}"
    )
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def make_repo(root: Path, toml: str = BASE_TOML) -> Path:
    """A primary checkout with one commit on main and a forge.toml."""
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", "main")
    (root / "forge.toml").write_text(toml)
    (root / ".gitignore").write_text(".forge/state/\n.forge/logs/\n.beads/\n")
    (root / "README.md").write_text("# demo\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    return root


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path / "demo")


@pytest.fixture
def cfg(repo: Path) -> Config:
    return config_mod.load(repo / "forge.toml")


@pytest.fixture
def project(cfg: Config) -> Project:
    """A project on an in-memory tracker."""
    return Project.for_config(cfg, tracker=MemoryTracker())


@pytest.fixture
def worktree(repo: Path, cfg: Config) -> Path:
    """The first coder worktree, detached at main."""
    path = cfg.coder_worktrees()[0]
    path.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "-q", "--detach", str(path), "main")
    return path


@pytest.fixture
def fake_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A directory at the front of PATH for fake tools."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return bin_dir


@pytest.fixture
def fake_bd(fake_bin: Path) -> Path:
    return write_script(fake_bin / "bd", "import fakebd\nsys.exit(fakebd.main(sys.argv[1:]))\n")


@pytest.fixture
def bd_project(cfg: Config, fake_bd: Path) -> Project:
    """A project whose tracker runs the fake bd binary (shared across processes)."""
    tracker = BdTracker(cfg.primary, bd=str(fake_bd), backoff=0.0)
    return Project.for_config(cfg, tracker=tracker)


@pytest.fixture
def fast_project(cfg: Config, fake_bd: Path) -> Project:
    """Like ``bd_project``, but this process reads and writes the fake bd's
    file directly; only the ``forge`` commands that sessions run go through
    the fake binary. Same beads, far fewer processes."""
    path = cfg.primary / ".beads" / "fake.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return Project.for_config(cfg, tracker=MemoryTracker(path=path, actor="forge"))


def commit_file(cwd: Path, name: str, text: str, message: str = "work") -> str:
    (cwd / name).parent.mkdir(parents=True, exist_ok=True)
    (cwd / name).write_text(text)
    git(cwd, "add", "-A")
    git(cwd, "commit", "-q", "-m", message)
    return git(cwd, "rev-parse", "HEAD")


REAL_BD = shutil.which("bd")


class FakeEngines:
    """The fake claude, codex and agy on PATH, and the plan they play."""

    def __init__(self, bin_dir: Path, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        for name in ("claude", "codex", "agy"):
            write_script(
                bin_dir / name,
                f"import fakeengine\nsys.exit(fakeengine.main({name!r}, sys.argv[1:]))\n",
            )

    def plan(self, *rules: dict) -> None:
        (self.root / "plan.json").write_text(json.dumps(list(rules)))

    def calls(self) -> list[dict]:
        path = self.root / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def runs(self) -> list[dict]:
        path = self.root / "runs.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture
def engines(
    fake_bin: Path, fake_bd: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> FakeEngines:
    """Fake engines always come with the fake bd: the ``forge`` commands a fake
    session runs must never reach the real bd."""
    root = tmp_path / "engine"
    monkeypatch.setenv("FAKE_ENGINE_DIR", str(root))
    return FakeEngines(fake_bin, root)
