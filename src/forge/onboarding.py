"""Setup actions are explicit. Inspection only looks for executable paths."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from forge.api import Project, Result

LOGIN = {
    "claude": ["claude", "auth", "login"],
    "codex": ["codex", "login"],
    "gh": ["gh", "auth", "login"],
}
PACKAGES = {
    "git": "git",
    "uv": "uv",
    "bd": "beads",
    "node": "node",
    "gh": "gh",
    "claude": "claude-code",
    "codex": "codex",
}
MAC = sys.platform == "darwin"


def launch(argv: list[str], directory: Path) -> None:
    if MAC:
        if not argv:
            subprocess.Popen(["/usr/bin/open", "-a", "Terminal", str(directory)])
            return
        script = """on run args
        tell application "Terminal"
            activate
            do script (item 1 of args)
        end tell
        end run"""
        subprocess.Popen(["/usr/bin/osascript", "-e", script, shlex.join(argv)], cwd=directory)
    elif os.getenv("WSL_DISTRO_NAME"):
        command = ["wt.exe", "wsl.exe", "-d", os.environ["WSL_DISTRO_NAME"], "--cd", str(directory)]
        subprocess.Popen(command + (["--exec", *argv] if argv else []), cwd=directory)
    else:
        raise ValueError("Open your local terminal to run this command.")


def installer(tool: str) -> list[str]:
    if MAC:
        cmd = ["brew", "install"]
        if tool in ("claude", "codex"):
            cmd.append("--cask")
        return [*cmd, PACKAGES[tool]]
    if tool in ("git", "gh", "node"):
        return ["sudo", "apt-get", "install", *(["nodejs", "npm"] if tool == "node" else [tool])]
    if tool == "uv":
        return ["pipx", "install", "uv"]
    return [
        "npm",
        "install",
        "-g",
        {"claude": "@anthropic-ai/claude-code", "codex": "@openai/codex", "bd": "@beads/bd"}[tool],
    ]


def action(project: Project | None, body: dict[str, Any]) -> Result:
    verb = str(body.get("verb", ""))
    tool = str(body.get("tool", ""))
    if verb == "inspect":
        from forge.setup.doctor import required_tools

        required = required_tools(project.cfg if project else None)
        tools = {
            name: dict(
                found=bool(shutil.which(name)),
                required=name in required,
                install=shlex.join(installer(name)),
                login=shlex.join(LOGIN.get(name, [])),
            )
            for name in PACKAGES
        }
        routes = {}
        if project:
            routing = project.cfg.routing
            for level in ("trivial", "standard", "hard"):
                pair = routing.tier(level)
                routes[level] = pair.coder.label() + " → " + pair.reviewer.label()
        return Result(
            True,
            data=dict(
                tools=tools, routes=routes, mac=MAC, desktop=os.getenv("FORGE_DESKTOP") == "1"
            ),
        )
    if body.get("confirm") is not True:
        return Result.fail("Confirm the action first.", 2)
    try:
        if verb == "terminal" and project is not None:
            launch([], project.cfg.primary)
        elif verb == "login" and tool in LOGIN:
            launch(LOGIN[tool], Path.home())
        elif verb == "install" and tool in PACKAGES:
            launch(installer(tool), Path.home())
        else:
            return Result.fail("Unsupported setup action.", 2)
    except (OSError, ValueError) as exc:
        return Result.fail(str(exc), 2)
    return Result(True, "Continue in Terminal, then refresh this list.")
