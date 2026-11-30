"""A GitHub repository for every project forge works on.

A new project gets its own repository on the person's account (private unless
they say otherwise), created with ``gh``, and forge pushes the base branch
there after every merge. So the work is on GitHub as it is built, without
anyone remembering to push.

Nothing here opens or merges pull requests: that is ``pr`` mode.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from forge.api import Project, Result

Run = Callable[..., subprocess.CompletedProcess[str]]


def has_origin(directory: Path) -> bool:
    proc = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=directory,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    return proc.returncode == 0 and bool(proc.stdout.strip())


def not_ready(run: Run = subprocess.run) -> str:
    """Why a repository cannot be created now ("" when it can)."""
    if shutil.which("gh") is None:
        return "gh (the GitHub command line) is not installed"
    proc = run(["gh", "auth", "status"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if proc.returncode != 0:
        return "gh is not logged in (run: gh auth login)"
    return ""


def ensure_repo(
    directory: Path, name: str, *, visibility: str = "private", run: Run = subprocess.run
) -> tuple[str, str]:
    """Create the project's repository and push to it, unless it has a remote.

    Returns (status, detail); the status is ``exists``, ``created``,
    ``skipped`` or ``failed``.
    """
    if has_origin(directory):
        return "exists", "the project already has an origin remote"
    if visibility not in ("private", "public"):
        return "skipped", "turned off"
    why = not_ready(run)
    if why:
        return "skipped", why
    proc = run(
        ["gh", "repo", "create", name, f"--{visibility}", "--source", str(directory),
         "--remote", "origin", "--push"],
        cwd=directory,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )  # fmt: skip
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ["gh failed"]
        return "failed", detail[0][:300]
    return "created", f"a {visibility} repository named {name}"


def push_base(primary: Path, base: str, *, run: Run = subprocess.run) -> tuple[bool, str]:
    """Push the base branch to origin. (True, "") when there is no origin."""
    if not has_origin(primary):
        return True, ""
    proc = run(
        ["git", "push", "--quiet", "origin", f"{base}:{base}"],
        cwd=primary,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout).strip()[-300:]
    return True, "pushed"


def create(project: Project, *, visibility: str = "") -> Result:
    """``forge github``: give an existing project its repository."""
    cfg = project.cfg
    wanted = visibility or cfg.ship.github
    if wanted == "off":
        wanted = "private"  # asked for by hand
    status, detail = ensure_repo(cfg.primary, cfg.project.name, visibility=wanted)
    if status == "exists":
        ok, why = push_base(cfg.primary, cfg.project.base)
        text = (
            f"{detail}; {cfg.project.base} is pushed."
            if ok
            else f"{detail}; the push failed: {why}"
        )
        return Result(ok, text, data={"status": status})
    if status == "created":
        return Result(
            True, f"Created {detail} and pushed {cfg.project.base}.", data={"status": status}
        )
    return Result.fail(f"No repository was created: {detail}.", 1, status=status)


def register(add: Any) -> None:
    import argparse

    def handler(args: argparse.Namespace) -> Result:
        from forge import cli

        cli._human_only(args, "github")
        return create(cli._project(args), visibility="public" if args.public else "")

    p = add("github", handler, "Create this project's GitHub repository and push to it.")
    p.add_argument("--public", action="store_true", help="a public repository (default: private)")
