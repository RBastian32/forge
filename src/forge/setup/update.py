"""``forge update``: bring a project's setup up to what this forge installs.

Every check runs before any change, as update.sh did. Nothing is committed.
The version stamp ``.forge/version.json`` records what was installed, so that
a newer forge can tell, and so that edits a person made inside the interactive
section are noticed and kept.
"""

from __future__ import annotations

import fcntl
import json
import re
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import forge
from forge import config as config_mod
from forge import gitops, precedents
from forge.api import Project, Result
from forge.config import Config, ConfigError
from forge.setup import interactive

DOC_FILES = ("CLAUDE.md", "AGENTS.md")
IGNORE_LINES = (".forge/state/", ".forge/logs/")
NEWER_LINE = "forge is newer than this project's setup; run forge update"

Run = Callable[..., Any]


def stamp_path(cfg: Config) -> Path:
    return cfg.forge_dir / "version.json"


def read_stamp(cfg: Config) -> dict[str, Any]:
    try:
        data = json.loads(stamp_path(cfg).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_stamp(cfg: Config, *, keep_installed: bool = True) -> bool:
    """Write the stamp for what this forge installs. False when it was already right."""
    old = read_stamp(cfg)
    want = {"forge": forge.__version__, "interactive_sha": interactive.sha(interactive.render(cfg))}
    if all(old.get(k) == v for k, v in want.items()):
        return False
    installed = old.get("installed") if keep_installed and old.get("installed") else None
    stamp = {
        "forge": want["forge"],
        "installed": installed or datetime.now(UTC).isoformat(timespec="seconds"),
        "interactive_sha": want["interactive_sha"],
    }
    stamp_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    stamp_path(cfg).write_text(json.dumps(stamp, indent=2) + "\n")
    return True


def _version(text: object) -> tuple[int, ...]:
    # A final release follows every candidate for that same version.
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:rc(\d+))?", str(text))
    if match:
        major, minor, patch, candidate = match.groups()
        return int(major), int(minor), int(patch), int(candidate is None), int(candidate or 0)
    return tuple(int(n) for n in re.findall(r"\d+", str(text))[:4])


def fix_gitignore(cfg: Config) -> list[str]:
    """Add the missing ``.gitignore`` lines. Returns the lines added."""
    path = cfg.primary / ".gitignore"
    text = path.read_text() if path.exists() else ""
    have = {line.strip() for line in text.splitlines()}
    missing = [line for line in IGNORE_LINES if line not in have]
    if missing:
        if text and not text.endswith("\n"):
            text += "\n"
        path.write_text(text + "".join(f"{line}\n" for line in missing))
    return missing


def create_worktrees(cfg: Config, run: Run = subprocess.run) -> list[tuple[Path, str]]:
    """Create the missing worktrees, detached at the base, and run the project's
    setup command in each new one. Returns (path, setup problem or "")."""
    from forge.env import clean_env

    created: list[tuple[Path, str]] = []
    paths = cfg.all_worktrees()
    for path in paths:
        if not gitops.ensure_worktree(cfg.primary, path, cfg.project.base):
            continue
        if path in cfg.reviewer_worktrees()[1:]:
            gitops.mark_worker(path)
        problem = ""
        if cfg.project.setup.strip():
            try:
                proc = run(
                    ["bash", "-c", cfg.project.setup],
                    cwd=path,
                    env=clean_env(),
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                )
                if proc.returncode != 0:
                    problem = (
                        f"setup failed in {path}: {(proc.stderr or proc.stdout).strip()[-200:]}"
                    )
            except OSError as exc:
                problem = f"setup could not run in {path}: {exc}"
        created.append((path, problem))
    return created


