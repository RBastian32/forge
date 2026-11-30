"""``forge service``: a per-project launchd agent, so forge comes back after a
restart.

``forge service install`` writes ``~/Library/LaunchAgents/com.forge.<name>.plist``
and loads it. launchd then starts ``forge run --service`` for the project at
login and starts it again if it crashes. The output goes to
``~/Library/Logs/forge/<name>.log``. ``forge service uninstall`` unloads and
removes it; ``forge service status`` says whether it is loaded and running.

Things worth knowing:

* launchd gives a process almost no ``PATH``, so the agent records the ``PATH``
  of the shell that installed it (that is where ``claude``, ``codex``, ``bd``,
  ``uv`` and ``git`` are found).
* No token is written into the plist. If the project has an ``.envrc`` and
  ``direnv`` is installed, the agent starts forge through ``direnv exec``, as
  the old loop did, so ``TELEGRAM_*`` come from there.
* ``forge run --service`` exits cleanly, without being restarted, when another
  ``forge run`` already holds the project (one you started by hand).
* The keep-awake setting in forge.toml applies as always: each session runs
  under ``caffeinate`` while it works.
"""

from __future__ import annotations

import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from forge.api import Project, Result
from forge.config import Config
from forge.records import read_json

Run = Callable[..., subprocess.CompletedProcess[str]]


def label(cfg: Config) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", cfg.project.name).strip("-") or "project"
    return f"com.forge.{slug}"


def plist_path(cfg: Config) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{label(cfg)}.plist"


def log_path(cfg: Config) -> Path:
    return (
        Path.home() / "Library" / "Logs" / "forge" / f"{label(cfg).removeprefix('com.forge.')}.log"
    )


def domain() -> str:
    return f"gui/{os.getuid()}"


def program(cfg: Config) -> list[str]:
    """The command launchd runs: this same forge installation, on this project."""
    argv = [sys.executable, "-m", "forge", "run", "--service", "--project", str(cfg.primary)]
    direnv = shutil.which("direnv")
    if direnv and (cfg.primary / ".envrc").exists():
        # Secrets stay in .envrc; they are read at start, never stored here.
        return [direnv, "exec", str(cfg.primary), *argv]
    return argv


def build_plist(cfg: Config, *, path_env: str | None = None) -> dict[str, Any]:
    log = str(log_path(cfg))
    return {
        "Label": label(cfg),
        "ProgramArguments": program(cfg),
        "WorkingDirectory": str(cfg.primary),
        "RunAtLoad": True,
        # Start again after a crash, not after a clean exit (forge drain, or a
        # forge run that was already running for this project).
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 30,
        "ProcessType": "Background",
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "EnvironmentVariables": {
            "PATH": path_env if path_env is not None else os.environ.get("PATH", ""),
            "HOME": str(Path.home()),
            "LANG": os.environ.get("LANG", "en_US.UTF-8"),
        },
    }


def _launchctl(run: Run, *args: str) -> subprocess.CompletedProcess[str]:
    return run(["launchctl", *args], capture_output=True, text=True, stdin=subprocess.DEVNULL)


def _loaded(run: Run, cfg: Config) -> tuple[bool, str]:
    proc = _launchctl(run, "print", f"{domain()}/{label(cfg)}")
    return proc.returncode == 0, proc.stdout or ""


def _lock_held(cfg: Config) -> bool:
    """True when a ``forge run`` holds this project right now."""
    import fcntl

    path = cfg.state_dir / "run.lock"
    if not path.exists():
        return False
    try:
        with path.open("a+") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(fh, fcntl.LOCK_UN)
    except OSError:
        return False
    return False


