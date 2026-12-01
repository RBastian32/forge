"""Command-line registration for ``forge layout`` and ``forge migrate``."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from forge.api import Result


def cmd_layout(args: argparse.Namespace) -> Result:
    from forge import cli
    from forge.setup import layout

    project = cli._project(args)
    return layout.layout(
        project.cfg,
        dry_run=args.dry_run,
        restart=args.restart,
        rebuild=args.rebuild,
        space=args.space or "",
    )


def cmd_migrate(args: argparse.Namespace) -> Result:
    from forge.setup import migrate

    directory = Path(args.directory or args.project or ".")
    return migrate.migrate(
        directory,
        dry_run=not args.apply,
        force=args.force,
        precedents_file=Path(args.precedents) if args.precedents else None,
    )


def register(add: Any) -> None:
    p = add(
        "layout",
        cmd_layout,
        "Set up the Herdr space: a status tab, an agents tab and a tab for forge run.",
    )
    p.add_argument("--dry-run", action="store_true", help="print the steps and run nothing")
    p.add_argument("--restart", action="store_true", help="restart panes whose process has exited")
    p.add_argument(
        "--rebuild",
        action="store_true",
        help="close the status and agents tabs and make them again (after forge was updated); "
        "forge run is not touched",
    )
    p.add_argument("--space", metavar="NAME", help="the Herdr space (default: the project name)")

    p = add(
        "migrate", cmd_migrate, "Turn a loop-engineering project (.loop/) into a forge project."
    )
    p.add_argument("directory", nargs="?", help="the project (default: --project or the cwd)")
    p.add_argument("--apply", action="store_true", help="make the changes (default: a dry run)")
    p.add_argument("--force", action="store_true", help="replace an existing forge.toml")
    p.add_argument(
        "--precedents", metavar="FILE", help="append each '- ' line of FILE as a precedent"
    )
