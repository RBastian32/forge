"""``forge skill``: link forge's Claude Code skills into ``~/.claude/skills``.

The skills (forge-init, forge-layout, forge-refine, forge-spec, forge-status) ship inside
the forge package. Installing them makes a symbolic link per skill, so they stay current
when forge is updated. Uninstalling removes only links that point into forge;
a skill folder of the same name that is not such a link is never touched.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Any

from forge.api import Result


def source_dir() -> Path:
    return Path(str(resources.files("forge"))) / "skills"


def available() -> list[str]:
    root = source_dir()
    return sorted(p.name for p in root.iterdir() if (p / "SKILL.md").is_file())


def default_target() -> Path:
    return Path.home() / ".claude" / "skills"


def _is_ours(link: Path) -> bool:
    if not link.is_symlink():
        return False
    try:
        return source_dir().resolve() in link.resolve().parents
    except OSError:
        return False


def install(target: Path | None = None, *, force: bool = False) -> Result:
    target = target or default_target()
    target.mkdir(parents=True, exist_ok=True)
    done: dict[str, str] = {}
    problems: list[str] = []
    for name in available():
        link = target / name
        source = source_dir() / name
        if link.is_symlink() and link.resolve() == source.resolve():
            done[name] = "already linked"
            continue
        if link.exists() or link.is_symlink():
            if _is_ours(link) or (force and link.is_symlink()):
                link.unlink()
            else:
                problems.append(
                    f"{link} exists and is not a link made by forge; it was left alone"
                    + ("" if link.is_symlink() else " (it is a real folder)")
                )
                continue
        link.symlink_to(source, target_is_directory=True)
        done[name] = "linked"
    lines = [f"{name}: {what}" for name, what in done.items()] + problems
    lines.append(f"Skills are in {target}. Restart Claude Code to pick up new ones.")
    return Result(
        not problems,
        "\n".join(lines),
        code=1 if problems else 0,
        data={"skills": done, "problems": problems, "target": str(target)},
    )


def uninstall(target: Path | None = None) -> Result:
    target = target or default_target()
    removed: list[str] = []
    kept: list[str] = []
    for name in available():
        link = target / name
        if _is_ours(link):
            link.unlink()
            removed.append(name)
        elif link.exists() or link.is_symlink():
            kept.append(name)
    lines = [
        f"Removed: {', '.join(removed)}." if removed else "No forge skill links were installed."
    ]
    if kept:
        lines.append(f"Left alone (not links made by forge): {', '.join(kept)}.")
    return Result(True, "\n".join(lines), data={"removed": removed, "kept": kept})


def status(target: Path | None = None) -> Result:
    target = target or default_target()
    rows = {}
    for name in available():
        link = target / name
        rows[name] = (
            "installed"
            if _is_ours(link)
            else "another skill has this name"
            if link.exists() or link.is_symlink()
            else "not installed"
        )
    return Result(
        True,
        "\n".join(f"{name}: {what}" for name, what in rows.items()),
        data={"skills": rows, "target": str(target)},
    )


def register(add: Any) -> None:
    import argparse

    def handler(args: argparse.Namespace) -> Result:
        from forge import cli

        target = Path(args.dir).expanduser() if args.dir else None
        if args.action == "status":
            return status(target)
        cli._human_only(args, f"skill {args.action}")
        if args.action == "install":
            return install(target, force=args.force)
        return uninstall(target)

    p = add("skill", handler, "Link forge's Claude Code skills into ~/.claude/skills.")
    p.add_argument("action", choices=("install", "uninstall", "status"))
    p.add_argument("--dir", help="the skills folder (default: ~/.claude/skills)")
    p.add_argument("--force", action="store_true", help="replace a link that points elsewhere")