def _drift(cfg: Config) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    stamp = read_stamp(cfg)
    if not stamp:
        found.append(("version", "no version stamp (.forge/version.json)"))
    elif _version(stamp.get("forge", "0")) < _version(forge.__version__):
        found.append(
            (
                "version",
                f"installed by forge {stamp.get('forge')}, this is forge {forge.__version__}",
            )
        )
    for name in DOC_FILES:
        path = cfg.primary / name
        text = path.read_text() if path.exists() else ""
        problem = interactive.broken(text)
        if problem:
            found.append(("interactive", f"{name}: the section markers are broken ({problem})"))
        elif not interactive.markers_intact(text):
            found.append(("interactive", f"{name} has no forge interactive section"))
        elif not interactive.is_current(path, cfg):
            found.append(("interactive", f"{name}: the interactive section is not current"))
    if gitops.is_repo(cfg.primary):
        known = {w.path for w in gitops.worktrees(cfg.primary)}
        for path in cfg.all_worktrees():
            if path.resolve() not in known:
                found.append(("worktree", f"missing worktree {path}"))
    gi = cfg.primary / ".gitignore"
    have = {line.strip() for line in gi.read_text().splitlines()} if gi.exists() else set()
    for line in IGNORE_LINES:
        if line not in have:
            found.append(("gitignore", f".gitignore lacks {line}"))
    if not cfg.precedents_path.exists():
        found.append(("precedents", f"missing {cfg.precedents_path.relative_to(cfg.primary)}"))
    return found


def drift(cfg: Config) -> list[str]:
    """What differs between this project and what this forge would install."""
    return [text for _, text in _drift(cfg)]


def drift_line(cfg: Config) -> str:
    """One line for the dispatcher's start-up, or "" when the setup is current."""
    try:
        found = _drift(cfg)
    except (OSError, gitops.GitError):
        return ""
    return NEWER_LINE if any(kind in ("version", "interactive") for kind, _ in found) else ""


def _as_cfg(target: Project | Config | Path | str) -> Config:
    if isinstance(target, Project):
        return target.cfg
    if isinstance(target, Config):
        return target
    path = Path(target)
    return config_mod.load(path if path.suffix == ".toml" else path / config_mod.CONFIG_NAME)


def _running(cfg: Config) -> bool:
    """Is a ``forge run`` holding this project's lock? Never creates the file."""
    path = cfg.state_dir / "run.lock"
    if not path.exists():
        return False
    with path.open("a+") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(fh, fcntl.LOCK_UN)
    return False


def update(
    project: Project | Config | Path | str, *, force: bool = False, run: Run = subprocess.run
) -> Result:
    try:
        cfg = _as_cfg(project)
    except ConfigError as exc:
        return Result.fail(f"forge.toml is not valid, nothing changed:\n{exc}", 2)
    problems: list[str] = []
    if _running(cfg):
        problems.append("forge run is running for this project; stop it first")
    stamp = read_stamp(cfg)
    kept: list[str] = []
    for name in DOC_FILES:
        path = cfg.primary / name
        if not path.exists():
            continue
        text = path.read_text()
        problem = interactive.broken(text)
        if problem:
            problems.append(f"{name}: {problem}. Fix the markers by hand.")
        elif interactive.markers_intact(text) and not force:
            current = interactive.block(text) or ""
            if current != interactive.render(cfg) and interactive.sha(current) != stamp.get(
                "interactive_sha"
            ):
                kept.append(name)
    if problems:
        return Result.fail(
            "forge update changed nothing:\n- " + "\n- ".join(problems), 1, problems=problems
        )

    changed: list[str] = []
    for name in DOC_FILES:
        if name in kept:
            continue
        outcome = interactive.install(cfg.primary / name, cfg)
        if outcome != "unchanged":
            changed.append(f"{name}: interactive section {outcome}")
    for path, issue in create_worktrees(cfg, run):
        changed.append(f"created worktree {path}")
        if issue:
            changed.append(issue)
    for line in fix_gitignore(cfg):
        changed.append(f".gitignore: added {line}")
    if not cfg.precedents_path.exists():
        precedents.ensure(cfg)
        changed.append("created .forge/precedents.md")
    if write_stamp(cfg):
        changed.append(f"version stamp now forge {forge.__version__}")
    message = "; ".join(changed) if changed else "already up to date"
    if kept:
        message += (
            f"\nKept your edits in the interactive section of {', '.join(kept)}. "
            "Run forge update --force to replace them."
        )
    return Result(True, message, data={"changed": changed, "kept": kept})
