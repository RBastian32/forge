"""Budgets: per bead, per day and per account, shared by every project on the Mac.

Every real session appends one row to a JSONL ledger (one file for the whole
machine). ``check`` answers "may one more session start?" from that ledger and
the caps in ``[spend]``; ``summary`` is what ``forge spend`` prints. Every money
figure is an estimate and is labelled "est.". A cap of 0 means no cap.
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from typing import Any

from forge.api import Result
from forge.config import Config
from forge.records import append_jsonl, read_jsonl

# The accounts that have a daily cap in [spend]; the setting is <provider>_day_usd.
CAPPED_PROVIDERS = ("claude", "codex", "agy", "fw")


def day_start(now: float) -> float:
    """Epoch seconds of the local midnight that starts the day of ``now``."""
    return (
        datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    )


def next_midnight(now: float) -> float:
    """Epoch seconds of the next local midnight (a day can be 23 or 25 hours long)."""
    today = datetime.fromtimestamp(now).date()
    return datetime.combine(today + timedelta(days=1), dtime()).timestamp()


def project_key(cfg: Config) -> str:
    return str(cfg.primary)


class Ledger:
    """One JSONL file shared by every forge project on this machine."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def append(
        self,
        *,
        project: str,
        bead: str,
        provider: str,
        cost_usd: float | None,
        session: str = "",
        ts: float | None = None,
    ) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        append_jsonl(
            self.path,
            {
                "ts": time.time() if ts is None else ts,
                "project": project,
                "bead": bead,
                "provider": provider,
                "cost_usd": 0.0 if cost_usd is None else float(cost_usd),
                "known": cost_usd is not None,
                "session": session,
            },
        )

    def rows(self, since: float = 0.0) -> Iterator[dict[str, Any]]:
        for row in read_jsonl(self.path):
            ts, cost = row.get("ts"), row.get("cost_usd")
            if not isinstance(ts, (int, float)) or not isinstance(cost, (int, float)):
                continue
            if ts >= since:
                yield row

    def spent_today(self, now: float | None = None) -> dict[str, float]:
        now = time.time() if now is None else now
        start, end = day_start(now), next_midnight(now)
        out: dict[str, float] = defaultdict(float)
        out["all"] = 0.0
        for row in self.rows(start):
            if row["ts"] >= end:
                continue
            out[str(row.get("provider") or "-")] += float(row["cost_usd"])
            out["all"] += float(row["cost_usd"])
        return dict(out)

    def spent_on_bead(self, project: str, bead: str) -> float:
        return sum(
            float(r["cost_usd"])
            for r in self.rows()
            if r.get("project") == project and r.get("bead") == bead
        )


@dataclass
class Verdict:
    allowed: bool
    reason: str = ""
    wait_until: float | None = None
    needs_human: bool = False
    warnings: list[str] = field(default_factory=list)
    remaining_usd: float | None = None


def _cap(cfg: Config, provider: str) -> float:
    if provider not in CAPPED_PROVIDERS:
        return 0.0
    return float(getattr(cfg.spend, f"{provider}_day_usd"))


def _usd(value: float) -> str:
    return f"${value:.2f}"


def check(
    cfg: Config,
    ledger: Ledger,
    *,
    bead: str,
    provider: str,
    now: float | None = None,
    extra: float = 0.0,
) -> Verdict:
    """May one more session start for ``bead`` on ``provider``?

    ``extra`` is what the human allowed this one bead on top of its budget."""
    now = time.time() if now is None else now
    if provider not in CAPPED_PROVIDERS:
        return Verdict(True)  # a local model costs nothing and has no account
    s = cfg.spend
    warnings: list[str] = []
    remaining: list[float] = []
    wait = next_midnight(now)

    if s.per_bead_usd > 0:
        limit = s.per_bead_usd + max(0.0, extra)
        used = ledger.spent_on_bead(project_key(cfg), bead)
        remaining.append(limit - used)
        if used >= limit:
            return Verdict(
                False,
                f"{bead} has used {_usd(used)} est. of its {_usd(limit)} budget",
                needs_human=True,
            )
        if used >= s.warn_at * limit:
            pct = round(100 * used / limit)
            warnings.append(f"{bead}: {_usd(used)} est. of {_usd(limit)} for this bead ({pct}%)")

    today = ledger.spent_today(now)
    for name, limit, spent in (
        ("all providers", s.per_day_usd, today.get("all", 0.0)),
        (provider, _cap(cfg, provider), today.get(provider, 0.0)),
    ):
        if limit <= 0:
            continue
        remaining.append(limit - spent)
        if spent >= limit:
            return Verdict(
                False,
                f"{name}: {_usd(spent)} est. of {_usd(limit)} spent today",
                wait_until=wait,
            )
        if spent >= s.warn_at * limit:
            pct = round(100 * spent / limit)
            label = "all" if name == "all providers" else name
            warnings.append(f"{label}: {_usd(spent)} est. of {_usd(limit)} today ({pct}%)")
    return Verdict(True, warnings=warnings, remaining_usd=min(remaining, default=None))


