"""A cost forecast from past sessions, for ``forge run --dry-run``.

The forecast prices what is LEFT to do on each bead the dispatcher would
start. It uses the mean cost of past sessions per (tier, role); where there is
too little history it falls back to ``DEFAULTS``. Every figure is an estimate
and is labelled "est.".
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from forge.api import Project, Result
from forge.config import ROLES, TIERS
from forge.states import next_tier

# Used only for a (tier, role) pair with fewer than ``min_samples`` finished
# sessions in the project. The rows marked "measured" are means of forge's own
# real sessions on 2026-11-30 (the trial project and the two measurement
# projects, lean sessions on Claude): a standard bead cost $0.20 to $0.32 in
# all. The first guesses, taken from the old loop's sessions, were about ten
# times that. The other rows are still assumptions.
# (cost in dollars, turns, wall seconds)
DEFAULTS: dict[tuple[str, str], tuple[float, float, float]] = {
    ("trivial", "coder"): (0.05, 12, 90),
    ("standard", "coder"): (0.10, 8, 30),  # measured (Sonnet): $0.07 to $0.16
    ("hard", "coder"): (0.35, 12, 90),  # measured (Opus)
    ("trivial", "reviewer"): (0.05, 4, 10),  # measured
    ("standard", "reviewer"): (0.10, 5, 25),  # measured
    ("hard", "reviewer"): (0.15, 8, 40),  # measured
    ("trivial", "judge"): (0.05, 3, 10),
    ("standard", "judge"): (0.06, 3, 10),  # measured (Opus)
    ("hard", "judge"): (0.08, 3, 15),  # measured (Opus)
    ("trivial", "planner"): (0.40, 10, 200),
    ("standard", "planner"): (1.00, 18, 500),
    ("hard", "planner"): (2.00, 25, 900),
    ("trivial", "classifier"): (0.02, 3, 30),
    ("standard", "classifier"): (0.03, 3, 30),
    ("hard", "classifier"): (0.05, 4, 40),
    # The tester writes a bead's tests before the coder starts.
    ("trivial", "tester"): (0.08, 8, 30),
    ("standard", "tester"): (0.12, 9, 40),  # measured
    ("hard", "tester"): (0.20, 12, 60),
    # The lead decides one stop per session; assumed, not yet measured.
    ("trivial", "lead"): (0.15, 6, 45),
    ("standard", "lead"): (0.20, 8, 60),
    ("hard", "lead"): (0.25, 10, 75),
}

DEFAULT_ROUNDS = 1.3
JUDGE_SHARE = 0.5  # the share of review rounds in which a judge is needed

Table = dict[tuple[str, str], dict[str, float]]


def _row(cost: float, turns: float, wall: float, n: float, assumed: bool) -> dict[str, float]:
    return {
        "cost_usd": cost,
        "turns": turns,
        "wall_seconds": wall,
        "n": float(n),
        "assumed": 1.0 if assumed else 0.0,
    }


def averages(sessions: Iterable[dict[str, Any]], *, min_samples: int = 3) -> Table:
    """Mean cost, turns and wall time per (tier, role) over sessions that ended "ok"
    with a known cost. Pairs with too few samples carry the assumed defaults."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for s in sessions:
        cost = s.get("cost_usd")
        if s.get("outcome") != "ok" or isinstance(cost, bool) or not isinstance(cost, (int, float)):
            continue
        groups[(str(s.get("tier") or ""), str(s.get("role") or ""))].append(s)
    table: Table = {pair: _row(*vals, 0, True) for pair, vals in DEFAULTS.items()}
    for pair, rows in groups.items():
        if len(rows) < min_samples:
            if pair in table:
                table[pair]["n"] = float(len(rows))
            continue

        def mean(key: str, default: float, rows: list[dict[str, Any]] = rows) -> float:
            vals = [
                float(r[key])
                for r in rows
                if isinstance(r.get(key), (int, float)) and not isinstance(r.get(key), bool)
            ]
            return statistics.fmean(vals) if vals else default

        base = DEFAULTS.get(pair, (0.0, 0.0, 0.0))
        table[pair] = _row(
            statistics.fmean(float(r["cost_usd"]) for r in rows),
            mean("turns", base[1]),
            mean("wall_seconds", base[2]),
            len(rows),
            False,
        )
    return table


def rounds_per_bead(events: Iterable[dict[str, Any]]) -> float:
    """Mean number of review rounds per bead that reached a ``pass``."""
    top: dict[str, int] = defaultdict(int)
    passed: set[str] = set()
    for e in events:
        if e.get("type") != "state_changed" or not e.get("bead"):
            continue
        bead = str(e["bead"])
        if e.get("action") == "handoff" and isinstance(e.get("round"), int):
            top[bead] = max(top[bead], int(e["round"]))
        elif e.get("action") == "pass":
            passed.add(bead)
    counts = [top[b] for b in passed if top.get(b)]
    return statistics.fmean(counts) if counts else DEFAULT_ROUNDS


