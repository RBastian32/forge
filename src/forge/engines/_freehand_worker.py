"""Isolated entry point run by uvx's Python, without Forge on sys.path."""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

SANDBOX = "/usr/bin/sandbox-exec"


def sandbox_command(tree: Path, scratch: Path, command: str) -> tuple[list[str], dict[str, str]]:
    """The only model tool. Neither the agent's environment nor its state is shared."""
    tree, scratch = tree.resolve(), scratch.resolve()
    scratch.mkdir(exist_ok=True, mode=0o700)
    roots = " ".join(f"(subpath {json.dumps(str(p))})" for p in (tree, scratch))
    protected = " ".join(
        f"(subpath {json.dumps(str(tree / name))})" for name in (".git", ".forge", ".beads", ".env")
    )
    profile = f"""(version 1)
    (allow default)
    (deny network* file-write* file-read* appleevent-send signal)
    (allow file-read-metadata)(allow file-read* (literal "/"))
    (allow file-read* (subpath "/private/var/db/dyld")
        (subpath "/private/var/db/timezone")(subpath "/private/var/db/oah"))
    (allow signal (target self))
    (allow file-read* (subpath "/System")(subpath "/usr")(subpath "/bin")
      (subpath "/sbin")(subpath "/dev")(subpath "/Applications/Xcode.app")
      (subpath "/Library/Developer")(subpath "/private/etc"))
    (allow file-read* file-write* {roots} (literal "/dev/null"))
    (deny file-read* file-write* {protected})
    (deny file-write-unlink (literal {json.dumps(str(tree))}) (literal {json.dumps(str(scratch))}))
    """
    env = {
        "HOME": str(scratch),
        "TMPDIR": str(scratch),
        "LANG": "en_US.UTF-8",
        "PATH": "/Applications/Xcode.app/Contents/Developer/usr/bin:/usr/bin:/bin",
    }
    return [SANDBOX, "-p", profile, "/bin/bash", "--noprofile", "--norc", "-c", command], env


def shell(tree: Path, scratch: Path, command: str) -> str:
    argv, env = sandbox_command(tree, scratch, command)
    proc = subprocess.run(
        argv,
        cwd=tree,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=120,
    )
    return f"[exit {proc.returncode}]\n" + proc.stdout[-40000:].decode(errors="replace")


def emit(kind: str, **fields: Any) -> None:
    print(json.dumps({"type": kind, **fields}), flush=True)


def main(root: Path) -> int:
    agent = importlib.import_module("freehand.runtime.agent").Agent(root)
    cfg = json.loads((root / "config.json").read_text())
    tree = Path(cfg["workdir"])
    journal = agent.journal

    class BudgetStop(BaseException):
        """Stop even inside the runtime's retry and compaction handlers."""

    def record(kind: str, **fields: Any) -> None:
        journal(kind, **fields)
        if kind == "model_call":
            emit(kind, **fields)
            if cfg["max_cost_usd"] and (
                fields.get("cost_usd") is None or agent.meta["cost_usd"] >= cfg["max_cost_usd"]
            ):
                raise BudgetStop

    def bash(args: dict[str, Any], k: int) -> str:
        command = args["command"]
        emit("tool", command=command[:500])
        return shell(tree, root / "scratch", command)

    agent.journal = record
    agent.tool_bash = bash
    emit("init", model=cfg["model"], session=agent.meta["session_id"])
    try:
        rc = agent.run()
    except BudgetStop:
        emit("result", status="stopped_max_cost", summary="FreeHand spending limit reached")
        return 0
    emit("result", status=agent.meta["status"], summary=agent.meta["finish_summary"])
    return int(rc)


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
