"""``forge route``: see and change where jobs run without editing forge.toml.

This brings back ``swap.py``'s ``status``, ``set`` and ``menu``. An override
is a route the human chose by hand for a role (or for a role at one tier). It
is stored in ``.forge/state/routes.json``; the dispatcher reads that file for
every job, so a change applies from the next job and never interrupts a
running session.

Precedence, from weakest to strongest: the routing table in forge.toml; a
manual override; a detour forced by a provider that cannot be used right now
(at its usage limit, or the local model's PC is down). A manual override is
never swapped away merely because its provider is *nearly* full: only a hard
limit routes around it, and forge says so when it does.
"""

from __future__ import annotations

from typing import Any

from forge.api import Project, Result
from forge.config import ENGINES, TIERS, Config, Route
from forge.ratelimit import Limits, format_wait
from forge.records import write_json_atomic
from forge.routing import (
    SINGLE_ROLES,
    TIERED_ROLES,
    Router,
    base_route,
    load_overrides,
    overrides_path,
    table_route,
)
from forge.usage import Usage

EFFORTS = {
    "high": "high",
    "med": "medium",
    "medium": "medium",
    "low": "low",
    "xhigh": "xhigh",
    "max": "max",
}
# The effort a shortcut gets when it names none, as in swap.py.
DEFAULT_EFFORT = {
    "coder": "high",
    "reviewer": "medium",
    "judge": "medium",
    "planner": "high",
    "classifier": "low",
    "integration": "high",
    "lead": "medium",
}
SHORTCUTS: dict[str, tuple[str, str]] = {
    "claude": ("claude", ""),
    "fable": ("claude", "claude-fable-5-2"),
    "opus": ("claude", "claude-opus-5-5"),
    "sonnet": ("claude", "claude-sonnet-5-5"),
    "haiku": ("claude", "claude-haiku-5-5"),
    "freehand": ("freehand", ""),
    "codex": ("codex", ""),
    "agy": ("agy", ""),
    "gemini": ("agy", ""),
    "local": ("claude-local", ""),
}
# swap.py's seven pairings: (coder, reviewer, what it is for).
MENU: tuple[tuple[str, str, str], ...] = (
    ("codex", "agy", "codex (high) + agy (med): cross-provider workhorse"),
    ("agy", "codex", "agy (high) + codex (med): when Codex's 5-hour window is high"),
    ("sonnet", "codex", "sonnet (high) + codex (med): when Antigravity's window is high"),
    ("sonnet", "agy", "sonnet (high) + agy (med): when Codex is high and Claude has room"),
    ("codex", "sonnet", "codex (high) + sonnet (med): fast Claude review"),
    ("opus", "agy-high", "opus (high) + agy (high): heavy architecture beads"),
    ("codex", "agy-high", "codex (high) + agy (high): heavy, without Claude"),
)
ROUTE_ROLES = (*TIERED_ROLES, *SINGLE_ROLES)


class RouteError(ValueError):
    pass


def parse_spec(raw: str, role: str) -> Route:
    """A shortcut (``opus``, ``sonnet-med``, ``codex-high``, ``gemini``,
    ``local``) or ``engine:model@effort``, as a route for ``role``."""
    spec = raw.strip()
    effort = DEFAULT_EFFORT.get(role, "medium")
    if ":" in spec:
        engine, _, tail = spec.partition(":")
        model, at, given = tail.rpartition("@") if "@" in tail else (tail, "", "")
        if at:
            if given not in EFFORTS and given != "":
                raise RouteError(f"unknown effort {given!r} (use low, med, high, xhigh or max)")
            effort = EFFORTS.get(given, "")
    else:
        name, dash, level = spec.rpartition("-")
        if dash and level in EFFORTS and name in SHORTCUTS:
            spec, effort = name, EFFORTS[level]
        if spec not in SHORTCUTS:
            raise RouteError(
                f"unknown model spec {raw!r}. Use a shortcut ({', '.join(SHORTCUTS)}, with an "
                "optional -high, -med or -low) or engine:model@effort"
            )
        engine, model = SHORTCUTS[spec]
    if engine not in ENGINES:
        raise RouteError(f"unknown engine {engine!r} (use one of {', '.join(ENGINES)})")
    if engine == "freehand" and role != "coder":
        raise RouteError("freehand only supports the coder role")
    if engine == "fw" and not model:
        raise RouteError("the fw engine needs a model, for example fw:deepseek-flash-latest[1m]")
    if engine == "claude-local":
        effort = ""  # a local model takes no effort setting
    return Route(engine=engine, model=model, effort=effort)  # type: ignore[arg-type]


