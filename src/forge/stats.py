"""``forge stats``: what the work cost and how the review process behaved.

Computed from ``sessions.jsonl`` (one record per real session) and
``events.jsonl``. Every money figure is an estimate and is labelled "est.".
"""

from __future__ import annotations

import argparse
import math
import statistics
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

from forge.api import Project, Result

OUTCOMES = ("ok", "crash", "timeout", "limit", "outage", "max_turns", "budget")
ROUNDS_PASSED = ("1", "2", "3+")
RULING_KINDS = ("blocks", "not_blocking", "follow_up", "spec_question")


def _ts(value: Any) -> float | None:
    from forge.watch import parse_ts

    return parse_ts(value)


def parse_since(text: str) -> float:
    """Epoch seconds of local midnight for ``YYYY-MM-DD``, or of a full timestamp."""
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError as exc:
        raise ValueError(f"--since wants a date like 2026-11-01, not {text!r}") from exc


def percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile of a non-empty list."""
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def _num(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(value, 1)


def merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for start, end in sorted(i for i in intervals if i[1] > i[0]):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def compute(
    sessions: list[dict[str, Any]],
    events: list[dict[str, Any]],
    *,
    since: float | None = None,
    bead: str = "",
) -> dict[str, Any]:
    """Every figure of the report, from plain lists of records."""
    if since is not None:
        sessions = [s for s in sessions if (_ts(s.get("started")) or 0.0) >= since]
        events = [e for e in events if (_ts(e.get("ts")) or 0.0) >= since]
    if bead:
        sessions = [s for s in sessions if s.get("bead") == bead]
        events = [e for e in events if e.get("bead") == bead]
    return {
        "sessions": len(sessions),
        "events": len(events),
        "cost": _costs(sessions),
        "turns": _turns(sessions),
        "tokens": _tokens(sessions),
        "outcomes": _outcomes(sessions),
        "review_rounds": _review_rounds(events),
        "by_coder_engine": _coder_engines(sessions, events),
        "rulings": _rulings(events),
        "overruled": _overruled(events),
        "findings": _findings(events),
        "promotions": _promotions(events),
        "rate_limits": _rate_limits(events),
    }


def _cost_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    known = [r["cost_usd"] for r in rows if isinstance(r.get("cost_usd"), (int, float))]
    return {
        "sessions": len(rows),
        "cost_usd": round(sum(known), 4),
        "unknown": len(rows) - len(known),
    }


def _costs(sessions: list[dict[str, Any]]) -> dict[str, Any]:
    def group(key: str) -> dict[str, dict[str, Any]]:
        buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for s in sessions:
            buckets[str(s.get(key) or "-")].append(s)
        return {k: _cost_group(v) for k, v in sorted(buckets.items())}

    return {
        "total": _cost_group(sessions),
        "by_bead": group("bead"),
        "by_tier": group("tier"),
        "by_role": group("role"),
    }


CLAUDE_ENGINES = ("claude", "claude-local", "fw")


def _tokens(sessions: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per role: what sessions sent, and the size of the first request.

    The first request of a Claude Code session is its fixed prompt (system
    prompt and tool descriptions) plus forge's brief; every later turn sends it
    again. Other engines report a whole turn at once, so they have no figure.
    """
    by_role: dict[str, dict[str, Any]] = {}
    firsts: dict[str, list[float]] = defaultdict(list)
    for s in sessions:
        if "cache_read_tokens" not in s:
            continue  # recorded before forge kept these
        role = str(s.get("role") or "-")
        row = by_role.setdefault(
            role, {"sessions": 0, "input": 0, "cache_write": 0, "cache_read": 0, "output": 0}
        )
        row["sessions"] += 1
        row["input"] += int(s.get("input_tokens") or 0)
        row["cache_write"] += int(s.get("cache_write_tokens") or 0)
        row["cache_read"] += int(s.get("cache_read_tokens") or 0)
        row["output"] += int(s.get("output_tokens") or 0)
        first = s.get("first_prompt_tokens")
        if s.get("engine") in CLAUDE_ENGINES and isinstance(first, (int, float)) and first:
            firsts[role].append(float(first))
    for role, row in by_role.items():
        vals = firsts.get(role)
        row["first_prompt_median"] = _num(statistics.median(vals)) if vals else None
    return by_role


