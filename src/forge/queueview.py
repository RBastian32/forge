"""The queue view: ``forge queue`` and ``forge queue --watch`` (loop-engineering's queue.sh).

It shows what ``forge status`` shows, plus the ids that each waiting bead
waits for, the sessions running now (from ``run.json``) and the provider
limits that are active.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from forge import actions
from forge.api import Project, Result
from forge.beads import TrackerError
from forge.records import read_json


def blockers_of(project: Project, bead_id: str) -> list[str]:
    try:
        return [d.id for d in project.tracker.show(bead_id).open_blockers]
    except (TrackerError, KeyError, OSError):
        return []


def _duration(seconds: float) -> str:
    minutes = int(max(0, seconds) // 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m" if hours else f"{minutes}m"


def queue_result(project: Project, *, now: float | None = None) -> Result:
    """The status of every open bead, with blockers, running sessions and limits."""
    from forge.watch import parse_ts

    now = time.time() if now is None else now
    status = actions.status(project)
    if not status.ok:
        return status
    rows: list[dict[str, Any]] = status.data.get("beads", [])
    waiting = {
        r["id"]: blockers_of(project, r["id"]) for r in rows if r["waiting_on"] == "blockers"
    }
    lines: list[str] = []
    for line in status.message.splitlines():
        lines.append(line)
        parts = line.split()
        if line.startswith("  ") and parts and parts[0] in waiting and waiting[parts[0]]:
            lines.append(f"      blocked by: {', '.join(waiting[parts[0]])}")

    run = read_json(project.store.run_path, {})
    run = run if isinstance(run, dict) else {}
    sessions = [s for s in run.get("sessions") or [] if isinstance(s, dict)]
    lines.append("")
    if sessions:
        lines.append("Running now:")
        for s in sessions:
            started = parse_ts(s.get("started"))
            age = _duration(now - started) if started else "?"
            lines.append(
                f"  {s.get('slot', '?'):<10} {s.get('bead', ''):<14} {s.get('kind', ''):<8} "
                f"{s.get('label', '')}  {age}  {s.get('title', '')}"
            )
    else:
        lines.append("Running now: nothing" + ("" if run.get("running") else " (forge run is off)"))
    limits: dict[str, Any] = {}
    for provider, entry in (run.get("limits") or {}).items():
        until = parse_ts(entry.get("until")) if isinstance(entry, dict) else None
        if until is not None and until > now:
            limits[provider] = {
                "until": entry["until"],
                "message": entry.get("message"),
                "minutes": round((until - now) / 60),
            }
    if limits:
        lines.append("Rate limits:")
        for provider, entry in limits.items():
            clock = time.strftime("%H:%M", time.localtime(parse_ts(entry["until"])))
            lines.append(f"  {provider}: until {clock} ({_duration(entry['minutes'] * 60)} left)")
    return Result(
        True,
        "\n".join(lines),
        data={
            "beads": rows,
            "blockers": {k: v for k, v in waiting.items() if v},
            "running": sessions,
            "limits": limits,
        },
    )


def status_watch(
    project: Project,
    interval: float,
    stop: threading.Event,
    writer: Any,
    *,
    max_draws: int = 0,
) -> None:
    """Redraw the queue every ``interval`` seconds, but only when it has changed."""
    previous = None
    draws = 0
    while not stop.is_set():
        result = queue_result(project)
        text = result.message if result.ok else f"(unavailable) {result.message}"
        if text != previous:
            writer.screen(f"updated {time.strftime('%H:%M:%S')}\n{text}")
            previous = text
            draws += 1
            if max_draws and draws >= max_draws:
                return
        if stop.wait(max(0.0, interval)):
            return
