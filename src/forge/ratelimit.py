"""Usage limits: recognising a limit reply, parsing its reset time, and
remembering which providers are limited.

A limit reply is not a session. The dispatcher asks ``detect()`` after every
session; when ``only_a_limit()`` is true it records nothing but the limit.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from forge.events import RateInfo, Totals
from forge.records import read_json, write_json_atomic

PROVIDERS = {
    "claude": "claude",
    "claude-local": "local",
    "fw": "fw",
    "freehand": "codex",
    "codex": "codex",
    "agy": "agy",
}

# Waits when the reply does not say when the limit resets: 5, 15, 30, 60 minutes.
UNKNOWN_BACKOFF = (300, 900, 1800, 3600)
# Never trust a reset more than this far ahead (a parse gone wrong).
MAX_WAIT = 8 * 86400

_LIMIT = re.compile(
    r"hit your .{0,40}limit|usage limit|rate[ _-]?limit|quota (?:exceeded|exhausted)|"
    r"resource_exhausted|too many requests|limit reached|\b429\b",
    re.IGNORECASE,
)
_CLOCK = re.compile(
    r"(?:resets?|try again|again)\s*(?:at|on)?\s*"
    r"(?:(?P<mon>[A-Z][a-z]{2})[a-z]*\.? (?P<day>\d{1,2})(?:st|nd|rd|th)?,?(?: (?P<year>\d{4}))?"
    r"(?:,| at)? )?"
    r"(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>am|pm)?"
    r"(?:\s*\((?P<tz>[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+)*)\))?",
    re.IGNORECASE,
)
_IN = re.compile(
    r"(?:try again|resets?|retry)\s+in\s+(?P<body>(?:\d+\s*(?:d|h|m|s)[a-z]*[\s,]*(?:and\s+)?)+)",
    re.IGNORECASE,
)
_PART = re.compile(r"(\d+)\s*(d|h|m|s)", re.IGNORECASE)
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def provider_of(engine: str) -> str:
    return PROVIDERS.get(engine, engine)


def is_limit_text(text: str) -> bool:
    return bool(text and _LIMIT.search(text))


def parse_reset(text: str, now: float | None = None) -> float | None:
    """The epoch time a limit message says the limit resets, if it says.

    Understands "resets 10:20pm (America/Chicago)", "try again at 9:41 PM",
    "resets Dec 3, 9am", and "try again in 3 hours 5 minutes".
    """
    now = time.time() if now is None else now
    if m := _IN.search(text):
        seconds = 0
        for amount, unit in _PART.findall(m.group("body")):
            seconds += int(amount) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[unit.lower()]
        return now + seconds if seconds else None
    m = _CLOCK.search(text)
    if not m or (m.group("ap") is None and m.group("m") is None):
        return None
    hour = int(m.group("h"))
    minute = int(m.group("m") or 0)
    ap = (m.group("ap") or "").lower()
    if ap == "pm" and hour < 12:
        hour += 12
    if ap == "am" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return None
    tz: Any = None
    if m.group("tz"):
        try:
            tz = ZoneInfo(m.group("tz"))
        except (ZoneInfoNotFoundError, ValueError):
            tz = None
    current = datetime.fromtimestamp(now, tz) if tz else datetime.fromtimestamp(now).astimezone()
    target = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if m.group("mon") and m.group("mon").lower()[:3] in _MONTHS:
        month = _MONTHS.index(m.group("mon").lower()[:3]) + 1
        year = int(m.group("year")) if m.group("year") else current.year
        try:
            target = target.replace(year=year, month=month, day=int(m.group("day")))
        except ValueError:
            return None
        if target < current and not m.group("year"):
            target = target.replace(year=year + 1)
    elif target <= current:
        target += timedelta(days=1)
    return target.timestamp()


def rate_from_text(text: str, now: float | None = None) -> RateInfo | None:
    """A rejection built from an error message, or None if it is not a limit."""
    if not is_limit_text(text):
        return None
    return RateInfo(rejected=True, resets_at=parse_reset(text, now), message=" ".join(text.split()))


@dataclass(frozen=True)
class Limit:
    resets_at: float | None
    window: str
    message: str


def detect(totals: Totals, now: float | None = None) -> Limit | None:
    """The limit a session ran into, or None."""
    texts = [totals.result_text, *totals.errors]
    failed = totals.is_error or not totals.finished
    if totals.subtype in ("error_max_turns", "error_max_budget_usd"):
        return None  # the session hit forge's own caps, not the provider's limit
    rate = totals.rate
    text_limit = next((t for t in texts if is_limit_text(t)), "")
    if not failed:
        return None
    if rate is not None and rate.rejected:
        resets = rate.resets_at or parse_reset(text_limit or rate.message, now)
        return Limit(resets, rate.window, text_limit or rate.message or "usage limit reached")
    if totals.api_status == 429 or text_limit:
        return Limit(parse_reset(text_limit, now), "", text_limit or "usage limit reached (429)")
    return None


# How long to leave a provider alone after its API did not answer: longer each
# time in a row, about two and a half hours in all. After the last step a failed
# session counts as a failure again, so a provider that stays down ends with the
# bead waiting for somebody.
OUTAGE_WAITS = (300.0, 600.0, 1200.0, 1800.0, 1800.0, 1800.0, 1800.0)
OUTAGE = "outage"


def outage(totals: Totals) -> bool:
    """True when a session ended because the provider's API could not be
    reached or failed on its side, after the client's own retries. That is not
    the bead's or the model's fault. On a real run three such sessions in a
    row parked a bead, and the run stood still until somebody said "try again".

    A refused request (a bad sign-in, an invalid request) is not an outage:
    waiting does not cure it.
    """
    status = totals.api_status
    return (
        totals.finished
        and totals.is_error
        and totals.terminal == "api_error"
        and (status is None or status >= 500)
    )


def only_a_limit(totals: Totals) -> bool:
    """True when the session did nothing but report the limit: at most one
    turn, no tool call and no cost. Such a reply is not counted as a session."""
    return totals.turns <= 1 and totals.tools == 0 and not totals.cost_usd


class Limits:
    """Which providers are limited, and until when. Kept in ``limits.json``."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _read(self) -> dict[str, dict[str, Any]]:
        """The file's entries; anything malformed in it is ignored."""
        try:
            data = read_json(self.path, {})
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            str(provider): entry
            for provider, entry in data.items()
            if isinstance(entry, dict) and isinstance(entry.get("until"), (int, float))
        }

    def mark(self, provider: str, limit: Limit, now: float | None = None) -> dict[str, Any]:
        """Record a limit. Returns the entry; ``new`` is true when the provider
        was not already known to be limited (so one message is sent, not many)."""
        now = time.time() if now is None else now
        data = self._read()
        old = data.get(provider) or {}
        still = float(old.get("until", 0)) > now
        if limit.resets_at and now < limit.resets_at <= now + MAX_WAIT:
            until = limit.resets_at + 30  # a small margin past the stated reset
            unknown = 0
        else:
            unknown = int(old.get("unknown", 0)) + 1 if old else 1
            until = now + UNKNOWN_BACKOFF[min(unknown, len(UNKNOWN_BACKOFF)) - 1]
        entry = {
            "until": until,
            "window": limit.window,
            "message": limit.message[:300],
            "since": old.get("since", now) if still else now,
            "hits": int(old.get("hits", 0)) + 1 if still else 1,
            "unknown": unknown,
            "known_reset": bool(limit.resets_at),
            "new": not still,
        }
        data[provider] = entry
        write_json_atomic(self.path, data)
        return entry

    def active(self, provider: str, now: float | None = None) -> dict[str, Any] | None:
        now = time.time() if now is None else now
        entry = self._read().get(provider)
        if entry and float(entry.get("until", 0)) > now:
            return entry
        return None

    def all_active(self, now: float | None = None) -> dict[str, dict[str, Any]]:
        now = time.time() if now is None else now
        return {p: e for p, e in self._read().items() if float(e.get("until", 0)) > now}

    def clear(self, provider: str) -> None:
        data = self._read()
        if data.pop(provider, None) is not None:
            write_json_atomic(self.path, data)


def format_wait(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes = rest // 60
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m" if minutes else f"{seconds}s"
