"""``forge doctor``: independent checks of the tools and settings forge relies on.

Each check is ``{name, ok, detail, fix, required}``. A failing check that is
not required is a warning. Nothing here prints a token, and nothing changes
the project except creating the session ``forge`` shim.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from forge import config as config_mod
from forge import engines, env, gitops, remote, routing, sandbox
from forge.api import Project, Result
from forge.config import Config, ConfigError
from forge.setup import update

Check = dict[str, Any]
# Tools that are not started to ask their version: the first two have no such
# option, and every start of agy signs in to the account (a notice each time).
NO_VERSION = ("herdr-app", "caffeinate", "agy")
ENGINE_TOOL = {
    "claude": "claude",
    "claude-local": "claude",
    "fw": "fw",
    "freehand": "uvx",
    "codex": "codex",
    "agy": "agy",
}


def _check(name: str, ok: bool, detail: str = "", fix: str = "", required: bool = True) -> Check:
    return {
        "name": name,
        "ok": ok,
        "detail": detail,
        "fix": "" if ok else fix,
        "required": required,
    }


def _version(binary: str) -> str:
    try:
        proc = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return "version unknown"
    lines = ((proc.stdout or "") + (proc.stderr or "")).strip().splitlines()
    return lines[0][:80] if lines else "version unknown"


def _used_engines(cfg: Config) -> set[str]:
    return {route.engine for _, route in config_mod._all_routes(cfg)}


def required_tools(cfg: Config | None) -> set[str]:
    required = {"git", "uv", "bd"}
    if cfg is not None:
        if cfg.ship.mode == "pr":
            required.add("gh")
        required.update(ENGINE_TOOL[engine] for engine in _used_engines(cfg))
    return required


def tool_checks(cfg: Config | None) -> list[Check]:
    used = _used_engines(cfg) if cfg else set()
    required = required_tools(cfg)
    optional = ["gh", "claude", "codex", "agy", "fw", "herdr-app", "caffeinate"]
    if "freehand" in used:
        optional.append("uvx")
    bins = {
        "uvx": cfg.engines.freehand.bin if cfg else "uvx",
        "claude": cfg.engines.claude.bin if cfg else "claude",
        "codex": cfg.engines.codex.bin if cfg else "codex",
        "agy": cfg.engines.agy.bin if cfg else "agy",
        "fw": cfg.engines.fw.bin if cfg else "fw",
    }
    checks: list[Check] = []
    for tool in [*sorted(required & {"git", "uv", "bd"}), *optional]:
        binary = bins.get(tool, tool) or tool
        is_required = tool in required
        found = shutil.which(binary)
        name = f"tool {tool}"
        if found:
            # herdr-app and caffeinate are not asked for a version: they may start things.
            shown = found if tool in NO_VERSION else f"{found} ({_version(binary)})"
            checks.append(_check(name, True, shown, required=is_required))
        elif is_required:
            checks.append(_check(name, False, "not found on PATH", f"install {tool}"))
        else:
            checks.append(_check(name, True, "not installed (not needed here)", required=False))
    return checks


def _tcheck(cfg: Config, online: bool) -> Check:
    """Telegram: the variables, and with ``online`` a getMe call."""
    t = cfg.telegram
    if not t.enabled:
        return _check("telegram", True, "disabled in forge.toml", required=False)
    # The sender id is optional: it defaults to the chat id (a private chat).
    names = (t.token_env, t.chat_id_env)
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        return _check(
            "telegram",
            False,
            f"not set: {', '.join(missing)}",
            f"export {missing[0]} (and the others) in the shell that runs forge run",
            required=False,
        )
    try:
        from forge.telegram.notify import Notifier
    except ImportError:
        return _check(
            "telegram",
            True,
            "variables are set; the forge telegram module is not installed",
            required=False,
        )
    if not online:
        return _check(
            "telegram", True, "variables are set (use --online to call getMe)", required=False
        )
    # Through the notifier, which never lets the token into a message.
    try:
        ok, detail = Notifier(cfg).check()
    except Exception as exc:  # noqa: BLE001 - whatever it is, its text may hold the URL
        ok, detail = False, f"getMe failed ({type(exc).__name__})"
    return _check("telegram", ok, detail, "check the bot token and the network", required=False)


def _tracker_check(cfg: Config) -> list[Check]:
    checks: list[Check] = []
    try:
        count = len(Project.for_config(cfg).tracker.list())
        checks.append(_check("bd", True, f"reachable, {count} open bead(s)"))
    except Exception as exc:
        checks.append(
            _check(
                "bd",
                False,
                str(exc).strip()[:200] or type(exc).__name__,
                "run bd init, or bd doctor",
            )
        )
    beads = cfg.primary / ".beads"
    if beads.exists():
        mode = stat.S_IMODE(beads.stat().st_mode)
        if mode & 0o077:
            checks.append(
                _check(
                    ".beads permissions",
                    False,
                    f"mode is {mode:04o}, others can read the database",
                    f"chmod 700 {beads}",
                    required=False,
                )
            )
        else:
            checks.append(_check(".beads permissions", True, f"mode {mode:04o}", required=False))
    return checks


def _git_checks(cfg: Config) -> list[Check]:
    checks: list[Check] = []
    if not gitops.is_repo(cfg.primary):
        return [
            _check("git repository", False, f"{cfg.primary} is not a git repository", "forge init")
        ]
    known = {w.path: w for w in gitops.worktrees(cfg.primary)}
    expected = {
        **{f"coder worktree {i + 1}": p for i, p in enumerate(cfg.coder_worktrees())},
        **{
            ("reviewer worktree" if i == 1 else f"reviewer worktree {i}"): path
            for i, path in enumerate(cfg.reviewer_worktrees(), 1)
        },
        "merge worktree": cfg.merge_worktree(),
    }
    for name, path in expected.items():
        if path.resolve() in known:
            checks.append(_check(name, True, str(path)))
        elif path.exists():
            checks.append(
                _check(
                    name,
                    False,
                    f"{path} is not a worktree of this repository",
                    f"move {path} away, then forge update",
                )
            )
        else:
            checks.append(_check(name, False, f"{path} is missing", "forge update"))
    branch = gitops.current_branch(cfg.primary)
    dirty = gitops.dirty_files(cfg.primary)
    if branch != cfg.project.base:
        checks.append(
            _check(
                "primary checkout",
                False,
                f"on '{branch}', not {cfg.project.base}",
                f"git -C {cfg.primary} switch {cfg.project.base}",
                required=False,
            )
        )
    elif dirty:
        checks.append(
            _check(
                "primary checkout",
                False,
                f"{len(dirty)} changed file(s): {', '.join(dirty[:3])}",
                "commit or discard them; merges need a clean primary checkout",
                required=False,
            )
        )
    else:
        checks.append(_check("primary checkout", True, f"on {branch}, clean", required=False))
    return checks


def _remote_check(cfg: Config) -> Check | None:
    if cfg.ship.mode != "pr":
        return None
    try:
        remote.pin_account(cfg)  # the token is dropped here, never shown
    except remote.RemoteError as exc:
        return _check(
            "github account", False, str(exc), f"gh auth login as {cfg.ship.github_account}"
        )
    return _check("github account", True, f"gh has a token for {cfg.ship.github_account}")


def _engine_checks(cfg: Config) -> list[Check]:
    checks: list[Check] = []
    used = _used_engines(cfg)
    if "claude-local" in used:
        up, detail = routing.local_health(cfg)
        checks.append(
            _check(
                "local engine",
                up,
                detail if not up else f"{cfg.local.base_url} has {cfg.local.model}",
                "start the tunnel to the PC and Ollama"
                + (f" ({cfg.local.connect_command})" if cfg.local.connect_command else ""),
                required=False,
            )
        )
        cdir = Path(os.path.expanduser(cfg.local.config_dir))
        checks.append(
            _check("local config dir", cdir.is_dir(), str(cdir), f"mkdir {cdir}", required=False)
        )
    if "fw" in used:
        seen: set[str] = set()
        for _, route in config_mod._all_routes(cfg):
            if route.engine != "fw" or route.model in seen:
                continue
            seen.add(route.model)
            problem = engines.get("fw").preflight(cfg, route)
            checks.append(
                _check(
                    f"fw {route.model}", not problem, problem or "fw --check passed", "fw --check"
                )
            )
    off = sorted(e for e in used if cfg.engines.get(e).sandbox == "off")
    if off:
        checks.append(
            _check(
                "sandbox",
                False,
                f"the sandbox is off for: {', '.join(off)}",
                'set sandbox = "on" under [engines.<name>] in forge.toml',
                required=False,
            )
        )
    else:
        checks.append(_check("sandbox", True, "on for every engine in use", required=False))
    return checks


def _misc_checks(cfg: Config, online: bool) -> list[Check]:
    checks: list[Check] = [_tcheck(cfg, online)]
    names = env.secrets_in(os.environ)
    if names:
        checks.append(
            _check(
                "secrets in this shell",
                False,
                f"{len(names)} secret-looking variable(s), kept out of sessions: "
                f"{', '.join(names)}",
                "nothing to do; forge strips them. Unset them to silence this",
                required=False,
            )
        )
    else:
        checks.append(_check("secrets in this shell", True, "none found", required=False))
    drift = update.drift(cfg)
    checks.append(
        _check(
            "drift",
            not drift,
            "; ".join(drift) or "setup is current",
            "forge update",
            required=False,
        )
    )
    try:
        shim = sandbox.ensure_shim(cfg.state_dir)
        checks.append(_check("session shim", True, str(shim / "forge")))
    except OSError as exc:
        checks.append(_check("session shim", False, str(exc), f"make {cfg.state_dir} writable"))
    try:
        rows = update_usage(cfg)
        checks.append(_check("usage sources", True, rows, required=False))
    except Exception as exc:
        checks.append(
            _check(
                "usage sources",
                False,
                f"unreadable: {exc}",
                "see forge.toml [paths]",
                required=False,
            )
        )
    return checks


def update_usage(cfg: Config) -> str:
    from forge.usage import Usage

    parts = []
    used = _used_engines(cfg)
    providers = tuple(
        p
        for p, engines_ in (
            ("claude", {"claude", "claude-local"}),
            ("codex", {"codex"}),
            ("agy", {"agy"}),
        )
        if used & engines_
    )
    for row in Usage(cfg).status(providers):
        five, week = row.get("five_hour"), row.get("weekly")
        known = [f"{v:.0f}% {w}" for v, w in ((five, "5h"), (week, "week")) if v is not None]
        parts.append(f"{row['provider']}: {', '.join(known) or 'no reading'}")
    return "; ".join(parts)


def doctor(target: Config | Path | str, *, online: bool = False) -> Result:
    cfg: Config | None = None
    config_check: Check
    if isinstance(target, Config):
        cfg = target
    else:
        path = Path(target)
        path = path if path.suffix == ".toml" else path / config_mod.CONFIG_NAME
        try:
            cfg = config_mod.load(path)
        except ConfigError as exc:
            config_check = _check(
                "forge.toml",
                False,
                "; ".join(exc.errors)[:300],
                "edit forge.toml, then forge config check",
            )
    if cfg is not None:
        config_check = _check("forge.toml", True, f"{cfg.project.name}, ship mode {cfg.ship.mode}")
    checks = [config_check, *tool_checks(cfg)]
    if cfg is not None:
        steps: list[Callable[[], list[Check]]] = [
            lambda: _tracker_check(cfg),
            lambda: _git_checks(cfg),
            lambda: [c for c in [_remote_check(cfg)] if c],
            lambda: _engine_checks(cfg),
            lambda: _misc_checks(cfg, online),
        ]
        for step in steps:
            try:
                checks.extend(step())
            except Exception as exc:  # one broken check must not hide the others
                checks.append(
                    _check(
                        "doctor",
                        False,
                        f"a check crashed: {type(exc).__name__}: {exc}",
                        "report this",
                    )
                )
    failed = [c for c in checks if not c["ok"] and c["required"]]
    warned = [c for c in checks if not c["ok"] and not c["required"]]
    lines = []
    for c in checks:
        mark = "ok  " if c["ok"] else ("FAIL" if c["required"] else "warn")
        lines.append(f"{mark} {c['name']}: {c['detail']}")
        if not c["ok"] and c["fix"]:
            lines.append(f"       fix: {c['fix']}")
    summary = f"{len(failed)} problem(s), {len(warned)} warning(s)"
    message = "\n".join([*lines, summary])
    data = {"checks": checks, "failed": len(failed), "warnings": len(warned)}
    return Result(not failed, message, 0 if not failed else 1, data)
