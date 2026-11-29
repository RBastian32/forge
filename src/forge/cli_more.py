"""Subcommands added by later parts of forge (run, findings, plan, watch, ...).

Kept apart from ``cli.py`` so that the state commands, which agents run many
times per bead, import as little as possible. Each handler imports what it
needs when it is called.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from forge.api import Result


def _read_json_arg(path: str) -> Any:
    text = sys.stdin.read() if path == "-" else Path(path).read_text()
    from forge.engines.base import extract_json

    value = extract_json(text)
    if value is None:
        raise ValueError(f"{path} does not contain JSON")
    return value


def cmd_run(args: argparse.Namespace) -> Result:
    import threading

    from forge import cli
    from forge.dispatcher import AlreadyRunning, Dispatcher
    from forge.remote import RemoteError
    from forge.telegram.notify import Notifier
    from forge.telegram.reply import Replies

    project = cli._project(args)
    cfg = project.cfg

    def title(bead_id: str) -> str:
        try:
            return project.tracker.show(bead_id).title
        except Exception:  # noqa: BLE001 - a title is a nicety
            return ""

    notifier = Notifier(cfg, title=title)

    from forge.telegram.outbox import Outbox

    # Messages are sent from their own thread: a slow or unreachable Telegram
    # must never hold up the loop.
    outbox = Outbox(notifier)
    dispatcher = Dispatcher(project, notify=outbox.send, report=outbox.report)
    dispatcher.log(f"notifications {'on' if notifier.enabled else 'off'}")
    stop_replies = threading.Event()
    if notifier.enabled and not args.once:
        # Replies to decision messages become decisions. A second reader for
        # the same bot simply does not start (single-reader lock).
        threading.Thread(
            target=Replies(project, notifier).run,
            args=(stop_replies,),
            daemon=True,
            name="telegram-replies",
        ).start()
    if not args.once:
        dispatcher.install_signals()
    code = 1
    try:
        code = dispatcher.run(once=args.once, max_sessions=args.max_sessions)
    except AlreadyRunning as exc:
        if args.service:
            # Started by launchd while a forge run you started by hand holds
            # the project: leave cleanly, so that launchd does not start it
            # again every 30 seconds.
            code = 0
            return Result(True, f"{exc} The service leaves it alone.", data={"sessions": 0})
        return Result.fail(str(exc), 1)
    except RemoteError as exc:
        return Result.fail(str(exc), 1)
    finally:
        stop_replies.set()
        if not args.once:
            outbox.send(f"forge run stopped for {cfg.project.name} (exit {code})")
        outbox.close()
    if code:
        return Result.fail("forge run stopped.", code, sessions=dispatcher.sessions_started)
    return Result(True, "", data={"sessions": dispatcher.sessions_started})


def cmd_findings(args: argparse.Namespace) -> Result:
    from forge import cli, review

    ctx = cli._ctx(args)
    project = cli._project(args)
    if args.action == "list":
        return review.findings_list(project, args.target or cli._bead(args, ctx))
    if not args.target:
        raise cli.UsageError("forge findings submit <file>")
    try:
        data = _read_json_arg(args.target)
    except (OSError, ValueError) as exc:
        return Result.fail(f"Cannot read the findings: {exc}", 2)
    if ctx.role not in ("reviewer", "human"):
        return Result.fail(f"The {ctx.role} cannot submit review findings.", 2)
    return review.submit_findings(
        project, cli._bead(args, ctx), data, reviewer=ctx.role, session=ctx.session
    )


def cmd_rulings(args: argparse.Namespace) -> Result:
    from forge import cli, review

    ctx = cli._ctx(args)
    if ctx.role not in ("judge", "human"):
        return Result.fail(f"The {ctx.role} cannot submit rulings.", 2)
    try:
        data = _read_json_arg(args.file)
    except (OSError, ValueError) as exc:
        return Result.fail(f"Cannot read the rulings: {exc}", 2)
    return review.submit_rulings(
        cli._project(args), cli._bead(args, ctx), data, session=ctx.session
    )


def cmd_dispute(args: argparse.Namespace) -> Result:
    from forge import cli, review

    ctx = cli._ctx(args)
    project = cli._project(args)
    actor = project.cfg.agent_name(ctx.role) if ctx.role != "human" else project.cfg.project.human
    return review.dispute(project, cli._bead(args, ctx), args.finding, args.why, actor=actor)


def cmd_followup(args: argparse.Namespace) -> Result:
    from forge import cli, review

    cli._human_only(args, "followup")
    return review.follow_up(cli._project(args), args.bead, args.finding)


def cmd_prompt(args: argparse.Namespace) -> Result:
    """Print the prompt a session for this bead would get (no session starts)."""
    from forge import actions, brief, cli

    project = cli._project(args)
    bead = project.tracker.show(args.bead)
    ctx = brief.Context(
        role=args.role, tier=actions.tier_of(bead), base=actions.base_of(project, bead)
    )
    text = brief.build(project, bead, ctx)
    return Result(True, text.rstrip(), data={"prompt": text, "bytes": len(text.encode())})


PLAN_ACTIONS = ("show", "approve", "reject", "submit")


def cmd_plan(args: argparse.Namespace) -> Result:
    from forge import cli, planner

    ctx = cli._ctx(args)
    project = cli._project(args)
    if args.first not in PLAN_ACTIONS:
        cli._human_only(args, "plan")
        return planner.request(project, args.first)
    action = args.first
    if action == "submit":
        if ctx.role not in ("planner", "human"):
            return Result.fail(f"The {ctx.role} cannot submit a plan.", 2)
        if not args.second:
            raise cli.UsageError("forge plan submit <file>")
        try:
            data = _read_json_arg(args.second)
        except (OSError, ValueError) as exc:
            return Result.fail(f"Cannot read the plan: {exc}", 2)
        return planner.submit(project, args.bead or ctx.bead, data, session=ctx.session)
    if not args.second:
        raise cli.UsageError(f"forge plan {action} <epic>")
    if action == "show":
        return planner.show(project, args.second)
    cli._human_only(args, f"plan {action}")
    if action == "approve":
        return planner.approve(project, args.second)
    return planner.reject(project, args.second, args.text or "")


def cmd_precedents(args: argparse.Namespace) -> Result:
    from forge import cli, precedents

    project = cli._project(args)
    cfg = project.cfg
    if args.action == "add":
        cli._human_only(args, "precedents add")
        if not args.rule:
            raise cli.UsageError('forge precedents add "<rule>"')
        line = precedents.append(cfg, args.rule)
        return Result(True, line or "That rule is already there.", data={"added": line})
    if args.action == "seed":
        cli._human_only(args, "precedents seed")
        existed = cfg.precedents_path.exists()
        path = precedents.ensure(cfg)
        text = f"{path} already exists; left as it is." if existed else f"Wrote {path}."
        return Result(True, text, data={"path": str(path), "created": not existed})
    rules = precedents.rules(cfg)
    text = precedents.load(cfg) or (
        "No precedents yet. `forge precedents seed` writes the rules shipped with forge."
    )
    return Result(True, text, data={"rules": rules, "path": str(cfg.precedents_path)})


def register(add: Any) -> None:
    """Register the remaining subcommands on the parser."""
    p = add("run", cmd_run, "Run the dispatcher: start sessions for this project's beads.")
    p.add_argument(
        "--once",
        action="store_true",
        help="stop when nothing is running and nothing can be started",
    )
    p.add_argument(
        "--max-sessions",
        type=int,
        default=0,
        metavar="N",
        help="start at most N sessions, then finish the running ones",
    )
    p.add_argument(
        "--service",
        action="store_true",
        help="started by launchd: exit cleanly if a forge run already holds the project",
    )

    p = add(
        "findings", cmd_findings, "Reviewer: submit findings. Human: list the non-blocking ones."
    )
    p.add_argument("action", choices=("submit", "list"))
    p.add_argument("target", nargs="?", help="submit: the JSON file (- for stdin); list: the bead")
    p.add_argument("--bead")

    p = add("rulings", cmd_rulings, "Judge: submit rulings on the proposed findings.")
    p.add_argument("action", choices=("submit",))
    p.add_argument("file")
    p.add_argument("--bead")

    p = add("dispute", cmd_dispute, "Coder: say why a confirmed finding is wrong.")
    p.add_argument("finding")
    p.add_argument("why")
    p.add_argument("--bead")

    p = add("followup", cmd_followup, "Human: turn a non-blocking finding into a bead.")
    p.add_argument("bead")
    p.add_argument("finding")

    p = add(
        "plan",
        cmd_plan,
        "Plan an epic: `forge plan <epic>`, then `forge plan show|approve|reject <epic>`.",
    )
    p.add_argument(
        "first", metavar="epic-or-action", help="an epic id, or show/approve/reject/submit"
    )
    p.add_argument("second", nargs="?", metavar="epic-or-file")
    p.add_argument("text", nargs="?", help="reject: what to change")
    p.add_argument("--bead")

    p = add("precedents", cmd_precedents, "Show or add to the rules the judge follows.")
    p.add_argument("action", nargs="?", default="show", choices=("show", "add", "seed"))
    p.add_argument("rule", nargs="?")

    from forge import evaljudge, eventscli, routes, service, skillcli, stats, watch
    from forge.setup import cli as setup_cli
    from forge.setup import layoutcli
    from forge.telegram import cli as telegram_cli

    telegram_cli.register(add)
    evaljudge.register(add)
    routes.register(add)
    watch.register(add)  # "watch" and "queue"
    stats.register(add)
    eventscli.register(add)
    setup_cli.register(add)  # "init", "update", "doctor"
    layoutcli.register(add)  # "layout", "migrate"
    service.register(add)
    skillcli.register(add)
    from forge import flaky, lessons, speccheck

    flaky.register(add)
    speccheck.register(add)  # "assign" and "spec"
    lessons.register(add)

    p = add("prompt", cmd_prompt, "Show the prompt a session for a bead would get.")
    p.add_argument("bead")
    p.add_argument(
        "--role",
        default="coder",
        choices=("coder", "reviewer", "judge", "classifier", "planner"),
    )
