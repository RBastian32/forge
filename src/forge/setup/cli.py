"""The ``init``, ``update`` and ``doctor`` commands."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from forge.api import Result


def cmd_init(args: argparse.Namespace) -> Result:
    # No forge.toml exists yet, so this must not go through forge.cli._project.
    from forge.setup.init import init

    directory = Path(args.dir if args.dir else (args.project or ".")).resolve()
    return init(
        directory,
        name=args.name or directory.name,
        prefix=args.prefix,
        human=args.human,
        mode=args.mode,
        github_account=args.github_account,
        gate=args.gate,
        coder=args.coder,
        reviewer=args.reviewer,
        slots=args.slots,
        force=args.force,
        use_bd=not args.no_bd,
        use_uv=not args.no_uv,
        github="off" if args.no_github else "public" if args.public else "private",
    )


def cmd_update(args: argparse.Namespace) -> Result:
    from forge import cli
    from forge.setup import update

    project = cli._project(args)
    if args.check:
        found = update.drift(project.cfg)
        if not found:
            return Result(True, "up to date", data={"drift": []})
        return Result.fail("drift:\n- " + "\n- ".join(found), 1, drift=found)
    return update.update(project, force=args.force)


def cmd_doctor(args: argparse.Namespace) -> Result:
    from forge import config as config_mod
    from forge.setup.doctor import doctor

    if args.project:
        target = Path(args.project) / config_mod.CONFIG_NAME
    else:
        try:
            target = config_mod.find()
        except config_mod.ConfigError:
            target = Path.cwd() / config_mod.CONFIG_NAME
    return doctor(target, online=args.online)


def register(add: Any) -> None:
    p = add("init", cmd_init, "Set a project up for forge: git, uv, bd, forge.toml, worktrees.")
    p.add_argument("dir", nargs="?", help="the project directory (default: the current one)")
    p.add_argument("--prefix", required=True, help="the bead id prefix, for example tst")
    p.add_argument("--human", required=True, help="your bd assignee name")
    p.add_argument("--name", default="", help="the project name (default: the directory name)")
    p.add_argument("--mode", choices=("pr", "local"), default="pr")
    p.add_argument("--github-account", default="", help="the GitHub account the agents act as")
    p.add_argument("--gate", default=None, help="the command that must pass before a handoff")
    p.add_argument("--coder", default="Ralph")
    p.add_argument("--reviewer", default="Alice")
    p.add_argument("--slots", type=int, default=2, help="coder worktrees")
    p.add_argument("--force", action="store_true", help="continue when forge.toml exists")
    p.add_argument("--no-bd", action="store_true", help="do not run bd init")
    p.add_argument("--no-uv", action="store_true", help="do not set up a uv project")
    p.add_argument("--no-github", action="store_true", help="do not create a GitHub repository")
    p.add_argument("--public", action="store_true", help="make the GitHub repository public")

    p = add(
        "update", cmd_update, "Bring the project's setup up to this forge, or --check for drift."
    )
    p.add_argument("--check", action="store_true", help="print the drift and exit 1 if any")
    p.add_argument("--force", action="store_true", help="replace local edits in the sections")

    p = add("doctor", cmd_doctor, "Check the tools, bd, accounts, the local model and Telegram.")
    p.add_argument("--online", action="store_true", help="also call Telegram getMe")
