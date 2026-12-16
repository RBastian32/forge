"""Voluntary project feedback. Only fixed categories and totals reach the report."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import secrets
from collections import Counter
from pathlib import Path
from typing import Any

from forge import __version__
from forge.api import Project, Result
from forge.records import write_json_atomic

OPTIONS = {
    "kind": ["Other", "Feature", "Fix", "Integration", "Cleanup"],
    "first": ["Untested", "Yes", "No"],
    "done": ["Unclear", "Yes", "No"],
    "outcome": ["Unknown", "Used as delivered", "Used after fixes", "Still blocked", "Abandoned"],
    "obstacle": [
        "Unspecified",
        "None",
        "Wrong result",
        "Missing access",
        "Misunderstood goal",
        "Bad plan",
        "Broken code",
        "Missed review",
        "Confusing interface",
        "Other",
    ],
    "followup": ["Unknown", "Yes", "No"],
}
OUTCOMES = {
    "interrupted": "Interrupted",
    "crash": "Crashes",
    "timeout": "Timeouts",
    "limit": "Rate limits",
    "outage": "Outages",
    "max_turns": "Turn limits",
    "budget": "Budget stops",
}


def _valid(row: Any) -> bool:
    if not isinstance(row, dict) or row.keys() != OPTIONS.keys() | {"minutes"}:
        return False
    minutes = row["minutes"]
    return (minutes is None or (type(minutes) is int and 0 <= minutes <= 100_000)) and all(
        row[key] in choices for key, choices in OPTIONS.items()
    )


def _mark(path: Path) -> dict[str, int]:
    try:
        info = path.stat()
    except FileNotFoundError:
        return {}
    return dict(device=info.st_dev, inode=info.st_ino, start=info.st_size, seen=info.st_size)


def _counts(path: Path, mark: dict[str, int], sessions: bool) -> Counter[str] | None:
    """Read only records appended after enable. Do not guess after log rotation."""
    counts: Counter[str] = Counter()
    try:
        with path.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            if not mark:
                # A new project may have no logs when the user opts in.
                mark.update(device=stat.st_dev, inode=stat.st_ino, start=0, seen=0)
            if (
                mark.get("lost")
                or mark["device"] != stat.st_dev
                or mark["inode"] != stat.st_ino
                or stat.st_size < mark["seen"]
            ):
                mark["lost"] = 1
                return None
            stream.seek(mark["start"])
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(row, dict):
                    continue
                if sessions:
                    value = row.get("outcome")
                    counts[
                        value if isinstance(value, str) and value in (*OUTCOMES, "ok") else "other"
                    ] += 1
                elif row.get("type") == "state_changed" and row.get("action") == "return":
                    counts["returns"] += 1
            mark["seen"] = stream.tell()
    except FileNotFoundError:
        if not mark:
            return counts
        mark["lost"] = 1
        return None
    except OSError:
        return None
    return counts


def _report(project: Project, state: dict[str, Any]) -> str:
    rows = state["ratings"]
    tested = [r for r in rows if r["first"] != "Untested"]
    claimed = [r for r in tested if r["done"] == "Yes"]
    checked = [r for r in rows if r["followup"] != "Unknown"]
    minutes = [r["minutes"] for r in rows if r["minutes"] is not None]
    avg = f"{sum(minutes) / len(minutes):.1f}" if minutes else "unknown"
    failures = sum(r["first"] == "No" for r in claimed)
    fixes = sum(r["followup"] == "Yes" for r in checked)
    lines = [
        f"Forge feedback · export version {__version__}",
        "",
        "User feedback · one project, cumulative since opt-in",
        f"Goals rated  {len(rows)}",
        f"Worked first try  {sum(r['first'] == 'Yes' for r in tested)}/{len(tested)} tested",
        f"Failed after Forge said done  {failures}/{len(claimed)} tested claims",
        f"Needed another fix within 48h  {fixes}/{len(checked)} checked",
        f"Average active minutes  {avg} ({len(minutes)} timed)",
    ]
    for key, title in [
        ("kind", "Task types"),
        ("outcome", "Final outcomes"),
        ("obstacle", "Main obstacles"),
    ]:
        counts = Counter(r[key] for r in rows)
        if counts:
            lines.extend(["", title])
            lines.extend(f"{label}  {counts[label]}" for label in OPTIONS[key] if counts[label])
    lines.extend(
        [
            "",
            "Project activity · log entries appended since opt-in",
            "Includes unrated work. Multiple sessions can serve one goal.",
        ]
    )
    sessions = _counts(project.store.sessions_path, state["sessions"], True)
    events = _counts(project.store.events_path, state["events"], False)
    if sessions is None:
        lines.append("Session counts unavailable (log changed or unreadable)")
    else:
        lines.append(f"Sessions  {sessions.total()}")
        lines.extend(f"{label}  {sessions[key]}" for key, label in OUTCOMES.items())
        lines.append(f"Other outcomes  {sessions['other']}")
    lines.append(
        f"Review returns  {events['returns']}"
        if events is not None
        else "Review returns unavailable (log changed or unreadable)"
    )
    return "\n".join(lines)


def _change(project: Project, path: Path, body: dict[str, Any]) -> Result:
    verb = body.get("verb")
    off = Result(True, data={"enabled": False})
    stale = Result.fail("Feedback changed. Reopen Feedback to refresh.", 2)
    state: dict[str, Any]
    if verb == "enable" and body.get("confirm") is True:
        if path.exists():
            return stale
        state = dict(
            ratings=[],
            sessions=_mark(project.store.sessions_path),
            events=_mark(project.store.events_path),
        )
    else:
        if not path.exists():
            return off if verb == "status" else stale
        state = json.loads(path.read_text())
        if verb != "status" and body.get("revision") != state["revision"]:
            return stale
        if verb == "clear" and body.get("confirm") is True:
            path.unlink()
            return off
        if not all(_valid(row) for row in state["ratings"]):
            raise ValueError
        if verb in ("save", "remove"):
            rows = state["ratings"]
            index = body.get("index")
            if (verb == "remove" or "index" in body) and (
                type(index) is not int or not 0 <= index < len(rows)
            ):
                return stale
            if verb == "remove":
                rows.pop(index)
            elif not _valid(body.get("rating")):
                return Result.fail("Choose a value from each list and enter whole minutes.", 2)
            elif index is None:
                rows.append(body["rating"])
            else:
                rows[index] = body["rating"]
        elif verb != "status":
            return Result.fail("Unknown feedback action or missing confirmation.", 2)
    previous = state["sessions"].copy(), state["events"].copy()
    report = _report(project, state)
    if verb != "status":
        state["revision"] = secrets.token_hex(16)
    # Observing new activity must not invalidate a rating open in another tab.
    if verb != "status" or previous != (state["sessions"], state["events"]):
        write_json_atomic(path, state, mode=0o600)
    return Result(
        True,
        data=dict(
            enabled=True,
            desktop=os.getenv("FORGE_DESKTOP") == "1",
            options=OPTIONS,
            ratings=state["ratings"],
            revision=state["revision"],
            report=report,
        ),
    )


def scope(project: Project) -> str:
    """A fresh checkout at the same path has not opted in."""
    root = project.cfg.primary.resolve()
    info = root.stat()
    identity = [str(root), info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None)]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def action(project: Project, body: dict[str, Any]) -> Result:
    folder = Path.home() / ".forge" / "feedback"
    try:
        key = scope(project)
        if "scope" in body and body["scope"] != key:
            return Result.fail("Project changed. Reopen Feedback.", 2)
        path = folder / (key + ".json")
        if not path.exists() and not (body.get("verb") == "enable" and body.get("confirm") is True):
            if body.get("verb") == "status":
                return Result(True, data={"enabled": False})
            return Result.fail("Enable feedback for this project first.", 2)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (folder / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return _change(project, path, body)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return Result.fail("Could not read or update local feedback.", 2)
