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

    from forge import cli, desktop
    from forge.dispatcher import AlreadyRunning, Dispatcher
    from forge.remote import RemoteError
    from forge.telegram.notify import Notifier
    from forge.telegram.reply import Replies

    project = cli._project(args)
    cfg = project.cfg
    if args.dry_run:
        # Nothing starts and nothing changes: what would run, where, and a cost
        # forecast from this project's own history.
        from forge import forecast

        jobs = Dispatcher(project, log=lambda text: None).preview()
        result = forecast.forecast(project, jobs)
        lines = [f"{len(jobs)} job(s) would be considered (nothing was started):"]
        for job in jobs:
            where = f"{job['label']}{' @' + job['effort'] if job['effort'] else ''}"
            state = f"waits: {job['wait']}" if job["wait"] else f"starts in {job['slot']}"
            lines.append(
                f"  {job['bead']:<14} {job['kind']:<8} tier {job['tier']:<8} {where:<32} {state}"
            )
            if job["note"] and not job["wait"]:
                # Not the configured route: say why (a limit, a full window, an override).
                lines.append(f"  {'':<14} {job['source']}: {job['note']}")
        result.message = "\n".join(lines) + ("\n\n" + result.message if result.message else "")
        result.data["jobs"] = jobs
        return result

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

    def send(text: str, sound: bool = False, bead: str = "") -> None:
        outbox.send(text, sound=sound, bead=bead)
        if sound and project.cfg.notices.desktop:
            desktop.show(f"forge: {project.cfg.project.name}", text)

    dispatcher = Dispatcher(project, notify=send, report=outbox.report)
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
    if code == 130 and args.service:
        # Stopped on purpose (forge stop --force, a logout): a clean exit, so
        # that launchd does not start it again half a minute later.
        return Result(True, "forge run stopped.", data={"sessions": dispatcher.sessions_started})
    if code:
        return Result.fail("forge run stopped.", code, sessions=dispatcher.sessions_started)
    return Result(True, "", data={"sessions": dispatcher.sessions_started})


def cmd_stop(args: argparse.Namespace) -> Result:
    """swap.py's ``stop``: without --force forge finishes what is running and
    then exits (a drain); with it, the dispatcher is told to stop now, which
    interrupts the sessions the way Ctrl-C does."""
    import os
    import signal

    from forge import cli, control

    cli._human_only(args, "stop")
    project = cli._project(args)
    if not args.force:
        result = control.drain(project)
        result.message += " Use `forge stop --force` to interrupt the running sessions."
        return result
    from forge import service

    lock = project.cfg.state_dir / "run.lock"
    # The pid in the file is only believed while a forge run holds the lock: a
    # number left by a run that died belongs, sooner or later, to another process.
    if not service._lock_held(project.cfg):
        return Result.fail("forge run is not running for this project.", 1)
    try:
        pid = int(lock.read_text().strip())
    except (OSError, ValueError):
        return Result.fail("forge run does not seem to be running for this project.", 1)
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return Result.fail("forge run is not running (its last process is gone).", 1)
    except PermissionError:
        return Result.fail(f"forge run (pid {pid}) belongs to another user.", 1)
    return Result(
        True,
        f"Told forge run (pid {pid}) to stop; its sessions are interrupted.",
        data={"pid": pid},
    )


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
    project = cli._project(args)
    result = review.follow_up(project, args.bead, args.finding)
    created = str(result.data.get("created") or "") if result.ok else ""
    if created:
        # Asked for by the person: the lead neither starts nor closes it.
        from forge import lead

        lead.leave_to_human(project, created)
    return result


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


PLAN_ACTIONS = ("show", "approve", "reject", "submit", "apply", "discover")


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
    if action == "discover":
        from forge import planfile

        cli._human_only(args, "discover")
        if not args.second:
            raise cli.UsageError("forge plan discover <file>")
        return planfile.discover(project, Path(args.second))
    if action == "apply":
        from forge import planfile

        cli._human_only(args, "plan apply")
        if not args.second:
            raise cli.UsageError("forge plan apply <file> [--dry-run] [--assign]")
        return planfile.apply(project, Path(args.second), dry_run=args.dry_run, assign=args.assign)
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
    if args.action in ("cases", "nearest", "import"):
        from forge import rulings

        return rulings.handle(args, cfg)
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
        "--dry-run",
        action="store_true",
        help="show what would start and a cost forecast; start nothing",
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
        "Plan an epic: `forge plan <epic>`, then `forge plan show|approve|reject <epic>`. "
        "Create the tasks of a spec from a file: `forge plan apply <file>`.",
    )
    p.add_argument(
        "first",
        metavar="epic-or-action",
        help="an epic id, or show/approve/reject/submit/discover/apply",
    )
    p.add_argument("second", nargs="?", metavar="epic-or-file")
    p.add_argument("text", nargs="?", help="reject: what to change")
    p.add_argument("--bead")
    p.add_argument("--dry-run", action="store_true", help="apply: say what would be created")
    p.add_argument("--assign", action="store_true", help="apply: hand the new tasks to the coder")

    p = add(
        "precedents",
        cmd_precedents,
        "The rules the judge follows, and the past findings you ruled on (cases).",
    )
    p.add_argument(
        "action",
        nargs="?",
        default="show",
        choices=("show", "add", "seed", "cases", "nearest", "import"),
    )
    p.add_argument("rule", nargs="?", help="add: the rule; nearest: the finding to look up")
    p.add_argument("-k", type=int, default=6, help="cases, nearest: how many to show")
    p.add_argument("--data", help="import: folder with the labelled findings")

    from forge import (
        bench,
        board,
        evaljudge,
        eventscli,
        github,
        lead,
        routes,
        service,
        skillcli,
        stats,
        ui,
        watch,
    )
    from forge.setup import cli as setup_cli
    from forge.setup import layoutcli
    from forge.telegram import cli as telegram_cli

    telegram_cli.register(add)
    evaljudge.register(add)
    bench.register(add)
    ui.register(add)
    github.register(add)
    lead.register(add)
    board.register(add)
    routes.register(add)
    watch.register(add)  # "watch" and "queue"
    stats.register(add)
    eventscli.register(add)
    setup_cli.register(add)  # "init", "update", "doctor"
    layoutcli.register(add)  # "layout", "migrate"
    service.register(add)
    skillcli.register(add)
    from forge import control, flaky, inbox, lessons, showbead, speccheck, spend, visual
    from forge.discovery import cli as discovery_cli

    discovery_cli.register(add)  # "investigate"

    flaky.register(add)
    speccheck.register(add)  # "assign" and "spec"
    lessons.register(add)
    visual.register(add)
    spend.register(add)
    inbox.register(add)
    showbead.register(add)  # "show"
    control.register(add)  # "pause", "resume", "drain"

    p = add("stop", cmd_stop, "Stop forge run: after the running sessions, or now with --force.")
    p.add_argument("--force", action="store_true", help="interrupt the running sessions")

    p = add("prompt", cmd_prompt, "Show the prompt a session for a bead would get.")
    p.add_argument("bead")
    p.add_argument(
        "--role",
        default="coder",
        choices=("coder", "reviewer", "judge", "classifier", "planner"),
    )