def _turns(sessions: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_role: dict[str, list[float]] = defaultdict(list)
    for s in sessions:
        if isinstance(s.get("turns"), (int, float)):
            by_role[str(s.get("role") or "-")].append(float(s["turns"]))
    return {
        role: {
            "sessions": len(vals),
            "median": _num(statistics.median(vals)),
            "p90": _num(percentile(vals, 90)),
            "max": _num(max(vals)),
        }
        for role, vals in sorted(by_role.items())
    }


def _outcomes(sessions: list[dict[str, Any]]) -> dict[str, int]:
    counts = Counter(str(s.get("outcome") or "unknown") for s in sessions)
    out = {k: counts.pop(k, 0) for k in OUTCOMES}
    out.update(sorted(counts.items()))
    return out


def _coder_engines(
    sessions: list[dict[str, Any]], events: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Attribute a review decision to the session that handed off that revision."""
    rows: dict[str, dict[str, Any]] = {}
    authors = {}
    pending = {}
    measures = (
        "input_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "output_tokens",
        "wall_seconds",
    )
    for session in sessions:
        if session.get("role") != "coder":
            continue
        engine = str(session.get("engine") or "unknown")
        row = rows.setdefault(
            engine, dict.fromkeys((*measures, "sessions", "passed", "returned"), 0)
        )
        row["sessions"] += 1
        for key in measures:
            row[key] += session.get(key) or 0
        if session.get("session"):
            authors[(session.get("bead"), session["session"])] = engine
    for event in events:
        if event.get("type") != "state_changed":
            continue
        bead, action = event.get("bead"), event.get("action")
        if action == "handoff":
            pending[bead] = authors.get((bead, event.get("session")))
        elif action in ("pass", "return"):
            author = pending.pop(bead, None)
            if author:
                rows[author]["passed" if action == "pass" else "returned"] += 1
    return rows


def _review_rounds(events: list[dict[str, Any]]) -> dict[str, Any]:
    returns: Counter[str] = Counter()
    passed: dict[str, int] = {}
    handed: set[str] = set()
    for e in events:
        if e.get("type") != "state_changed" or not e.get("bead"):
            continue
        bead, action = str(e["bead"]), e.get("action")
        if action == "handoff":
            handed.add(bead)
        elif action == "return":
            returns[bead] += 1
        elif action == "pass":
            rnd = e.get("round")
            passed[bead] = int(rnd) if isinstance(rnd, int) and rnd > 0 else returns[bead] + 1
    buckets = dict.fromkeys(ROUNDS_PASSED, 0)
    for rnd in passed.values():
        buckets["3+" if rnd >= 3 else str(rnd)] += 1
    return {
        "passed_in_round": buckets,
        "beads_passed": len(passed),
        "returns": sum(returns.values()),
        "in_review": len(handed - set(passed)),
    }


def _rulings(events: list[dict[str, Any]]) -> dict[str, int]:
    latest: dict[tuple[str, Any, Any], str] = {}
    for e in events:
        if e.get("type") == "ruling":
            latest[(str(e.get("bead")), e.get("round"), e.get("id"))] = str(e.get("ruling"))
    counts = Counter(latest.values())
    out = {k: counts.pop(k, 0) for k in RULING_KINDS}
    out.update(counts)
    return out


def _overruled(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Decisions where the human went against the judge's latest rulings on the bead."""
    rounds: dict[str, dict[Any, dict[Any, str]]] = defaultdict(lambda: defaultdict(dict))
    considered = overruled = decisions = 0
    for e in events:
        bead = str(e.get("bead") or "")
        if e.get("type") == "ruling":
            rounds[bead][e.get("round") or 0][e.get("id")] = str(e.get("ruling"))
        elif e.get("type") == "decision":
            decisions += 1
            outcome = e.get("outcome")
            if outcome not in ("accept", "fix") or not rounds.get(bead):
                continue
            newest = max(rounds[bead])
            kinds = set(rounds[bead][newest].values())
            considered += 1
            if (outcome == "accept" and "blocks" in kinds) or (
                outcome == "fix" and kinds <= {"not_blocking", "follow_up"}
            ):
                overruled += 1
    return {
        "decisions": decisions,
        "judged": considered,
        "overruled": overruled,
        "percent": round(100 * overruled / considered, 1) if considered else 0.0,
    }


def _findings(events: list[dict[str, Any]]) -> dict[str, int]:
    latest: dict[tuple[str, Any, Any], dict[str, Any]] = {}
    for e in events:
        if e.get("type") == "finding":
            latest[(str(e.get("bead")), e.get("round"), e.get("id"))] = e
    rows = list(latest.values())
    return {
        "total": len(rows),
        "proposed": sum(1 for r in rows if r.get("proposed")),
        "demoted": sum(1 for r in rows if r.get("demoted")),
    }


def _promotions(events: list[dict[str, Any]]) -> dict[str, Any]:
    pairs: Counter[str] = Counter()
    for e in events:
        if e.get("type") == "promotion":
            pairs[f"{e.get('source') or '?'} -> {e.get('target') or '?'}"] += 1
    return {"count": sum(pairs.values()), "by_tier": dict(sorted(pairs.items()))}


def _rate_limits(events: list[dict[str, Any]]) -> dict[str, Any]:
    spans: dict[str, list[tuple[float, float]]] = defaultdict(list)
    counts: Counter[str] = Counter()
    not_sessions = 0
    for e in events:
        if e.get("type") != "rate_limit":
            continue
        provider = str(e.get("provider") or "?")
        counts[provider] += 1
        if e.get("counted_as_session") is False:
            not_sessions += 1
        start, end = _ts(e.get("ts")), _ts(e.get("until"))
        if start is not None and end is not None:
            spans[provider].append((start, end))
    per = {
        p: {
            "limits": counts[p],
            "wait_seconds": round(sum(b - a for a, b in merge_intervals(spans[p]))),
        }
        for p in sorted(counts)
    }
    every = [i for v in spans.values() for i in v]
    return {
        "count": sum(counts.values()),
        "by_provider": per,
        "wait_seconds": round(sum(b - a for a, b in merge_intervals(every))),
        "not_counted_as_session": not_sessions,
    }


# ---- the text report -------------------------------------------------------------------


def money(group: dict[str, Any]) -> str:
    text = f"${group['cost_usd']:.2f} est."
    return text + (f" + {group['unknown']} unknown" if group["unknown"] else "")


def _wait(seconds: int) -> str:
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m" if hours else f"{minutes}m{secs:02d}s"


def render(data: dict[str, Any]) -> str:
    if not data["sessions"] and not data["events"]:
        return "No sessions or events recorded yet."
    out: list[str] = []
    cost = data["cost"]
    total = cost["total"]
    out.append(f"Sessions: {data['sessions']}, cost {money(total)}")
    if total["unknown"]:
        out.append(f"  {total['unknown']} session(s) have no known cost and are not in the sum.")
    for title, key in (("bead", "by_bead"), ("tier", "by_tier"), ("role", "by_role")):
        if cost[key]:
            out.append(f"Cost per {title} (est.):")
            for name, grp in cost[key].items():
                out.append(f"  {name:<16} {grp['sessions']:>3} sessions  {money(grp)}")
    if data["turns"]:
        out.append("Turns per session:")
        for role, t in data["turns"].items():
            out.append(
                f"  {role:<16} median {t['median']}, p90 {t['p90']}, max {t['max']} "
                f"({t['sessions']} sessions)"
            )
    if data.get("tokens"):
        out.append("Tokens sent per role (cache written / cache read / not cached / output):")
        for role, t in data["tokens"].items():
            first = t["first_prompt_median"]
            out.append(
                f"  {role:<16} {t['cache_write']:,} / {t['cache_read']:,} / {t['input']:,} / "
                f"{t['output']:,} in {t['sessions']} sessions"
                + (f"; first request median {first:,} tokens" if first else "")
            )
    out.append("Sessions by outcome: " + ", ".join(f"{k} {v}" for k, v in data["outcomes"].items()))
    for engine, row in sorted(data["by_coder_engine"].items()):
        out.append(
            f"  {engine} coder: {row['sessions']} sessions, {row['wall_seconds']:.1f}s, "
            f"{row['input_tokens']:,} uncached in, {row['cache_read_tokens']:,} cached, "
            f"{row['output_tokens']:,} out, {row['passed']} passed, {row['returned']} returned"
        )
    rr = data["review_rounds"]
    p = rr["passed_in_round"]
    out.append(
        f"Review: {rr['beads_passed']} beads passed (round 1: {p['1']}, round 2: {p['2']}, "
        f"round 3+: {p['3+']}); {rr['returns']} returns; {rr['in_review']} still in review"
    )
    out.append("Judge rulings: " + ", ".join(f"{k} {v}" for k, v in data["rulings"].items()))
    ov = data["overruled"]
    out.append(
        f"Human overruled the judge in {ov['overruled']} of {ov['judged']} judged decisions "
        f"({ov['percent']:.1f}%)"
    )
    f = data["findings"]
    out.append(
        f"Findings: {f['total']} reported, {f['proposed']} proposed, "
        f"{f['demoted']} demoted by the policy"
    )
    pr = data["promotions"]
    pairs = ", ".join(f"{k} x{v}" for k, v in pr["by_tier"].items())
    out.append(f"Promotions: {pr['count']}" + (f" ({pairs})" if pairs else ""))
    rl = data["rate_limits"]
    waits = ", ".join(
        f"{p} {v['limits']}x/{_wait(v['wait_seconds'])}" for p, v in rl["by_provider"].items()
    )
    out.append(
        f"Rate limits: {rl['count']}, waiting {_wait(rl['wait_seconds'])} in all"
        + (f" ({waits})" if waits else "")
        + f"; {rl['not_counted_as_session']} limit replies not counted as sessions"
    )
    return "\n".join(out)


def stats(project: Project, *, since: str = "", bead: str = "") -> Result:
    try:
        since_ts = parse_since(since) if since else None
    except ValueError as exc:
        return Result.fail(str(exc), 2)
    data = compute(
        list(project.store.sessions()),
        list(project.store.events()),
        since=since_ts,
        bead=bead,
    )
    data["filters"] = {"since": since or None, "bead": bead or None}
    return Result(True, render(data), data=data)


def cmd_stats(args: argparse.Namespace) -> Result:
    from forge import cli

    return stats(cli._project(args), since=args.since or "", bead=args.bead or "")


def register(add: Any) -> None:
    p = add("stats", cmd_stats, "Cost, review rounds, rulings, promotions and limit waits.")
    p.add_argument("--since", metavar="DATE", help="only work from this date on (2026-11-01)")
    p.add_argument("--bead", metavar="ID", help="only this bead")
