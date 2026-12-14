"""The ``forge`` command: parse arguments, call the library, print the result.

No logic lives here. Every subcommand accepts ``--json`` and then prints one
JSON object, so another front end can run the same commands.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from forge import __version__, actions
from forge import config as config_mod
from forge.api import Project, Result, SessionContext
from forge.config import TIERS, ConfigError

Handler = Callable[[argparse.Namespace], Result]


def _project(args: argparse.Namespace) -> Project:
    start = Path(args.project) if getattr(args, "project", None) else None
    if start is not None:
        # A worktree's path means its project: one state folder, one lock.
        return Project.for_config(config_mod.load(config_mod.find(start, use_env=False)))
    return Project.open()


def _ctx(args: argparse.Namespace) -> SessionContext:
    ctx = SessionContext.from_env()
    if getattr(args, "as_role", None):
        if ctx.in_session:
            raise UsageError("--as is not available inside a forge session.")
        ctx.role = args.as_role
    return ctx


# What the app's planning helper may do for the person, once they have said yes
# in the chat: get work going. Answering questions, accepting work, stopping
# forge and everything else stays the person's own.
HELPER_MAY = ("assign", "plan", "tier", "followup")


def _human_only(args: argparse.Namespace, what: str) -> None:
    """Decisions belong to the human: a forge session may not make them."""
    ctx = _ctx(args)
    if ctx.role == "helper" and what.split()[0] in HELPER_MAY:
        return
    if ctx.in_session or ctx.role != "human":
        raise UsageError(
            f"`forge {what}` is the human's command and cannot be run from a forge session. "
            'If you need a decision, run: forge park "<the question>"'
        )


def _bead(args: argparse.Namespace, ctx: SessionContext) -> str:
    bead = getattr(args, "bead", None) or ctx.bead
    if not bead:
        raise UsageError("Name the bead (this is not a forge session, so there is no default).")
    return str(bead)


class UsageError(Exception):
    pass


def _text_arg(args: argparse.Namespace, name: str) -> str:
    """A text argument, or the contents of ``--<name>-file`` (``-`` is stdin)."""
    file_value = getattr(args, f"{name}_file", None)
    if file_value:
        return sys.stdin.read() if file_value == "-" else Path(file_value).read_text()
    return str(getattr(args, name, "") or "")


# ---- handlers ---------------------------------------------------------------


def cmd_handoff(args: argparse.Namespace) -> Result:
    ctx = _ctx(args)
    project = _project(args)
    role = ctx.role if ctx.role != "human" else "coder"
    return actions.handoff(
        project,
        _bead(args, ctx),
        role=role,
        cwd=Path.cwd(),
        summary=_text_arg(args, "summary"),
        session=ctx.session,
    )


def cmd_park(args: argparse.Namespace) -> Result:
    ctx = _ctx(args)
    role = ctx.role if ctx.role != "human" else "forge"
    # An agent that asks has to offer answers the person can click, or say
    # that the question has none (--open).
    asking = ctx.in_session and role in ("coder", "tester")
    project, bead_id = _project(args), _bead(args, ctx)
    result = actions.park(
        project,
        bead_id,
        args.why,
        role=role,
        cwd=Path.cwd(),
        session=ctx.session,
        options=args.option,
        pick=args.pick,
        because=args.because,
        need_answers=asking and not args.open,
    )
    if result.ok and ctx.role == "human" and not ctx.in_session:
        # Stopped by the person at the terminal: theirs to answer, not the lead's.
        from forge import lead

        lead.leave_to_human(project, bead_id)
    return result


def cmd_block(args: argparse.Namespace) -> Result:
    ctx = _ctx(args)
    role = ctx.role if ctx.role != "human" else "forge"
    return actions.block(
        _project(args),
        _bead(args, ctx),
        args.what,
        role=role,
        in_session=ctx.in_session,
        session=ctx.session,
    )


def cmd_note(args: argparse.Namespace) -> Result:
    ctx = _ctx(args)
    project = _project(args)
    actor = project.cfg.agent_name(ctx.role) if ctx.role != "human" else project.cfg.project.human
    return actions.note(project, _bead(args, ctx), args.text, actor=actor)


def cmd_discovered(args: argparse.Namespace) -> Result:
    ctx = _ctx(args)
    project = _project(args)
    actor = project.cfg.agent_name(ctx.role) if ctx.role != "human" else project.cfg.project.human
    return actions.discovered(
        project,
        _bead(args, ctx),
        args.title,
        issue_type=args.type,
        description=args.description or "",
        actor=actor,
    )


def cmd_decide(args: argparse.Namespace) -> Result:
    _human_only(args, "decide")
    outcome = "accept" if args.accept else "fix" if args.fix else "review" if args.review else None
    return actions.decide(
        _project(args), args.bead, args.text, outcome=outcome, rule=args.rule or ""
    )


def cmd_verify(args: argparse.Namespace) -> Result:
    _human_only(args, "verify")
    return actions.verify(_project(args), args.bead, args.text, failed=args.failed)


def cmd_done(args: argparse.Namespace) -> Result:
    _human_only(args, "done")
    return actions.done(_project(args), args.bead)


def cmd_tier(args: argparse.Namespace) -> Result:
    _human_only(args, "tier")
    project = _project(args)
    return actions.set_tier(project, args.bead, args.tier, by=project.cfg.project.human)


def cmd_status(args: argparse.Namespace) -> Result:
    project = _project(args)
    if getattr(args, "watch", False):
        # The queue view that redraws (queue.sh --watch): running sessions,
        # limits, the queue per role, and what each waiting bead waits for.
        from forge import watch

        args.interval = float(args.interval)
        return watch.cmd_queue(args)
    return actions.status(project)


def cmd_config(args: argparse.Namespace) -> Result:
    project = _project(args)
    cfg = project.cfg
    if args.what == "facts":
        return Result(
            True,
            config_mod.render_facts(cfg).rstrip(),
            data={"facts": config_mod.render_facts(cfg)},
        )
    import dataclasses

    data = dataclasses.asdict(cfg)
    data["primary"] = str(cfg.primary)
    if args.what == "show":
        return Result(True, json.dumps(data, indent=2), data={"config": data})
    if args.what == "get":
        # One value by its dotted key, for scripts: forge config get ship.mode
        if not args.key:
            raise UsageError("forge config get <section.key>, for example ship.mode")
        value: object = data
        for part in args.key.split("."):
            if not isinstance(value, dict) or part not in value:
                return Result.fail(f"forge.toml has no key {args.key!r}", 2)
            value = value[part]
        text = value if isinstance(value, str) else json.dumps(value)
        return Result(True, str(text), data={"key": args.key, "value": value})
    if args.what == "roles":
        from forge.routing import base_route

        rows = []
        for role in ("coder", "reviewer", "judge", "planner"):
            route, source = base_route(cfg, role, "standard")
            rows.append(
                {
                    "role": role,
                    "name": cfg.agent_name(role),
                    "route": route.label(),
                    "effort": route.effort,
                    "source": source,
                }
            )
        rows.append(
            {"role": "human", "name": cfg.project.human, "route": "", "effort": "", "source": ""}
        )
        lines = [
            f"{r['role']:<9} {r['name']:<12} {r['route']}"
            + (f" @{r['effort']}" if r["effort"] else "")
            for r in rows
        ]
        return Result(True, "\n".join(lines), data={"roles": rows})
    if args.what == "export":
        # KEY=value lines with the names project.md used, for old scripts.
        coder = cfg.routing.standard.coder
        reviewer = cfg.routing.standard.reviewer
        pairs = {
            "CODER": cfg.agents.coder,
            "REVIEWER": cfg.agents.reviewer,
            "HUMAN": cfg.project.human,
            "BEAD_PREFIX": cfg.project.bead_prefix,
            "SHIP_MODE": cfg.ship.mode,
            "GITHUB_ACCOUNT": cfg.ship.github_account,
            "PRIMARY": str(cfg.primary),
            "CODER_ENGINE": coder.engine,
            "CODER_MODEL": coder.model,
            "REVIEWER_ENGINE": reviewer.engine,
            "REVIEWER_MODEL": reviewer.model,
            "CODER_WORKTREE": str(cfg.coder_worktrees()[0]),
            "REVIEWER_WORKTREE": str(cfg.reviewer_worktree()),
        }
        return Result(True, "\n".join(f"{k}={v}" for k, v in pairs.items()), data={"export": pairs})
    capacity = f"{cfg.slots.coder_limit} coder slots"
    if cfg.slots.dynamic or cfg.slots.reviewer > 1:
        capacity += f" and {cfg.slots.reviewer_limit} review slots"
    if cfg.slots.dynamic:
        capacity = f"dynamic, up to {capacity}"
    return Result(
        True,
        f"{cfg.primary / config_mod.CONFIG_NAME}: ok ({cfg.project.name}, ship mode "
        f"{cfg.ship.mode}, {capacity})",
        data={"path": str(cfg.primary / config_mod.CONFIG_NAME)},
    )


# ---- parser -----------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="print one JSON object")
    common.add_argument(
        "--project", metavar="DIR", help="the primary checkout (default: found from the cwd)"
    )
    common.add_argument("--as", dest="as_role", metavar="ROLE", help=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(
        prog="forge",
        description="Plan, code, review, judge and ship work through beads.",
    )
    parser.add_argument("--version", action="version", version=f"forge {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    def add(name: str, handler: Handler, help: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help, description=help, parents=[common])
        p.set_defaults(handler=handler)
        return p

    p = add("handoff", cmd_handoff, "Coder: run the gate and hand the bead on for review.")
    p.add_argument("bead", nargs="?")
    p.add_argument("--summary", default="", help="what changed and why, in a few lines")
    p.add_argument("--summary-file", help="read the summary from a file (- for stdin)")

    p = add("park", cmd_park, "Stop work on a bead and ask the human, with the reason.")
    p.add_argument("why")
    p.add_argument("--bead")
    p.add_argument(
        "--option",
        action="append",
        default=[],
        metavar="ANSWER",
        help="an answer the person can pick (give two to four)",
    )
    p.add_argument("--pick", type=int, default=0, metavar="N", help="the answer you would pick")
    p.add_argument("--because", default="", help="why you would pick it, in a sentence")
    p.add_argument("--open", action="store_true", help="the question has no fixed answers")

    p = add("block", cmd_block, "Report that the base branch itself fails the gate.")
    p.add_argument("what")
    p.add_argument("--bead")

    p = add("note", cmd_note, "Append a note to a bead.")
    p.add_argument("text")
    p.add_argument("--bead")

    p = add("discovered", cmd_discovered, "File work you found but should not do in this bead.")
    p.add_argument("title")
    p.add_argument("--type", default="task")
    p.add_argument("--description")
    p.add_argument("--bead")

    p = add("decide", cmd_decide, "Human: decide an escalated or parked bead.")
    p.add_argument("bead")
    p.add_argument("text")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--accept", action="store_true", help="accept the work as it is")
    group.add_argument("--fix", action="store_true", help="send it to the coder")
    group.add_argument("--review", action="store_true", help="run the review again")
    p.add_argument("--rule", help="the short rule to add to the precedents (default: the text)")

    p = add("verify", cmd_verify, "Human: record a prototype or validation result.")
    p.add_argument("bead")
    p.add_argument("text", help="short observation without sensitive data")
    p.add_argument("--failed", action="store_true", help="keep dependent work waiting")

    p = add("done", cmd_done, "Human: mark a merged bead as accepted.")
    p.add_argument("bead")

    p = add("tier", cmd_tier, "Set a bead's difficulty tier.")
    p.add_argument("bead")
    p.add_argument("tier", choices=TIERS)

    p = add("status", cmd_status, "Show every open bead, grouped by who it waits on.")
    p.add_argument("--watch", action="store_true", help="redraw every few seconds, with sessions")
    p.add_argument("--interval", default="5", help="seconds between redraws (default 5)")

    p = add("config", cmd_config, "Check or show forge.toml.")
    p.add_argument(
        "what",
        nargs="?",
        default="check",
        choices=("check", "show", "facts", "get", "roles", "export"),
    )
    p.add_argument("key", nargs="?", help="get: a dotted key such as ship.mode")

    from forge import cli_more

    cli_more.register(add)
    return parser


def emit(result: Result, as_json: bool) -> int:
    if as_json:
        print(json.dumps(result.to_json(), indent=2, default=str))
    elif result.message:
        print(result.message, file=sys.stdout if result.ok else sys.stderr)
    code = result.code if not result.ok else 0
    return code if code or result.ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "handler", None):
        parser.print_help()
        return 2
    as_json = bool(getattr(args, "json", False))
    try:
        result = actions.safe(args.handler, args)
    except UsageError as exc:
        result = Result.fail(str(exc), 2)
    except ConfigError as exc:
        result = Result.fail(str(exc), 2)
    except OSError as exc:
        result = Result.fail(f"{exc.strerror or exc}: {exc.filename or ''}".rstrip(": "), 1)
    except KeyboardInterrupt:
        return 130
    return emit(result, as_json)


if __name__ == "__main__":
    sys.exit(main())
