"""What a session may touch: its settings file and its environment.

Sessions run unattended, so permission prompts are off. What replaces them is
confinement: the engine's sandbox limits shell commands to the worktree plus
the few shared directories a session really needs, deny rules keep the file
tools away from keys and configuration, and the environment carries no tokens.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from forge import gitops
from forge.config import Config
from forge.env import clean_env

# The file tools may not read or change these, in any permission mode.
DENY_EDIT = (
    "~/.ssh/**",
    "~/.claude/**",
    "~/.claude-local/**",
    "~/.codex/**",
    "~/.config/**",
    "~/.zshrc",
    "~/.zprofile",
    "~/.bashrc",
    "~/.bash_profile",
    "~/.profile",
    "~/.gitconfig",
    "~/.local/bin/**",
    "~/Library/LaunchAgents/**",
)
DENY_READ = ("~/.ssh/**", "~/.config/gh/**", "~/.netrc", "~/.aws/**")
DEFAULT_DOMAINS = ("pypi.org", "files.pythonhosted.org")


def write_roots(cfg: Config, cwd: Path) -> list[Path]:
    """Directories outside the worktree a session must be able to write:
    the shared git directory (commits), the bd database and forge's state
    (the ``forge`` commands), and the uv cache (``uv run``)."""
    # bd takes a lock file beside its database; without it every bd command in
    # a session warned that it ran unlocked (seen on the first real trial).
    roots = [cfg.primary / ".beads", cfg.primary / ".beads.gate.lock", cfg.state_dir]
    if gitops.is_repo(cwd):
        roots.insert(0, gitops.common_dir(cwd))
    uv_cache = os.environ.get("UV_CACHE_DIR") or str(Path.home() / ".cache" / "uv")
    roots.append(Path(uv_cache))
    roots += [Path(os.path.expanduser(p)) for p in cfg.sandbox.extra_write]
    seen: list[Path] = []
    for root in roots:
        if root not in seen:
            seen.append(root)
    return seen


def codex_write_roots(cfg: Config, cwd: Path) -> list[Path]:
    """The writable directories for a Codex session.

    Codex's sandbox refuses a writable root that is itself a ``.git`` folder
    (seen on a real run: a Codex coder wrote the code and could not commit it,
    "Unable to create .../index.lock: Operation not permitted"). It accepts the
    folders inside it, so the shared git directory is given as the parts a
    commit writes: the worktree's own git folder, the objects, the refs and
    the logs.
    """
    roots = write_roots(cfg, cwd)
    if not gitops.is_repo(cwd):
        return roots
    common = gitops.common_dir(cwd)
    own = Path(gitops.out(cwd, "rev-parse", "--absolute-git-dir"))
    parts = [own, common / "objects", common / "refs", common / "logs"]
    out: list[Path] = []
    for root in roots:
        for item in parts if root == common else [root]:
            if item not in out:
                out.append(item)
    return out


def claude_settings(cfg: Config, cwd: Path, *, sandbox: bool = True) -> dict[str, Any]:
    """The settings passed to a Claude Code session with ``--settings``."""
    primary_toml = cfg.primary / "forge.toml"
    deny = [f"Edit({p})" for p in DENY_EDIT] + [f"Read({p})" for p in DENY_READ]
    # An absolute path in a permission rule starts with two slashes.
    deny.append(f"Edit(/{primary_toml})")
    settings: dict[str, Any] = {
        "disableAllHooks": True,
        "permissions": {"deny": deny},
    }
    if sandbox:
        settings["permissions"]["blockWritesOutsideWorkingDirectories"] = True
        settings["permissions"]["additionalDirectories"] = [str(cfg.state_dir)]
        settings["sandbox"] = {
            "enabled": True,
            "allowUnsandboxedCommands": False,
            "autoAllowBashIfSandboxed": True,
            "filesystem": {
                "allowWrite": [str(p) for p in write_roots(cfg, cwd)],
                "denyRead": ["~/.ssh", "~/.config/gh", "~/.netrc", "~/.aws"],
            },
            "network": {
                "allowedDomains": [*DEFAULT_DOMAINS, *cfg.sandbox.allowed_domains],
                "allowLocalBinding": True,
            },
        }
    return settings


def session_env(
    cfg: Config,
    *,
    role: str,
    bead: str,
    session_id: str,
    worktree: Path,
    shim_dir: Path | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """The environment of a session: scrubbed, plus forge's own variables.

    ``GH_TOKEN`` is added only when the project asks for it in pr mode.
    """
    add = {
        "FORGE_PROJECT": str(cfg.primary),
        "FORGE_ROLE": role,
        "FORGE_BEAD": bead,
        "FORGE_SESSION": session_id,
        "FORGE_WORKTREE": str(worktree),
        "BEADS_ACTOR": cfg.agent_name(role),
    }
    env = clean_env(extra_pass=cfg.sandbox.env_pass)
    env = {k: v for k, v in env.items() if not k.startswith("FORGE_")}
    env.update(add)
    if shim_dir is not None:
        env["PATH"] = f"{shim_dir}{os.pathsep}{env.get('PATH', '')}"
    if cfg.ship.mode == "pr" and cfg.ship.pass_gh_token and os.environ.get("GH_TOKEN"):
        env["GH_TOKEN"] = os.environ["GH_TOKEN"]
    if extra:
        env.update(extra)
    return env


def ensure_shim(state_dir: Path) -> Path:
    """A ``forge`` command for sessions that runs this same installation.

    Sessions run in other projects' worktrees, where ``forge`` may not be on
    PATH or may be another version; the shim removes the doubt.
    """
    import sys

    shim_dir = state_dir / "bin"
    shim_dir.mkdir(parents=True, exist_ok=True)
    shim = shim_dir / "forge"
    body = f'#!/bin/sh\nexec "{sys.executable}" -m forge "$@"\n'
    if not shim.exists() or shim.read_text() != body:
        shim.write_text(body)
        shim.chmod(0o755)
    return shim_dir
