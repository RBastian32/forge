"""How full each provider's usage windows are.

Ported from loop-engineering's ``swap.py``. The sources are:

* Claude: the ``rate_limit_event`` lines of forge's own sessions (saved to
  ``.forge/state/usage.json`` as they arrive) and the herdr usage cache;
* Codex: the newest ``rate_limits`` record in ``~/.codex/sessions``;
* agy: ``agy -p /usage``, which prints the remaining share of each limit.

The router asks ``hot(provider)`` before it starts a job, and switches to a
configured fallback when a window is nearly full, so that a session is not
started only to run into the limit. A running session is never interrupted.
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from forge.config import Config
from forge.events import RateInfo
from forge.records import read_json, write_json_atomic

CACHE_SECONDS = 120.0
FIVE_HOURS = 5 * 3600.0
WEEK = 7 * 86400.0
HEADROOM_CAP = 4.0  # beyond this, "more room" is no reason to prefer a provider
AGY_CACHE_SECONDS = 1800.0


@dataclass
class Quota:
    provider: str
    five_hour: float | None = None  # percent used, 0..100
    five_hour_resets_at: float | None = None
    weekly: float | None = None
    weekly_resets_at: float | None = None
    limited: bool = False
    source: str = ""

    def active_five_hour(self, now: float) -> float | None:
        if self.five_hour is None:
            return None
        if self.five_hour_resets_at is not None and self.five_hour_resets_at <= now:
            return None  # that window is over
        return self.five_hour

    def active_weekly(self, now: float) -> float | None:
        if self.weekly is None:
            return None
        if self.weekly_resets_at is not None and self.weekly_resets_at <= now:
            return None
        return self.weekly

    def hot_reason(self, now: float, five_hour_threshold: float, weekly_threshold: float) -> str:
        """Why this provider should be avoided now, or "". Thresholds are 0..1."""
        five = self.active_five_hour(now)
        if five is not None and five >= five_hour_threshold * 100:
            return f"5-hour window at {five:.0f}%"
        week = self.active_weekly(now)
        if week is not None and week >= weekly_threshold * 100:
            return f"weekly window at {week:.0f}%"
        return ""

    def known(self) -> bool:
        return self.five_hour is not None or self.weekly is not None or self.limited

    def headroom(self, now: float) -> float | None:
        """How much room is left for the time that is left, in the tighter of
        the two windows. 1.0 means on pace to use the window up exactly as it
        resets; 2.0 means it could be used twice as fast; near 0 means nearly
        out. None when nothing is known."""
        scores = []
        for used, resets, length in (
            (self.active_five_hour(now), self.five_hour_resets_at, FIVE_HOURS),
            (self.active_weekly(now), self.weekly_resets_at, WEEK),
        ):
            if used is None:
                continue
            left = max(0.0, 1.0 - used / 100.0)
            time_left = 1.0 if resets is None else min(1.0, max(0.02, (resets - now) / length))
            scores.append(min(left / time_left, HEADROOM_CAP))
        return min(scores) if scores else None


def epoch(raw: object) -> float | None:
    """Epoch seconds from a number or an ISO-8601 string."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
        try:
            return float(text)
        except ValueError:
            pass
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _table(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _pct(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def read_herdr_claude(path: Path) -> Quota:
    """The Claude usage that herdr's status line caches."""
    quota = Quota("claude")
    data = read_json(path)
    limits = data.get("rate_limits") if isinstance(data, dict) else None
    if not isinstance(limits, dict):
        return quota
    five = limits.get("five_hour")
    week = limits.get("seven_day")
    if isinstance(five, dict):
        quota.five_hour = _pct(five.get("used_percentage"))
        quota.five_hour_resets_at = epoch(five.get("resets_at"))
    if isinstance(week, dict):
        quota.weekly = _pct(week.get("used_percentage"))
        quota.weekly_resets_at = epoch(week.get("resets_at"))
    if quota.known():
        quota.source = str(path)
    return quota


def read_codex(sessions_dir: Path, *, newest: int = 15) -> Quota:
    """The newest ``rate_limits`` record Codex wrote to its session files."""
    if not sessions_dir.is_dir():
        return Quota("codex")
    files = sorted(
        sessions_dir.rglob("*.jsonl"),
        key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
        reverse=True,
    )
    for path in files[:newest]:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            if "rate_limits" not in line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            payload = entry.get("payload")
            limits = (payload.get("rate_limits") if isinstance(payload, dict) else None) or (
                entry.get("rate_limits")
            )
            if not isinstance(limits, dict):
                continue
            primary = _table(limits.get("primary"))
            secondary = _table(limits.get("secondary"))
            return Quota(
                "codex",
                five_hour=_pct(primary.get("used_percent")),
                five_hour_resets_at=epoch(primary.get("resets_at")),
                weekly=_pct(secondary.get("used_percent")),
                weekly_resets_at=epoch(secondary.get("resets_at")),
                limited=bool(limits.get("rate_limit_reached_type")),
                source=str(path),
            )
    return Quota("codex")


def parse_agy_usage(output: str) -> Quota:
    """``agy -p /usage`` prints rows of group, limit name, percent remaining
    and reset time, separated by tabs or runs of spaces."""
    quota = Quota("agy")
    for line in output.splitlines():
        parts = (
            [p.strip() for p in line.split("\t")]
            if "\t" in line
            else [p.strip() for p in re.split(r"\s{2,}", line.strip())]
        )
        if len(parts) < 3 or parts[0].lower() != "gemini models":
            continue
        match = re.match(r"^(\d+(?:\.\d+)?)%$", parts[2])
        if not match:
            continue
        remaining = float(match.group(1))
        if not 0.0 <= remaining <= 100.0:
            continue
        used = round(100.0 - remaining, 2)
        reset = epoch(parts[3]) if len(parts) >= 4 else None
        if parts[1] == "Five Hour Limit Remaining":
            quota.five_hour, quota.five_hour_resets_at = used, reset
        elif parts[1] == "Weekly Limit Remaining":
            quota.weekly, quota.weekly_resets_at = used, reset
    if quota.known():
        quota.source = "agy -p /usage"
    return quota


def agy_shared_path() -> Path:
    """Where the last Gemini usage reading is kept for every forge process."""
    return Path.home() / ".forge" / "usage-agy.json"


def peek_agy_shared(now: float | None = None, *, max_age: float | None = None) -> Quota:
    """Gemini's usage as the shared reading has it, if it is recent enough.
    Never starts ``agy``: for a caller that only shows the figure."""
    now = time.time() if now is None else now
    saved = read_json(agy_shared_path(), {})
    limit = 2 * AGY_CACHE_SECONDS if max_age is None else max_age
    if not isinstance(saved, dict) or now - float(saved.get("at") or 0) >= limit:
        return Quota("agy")
    return Quota(
        "agy",
        five_hour=_pct(saved.get("five_hour")),
        five_hour_resets_at=epoch(saved.get("five_hour_resets_at")),
        weekly=_pct(saved.get("weekly")),
        weekly_resets_at=epoch(saved.get("weekly_resets_at")),
        source=str(saved.get("source") or ""),
    )


def read_agy_shared(binary: str = "agy", *, now: float | None = None) -> Quota:
    """Gemini's usage, asked for at most once per ``AGY_CACHE_SECONDS`` on this
    machine, whatever the number of forge processes and projects.

    Every start of ``agy`` signs in to the account, and the person gets a
    sign-in notice each time. forge once started it about once a minute (each
    process and each project asked on its own); the reading is now shared
    through one small file, and a failed probe is remembered just as long.
    """
    now = time.time() if now is None else now
    path = agy_shared_path()
    saved = read_json(path, {})
    if isinstance(saved, dict) and now - float(saved.get("at") or 0) < AGY_CACHE_SECONDS:
        return Quota(
            "agy",
            five_hour=_pct(saved.get("five_hour")),
            five_hour_resets_at=epoch(saved.get("five_hour_resets_at")),
            weekly=_pct(saved.get("weekly")),
            weekly_resets_at=epoch(saved.get("weekly_resets_at")),
            source=str(saved.get("source") or ""),
        )
    # Claim the slot before the probe runs, so that another process that looks
    # in the next seconds does not start a second one.
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(path, {**(saved if isinstance(saved, dict) else {}), "at": now})
    quota = read_agy(binary)
    with contextlib.suppress(OSError):
        write_json_atomic(
            path,
            {
                "at": now,
                "five_hour": quota.five_hour,
                "five_hour_resets_at": quota.five_hour_resets_at,
                "weekly": quota.weekly,
                "weekly_resets_at": quota.weekly_resets_at,
                "source": quota.source,
            },
        )
    return quota


def read_agy(binary: str = "agy") -> Quota:
    path = shutil.which(binary)
    if not path:
        return Quota("agy")
    try:
        proc = subprocess.run(
            [path, "-p", "/usage"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return Quota("agy")
    return parse_agy_usage(proc.stdout or "") if proc.returncode == 0 else Quota("agy")


class Usage:
    """Usage snapshots for a project, cached for a short while."""

    def __init__(self, cfg: Config, *, clock: Callable[[], float] = time.time) -> None:
        self.cfg = cfg
        self.clock = clock
        self.path = cfg.state_dir / "usage.json"
        self._cache: dict[str, tuple[float, Quota]] = {}
        self._probing = False

    # ---- what forge saw itself ----
    def observe(self, provider: str, rate: RateInfo) -> None:
        """Remember the utilization a session's stream reported."""
        if rate.five_hour is None and rate.seven_day is None:
            return
        data = read_json(self.path, {})
        data = data if isinstance(data, dict) else {}
        entry = dict(_table(data.get(provider)))
        if rate.five_hour is not None:
            entry["five_hour"] = round(rate.five_hour * 100, 2)
            entry["five_hour_resets_at"] = rate.five_hour_resets_at or rate.resets_at
        if rate.seven_day is not None:
            entry["weekly"] = round(rate.seven_day * 100, 2)
            entry["weekly_resets_at"] = rate.seven_day_resets_at
        entry["seen"] = self.clock()
        data[provider] = entry
        write_json_atomic(self.path, data)
        self._cache.pop(provider, None)

    def _observed(self, provider: str) -> Quota:
        data = read_json(self.path, {})
        entry = data.get(provider) if isinstance(data, dict) else None
        if not isinstance(entry, dict):
            return Quota(provider)
        return Quota(
            provider,
            five_hour=_pct(entry.get("five_hour")),
            five_hour_resets_at=epoch(entry.get("five_hour_resets_at")),
            weekly=_pct(entry.get("weekly")),
            weekly_resets_at=epoch(entry.get("weekly_resets_at")),
            source="forge sessions",
        )

    # ---- snapshots ----
    def quota(self, provider: str) -> Quota:
        now = self.clock()
        cached = self._cache.get(provider)
        ttl = AGY_CACHE_SECONDS if provider == "agy" else CACHE_SECONDS
        if cached and now - cached[0] < ttl:
            return cached[1]
        quota = self._read(provider, now)
        self._cache[provider] = (now, quota)
        return quota

    def quota_soon(self, provider: str) -> Quota:
        """Like ``quota``, for a caller that must not wait (the app's page).

        Gemini's reading comes from running ``agy``, which can take up to
        twenty seconds. Here the last reading is returned at once, and a
        reading that has run out is fetched again in the background.
        """
        if provider != "agy":
            return self.quota(provider)  # these are read from files
        now = self.clock()
        cached = self._cache.get(provider)
        if cached and now - cached[0] < AGY_CACHE_SECONDS:
            return cached[1]
        if not self._probing:
            self._probing = True

            def probe() -> None:
                try:
                    self._cache[provider] = (self.clock(), self._read(provider, self.clock()))
                finally:
                    self._probing = False

            threading.Thread(target=probe, daemon=True).start()
        return cached[1] if cached else Quota(provider)

    def _read(self, provider: str, now: float) -> Quota:
        cfg = self.cfg
        if provider == "claude":
            mine = self._observed("claude")
            herdr = read_herdr_claude(Path(cfg.paths.herdr_usage).expanduser())
            return _newest(mine, herdr, now)
        if provider == "codex":
            return read_codex(Path(cfg.paths.codex_sessions).expanduser())
        if provider == "agy":
            if not cfg.rate_limits.agy_usage_probe:
                return Quota("agy")
            return read_agy_shared(cfg.engines.agy.bin or "agy", now=now)
        return Quota(provider)

    def headroom(self, provider: str) -> float | None:
        """Room left for the time left on ``provider`` (see ``Quota.headroom``)."""
        return self.quota(provider).headroom(self.clock())

    def hot(self, provider: str) -> str:
        """Why ``provider`` is nearly full, or "" (the router's question)."""
        limits = self.cfg.rate_limits
        return self.quota(provider).hot_reason(
            self.clock(), limits.five_hour_threshold, limits.weekly_threshold
        )

    def status(
        self, providers: tuple[str, ...] = ("claude", "codex", "agy")
    ) -> list[dict[str, Any]]:
        now = self.clock()
        limits = self.cfg.rate_limits
        rows = []
        for provider in providers:
            quota = self.quota(provider)
            rows.append(
                {
                    **asdict(quota),
                    "five_hour": quota.active_five_hour(now),
                    "weekly": quota.active_weekly(now),
                    "hot": quota.hot_reason(
                        now, limits.five_hour_threshold, limits.weekly_threshold
                    ),
                }
            )
        return rows


def _newest(a: Quota, b: Quota, now: float) -> Quota:
    """Per window, the reading whose window ends later (the fresher one)."""
    out = Quota(a.provider, source=", ".join(s for s in (a.source, b.source) if s))
    five = [q for q in (a, b) if q.active_five_hour(now) is not None]
    week = [q for q in (a, b) if q.active_weekly(now) is not None]
    if five:
        best = max(five, key=lambda q: (q.five_hour_resets_at or 0.0, q.five_hour or 0.0))
        out.five_hour, out.five_hour_resets_at = best.five_hour, best.five_hour_resets_at
    if week:
        best = max(week, key=lambda q: (q.weekly_resets_at or 0.0, q.weekly or 0.0))
        out.weekly, out.weekly_resets_at = best.weekly, best.weekly_resets_at
    return out
