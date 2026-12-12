"""Rank explicitly nominated coder routes using this project's reviewed work."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from typing import Any

from forge.config import Route
from forge.records import Store

WINDOW = 30
MARGIN = 0.10
Key = tuple[str, str]
Row = dict[str, Any]


def decisions(events: list[Row]) -> dict[Key, str]:
    """Join decisions to the exact coding session, never to the reviewer."""
    pending: dict[str, str] = {}
    resolved: dict[Key, str] = {}
    for e in events:
        bead, sid = e.get("bead"), e.get("session")
        if not isinstance(bead, str) or not bead:
            continue
        if (
            e.get("type") == "gate"
            and e.get("where") == "handoff"
            and e.get("passed") is False
            and isinstance(sid, str)
            and sid
        ):
            resolved[bead, sid] = "gate"
        if e.get("type") == "coder_stalled" and isinstance(sid, str) and sid:
            resolved[bead, sid] = "failure"
        if e.get("type") != "state_changed":
            continue
        action = e.get("action")
        if action == "handoff":
            pending[bead] = sid if isinstance(sid, str) else ""
            resolved.pop((bead, pending[bead]), None)
        elif action == "park" and e.get("source") == "judge":
            # conclude_judge parks instead of returning at the round limit.
            # Other parks (e.g. a missing ruling) carry no quality signal.
            if re.match(
                r"still [1-9]\d* blocking findings after \d+ review rounds:", str(e.get("reason"))
            ):
                author = pending.pop(bead, "")
                if author:
                    resolved[bead, author] = "return"
        elif action in ("pass", "return"):
            author = pending.pop(bead, "")
            if author:
                resolved[bead, author] = action
        elif action in ("handoff-gate-only", "merged", "drop"):
            pending.pop(bead, None)
    return resolved


@dataclass(frozen=True)
class Sample:
    tasks: int
    attempts: int
    accepted: int
    seconds_per_accept: float | None
    usd_per_accept: float | None

    @property
    def quality(self) -> float:
        return self.accepted / self.attempts if self.attempts else 0.0


def number(value: Any) -> float | None:
    if type(value) not in (float, int) or not 0 <= value < 1e100:
        return None
    return float(value)


def counted(store: Store) -> Iterator[tuple[Row, str, float]]:
    """Newest resolved attempts first, shared by the dashboard and selector."""
    resolved = decisions(store.events_so_far())
    seen: set[Key] = set()
    for s in reversed(store.sessions_so_far()):
        if s.get("role") != "coder":
            continue
        bead, sid = s.get("bead"), s.get("session")
        if not isinstance(bead, str) or not isinstance(sid, str) or not bead or not sid:
            continue
        key = (bead, sid)
        if key in seen:
            continue
        seen.add(key)
        outcome = resolved.get(key)
        if not outcome and s.get("outcome") in ("crash", "timeout", "max_turns", "budget"):
            outcome = "failure"
        seconds = number(s.get("wall_seconds"))
        if outcome and seconds is not None:
            yield s, outcome, seconds


def samples(
    store: Store, tier: str, routes: list[Route], *, work_type: str = ""
) -> dict[Route, Sample]:
    """Recent distinct tasks per route. Count each attempt, even on a later fix."""
    lookup: dict[tuple[str, str, str], Route] = {(r.engine, r.model, r.effort): r for r in routes}
    history: dict[Route, dict[str, list[tuple[str, float, float | None]]]] = {r: {} for r in routes}
    for s, outcome, seconds in counted(store):
        if s.get("tier") != tier or (work_type and s.get("work_type") != work_type):
            continue
        bead = s["bead"]
        route = lookup.get(
            (
                str(s.get("engine")),
                str(s.get("requested_model", s.get("model"))),
                str(s.get("effort", "")),
            )
        )
        if not route:
            continue
        tasks = history[route]
        if len(tasks) >= WINDOW and bead not in tasks:
            continue
        tasks.setdefault(bead, []).append((outcome, seconds, number(s.get("cost_usd"))))
    results = {}
    for route, tasks in history.items():
        attempts = [attempt for group in tasks.values() for attempt in group]
        accepted = sum(any(x[0] == "pass" for x in group) for group in tasks.values())
        costs = [cost for _, _, cost in attempts if cost is not None]
        results[route] = Sample(
            len(tasks),
            len(attempts),
            accepted,
            sum(x[1] for x in attempts) / accepted if accepted else None,
            sum(costs) / accepted if accepted and len(costs) == len(attempts) else None,
        )
    return results


def _saving(baseline: float, candidate: float) -> float:
    # Moving from zero to a positive value cancels even a 100% gain elsewhere.
    if baseline == 0:
        return -1.0 if candidate else 0.0
    return 1 - candidate / baseline


def recommend(
    history: dict[Route, Sample], minimum: int, unavailable: Callable[[Route], str]
) -> tuple[Route, Row]:
    """Never trade a lower acceptance rate for speed or cost."""
    home = next(iter(history))
    base = history[home]
    rows = []
    best = home
    best_score = (base.quality, 0.0)
    for route, sample in history.items():
        row: Row = {**asdict(route), **asdict(sample), "reason": "", "cost_used": False}
        rows.append(row)
        if sample.tasks < minimum:
            row["reason"] = f"needs {minimum - sample.tasks} more tasks"
        elif route != home:
            if not sample.accepted:
                row["reason"] = "no accepted work"
            elif sample.quality < base.quality:
                row["reason"] = "lower acceptance rate"
            elif base.tasks < minimum:
                row["reason"] = "insufficient baseline"
            else:
                row["reason"] = unavailable(route)
        if route == home or row["reason"]:
            continue
        gains = []
        if base.seconds_per_accept is not None and sample.seconds_per_accept is not None:
            gains.append(_saving(base.seconds_per_accept, sample.seconds_per_accept))
        if base.usd_per_accept is not None and sample.usd_per_accept is not None:
            row["cost_used"] = True
            gains.append(_saving(base.usd_per_accept, sample.usd_per_accept))
        saving = sum(gains) / len(gains) if gains else 0.0
        gain = sample.quality - base.quality
        if base.accepted and max(gain, saving) < MARGIN - 1e-12:
            row["reason"] = "below switching margin"
        elif (sample.quality, saving) > best_score:
            best, best_score = route, (sample.quality, saving)
    cost_used = any(row["cost_used"] for row in rows)
    return best, {"recommended": asdict(best), "routes": rows, "cost_used": cost_used}


def explain(advice: Row) -> str:
    best = Route(**advice["recommended"])
    lines = [
        f"  {advice['mode']} · suggested {best.label()} @{best.effort or 'default'} · "
        + ("cost compared where priced" if advice["cost_used"] else "cost not compared")
    ]
    for row in advice["routes"]:
        cost = row["usd_per_accept"]
        seconds = row["seconds_per_accept"]
        name = f"{row['engine']}/{row['model']} @{row['effort'] or 'default'}"
        status = f"{row['accepted']}/{row['attempts']} accepted over {row['tasks']} tasks"
        timing = f", {seconds:.1f}s per acceptance" if seconds is not None else ""
        money = f", ${cost:.2f} est." if cost is not None else ", cost unknown"
        reason = f" ({row['reason']})" if row["reason"] else ""
        lines.append(f"    {name}  {status}{timing}{money}{reason}")
    return "\n".join(lines)
