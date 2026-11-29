"""``forge events``: the event stream as text lines or JSON lines.

``--json`` while following prints one JSON object per line, so an app can
``tail`` it. Every event gets a ``seq`` (its place in the stream, from 1);
``--since N`` prints only the events after the N-th, so a reader can resume.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from forge.api import Result


def wanted(ev: dict[str, Any], types: set[str], bead: str) -> bool:
    if types and ev.get("type") not in types:
        return False
    return not (bead and ev.get("bead") != bead)


def text_line(ev: dict[str, Any], seq: int | None = None) -> str:
    from forge.watch import clip, describe_event

    kind, label, text = describe_event(ev)
    stamp = str(ev.get("ts") or "")[:19].replace("T", " ")
    who = " ".join(str(x) for x in (ev.get("slot"), ev.get("bead")) if x)
    return clip(f"{stamp:<19} {ev.get('type', '?'):<14} {who:<14} {label} {text}".rstrip(), 4000)


def read_events(
    path: Path, *, since: int = 0, types: set[str] | None = None, bead: str = ""
) -> list[dict[str, Any]]:
    """The matching events after the first ``since``, each with its ``seq``."""
    from forge.records import read_jsonl

    out = []
    for seq, ev in enumerate(read_jsonl(path), start=1):
        if seq > since and wanted(ev, types or set(), bead):
            out.append({**ev, "seq": seq})
    return out


def follow(
    path: Path,
    emit: Callable[[dict[str, Any]], None],
    *,
    since: int | None,
    types: set[str] | None = None,
    bead: str = "",
    stop: threading.Event,
    interval: float = 0.5,
    max_polls: int = 0,
) -> None:
    """Print events as they arrive. Without ``since``, only events from now on."""
    from forge.watch import FileTail

    tail = FileTail(path)
    seq = 0
    cursor = since
    polls = 0
    while not stop.is_set():
        batch: list[dict[str, Any]] = []
        for raw in tail.poll():
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            if isinstance(ev, dict):
                seq += 1
                batch.append({**ev, "seq": seq})
        if cursor is None:  # the first look: everything there already is, is the past
            cursor = seq
            batch = []
        for ev in batch:
            if ev["seq"] > cursor and wanted(ev, types or set(), bead):
                emit(ev)
        polls += 1
        if max_polls and polls >= max_polls:
            return
        if stop.wait(interval):
            return


def cmd_events(args: argparse.Namespace) -> Result:
    from forge import cli

    project = cli._project(args)
    path = project.store.events_path
    types = {t for item in args.type or [] for t in item.split(",") if t}
    bead = args.bead or ""
    if not args.follow:
        events = read_events(path, since=args.since or 0, types=types, bead=bead)
        return Result(True, "\n".join(text_line(e) for e in events), data={"events": events})

    def emit(ev: dict[str, Any]) -> None:
        line = json.dumps(ev, default=str) if args.json else text_line(ev)
        try:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
        except BrokenPipeError:
            raise KeyboardInterrupt from None

    follow(
        path,
        emit,
        since=args.since,
        types=types,
        bead=bead,
        stop=threading.Event(),
        interval=args.interval,
    )
    return Result(True, "")


def register(add: Any) -> None:
    p = add("events", cmd_events, "Print the event stream; --follow keeps printing new events.")
    p.add_argument("--follow", "-f", action="store_true", help="keep printing new events")
    p.add_argument(
        "--since",
        type=int,
        metavar="N",
        help="only events after the N-th (default: all; with --follow, only new ones)",
    )
    p.add_argument("--type", action="append", metavar="T", help="only this event type (repeatable)")
    p.add_argument("--bead", metavar="ID", help="only this bead")
    p.add_argument("--interval", type=float, default=0.5, metavar="SECONDS", help=argparse.SUPPRESS)
