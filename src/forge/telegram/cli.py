"""``forge telegram check|send|listen``."""

from __future__ import annotations

import argparse
import threading
from typing import Any

from forge.api import Result


def _notifier(args: argparse.Namespace) -> Any:
    from forge import cli
    from forge.telegram.notify import Notifier

    return Notifier(cli._project(args).cfg)


def cmd_telegram(args: argparse.Namespace) -> Result:
    from forge import cli

    action = args.action
    if action == "listen":
        cli._human_only(args, "telegram listen")
        return _listen(args)
    notifier = _notifier(args)
    if action == "check":
        ok, message = notifier.check()
        return Result(True, message) if ok else Result.fail(f"Telegram is not ready: {message}")
    if not args.text:
        raise cli.UsageError("forge telegram send needs the text to send.")
    problem = notifier.problem()
    if problem:
        return Result.fail(f"Telegram is not configured: {problem}")
    if notifier.send(args.text, sound=args.sound):
        return Result(True, "Sent.")
    return Result.fail("Telegram did not accept the message.")


def _listen(args: argparse.Namespace) -> Result:
    from forge import cli
    from forge.telegram.notify import Notifier
    from forge.telegram.reply import Replies

    project = cli._project(args)
    notifier = Notifier(project.cfg)
    problem = notifier.problem()
    if problem:
        return Result.fail(f"Telegram is not configured: {problem}")
    stop = threading.Event()
    try:
        started = Replies(project, notifier).run(stop)
    except KeyboardInterrupt:
        stop.set()
        return Result(True, "Stopped.")
    if not started:
        return Result.fail("Another reader already runs for this bot.")
    return Result(True, "Stopped.")


def register(add: Any) -> None:
    p = add("telegram", cmd_telegram, "Telegram: check the bot, send a message, or listen.")
    p.add_argument("action", choices=("check", "send", "listen"))
    p.add_argument("text", nargs="?", help="send: the message")
    p.add_argument("--sound", action="store_true", help="send: with a notification sound")