def parse_target(target: str) -> tuple[str, str]:
    """``coder`` or ``coder.hard`` as (role, tier or "")."""
    role, _, tier = target.partition(".")
    if role not in ROUTE_ROLES:
        raise RouteError(f"unknown role {role!r} (use one of {', '.join(ROUTE_ROLES)})")
    if tier and (role not in TIERED_ROLES or tier not in TIERS):
        raise RouteError(f"{target!r}: only coder and reviewer have tiers ({', '.join(TIERS)})")
    return role, tier


def _write(cfg: Config, overrides: dict[str, Route]) -> None:
    data = {
        key: {"engine": r.engine, "model": r.model, "effort": r.effort}
        for key, r in sorted(overrides.items())
    }
    write_json_atomic(overrides_path(cfg), data)


def set_route(project: Project, target: str, spec: str, *, dry_run: bool = False) -> Result:
    try:
        role, tier = parse_target(target)
        route = parse_spec(spec, role)
    except RouteError as exc:
        return Result.fail(str(exc), 2)
    cfg = project.cfg
    key = f"{role}.{tier}" if tier else role
    if dry_run:
        return Result(
            True,
            f"Would set {key}: {_text(route)} from the next job (nothing was changed).",
            data={"target": key, "route": _dict(route), "dry_run": True},
        )
    overrides = load_overrides(cfg)
    overrides[key] = route
    if not tier:
        # A role-wide override replaces any per-tier ones set earlier.
        for old in [k for k in overrides if k.startswith(f"{role}.")]:
            del overrides[old]
    _write(cfg, overrides)
    project.store.event("notice", text=f"route override: {key} -> {_text(route)}")
    project.store.wake()
    return Result(
        True,
        f"{key}: {_text(route)} from the next job. Running sessions are not interrupted. "
        f"Undo with: forge route clear {role}",
        data={"target": key, "route": _dict(route)},
    )


def clear(project: Project, target: str = "") -> Result:
    cfg = project.cfg
    overrides = load_overrides(cfg)
    if not target:
        removed = sorted(overrides)
        overrides = {}
    else:
        try:
            role, tier = parse_target(target)
        except RouteError as exc:
            return Result.fail(str(exc), 2)
        key = f"{role}.{tier}" if tier else role
        removed = sorted(
            k for k in overrides if k == key or (not tier and k.startswith(f"{role}."))
        )
        for k in removed:
            del overrides[k]
    _write(cfg, overrides)
    project.store.wake()
    text = f"Cleared: {', '.join(removed)}." if removed else "There was no override to clear."
    return Result(True, text + " forge.toml decides again.", data={"cleared": removed})


def apply_menu(project: Project, choice: int, *, dry_run: bool = False) -> Result:
    if not 1 <= choice <= len(MENU):
        return Result.fail(f"Pick a number from 1 to {len(MENU)}.", 2)
    coder, reviewer, what = MENU[choice - 1]
    first = set_route(project, "coder", coder, dry_run=dry_run)
    second = set_route(project, "reviewer", reviewer, dry_run=dry_run)
    if not (first.ok and second.ok):
        return first if not first.ok else second
    if dry_run:
        return Result(
            True,
            f"Preset {choice}: {what}.\n{first.message}\n{second.message}",
            data={
                "preset": choice,
                "coder": first.data["route"],
                "reviewer": second.data["route"],
                "dry_run": True,
            },
        )
    return Result(
        True,
        f"Preset {choice}: {what}. The coder and the reviewer use it on every tier from the "
        "next job. Undo with: forge route clear",
        data={"preset": choice, "coder": first.data["route"], "reviewer": second.data["route"]},
    )


def menu(project: Project) -> Result:
    lines = ["Presets (coder + reviewer, on every tier):"]
    lines += [f"  {i}) {what}" for i, (_, _, what) in enumerate(MENU, 1)]
    lines.append("Apply one with: forge route menu <number>")
    data = [
        {"number": i, "coder": c, "reviewer": r, "about": w} for i, (c, r, w) in enumerate(MENU, 1)
    ]
    return Result(True, "\n".join(lines), data={"presets": data})


def _text(route: Route) -> str:
    return route.label() + (f" @{route.effort}" if route.effort else "")


def _dict(route: Route) -> dict[str, str]:
    return {
        "engine": route.engine,
        "model": route.model,
        "effort": route.effort,
        "label": route.label(),
    }


SOURCES = {
    "config": "forge.toml",
    "adaptive": "review history",
    "override": "manual override",
    "fallback": "automatic: provider at its limit",
    "auto-swap": "automatic: provider nearly full",
    "local-down": "automatic: local model unavailable",
    "wait": "waiting",
}