def _cost(table: Table, tier: str, role: str) -> float:
    tier = tier if tier in TIERS else "standard"
    row = table.get((tier, role)) or _row(*DEFAULTS[(tier, role)], 0, True)
    return float(row["cost_usd"])


def _parts(tier: str, kind: str, table: Table, rounds: float) -> tuple[float, float, float]:
    """(low, expected, high) of what is left to do when the next job is ``kind``."""
    tier = tier if tier in TIERS else "standard"
    up = next_tier(tier) or tier
    rounds = max(1.0, rounds)
    extra = rounds - 1.0
    coder, coder_up = _cost(table, tier, "coder"), _cost(table, up, "coder")
    review, judge = _cost(table, tier, "reviewer"), _cost(table, tier, "judge")
    # after a coder session: reviews, some judging, a fix on the next tier up per extra round
    after_code = (
        (rounds * review + JUDGE_SHARE * rounds * judge + extra * coder_up),
        (review),
        (2 * review + judge + coder_up),
    )  # (expected, low, high)
    if kind == "classify":
        base = _cost(table, tier, "classifier")
        exp, low, high = after_code
        return (
            base + coder + low,
            base + coder + exp,
            base + coder + high,
        )
    if kind == "code":
        exp, low, high = after_code
        return coder + low, coder + exp, coder + high
    if kind == "test":
        # the tests first, then everything a coder job costs
        base = _cost(table, tier, "tester")
        exp, low, high = after_code
        return base + coder + low, base + coder + exp, base + coder + high
    if kind == "review":
        exp, low, high = after_code
        return low, exp, high
    if kind == "judge":
        fix = extra * (coder_up + review)
        return judge, judge + fix, judge + coder_up + review
    if kind == "plan":
        plan = _cost(table, tier, "planner")
        return plan, plan, plan
    return 0.0, 0.0, 0.0  # merge: no model session


def forecast_bead(tier: str, kind: str, table: Table, rounds: float) -> dict[str, float]:
    """``{"low", "expected", "high"}`` dollars for what is left on a bead."""
    low, expected, high = _parts(tier, kind, table, rounds)
    low = min(low, expected)
    high = max(high, expected)
    return {"low": low, "expected": expected, "high": high}


def _pairs(tier: str, kind: str) -> list[tuple[str, str]]:
    tier = tier if tier in TIERS else "standard"
    up = next_tier(tier) or tier
    after = [(tier, "reviewer"), (tier, "judge"), (up, "coder")]
    pairs: dict[str, list[tuple[str, str]]] = {
        "classify": [(tier, "classifier"), (tier, "coder"), *after],
        "code": [(tier, "coder"), *after],
        "test": [(tier, "tester"), (tier, "coder"), *after],
        "review": after,
        "judge": [(tier, "judge"), (up, "coder"), (tier, "reviewer")],
        "plan": [(tier, "planner")],
    }
    return pairs.get(kind, [])


def forecast(project: Project, jobs: list[dict[str, Any]]) -> Result:
    """Price the jobs the dispatcher would start."""
    table = averages(project.store.sessions())
    rounds = rounds_per_bead(project.store.events())
    lines: list[str] = []
    rows: list[dict[str, Any]] = []
    total = {"low": 0.0, "expected": 0.0, "high": 0.0}
    assumed_jobs = 0
    for job in jobs:
        tier = str(job.get("tier") or "standard")
        kind = str(job.get("kind") or "code")
        cost = forecast_bead(tier, kind, table, rounds)
        assumed = any(table.get(p, {}).get("assumed", 1.0) for p in _pairs(tier, kind))
        assumed_jobs += 1 if assumed else 0
        for key in total:
            total[key] += cost[key]
        wait = job.get("wait")
        rows.append({**job, **cost, "assumed": assumed})
        lines.append(
            f"  {job.get('bead', '?'):<12} {kind:<8} {tier:<9} {job.get('label', '')}: "
            f"${cost['expected']:.2f} est. (${cost['low']:.2f} to ${cost['high']:.2f})"
            + (f"  [waits: {wait}]" if wait else "")
            + (f"  {job.get('title', '')}" if job.get("title") else "")
        )
    if not jobs:
        message = "Nothing would start, so there is nothing to price."
    else:
        head = (
            f"Forecast for {len(jobs)} job(s), what is left to do on each bead (all figures est.):"
        )
        tail = (
            f"Total: ${total['expected']:.2f} est. "
            f"(${total['low']:.2f} to ${total['high']:.2f}), "
            f"assuming {rounds:.1f} review rounds per bead."
        )
        note = (
            f"{assumed_jobs} of {len(jobs)} job(s) use assumed costs for lack of history."
            if assumed_jobs
            else "All figures come from past sessions."
        )
        message = "\n".join([head, *lines, tail, note])
    return Result(
        True,
        message,
        data={
            "jobs": rows,
            "total": total,
            "rounds_per_bead": rounds,
            "assumed_jobs": assumed_jobs,
            "roles": list(ROLES),
        },
    )
