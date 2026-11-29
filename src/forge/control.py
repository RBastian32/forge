"""``forge pause``, ``forge resume``, ``forge drain`` and quiet hours.

The state is one file, ``<state dir>/control.json``, that the dispatcher reads
between rounds: ``paused`` starts no new session (running ones finish and
merges still happen); ``drain`` does the same and ``forge run`` exits by itself
once the running sessions have finished.
"""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from forge.api import Project, Result
from forge.records import Store, now_iso, read_json, write_json_atomic


@dataclass
class Control:
    paused: bool = False
    drain: bool = False
    reason: str = ""
    since: str = ""

    @property
    def stops_new_sessions(self) -> bool:
        return self.paused or self.drain


def path_of(store: Store) -> Path:
    return store.dir / "control.json"


def read(store: Store) -> Control:
    """The control state; a missing or damaged file means "running normally"."""
    data = read_json(path_of(store), {})
    if not isinstance(data, dict):
        return Control()
    return Control(
        paused=data.get("paused") is True,
        drain=data.get("drain") is True,
        reason=str(data.get("reason") or ""),
        since=str(data.get("since") or ""),
    )


def _write(project: Project, state: Control, text: str) -> None:
    write_json_atomic(path_of(project.store), asdict(state))
    project.store.event("notice", text=text)
    project.store.wake()


def pause(project: Project, reason: str = "") -> Result:
    state = Control(paused=True, drain=False, reason=reason.strip(), since=now_iso())
    why = f": {state.reason}" if state.reason else ""
    _write(project, state, f"forge is paused{why}")
    return Result(
        True,
        "Paused: no new session will start. Running sessions finish and merges still happen. "
        "`forge resume` starts work again." + (f" Reason: {state.reason}" if state.reason else ""),
        data=asdict(state),
    )


def resume(project: Project) -> Result:
    was = read(project.store)
    state = Control()
    _write(project, state, "forge resumed")
    message = (
        "Resumed: new sessions may start."
        if (was.paused or was.drain)
        else ("Nothing was paused. Sessions may start.")
    )
    return Result(
        True, message, data={**asdict(state), "was_paused": was.paused, "was_drain": was.drain}
    )


def drain(project: Project) -> Result:
    state = Control(paused=False, drain=True, reason="draining", since=now_iso())
    _write(project, state, "forge is draining: no new sessions; forge run exits when they finish")
    return Result(
        True,
        "Draining: no new session will start, and `forge run` exits once the running "
        "sessions have finished. `forge resume` cancels this.",
        data=asdict(state),
    )


# ---- quiet hours -----------------------------------------------------------------------

_HOURS = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")


def parse_hours(text: str) -> tuple[int, int] | None:
    """ "23:00-07:00" as minutes after midnight, (1380, 420); None for an empty text."""
    if not text.strip():
        return None
    match = _HOURS.match(text)
    if not match:
        raise ValueError(f'quiet hours must look like "23:00-07:00" (got {text!r})')
    h1, m1, h2, m2 = (int(g) for g in match.groups())
    if h1 > 23 or h2 > 23 or m1 > 59 or m2 > 59:
        raise ValueError(f"quiet hours are not a time of day: {text!r}")
    return h1 * 60 + m1, h2 * 60 + m2


def in_quiet_hours(hours: str, now: float | None = None) -> bool:
    """Is the local time ``now`` inside the range? start == end means never."""
    try:
        parsed = parse_hours(hours)
    except ValueError:
        return False
    if parsed is None:
        return False
    start, end = parsed
    if start == end:
        return False
    local = datetime.fromtimestamp(time.time() if now is None else now)
    minute = local.hour * 60 + local.minute
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end  # wraps midnight


# ---- the commands ----------------------------------------------------------------------


def cmd_pause(args: Any) -> Result:
    from forge import cli

    cli._human_only(args, "pause")
    return pause(cli._project(args), " ".join(args.reason))


def cmd_resume(args: Any) -> Result:
    from forge import cli

    cli._human_only(args, "resume")
    return resume(cli._project(args))


def cmd_drain(args: Any) -> Result:
    from forge import cli

    cli._human_only(args, "drain")
    return drain(cli._project(args))


def register(add: Any) -> None:
    p = add("pause", cmd_pause, "Human: start no new sessions (running ones finish).")
    p.add_argument("reason", nargs="*", help="why, shown in the status and the events")
    add("resume", cmd_resume, "Human: allow new sessions again after pause or drain.")
    add("drain", cmd_drain, "Human: finish the running sessions, then let `forge run` exit.")