def install(project: Project, *, run: Run = subprocess.run, start: bool = True) -> Result:
    cfg = project.cfg
    if sys.platform != "darwin" and run is subprocess.run:
        return Result.fail("forge service uses launchd, which only exists on macOS.", 2)
    if shutil.which("launchctl") is None:
        return Result.fail("launchctl was not found on PATH.", 2)
    target = plist_path(cfg)
    was_loaded, _ = _loaded(run, cfg)
    if was_loaded:
        # Reinstalling: unload the old definition first. launchd unloads in the
        # background, and loading again too early fails, so wait until it is gone.
        _launchctl(run, "bootout", f"{domain()}/{label(cfg)}")
        deadline = time.monotonic() + 10
        while _loaded(run, cfg)[0] and time.monotonic() < deadline:
            time.sleep(0.2)
    target.parent.mkdir(parents=True, exist_ok=True)
    log_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as fh:
        plistlib.dump(build_plist(cfg), fh)
    target.chmod(0o644)
    notes = [f"Wrote {target}."]
    if start:
        proc = _launchctl(run, "bootstrap", domain(), str(target))
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            return Result.fail(
                f"Wrote {target}, but launchctl could not load it: {detail}",
                1,
                plist=str(target),
            )
        notes.append("Loaded: forge run starts now and at every login.")
    if _lock_held(cfg):
        notes.append(
            "A forge run you started by hand holds this project now; the service waits and "
            "takes over the next time it starts (at login, or after you stop yours and run "
            f"`launchctl kickstart {domain()}/{label(cfg)}`)."
        )
    notes.append(f"Log: {log_path(cfg)}")
    return Result(
        True,
        "\n".join(notes),
        data={
            "label": label(cfg),
            "plist": str(target),
            "log": str(log_path(cfg)),
            "program": program(cfg),
            "reinstalled": was_loaded,
        },
    )


def uninstall(project: Project, *, run: Run = subprocess.run) -> Result:
    cfg = project.cfg
    target = plist_path(cfg)
    was_loaded, _ = _loaded(run, cfg)
    if was_loaded:
        _launchctl(run, "bootout", f"{domain()}/{label(cfg)}")
    existed = target.exists()
    if existed:
        target.unlink()
    if not (was_loaded or existed):
        return Result(True, "The service was not installed.", data={"removed": False})
    return Result(
        True,
        f"The service is removed ({label(cfg)})."
        + (
            " A forge run it had started was stopped; running sessions are interrupted the "
            "same way Ctrl-C would."
            if was_loaded
            else " It was not loaded, so nothing was stopped."
        ),
        data={"removed": True, "label": label(cfg)},
    )


def status(project: Project, *, run: Run = subprocess.run) -> Result:
    cfg = project.cfg
    target = plist_path(cfg)
    loaded, text = _loaded(run, cfg) if shutil.which("launchctl") else (False, "")
    state = _field(text, "state")
    pid = _field(text, "pid")
    last_exit = _field(text, "last exit code")
    run_state = read_json(cfg.state_dir / "run.json", {}) or {}
    sessions = run_state.get("sessions", []) if run_state.get("running") else []
    lines = [
        f"service {label(cfg)}: "
        + (
            "not installed"
            if not target.exists()
            else "installed" + (", loaded" if loaded else ", not loaded")
        )
    ]
    if loaded:
        lines.append(
            f"  launchd state: {state or '?'}"
            + (f", pid {pid}" if pid else "")
            + (f", last exit code {last_exit}" if last_exit else "")
        )
    held = _lock_held(cfg)
    lines.append(
        f"  forge run for this project: {'running' if held else 'not running'}"
        + (f", {len(sessions)} session(s) in progress" if held else "")
    )
    if target.exists():
        lines.append(f"  log: {log_path(cfg)}")
    return Result(
        True,
        "\n".join(lines),
        data={
            "label": label(cfg),
            "installed": target.exists(),
            "loaded": loaded,
            "state": state,
            "pid": int(pid) if pid.isdigit() else None,
            "last_exit": last_exit,
            "running": held,
            "sessions": len(sessions),
            "plist": str(target),
            "log": str(log_path(cfg)),
        },
    )


def _field(text: str, name: str) -> str:
    match = re.search(rf"^\s*{re.escape(name)} = (.+?)\s*$", text, re.MULTILINE)
    return match.group(1) if match else ""


def register(add: Any) -> None:
    import argparse

    def handler(args: argparse.Namespace) -> Result:
        from forge import cli

        project = cli._project(args)
        if args.action == "status":
            return status(project)
        cli._human_only(args, f"service {args.action}")
        if args.action == "install":
            return install(project, start=not args.no_start)
        return uninstall(project)

    p = add("service", handler, "Start forge run at login and after a crash (launchd).")
    p.add_argument("action", choices=("install", "uninstall", "status"))
    p.add_argument("--no-start", action="store_true", help="write the agent but do not load it")