def show(project: Project, *, router: Router | None = None) -> Result:
    """The route each role and tier would get right now, and why."""
    cfg = project.cfg
    usage = Usage(cfg)
    router = router or Router(
        cfg, Limits(cfg.state_dir / "limits.json"), hot=usage.hot, headroom=usage.headroom
    )
    rows: list[dict[str, Any]] = []
    targets: list[tuple[str, str]] = [(role, tier) for tier in TIERS for role in TIERED_ROLES]
    targets += [(role, "") for role in SINGLE_ROLES]
    for role, tier in targets:
        configured = table_route(cfg, role, tier or "standard")
        chosen, base_source = base_route(cfg, role, tier or "standard")
        choice = router.choose(role, tier or "standard")
        rows.append(
            {
                "role": role,
                "tier": tier,
                "route": _dict(choice.route) if choice.route else None,
                "source": choice.source,
                "source_text": SOURCES.get(choice.source, choice.source),
                "note": choice.note,
                "configured": _dict(configured),
                **({"adaptive": choice.advice} if choice.advice else {}),
                "override": _dict(chosen) if base_source == "override" else None,
            }
        )
    lines = ["Where each job runs now:"]
    for row in rows:
        name = f"{row['role']}.{row['tier']}" if row["tier"] else row["role"]
        route = row["route"]
        where = (
            f"{route['label']}{' @' + route['effort'] if route['effort'] else ''}" if route else "-"
        )
        line = f"  {name:<18} {where:<34} {row['source_text']}"
        if row["source"] not in ("config", "override"):
            line += f" ({row['note']})"
            if row["override"]:
                line += " [your override is set aside for now]"
        lines.append(line)
        if row.get("adaptive"):
            from forge.adaptive import explain

            lines.append(explain(row["adaptive"]))
    overrides = load_overrides(cfg)
    if overrides:
        lines.append(
            "Manual overrides: " + ", ".join(f"{k} = {_text(r)}" for k, r in overrides.items())
        )
    quotas = usage.status()
    known = [q for q in quotas if q["five_hour"] is not None or q["weekly"] is not None]
    limits = Limits(cfg.state_dir / "limits.json").all_active()
    if known or limits:
        lines.append("Usage:")
    for q in known:
        five = f"5-hour {q['five_hour']:.0f}%" if q["five_hour"] is not None else ""
        week = f"week {q['weekly']:.0f}%" if q["weekly"] is not None else ""
        hot = f"  <- {q['hot']}" if q["hot"] else ""
        lines.append(f"  {q['provider']:<8} {', '.join(x for x in (five, week) if x)}{hot}")
    import time

    for provider, entry in limits.items():
        left = format_wait(float(entry["until"]) - time.time())
        lines.append(f"  {provider:<8} at its limit for another {left}")
    return Result(
        True,
        "\n".join(lines),
        data={
            "routes": rows,
            "usage": quotas,
            "limits": limits,
            "overrides": {k: _dict(r) for k, r in overrides.items()},
        },
    )


def register(add: Any) -> None:
    import argparse
    import sys

    def handler(args: argparse.Namespace) -> Result:
        from forge import cli

        project = cli._project(args)
        action = args.action
        if action in (None, "show"):
            return show(project)
        cli._human_only(args, f"route {action}")
        if action == "set":
            if not (args.first and args.second):
                raise cli.UsageError("forge route set <role>[.<tier>] <spec>")
            return set_route(project, args.first, args.second, dry_run=args.dry_run)
        if action == "clear":
            return clear(project, args.first or "")
        if args.first:
            if not args.first.isdigit():
                raise cli.UsageError("forge route menu [<number>]")
            return apply_menu(project, int(args.first), dry_run=args.dry_run)
        listed = menu(project)
        if args.json or not sys.stdin.isatty():
            return listed
        print(show(project).message + "\n\n" + listed.message.rsplit("\n", 1)[0])
        answer = input(f"Choice [1-{len(MENU)}, q]: ").strip().lower()
        if answer in ("", "q"):
            return Result(True, "Nothing changed.")
        if not answer.isdigit():
            return Result.fail("Nothing changed: that is not a number.", 2)
        return apply_menu(project, int(answer), dry_run=args.dry_run)

    p = add("route", handler, "Show where jobs run, or switch models without editing forge.toml.")
    p.add_argument("action", nargs="?", choices=("show", "set", "clear", "menu"))
    p.add_argument("first", nargs="?", metavar="role-or-number")
    p.add_argument("second", nargs="?", metavar="spec")
    p.add_argument(
        "--dry-run", action="store_true", help="set, menu: show the change without making it"
    )