def summary(cfg: Config, ledger: Ledger, *, now: float | None = None, days: int = 7) -> Result:
    """Today's and the last ``days`` days' spend, by provider and by project."""
    now = time.time() if now is None else now
    days = max(1, days)
    start = day_start(now)
    # step back whole local days rather than 86400-second blocks
    d = datetime.fromtimestamp(start).date() - timedelta(days=days - 1)
    window_start = datetime.combine(d, dtime()).timestamp()
    today_total: dict[str, float] = defaultdict(float)
    by_provider: dict[str, float] = defaultdict(float)
    by_project: dict[str, float] = defaultdict(float)
    by_day: dict[str, float] = defaultdict(float)
    unknown = 0
    for row in ledger.rows(window_start):
        cost = float(row["cost_usd"])
        provider = str(row.get("provider") or "-")
        by_provider[provider] += cost
        by_project[str(row.get("project") or "-")] += cost
        by_day[datetime.fromtimestamp(row["ts"]).strftime("%Y-%m-%d")] += cost
        if not row.get("known", True):
            unknown += 1
        if row["ts"] >= start:
            today_total[provider] += cost
            today_total["all"] += cost
    caps = {"all": cfg.spend.per_day_usd, **{p: _cap(cfg, p) for p in CAPPED_PROVIDERS}}
    left = {k: max(0.0, v - today_total.get(k, 0.0)) for k, v in caps.items() if v > 0}

    lines = ["Spend today (all estimates, shared by every forge project on this machine):"]
    names = ["all", *sorted(p for p in today_total if p != "all")]
    for name in dict.fromkeys(names):
        spent = today_total.get(name, 0.0)
        cap = caps.get(name, 0.0)
        tail = f" of {_usd(cap)} cap, {_usd(left[name])} est. left" if cap > 0 else ", no cap"
        lines.append(f"  {name:<8} {_usd(spent)} est.{tail}")
    for name in CAPPED_PROVIDERS:
        if caps[name] > 0 and name not in names:
            lines.append(
                f"  {name:<8} $0.00 est. of {_usd(caps[name])} cap, {_usd(caps[name])} est. left"
            )
    if cfg.spend.per_bead_usd > 0:
        lines.append(f"  per bead cap: {_usd(cfg.spend.per_bead_usd)} est.")
    lines.append("")
    lines.append(f"Last {days} days: {_usd(sum(by_day.values()))} est.")
    for day in sorted(by_day):
        lines.append(f"  {day}  {_usd(by_day[day])} est.")
    if by_provider:
        lines.append(
            "By provider: "
            + ", ".join(f"{k} {_usd(v)} est." for k, v in sorted(by_provider.items()))
        )
    if by_project:
        lines.append("By project:")
        for name, value in sorted(by_project.items()):
            lines.append(f"  {name}  {_usd(value)} est.")
    if unknown:
        lines.append(f"{unknown} session(s) had no known cost and count as $0.00 est.")
    return Result(
        True,
        "\n".join(lines),
        data={
            "today": dict(today_total) or {"all": 0.0},
            "by_provider": dict(by_provider),
            "by_project": dict(by_project),
            "by_day": dict(sorted(by_day.items())),
            "caps": caps,
            "left": left,
            "unknown_cost_sessions": unknown,
            "days": days,
        },
    )


def cmd_spend(args: Any) -> Result:
    from forge import cli

    project = cli._project(args)
    ledger = Ledger(Path(project.cfg.spend.ledger).expanduser())
    return summary(project.cfg, ledger, days=args.days)


def register(add: Any) -> None:
    p = add("spend", cmd_spend, "Show what the sessions cost (est.) against the budgets.")
    p.add_argument("--days", type=int, default=7, metavar="N", help="how many days to list")
