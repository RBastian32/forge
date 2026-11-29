"""Fake uv, bd, gh, ssh and engine binaries for the init, update and doctor tests."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from conftest import git, write_script

UV = r"""
import json, os
from pathlib import Path
log = os.environ.get("FAKE_UV_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(json.dumps(sys.argv[1:]) + "\n")
args = sys.argv[1:]
py = Path("pyproject.toml")
if args[:1] == ["init"]:
    if py.exists():
        print("error: pyproject.toml exists", file=sys.stderr)
        sys.exit(2)
    py.write_text('[project]\nname = "x"\nversion = "0.1.0"\n')
elif args[:1] == ["add"]:
    py.write_text(py.read_text() + '\n[dependency-groups]\ndev = ["ruff", "pytest"]\n')
elif args[:1] == ["--version"]:
    print("uv 0.9.0")
sys.exit(0)
"""

BD = r"""
import json, os
from pathlib import Path
log = os.environ.get("FAKE_BD_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(json.dumps(sys.argv[1:]) + "\n")
args = sys.argv[1:]
if args[:1] == ["init"]:
    if Path(".beads").exists():
        print("error: already initialized", file=sys.stderr)
        sys.exit(1)
    Path(".beads").mkdir(mode=0o700)
    sys.exit(0)
if args[:1] == ["setup"]:
    sys.exit(1 if os.environ.get("FAKE_BD_SETUP_FAILS") else 0)
if args[:1] == ["--version"]:
    print("bd version 1.0.0")
    sys.exit(0)
import fakebd
sys.exit(fakebd.main(args))
"""

VERSIONED = 'print("{name} 1.2.3")\n'


def install(fake_bin: Path, *names: str) -> None:
    """Fake ``uv`` and ``bd`` always; ``names`` adds more tools that only report a version."""
    write_script(fake_bin / "uv", UV)
    write_script(fake_bin / "bd", BD)
    for name in names:
        write_script(fake_bin / name, VERSIONED.format(name=name))


def install_gh(fake_bin: Path, root: Path, monkeypatch, accounts: str = "octo") -> None:
    monkeypatch.setenv("FAKE_GH_DIR", str(root))
    monkeypatch.setenv("FAKE_GH_ACCOUNTS", accounts)
    write_script(fake_bin / "gh", "import fakegh\nsys.exit(fakegh.main(sys.argv[1:]))\n")
    write_script(fake_bin / "ssh", "import fakegh\nsys.exit(fakegh.ssh(sys.argv[1:]))\n")


def snapshot(root: Path) -> dict[str, bytes]:
    """Every file under ``root`` (and the directories) with its bytes, for a before/after check."""
    out: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        out[rel] = path.read_bytes() if path.is_file() else b"<dir>"
    return out


def log_lines(path: Path) -> list[list[str]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def commits(repo: Path) -> int:
    proc = subprocess.run(
        ["git", "rev-list", "--count", "HEAD"], cwd=repo, capture_output=True, text=True
    )
    return int(proc.stdout.strip()) if proc.returncode == 0 else 0


__all__ = ["commits", "git", "install", "install_gh", "log_lines", "snapshot"]
