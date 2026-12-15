"""``forge ui``: the app's screen for one project, served from this machine.

One page on ``http://127.0.0.1:<port>``. A question for the human is the first
thing on it, with answers to click. Below: a large panel per working agent
with its latest steps, the idle ones as a row, and a board of the beads (who
has what, what is finished). The right side is a chat with a planning helper
that writes and assigns beads with the person. A bead opens in a side drawer
with what it asks for, who did what, the findings and the commits.

It is a view over what the commands already give (``status``, ``inbox``,
``show``, ``stats``, the usage windows, the event stream), so nothing here
knows more than the command line does. It listens on the loopback address
only, and every change needs the token the page was served with, so another
web page open in the browser cannot post to it.
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from forge import (
    actions,
    adaptive,
    describe,
    engines,
    findings,
    forecast,
    gitops,
    inbox,
    lessons,
    preview,
    questions,
    registry,
    review,
    sandbox,
    showbead,
    speccheck,
    stats,
    studio,
    work,
    workbench,
)
from forge.api import Project, Result
from forge.beads import LABEL_DROPPED, Bead, TrackerError
from forge.config import Route
from forge.engines.base import SessionSpec
from forge.records import read_json, write_json_atomic
from forge.runner import run_session
from forge.usage import Usage

FEED_TYPES = (
    "state_changed",
    "push",
    "finding",
    "ruling",
    "repro",
    "repro_round",
    "tests_written",
    "promotion",
    "rate_limit",
    "dropped",
    "notice",
)
LIVE_TYPES = ("tool_call", "message")
RECENT = 60
LINES = 8  # of live activity per agent panel
PROVIDERS = ("claude", "codex", "agy")
ROLE_WORDS = {
    "tester": "writing the tests",
    "coder": "coding",
    "reviewer": "reviewing",
    "judge": "ruling on findings",
    "planner": "planning",
    "classifier": "estimating task size",
    "lead": "deciding a question",
    "forge": "merging and checking",
}
# Board lanes, in order, and the states that fall in each. A bead that waits
# for the human stays in the lane of the work it was in, marked as waiting:
# the question itself is at the top of the page.
COLUMNS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("queued", "Queued", ("new", "blocked", "planning", "planned", "plan-review")),
    ("building", "Building", ("coding", "returned", "rebase", "parked")),
    (
        "review",
        "In review",
        ("review", "judge", "rebased", "merge-wait", "merge", "verify", "escalated"),
    ),
    ("done", "Done", ("accept", "done")),
)
WAITS = {
    "verify": "needs your check",
    "parked": "waits for your answer",
    "escalated": "waits for your answer",
    "plan-review": "its plan waits for you",
    "merge": "its pull request waits for you",
}
STATE_WORDS = {
    "new": "queued",
    "coding": "being built",
    "review": "in review",
    "judge": "in review: the judge rules on a finding",
    "returned": "sent back to be fixed",
    "rebase": "being rebased",
    "rebased": "in review",
    "merge-wait": "being merged",
    "merge": "its pull request waits for you",
    "accept": "merged",
    "verify": "merged · waiting for your check",
    "escalated": "waits for your answer",
    "parked": "waits for your answer",
    "blocked": "waiting: the main branch fails its checks",
    "planning": "being planned",
    "plan-review": "its plan waits for you",
    "planned": "its pieces are being built",
    "done": "merged",
}
DONE_SHOWN = 8


# ---- what the page shows ---------------------------------------------------------------


def _lesson_rows(cfg: Any, query: str | None = None) -> list[Any]:
    try:
        if query is None:
            return lessons.load(cfg, limit=12)
        return lessons.search(cfg, query)[:3]
    except (OSError, UnicodeError):
        return []


def overview(
    project: Project, beads: list[dict[str, Any]], live: list[dict[str, Any]]
) -> dict[str, Any]:
    """Local project metrics. Never probe an engine or estimate an unknown price."""
    cfg = project.cfg
    routes: dict[tuple[str, ...], dict[str, Any]] = {}
    accepted: set[str] = set()
    credits: set[tuple[tuple[str, ...], str]] = set()
    attempts = 0
    for session, outcome, seconds in adaptive.counted(project.store):
        engine = str(session.get("engine") or "unknown")
        kind = str(session.get("work_type") or "other")
        model = str(session.get("model") or session.get("requested_model") or engine)
        tier = str(session.get("tier") or "unknown")
        effort = str(session.get("effort") or "")
        key = (engine, model, effort, kind, tier)
        row = routes.setdefault(
            key,
            dict(
                engine=engine,
                model=model,
                work_type=kind,
                tier=tier,
                effort=effort,
                attempts=0,
                accepted=0,
                tokens=0,
                cached=0,
                seconds=0.0,
                cost=0.0,
            ),
        )
        row["attempts"] += 1
        attempts += 1
        row["seconds"] += seconds
        cost = adaptive.number(session.get("cost_usd"))
        row["cost"] = row["cost"] + cost if cost is not None and row["cost"] is not None else None
        # Missing usage on a return would understate the cost of an eventual pass.
        counts = [
            session.get(k, -1)
            for k in ("input_tokens", "cache_write_tokens", "cache_read_tokens", "output_tokens")
        ]
        if (
            row["tokens"] is not None
            and all(type(v) is int and v >= 0 for v in counts)
            and any(counts[:3])
        ):
            row["tokens"] += sum(counts)
            row["cached"] += counts[2]
        else:
            row["tokens"] = row["cached"] = None
        credit = (key, session["bead"])
        if outcome == "pass" and credit not in credits:
            credits.add(credit)
            accepted.add(session["bead"])
            row["accepted"] += 1
    return dict(
        accepted=len(accepted),
        attempts=attempts,
        routes=list(routes.values()),
        ready=sum(
            b.get("waiting_on") == "coder" and b.get("state") == "new" and b.get("status") == "open"
            for b in beads
        ),
        blocked=sum(b.get("waiting_on") == "blockers" for b in beads),
        slots=cfg.slots.coder_limit,
        review_slots=cfg.slots.reviewer_limit,
        review_busy=sum(s.get("role") in ("reviewer", "judge") for s in live),
        dynamic=cfg.slots.dynamic,
        busy=sum(str(s.get("slot", "")).startswith("coder-") for s in live),
        lessons=_lesson_rows(cfg),
        adaptive=cfg.schedule.adaptive
        if any(cfg.routing.tier(t).coder_candidates for t in ("trivial", "standard", "hard"))
        else "off",
    )


def snapshot(project: Project, *, usage: Usage | None = None) -> dict[str, Any]:
    """Everything the page shows, in one object."""
    cfg, store = project.cfg, project.store
    now = time.time()
    run = read_json(store.run_path, {}) or {}
    running = bool(run.get("running")) and _alive(run.get("pid"))
    live = run.get("sessions", []) if running else []
    # Read once, then only what was added: the page asks every two seconds.
    sessions = store.sessions_so_far()
    events = store.events_so_far()
    figures = stats.compute(sessions, events)
    open_beads = actions.status(project).data.get("beads", [])
    waiting = inbox.collect(project)
    feed = [e for e in events if e.get("type") in FEED_TYPES][-RECENT:]
    return {
        "project": cfg.project.name,
        "human": cfg.project.human,
        "now": now,
        "running": running,
        "agents": agents(project, live, events, sessions),
        "overview": overview(project, open_beads, live),
        "board": board(project, open_beads, live, figures["cost"]["by_bead"], waiting),
        "inbox": needs_you(project, waiting, sessions, events),
        "usage": windows(cfg, usage or Usage(cfg), now),
        "totals": totals(figures, open_beads),
        "feed": [_feed_row(e, cfg) for e in reversed(feed)],
        "chat": Chat(project).state(),
        "repo": remote_url(cfg.primary),
    }


def _feed_row(event: dict[str, Any], cfg: Any) -> dict[str, str]:
    bead = str(event.get("bead") or "")
    text = describe.plain(event, cfg)
    if bead and text.startswith(bead):  # the row already names the bead
        text = text[len(bead) :].lstrip(" :")
    return {"ts": str(event.get("ts") or ""), "bead": bead, "text": text}


def _alive(pid: Any) -> bool:
    try:
        os.kill(int(pid), 0)
    except (TypeError, ValueError, ProcessLookupError):
        return False
    except PermissionError:
        return True
    return True


def _line(event: dict[str, Any]) -> dict[str, str]:
    if event.get("type") == "message":
        return {"t": str(event.get("ts", "")), "kind": "say", "text": _short(event.get("text"))}
    tool, detail = str(event.get("tool") or ""), str(event.get("detail") or "")
    wrapper = _SHELL_WRAPPER.match(detail)
    if wrapper:
        # Codex runs every command through a login shell: show the command.
        tool, detail = "run", wrapper.group(2)
    text = f"{tool}  {_short(detail, 150)}".strip()
    return {"t": str(event.get("ts", "")), "kind": "tool", "text": text}


_SHELL_WRAPPER = re.compile(r"""^\S*(?:zsh|bash|sh) -l?c (['"])(.*)\1$""", re.DOTALL)


def _short(value: Any, limit: int = 220) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _job(session: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    mine = [
        e
        for e in events
        if e.get("session") == session.get("session") and e.get("type") in LIVE_TYPES
    ]
    role = str(session.get("role") or "")
    return {
        "bead": session.get("bead", ""),
        "title": session.get("title", ""),
        "doing": ROLE_WORDS.get(role, role),
        "slot": session.get("slot", ""),
        "pair": session.get("pair", ""),
        "review_type": session.get("review_type", ""),
        "model": session.get("label", ""),
        "effort": session.get("effort", ""),
        "started": session.get("started", ""),
        "lines": [_line(e) for e in mine[-LINES:]],
    }


def agents(
    project: Project,
    live: list[dict[str, Any]],
    events: list[dict[str, Any]],
    sessions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """One panel per member of the team: the tester, a coder per slot, the
    reviewer and the judge (and the planner once it has worked). Each says what
    it is doing now, or what it did last and how much it has done."""
    cfg = project.cfg
    active = {s.get("slot") for s in live}
    slots = [
        f"coder-{i}"
        for i in range(1, cfg.slots.coder_limit + 1)
        if i <= cfg.slots.coder or f"coder-{i}" in active
    ]
    roster: list[tuple[str, str]] = [("tester", "")]
    roster += [("coder", slot) for slot in slots]
    # A fixed single-reviewer project keeps its original combined panel.
    reviews = (
        [
            name
            for i, name in enumerate(cfg.reviewer_slots(expanded=True), 1)
            if i <= cfg.slots.reviewer or name in active
        ]
        if cfg.slots.reviewer_limit > 1
        else [""]
    )
    roster += [("reviewer", slot) for slot in reviews]
    roster.append(("judge", ""))
    planned = any(s.get("role") == "planner" for s in [*sessions, *live])
    if planned:
        roster.insert(0, ("planner", ""))
    panels = []
    for role, slot in roster:

        def mine(row: dict[str, Any], role: str = role, slot: str = slot) -> bool:
            return row.get("role") == role and (not slot or row.get("slot") == slot)

        jobs = [_job(s, events) for s in live if mine(s)]
        done = [s for s in sessions if mine(s)]
        last = done[-1] if done else None
        priced = [float(s["cost_usd"]) for s in done if isinstance(s.get("cost_usd"), (int, float))]
        panels.append(
            {
                "role": role,
                "slot": slot,
                "agent": cfg.agent_name(role),
                "working": bool(jobs),
                "jobs": jobs,
                "sessions": len(done),
                "cost_usd": round(sum(priced), 2),
                "last": {
                    "bead": last.get("bead", ""),
                    "outcome": last.get("outcome", ""),
                    "ended": last.get("ended", ""),
                    "model": last.get("label", ""),
                }
                if last
                else None,
            }
        )
    return panels


def _name(cfg: Any, role: str) -> str:
    """Who a row of run.json is: an agent's name, or "forge" for forge's own
    jobs (a merge, a check of main), which have no agent. The page once went
    blank for as long as a merge ran, because that role has no name."""
    try:
        return str(cfg.agent_name(role))
    except AttributeError:
        return "forge" if role == "forge" else role


def _card(
    bead: Bead | dict[str, Any], working: dict[str, dict[str, Any]], costs: Any
) -> dict[str, Any]:
    def get(key: str, default: Any = None) -> Any:
        return bead.get(key, default) if isinstance(bead, dict) else getattr(bead, key, default)

    bead_id = str(get("id"))
    session = working.get(bead_id)
    cost = costs.get(bead_id) if isinstance(costs, dict) else None
    return {
        "id": bead_id,
        "title": get("title", ""),
        "tier": get("tier") or "",
        "round": get("round") or 0,
        "who": session.get("who") if session else "",
        "doing": session.get("doing") if session else "",
        "cost_usd": cost.get("cost_usd") if cost else None,
        "sessions": cost.get("sessions") if cost else 0,
    }


def board(
    project: Project,
    open_beads: list[dict[str, Any]],
    live: list[dict[str, Any]],
    costs: Any,
    waiting: list[inbox.Item] | None = None,
) -> list[dict[str, Any]]:
    """The beads by stage: queued, building, in review, done."""
    cfg = project.cfg
    working = {
        str(s.get("bead")): {
            "who": _name(cfg, str(s.get("role") or "coder")),
            "doing": ROLE_WORDS.get(str(s.get("role")), str(s.get("role"))),
        }
        for s in live
    }
    notes = {i.bead: int(i.extra.get("findings") or 0) for i in waiting or [] if i.kind == "merged"}
    columns: dict[str, list[dict[str, Any]]] = {key: [] for key, _, _ in COLUMNS}
    stage = {state: key for key, _, states in COLUMNS for state in states}
    for row in open_beads:
        state = str(row.get("state"))
        key = stage.get(state, "queued")
        card = _card(row, working, costs)
        card["state"] = state
        waits_on = str(row.get("waiting_on") or "")
        if state in WAITS:
            card["waits"] = WAITS[state]
        elif key == "queued":
            card["note"] = {
                "blockers": "waits for another bead",
                "refine": "not assigned yet",
                "plan": "an epic: not planned yet",
                "planner": "being planned",
                "forge": "its pieces are being built",
            }.get(waits_on, "next in line")
        elif key == "building" and not card["who"]:
            card["note"] = "waits for a free coder" if state == "coding" else "to be fixed"
        elif key == "review" and not card["who"]:
            card["note"] = "being merged" if state == "merge-wait" else "waits for review"
        columns[key].append(card)
    try:
        closed = project.tracker.list(statuses=("closed",))
    except TrackerError:
        closed = []
    finished = [b for b in closed if b.loop in ("accept", "done")]
    finished.sort(key=lambda b: b.created_at, reverse=True)
    for bead in finished[:DONE_SHOWN]:
        card = _card(bead, working, costs)
        card["state"] = bead.loop
        card["dropped"] = LABEL_DROPPED in bead.labels
        card["notes"] = notes.get(bead.id, 0)
        columns["done"].append(card)
    return [
        {
            "key": key,
            "title": title,
            "beads": columns[key],
            "more": max(0, len(finished) - DONE_SHOWN) if key == "done" else 0,
            "total": len(finished) if key == "done" else len(columns[key]),
        }
        for key, title, _ in COLUMNS
    ]


def _estimate(project: Project, bead: Bead, sessions: list[Any], events: list[Any]) -> float:
    """About what it costs to build ``bead`` from here (an estimate)."""
    tier = actions.tier_of(bead)
    first = "test" if tier in project.cfg.tests.tester else "code"
    table = forecast.averages(sessions)
    cost = forecast.forecast_bead(tier, first, table, forecast.rounds_per_bead(events))
    return round(float(cost["expected"]), 2)


def needs_you(
    project: Project,
    waiting: list[inbox.Item] | None = None,
    sessions: list[Any] | None = None,
    events: list[Any] | None = None,
) -> list[dict[str, Any]]:
    """What waits for the human, each with what is needed to answer it.

    Merged work stays here only when an explicit visual check remains.
    """
    cfg = project.cfg
    items = inbox.collect(project) if waiting is None else waiting
    out = []
    for item in items:
        if item.kind == "merged" and not item.extra.get("look"):
            continue
        row: dict[str, Any] = {
            "kind": item.kind,
            "bead": item.bead,
            "title": item.title,
            "why": item.why,
            "since": item.since,
        }
        try:
            bead = project.tracker.show(item.bead)
        except TrackerError:
            bead = None
        if bead is not None:
            row["tier"] = bead.tier or ""
            row["description"] = bead.description.strip()[:2400]
            row["acceptance"] = bead.acceptance.strip()[:1600]
        if item.kind in ("parked", "spec-question"):
            asked_by, _, question = item.why.partition(": ")
            who = asked_by.replace("Parked by ", "").replace("Escalated to ", "").strip()
            asked = question.strip() or item.why
            row["question"] = asked.removeprefix(f"{item.bead}:").strip()  # the card names it
            row["asked_by"] = who if question and item.kind == "parked" else ""
            answers = (
                questions.for_bead(project, bead, item.kind, item.why)
                if bead is not None
                else {"options": [], "pick": 0, "because": "", "by_forge": False}
            )
            row.update(answers)
            row["after"] = (
                f"{cfg.agents.coder} continues this task with your answer. "
                "Other tasks can continue in the meantime."
            )
        elif item.kind == "follow-up" and bead is not None:
            parent, finding = review.source_of(project, bead)
            row["from_bead"] = parent
            row["proven"] = bool(finding is not None and finding.repro == "fails")
            row["estimate_usd"] = _estimate(project, bead, sessions or [], events or [])
        elif item.kind == "merge":
            row["url"] = str(item.extra.get("pr_url") or "")
        out.append(row)
    return out


def bead_detail(project: Project, bead_id: str) -> Result:
    """One bead, for the side drawer: the ask, who did what, findings, commits."""
    shown = showbead.timeline(project, bead_id)
    if not shown.ok:
        return shown
    cfg, data = project.cfg, shown.data
    bead = project.tracker.show(bead_id)
    repo = remote_url(cfg.primary)
    people: dict[tuple[str, str], dict[str, Any]] = {}
    for s in data["sessions_data"]:
        role = str(s.get("role") or "")
        model = str(s.get("label") or s.get("engine") or "")
        row = people.setdefault(
            (role, model),
            {
                "agent": cfg.agent_name(role) if role in ROLE_WORDS else role,
                "role": role,
                "model": model,
                "sessions": 0,
                "cost_usd": 0.0,
                "unpriced": 0,
            },
        )
        row["sessions"] += 1
        if isinstance(s.get("cost_usd"), (int, float)):
            row["cost_usd"] = round(row["cost_usd"] + float(s["cost_usd"]), 4)
        else:
            row["unpriced"] += 1
    found = []
    for rev in findings.load_all(project.store.bead_dir(bead.id)):
        for f in rev.findings:
            verdict = (
                "blocked the merge"
                if f.blocks
                else "a question for you"
                if f.ruling == "spec_question"
                else f"filed as {f.follow_up}"
                if f.follow_up
                else "noted, not blocking"
            )
            found.append(
                {
                    "id": f.id,
                    "round": rev.round,
                    "severity": f.severity,
                    "title": f.title,
                    "problem": f.problem,
                    "where": f.where(),
                    "verdict": verdict,
                    "blocked": f.blocks,
                    "reason": f.ruling_reason or f.demoted,
                    "proof": f.repro_file if f.repro == "fails" else "",
                    "by_test": f.auto,
                }
            )
    history = [
        {"at": e.get("at", ""), "kind": e.get("kind", ""), "text": e.get("plain") or e.get("text")}
        for e in data["timeline"]
        if e.get("kind") != "finding"
    ]
    state = str(data["state"])
    return Result(
        True,
        shown.message,
        data={
            "id": bead.id,
            "title": bead.title,
            "state": state,
            "pair": {
                "task": bead.id,
                "coder": cfg.agents.coder,
                "reviewer": cfg.agents.reviewer,
                "integration": list(
                    project.store.bead_state(bead.id).get("integration_inputs") or {}
                ),
            }
            if cfg.slots.dynamic and not bead.is_epic
            else None,
            "state_words": "dropped"
            if LABEL_DROPPED in bead.labels
            else STATE_WORDS.get(state, state),
            "tier": data["tier"],
            "work_type": work.classify(bead),
            "advice": next(
                (s["adaptive"] for s in reversed(data["sessions_data"]) if s.get("adaptive")), None
            ),
            "lessons": _lesson_rows(cfg, bead.spec()),
            "round": data["round"],
            "cost_usd": data["cost_usd"],
            "sessions": data["sessions"],
            "unpriced": data["unknown_cost_sessions"],
            "description": bead.description.strip(),
            "design": bead.design.strip(),
            "acceptance": bead.acceptance.strip(),
            "check": bead.metadata.get(work.CHECK),
            "phase": bead.metadata.get(work.PHASE),
            "observation": bead.metadata.get(work.EVIDENCE),
            "outcome": bead.metadata.get(work.OUTCOME),
            "check_base": bead.metadata.get("forge.base", cfg.project.base),
            "look": speccheck.look_items(bead.acceptance) if state in ("accept", "verify") else [],
            "people": list(people.values()),
            "findings": found,
            "history": history,
            "commits": [
                {
                    "sha": c["sha"],
                    "subject": c["subject"],
                    "url": f"{repo}/commit/{c['sha']}" if repo else "",
                }
                for c in data["commits"]
            ],
            "branch": data["branch"],
        },
    )


def windows(cfg: Any, meter: Usage, now: float) -> list[dict[str, Any]]:
    rows = []
    for provider in PROVIDERS:
        quota = meter.quota_soon(provider)  # the page never waits for a usage probe
        rows.append(
            {
                "provider": provider,
                "five_hour": quota.active_five_hour(now),
                "five_hour_resets_at": quota.five_hour_resets_at,
                "weekly": quota.active_weekly(now),
                "weekly_resets_at": quota.weekly_resets_at,
                "headroom": quota.headroom(now),
                "hot": quota.hot_reason(
                    now, cfg.rate_limits.five_hour_threshold, cfg.rate_limits.weekly_threshold
                ),
            }
        )
    return rows


def totals(figures: dict[str, Any], open_beads: list[dict[str, Any]]) -> dict[str, Any]:
    cost = figures["cost"]["total"]
    rounds = figures["review_rounds"]
    passed = int(rounds["beads_passed"])
    first = int(rounds["passed_in_round"]["1"])
    return {
        "cost_usd": cost["cost_usd"],
        "sessions": cost["sessions"],
        "unpriced": cost["unknown"],
        "merged": passed,
        "first_round": first,
        "open": len(open_beads),
        "waiting_on_you": sum(1 for b in open_beads if b.get("waiting_on") == "human"),
        "cost_per_merged": round(cost["cost_usd"] / passed, 2) if passed else None,
    }


def remote_url(primary: Path) -> str:
    """The project's GitHub (or other) remote as a web address, or ""."""
    proc = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=primary,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    url = proc.stdout.strip()
    if proc.returncode != 0 or not url:
        return ""
    if url.startswith("git@") and ":" in url:
        host, _, path = url[4:].partition(":")
        url = f"https://{host}/{path}"
    return url.removesuffix(".git") if url.startswith("http") else ""


# ---- the planning chat ----------------------------------------------------------------

HELPER_ROUTE = Route(engine="claude", model="claude-sonnet-5-5", effort="medium")
HELPER_INTRO = """You are the planning helper in forge's app, talking with {human} about the \
project in this directory. Your goal is to help {human} decide what to build and to get it \
going as beads the team can implement without asking questions.

- {human} writes short messages in a chat panel; answer briefly and plainly, in a few \
sentences or a short list. Ask one question at a time when something is open.
- You do not write code and you do not edit files. {coder} implements, {reviewer} reviews.
- Start new features with Discovery. Identify consequential unknowns, compare approaches \
and check for evidence in the project. Never access a live account yourself. If uncertain, \
propose a tiny prototype, clarify what the person will observe, and keep independent work \
parallel. Wait for results before designing work whose scope depends on the outcome. Review \
the observation with the person, then plan execution and final validation of their goal.
- When a disposable sample of the real thing is at hand (no credentials, no private content), \
look before you plan: `forge investigate "<what {human} wants>" --sample <dir>` runs read-only \
checks on a copy and saves a report with what was observed, the options and the next check. \
Tell {human} what it found and what is still unverified. It creates no tasks and decides nothing.
- When {human} states a goal rather than an edit (something new, in a subject the project \
has not dealt with), do not hand over a design. Run `forge investigate "<the goal, in their \
words>" --docs <dir> --sample <dir> --json`, with whichever of the two is at hand: --docs is a \
folder of saved documents (forge searches every file and fetches nothing), --sample a \
disposable export as CSV. Forge drafts the checks itself. Read `handoff` in the result and plan \
from it: `approach` is what to build on, `rejected` and `not_tested` say why not the others, \
`unsupported` lists what {human} asked for that nothing in hand speaks to, `acceptance` goes \
into the tasks' acceptance, `do_not_claim` stays out of every description, and `next_check` is \
what {human} is asked to do first. Hold only the tasks that depend on `unsupported` or on \
`next_check`. Say plainly what a document says and what was observed: they are not the same. \
`experiments` lists the experiments forge generated and ran in a closed cell: build only on one \
whose state is `supported`, call it an association and not a cause, and treat every other state \
(inconclusive, withheld, nothing shown, not run) as not known. When a table check found that \
something else differs between the options, add `--iterate`: forge then designs, validates and \
runs follow-up checks itself, and the handoff gains `iteration`. In it, `decisions` says for each \
question which option to prefer, if any, and `scope` the rows that holds for: plan nothing \
that needs it to hold outside them. `stop` says why forge went no further, and `needs` what \
{human} has to record before it can: those are what to ask for, not something to work around.
- You cannot search the web, and you never send anything out. If documents are missing, run the \
same command with `--research preview`: it sends nothing and prints the search queries a public \
search would send. Show them to {human}. Only {human} can send them (`--research public`, in \
their own terminal); you can then read the recording with `--replay <dir>`. Pages found that way \
are leads that nobody has checked, not authorities: `leads_only` in the handoff lists what only \
such pages speak to. Treat it like `unsupported` until {human} has read the page.
- For these plans, after approval, use `forge plan apply -` with JSON on stdin. Give the plan \
a stable name and a tasks list. Each task needs key, title, description including supported \
inputs, acceptance (a list of testable criteria), tier and depends_on (keys). Set prototype \
or validation on a task to the specific check the human must perform after merge. Only the \
person can report pass or fail in the task drawer. Include the prototype task on reapplication \
and use depends_on for consumers. Use --dry-run to preview and --assign only with permission. \
Do not create those tasks a second time with bd. Otherwise follow the ordinary steps below.
- You turn what {human} wants into beads with `bd create` (a description, a design when it \
helps, numbered acceptance criteria, the supported range of inputs, the failure behaviour, \
and a tier label: tier:trivial, tier:standard or tier:hard), set the order with dependencies, \
and check each one with `forge spec <id>`. Show {human} the bead in plain words before you \
create it, and create or assign only when {human} says yes.
- Assign a ready bead with `forge assign <id>`; a large piece of work is an epic planned \
with `forge plan <id>`. `forge status` and `forge inbox` say what is going on.
- Never invent a requirement: when {human} has not said, ask.
- When your question has a few likely answers, end the message with them, each on its own \
line in double square brackets, like `[[A command-line tool]]`. {human} clicks one, or types \
something else. Give two to four, each a complete answer; put the one you would pick first \
and say why in the message. Use the brackets for nothing else.

What the project is set up as:

{facts}
"""


_ANSWER_LINE = re.compile(r"^\s*(?:[-*]\s*)?\[\[(.+?)\]\]\s*$")


def split_answers(text: str) -> tuple[str, list[str]]:
    """A helper message and the answers it ends with (``[[an answer]]`` lines)."""
    lines = text.rstrip().splitlines()
    answers: list[str] = []
    while lines:
        last = lines[-1]
        found = _ANSWER_LINE.match(last)
        if found:
            answers.insert(0, found.group(1).strip())
        elif last.strip():
            break
        lines.pop()
    if not 2 <= len(answers) <= 6:
        return text.strip(), []
    return "\n".join(lines).rstrip(), answers


class Chat:
    """The conversation with the planning helper, kept in the state folder."""

    _busy: set[str] = set()  # projects with a reply being written, in this process
    _lock = threading.Lock()

    def __init__(self, project: Project) -> None:
        self.project = project
        self.path = project.cfg.state_dir / "chat.json"
        self.key = str(project.cfg.primary)

    def _read(self) -> dict[str, Any]:
        data = read_json(self.path, {}) or {}
        data.setdefault("messages", [])
        data.setdefault("session", "")
        data.setdefault("cost_usd", 0.0)
        return data

    def state(self) -> dict[str, Any]:
        data = self._read()
        messages = []
        for m in data["messages"][-60:]:
            if m.get("who") == "you":
                messages.append(m)
                continue
            text, answers = split_answers(str(m.get("text") or ""))
            messages.append({**m, "text": text, "options": answers})
        return {
            "messages": messages,
            "busy": self.key in self._busy,
            "cost_usd": round(float(data["cost_usd"]), 4),
        }

    def _add(self, who: str, text: str, **more: Any) -> None:
        data = self._read()
        data["messages"].append({"who": who, "text": text, "ts": time.time()})
        data.update(more)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(self.path, data)

    def send(self, text: str, *, wait: bool = False) -> Result:
        """Add the person's message and start the helper's reply."""
        text = text.strip()
        if not text:
            return Result.fail("The message is empty.", 2)
        with self._lock:
            if self.key in self._busy:
                return Result.fail("The helper is still answering the last message.", 2)
            self._busy.add(self.key)
        self._add("you", text)
        worker = threading.Thread(target=self._reply, args=(text,), daemon=True)
        worker.start()
        if wait:
            worker.join()
        return Result(True, "Sent.")

    def clear(self) -> Result:
        if self.key in self._busy:
            return Result.fail("The helper is still answering.", 2)
        self.path.unlink(missing_ok=True)
        return Result(True, "A new conversation.")

    def _reply(self, text: str) -> None:
        try:
            answer, session, cost = self._ask(text)
            data = self._read()
            self._add(
                "forge",
                answer or "(the helper gave no answer; try again)",
                session=session or data["session"],
                cost_usd=float(data["cost_usd"]) + (cost or 0.0),
            )
        except Exception as exc:  # noqa: BLE001 - said in the chat, never a silent stop
            self._add("forge", f"The helper could not answer: {exc}")
        finally:
            self._busy.discard(self.key)

    def _ask(self, text: str) -> tuple[str, str, float | None]:
        cfg = self.project.cfg
        earlier = str(self._read().get("session") or "")
        prompt = text
        if not earlier:
            intro = HELPER_INTRO.format(
                human=cfg.project.human,
                coder=cfg.agents.coder,
                reviewer=cfg.agents.reviewer,
                facts=cfg.project.facts.strip() or "(nothing recorded yet)",
            )
            prompt = f"{intro}\n# {cfg.project.human} says\n\n{text}"
        from forge import notebook

        prompt = notebook.context(cfg) + prompt
        engine = engines.get(HELPER_ROUTE.engine)
        session_id = f"chat-{int(time.time() * 1000) % 100_000_000}"
        spec = SessionSpec(
            session_id=session_id,
            role="helper",
            bead="chat",
            prompt=prompt,
            route=HELPER_ROUTE,
            cwd=cfg.primary,
            cfg=cfg,
            work_dir=cfg.state_dir / "sessions" / session_id,
            max_turns=30,
            max_usd=1.0,
            resume=earlier,
        )
        # The helper works under the person's name, and may assign and plan for
        # them (cli.HELPER_MAY); the person's other commands stay closed to it.
        env = sandbox.session_env(
            cfg,
            role="human",
            bead="",
            session_id=session_id,
            worktree=cfg.primary,
            extra={"FORGE_ROLE": "helper"},
        )
        result = run_session(
            engine,
            engine.launch(spec),
            session_id=session_id,
            cwd=cfg.primary,
            env=env,
            log_path=cfg.logs_dir / f"{session_id}.jsonl",
            header={"engine": HELPER_ROUTE.engine, "role": "helper", "bead": "", "kind": "chat"},
            timeout=600,
            kill_grace=20,
        )
        totals = result.totals
        cost, _ = engine.cost(totals, HELPER_ROUTE, cfg)
        return (totals.result_text or totals.last_text).strip(), totals.external_id, cost


# ---- changes asked for from the page --------------------------------------------------


def wanted(project: Project) -> bool:
    """True when the person pressed Start and has not pressed Stop since."""
    return bool((read_json(project.cfg.state_dir / "app.json", {}) or {}).get("run"))


def _want(project: Project, run: bool) -> None:
    project.cfg.state_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(project.cfg.state_dir / "app.json", {"run": run})


def run_control(project: Project, what: str) -> Result:
    """Start or stop ``forge run`` for the project."""
    cfg = project.cfg
    base = [sys.executable, "-m", "forge"]
    if what in ("start", "stop", "stop-now"):
        _want(project, what == "start")
    if what in ("start", "keep"):  # keep: the app starts it again without being asked
        from forge import service

        if service._lock_held(cfg):
            return Result(True, "forge is already running.")
        cfg.logs_dir.mkdir(parents=True, exist_ok=True)
        with (cfg.logs_dir / "run-from-app.log").open("ab") as log:
            subprocess.Popen(  # noqa: S603 - this installation's own forge
                [*base, "run", "--project", str(cfg.primary)],
                cwd=cfg.primary,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        return Result(True, "forge is starting.")
    if what in ("stop", "stop-now"):
        argv = [*base, "stop", "--project", str(cfg.primary)]
        proc = subprocess.run(
            [*argv, "--force"] if what == "stop-now" else argv,
            cwd=cfg.primary,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            check=False,
        )
        return Result(proc.returncode == 0, (proc.stdout or proc.stderr).strip())
    return Result.fail(f"unknown run action {what!r}", 2)


def _for_page(result: Result) -> Result:
    """A result as the page shows it: the first paragraph, no terminal commands."""
    text = result.message.strip().split("\n\n")[0]
    lines = [line for line in text.splitlines() if "forge " not in line and "bd " not in line]
    return Result(result.ok, " ".join(lines).strip() or text, result.code, result.data)


def _decided(project: Project, result: Result) -> Result:
    """What an answer did, in the page's words."""
    if not result.ok:
        return _for_page(result)
    coder = project.cfg.agents.coder
    words = {
        "coding": f"Sent. {coder} continues with your answer.",
        "merge-wait": "Accepted. The work is being merged as it is.",
        "merge": "Accepted. Its pull request waits for you.",
        "review": "The review runs again.",
        "done": "Dropped. Nothing of it is merged.",
    }
    return Result(True, words.get(str(result.data.get("state")), result.message), 0, result.data)


def act(project: Project, action: str, body: dict[str, Any]) -> Result:
    """One change asked for from the page."""
    if action == "chat":
        return Chat(project).send(str(body.get("text") or ""))
    if action == "chat-clear":
        return Chat(project).clear()
    if action == "run":
        return run_control(project, str(body.get("what") or ""))
    bead = str(body.get("bead") or "").strip()
    if not bead:
        return Result.fail("No bead was named.", 2)
    text = str(body.get("text") or "")
    if action == "decide":
        choice = body.get("choice")
        if isinstance(choice, int) and not isinstance(choice, bool):
            return _decided(project, questions.answer(project, bead, choice, via="app"))
        outcome = str(body.get("outcome") or "") or None
        if outcome not in (None, "accept", "fix", "review"):
            return Result.fail("outcome must be accept, fix or review", 2)
        return _decided(project, actions.decide(project, bead, text, outcome=outcome, via="app"))
    if action == "follow-up":
        return _for_page(
            review.decide_follow_up(project, bead, fix=bool(body.get("fix")), why=text)
        )
    if action == "drop":
        return _for_page(actions.drop(project, bead, text, via="app"))
    if action == "verify":
        outcome = body.get("result")
        if outcome not in ("pass", "fail") or not isinstance(body.get("text"), str):
            return Result.fail("Choose pass or fail and describe what happened.", 2)
        return actions.verify(project, bead, text, failed=outcome == "fail")
    if action == "seen":
        # Opening the drawer never acknowledges a human-only criterion.
        try:
            shown = project.tracker.show(bead)
            waits = shown.loop == "accept" and not speccheck.look_items(shown.acceptance)
        except TrackerError:
            waits = False
        return actions.done(project, bead) if waits else Result(True, "")
    if action == "done":
        return actions.done(project, bead)
    if action == "assign":
        return _for_page(speccheck.assign(project, bead, force=bool(body.get("force"))))
    return Result.fail(f"unknown action {action!r}", 2)


def page() -> str:
    assets = resources.files("forge.data")
    html = assets.joinpath("ui.html").read_text()
    for name in (
        "preview.js",
        "preview.css",
        "studio.js",
        "create.js",
        "workbench.js",
        "product.js",
        "create.css",
    ):
        html = html.replace(f"/* {name} */", assets.joinpath(name).read_text())
    return html


# ---- the app: several projects, kept running, restarted after an update ----------------


def code_stamp() -> float:
    """When forge's own code last changed on disk."""
    root = Path(str(resources.files("forge")))
    newest = 0.0
    for pattern in ("*.py", "*/*.py", "data/*", "prompts/*"):
        for file in root.glob(pattern):
            try:
                newest = max(newest, file.stat().st_mtime)
            except OSError:
                continue
    return newest


def _prefix(name: str) -> str:
    """A short bead prefix from a project name: "chore chart" -> "cc"."""
    words = re.findall(r"[a-z0-9]+", name.lower())
    if not words:
        return "fx"
    letters = "".join(w[0] for w in words)[:4] if len(words) > 1 else words[0][:3]
    return letters if letters[0].isalpha() else f"p{letters}"[:4]


def new_project(body: dict[str, Any], *, human: str = "") -> Result:
    """Create a project from the page: the folder, git, the checks, beads and
    (unless turned off) its own GitHub repository. The same as ``forge init``."""
    from forge import github as github_api
    from forge import starters
    from forge.setup.init import init

    name = " ".join(str(body.get("name") or "").split())
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,60}", name):
        return Result.fail("Give the project a name: letters, digits, spaces, - and _ only.", 2)
    slug = re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-")
    folder = str(body.get("folder") or "").strip() or f"~/projects/{slug}"
    directory = Path(folder).expanduser()
    if not directory.is_absolute():
        return Result.fail("The folder must be a full path, or start with ~.", 2)
    if directory.exists() and any(directory.iterdir()) and not (directory / ".git").exists():
        return Result.fail(f"{directory} already holds files that are not a git project.", 2)
    kind = str(body.get("template") or "")
    idea = str(body.get("idea") or "").strip()
    if len(idea) > 12000:
        return Result.fail("Shorten your project brief.", 2)
    if (directory / "forge.toml").exists():
        if kind and kind != "existing":
            return Result.fail("Choose an empty folder for a starter.", 2)
        registry.add(directory, name)
        key = next(p["key"] for p in registry.known() if p["path"] == str(directory.resolve()))
        return Result(True, f"{name} was already set up; it is in the list now.", data={"key": key})
    github = str(body.get("github") or "private")
    if github not in ("private", "public", "off"):
        return Result.fail("The repository is private, public or off.", 2)
    has_remote = (directory / ".git").exists() and github_api.has_origin(directory)
    if has_remote and github != "off" and kind == "existing":
        return Result.fail("This checkout already has an origin. Import locally to keep it.", 2)
    who = human or os.environ.get("USER") or "me"
    use_uv, command = True, None
    if kind:
        try:
            use_uv, command = starters.prepare(directory, kind, name, idea, body.get("design", {}))
        except (ValueError, OSError) as exc:
            return Result.fail(str(exc), 2)
    directory.mkdir(parents=True, exist_ok=True)
    made = init(
        directory,
        name=slug,
        prefix=_prefix(name),
        human=who,
        mode="local",
        github=github,
        use_uv=use_uv,
        gate=command,
        local_only=has_remote and github == "off",
    )
    if not made.ok:
        return made
    key = next((p["key"] for p in registry.known() if Path(p["path"]) == directory.resolve()), "")
    return Result(
        True,
        f"{name} is ready.",
        data={
            "key": key,
            "steps": made.data.get("steps"),
            "gate": made.data.get("gate"),
            "preview": kind in starters.VITE | {"website"},
            "vite": kind in starters.VITE,
        },
    )


class Hub:
    """The projects the app shows. It opens each when first asked for, keeps
    ``forge run`` alive where the person pressed Start, and knows when forge's
    own code has changed since the app started."""

    def __init__(self, first: Project | None, *, supervise: bool = False) -> None:
        self.first = first
        self.lock = threading.Lock()
        self.opened: dict[str, Project] = {}
        self.meters: dict[str, Usage] = {}
        self.setup: dict[str, dict[str, Any]] = {}
        self.stamp = code_stamp()
        self.port = 0
        self.previews = preview.Previews()
        self.studios: dict[Path, studio.Studio] = {}
        self.stop = threading.Event()
        if first is not None:
            registry.add(first.cfg.primary, first.cfg.project.name)
        if supervise:
            threading.Thread(target=self._watch, daemon=True).start()

    def editor(self, project: Project) -> studio.Studio:
        home = project.cfg.primary
        with self.lock:
            if home not in self.studios:
                self.studios[home] = studio.Studio(project.cfg, self.previews)
            return self.studios[home]

    def projects(self) -> list[dict[str, str]]:
        return registry.known()

    def default(self) -> str:
        listed = self.projects()
        if self.first is not None:
            home = str(self.first.cfg.primary)
            return next((p["key"] for p in listed if p["path"] == home), "")
        return listed[0]["key"] if listed else ""

    def get(self, key: str = "") -> Project | None:
        """The project for ``key`` ("" is the one the app was started in)."""
        listed = {p["key"]: p for p in self.projects()}
        key = key if key in listed else self.default()
        if key not in listed:
            return self.first
        where = listed[key]["path"]
        if self.first is not None and where == str(self.first.cfg.primary):
            return self.first
        with self.lock:
            if key not in self.opened:
                self.opened[key] = Project.open(Path(where))
            return self.opened[key]

    def meter(self, project: Project) -> Usage:
        key = str(project.cfg.primary)
        with self.lock:
            if key not in self.meters:
                self.meters[key] = Usage(project.cfg)
            return self.meters[key]

    def about(self, project: Project | None) -> dict[str, Any]:
        """What the page needs beyond one project: the list, and whether a
        restart is due."""
        from forge import service

        rows = []
        for p in self.projects():
            running = False
            picture = ""
            opened = 0.0
            try:
                other = self.get(p["key"])
                running = other is not None and service._lock_held(other.cfg)
                if other:
                    state = other.cfg.state_dir
                    health = read_json(state / "health.json", {}) or {}
                    picture = health.get("picture", "")
                    opened = max(
                        float(health.get("at", 0)),
                        (other.cfg.primary / "forge.toml").stat().st_mtime,
                    )

            except Exception:  # noqa: BLE001 - a broken project still shows in the list
                pass
            rows.append({**p, "running": running, "picture": picture, "opened": opened})
        run_stale = False
        if project is not None:
            run = read_json(project.store.run_path, {}) or {}
            if run.get("running") and _alive(run.get("pid")):
                run_stale = showbead._epoch(run.get("started")) < code_stamp()
        return {
            "projects": rows,
            "stale": code_stamp() > self.stamp,
            "run_stale": run_stale,
            "setup": self.setup.get(str(project.cfg.primary)) if project is not None else None,
        }

    def check_setup(self, project: Project) -> dict[str, Any]:
        """Run the setup checks (``forge doctor``) and keep the result."""
        from forge.setup.doctor import doctor

        result = doctor(project.cfg)
        found = {
            "checks": result.data["checks"],
            "failed": result.data["failed"],
            "warnings": result.data["warnings"],
            "at": time.time(),
        }
        self.setup[str(project.cfg.primary)] = found
        return found

    def _watch(self) -> None:
        """Keep ``forge run`` alive where it is wanted; refresh the setup checks."""
        while not self.stop.wait(5):
            for p in self.projects():
                try:
                    project = self.get(p["key"])
                    if project is None:
                        continue
                    if wanted(project):
                        run_control(project, "keep")
                    # Run the setup checks once per project here and again only
                    # when the person opens Setup. Usage is read from local files.
                    if str(project.cfg.primary) not in self.setup:
                        self.check_setup(project)
                except Exception:  # noqa: BLE001 - one broken project must not stop the rest
                    continue

    def restart(self) -> Result:
        """Take up forge's new code: running work finishes its sessions and is
        started again, and this server replaces itself."""
        for p in self.projects():
            try:
                project = self.get(p["key"])
                if project is not None and wanted(project):
                    base = [sys.executable, "-m", "forge", "stop", "--project"]
                    subprocess.run(
                        [*base, str(project.cfg.primary)],
                        capture_output=True,
                        stdin=subprocess.DEVNULL,
                        check=False,
                    )
                    _want(project, True)  # the new server starts it again
            except Exception:  # noqa: BLE001
                continue
        argv = [sys.executable, "-m", "forge", "app", "--no-open", "--port", str(self.port)]
        if self.first is not None:
            argv += ["--project", str(self.first.cfg.primary)]
        for editor in list(self.studios.values()):
            editor.close()
        threading.Timer(0.4, os.execv, args=(sys.executable, argv)).start()
        return Result(True, "Restarting. The page reloads in a moment.")


class Handler(http.server.BaseHTTPRequestHandler):
    hub: Hub
    token: str

    def _send(self, code: int, body: bytes, kind: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data: Any) -> None:
        self._send(code, json.dumps(data).encode(), "application/json")

    def _get(self, path: str, key: str) -> None:
        hub = self.hub
        project = hub.get(key)
        if path == "/api/snapshot":
            if project is None:
                self._json(200, {"empty": True, "app": hub.about(None), "now": time.time()})
                return
            data = snapshot(project, usage=hub.meter(project))
            data["key"] = key or hub.default()
            data["app"] = hub.about(project)
            self._json(200, data)
        elif path == "/api/setup" and project is not None:
            # The checks take some seconds (they ask each tool for its version):
            # a result from the last few minutes is shown as it is.
            kept = hub.setup.get(str(project.cfg.primary))
            fresh = kept is not None and time.time() - float(kept["at"]) < 300
            self._json(200, kept if fresh else hub.check_setup(project))
        elif path.startswith("/api/bead/") and project is not None:
            found = bead_detail(project, unquote(path.rsplit("/", 1)[-1]))
            self._json(
                200 if found.ok else 404, found.data if found.ok else {"error": found.message}
            )
        else:
            self._json(404, {"error": "not found"})

    def do_GET(self) -> None:  # noqa: N802 - the base class's name
        url = urlsplit(self.path)
        if url.path in ("/", "/index.html"):
            html = page().replace("__FORGE_TOKEN__", self.token)
            self._send(200, html.encode(), "text/html; charset=utf-8")
            return
        try:
            self._get(url.path, (parse_qs(url.query).get("p") or [""])[0])
        except Exception as exc:  # noqa: BLE001 - the page shows the reason and keeps polling
            self._json(500, {"error": str(exc) or repr(exc)})

    def do_POST(self) -> None:  # noqa: N802 - the base class's name
        if not self.path.startswith("/api/do/"):
            self._json(404, {"error": "not found"})
            return
        if not secrets.compare_digest(self.headers.get("X-Forge-Token") or "", self.token):
            self._json(403, {"error": "this page is out of date; reload it"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, OSError):
            self._json(400, {"error": "the request was not JSON"})
            return
        if not isinstance(body, dict):
            self._json(400, {"error": "the request was not a JSON object"})
            return
        action = self.path.rsplit("/", 1)[-1]
        try:
            project = self.hub.get(str(body.get("project") or ""))
            if action == "new-project":
                human = project.cfg.project.human if project is not None else ""
                result = new_project(body, human=human)
            elif action == "onboarding":
                from forge import onboarding

                key = body.get("project")
                if (
                    body.get("verb") == "terminal"
                    and key
                    and not any(row["key"] == key for row in self.hub.projects())
                ):
                    result = Result.fail("Unknown project.", 2)
                else:
                    result = onboarding.action(project, body)
            elif action == "restart":
                result = self.hub.restart()
            elif project is None:
                result = Result.fail("There is no project yet. Create one first.", 2)
            elif action in ("preview", "studio", "workbench"):
                key = body.get("project", "")
                if key and not any(
                    row["key"] == key and row["path"] == str(project.cfg.primary)
                    for row in self.hub.projects()
                ):
                    result = Result.fail("Unknown preview project.", 2)
                elif action == "workbench":
                    editor = self.hub.editor(project)
                    if body.get("verb") == "image":
                        try:
                            result = workbench.action(project, body)
                        except (ValueError, OSError, gitops.GitError) as exc:
                            result = Result.fail(str(exc), 2)
                    elif not editor.lock.acquire(blocking=False):
                        result = Result.fail("Another edit or check is running.")
                    else:
                        try:
                            if editor.draft and body.get("verb") in ("save", "restore", "check"):
                                raise ValueError("Finish the pending edit first.")
                            result = workbench.action(project, body)
                        except (
                            ValueError,
                            OSError,
                            gitops.GitError,
                            subprocess.SubprocessError,
                        ) as exc:
                            result = Result.fail(str(exc), 2)
                        finally:
                            editor.lock.release()
                elif action == "studio":
                    result = self.hub.editor(project).action(body)
                elif body.get("source", "main") == "main":
                    result = self.hub.editor(project).current()
                else:
                    result = self.hub.previews.status(project.cfg, body.get("source"))
            else:
                result = act(project, action, body)
        except Exception as exc:  # noqa: BLE001 - said on the page, never a dead server
            self._json(500, {"ok": False, "message": str(exc) or repr(exc)})
            return
        self._json(
            200 if result.ok else 400,
            {"ok": result.ok, "message": result.message, "data": result.data},
        )

    def log_message(self, *args: object) -> None:
        pass


def make_server(
    project: Project | None,
    port: int = 0,
    *,
    token: str | None = None,
    supervise: bool = False,
) -> http.server.ThreadingHTTPServer:
    """A server on the loopback address (port 0: any free port). ``project`` is
    the one shown first; with ``supervise`` the app keeps runs alive."""
    hub = Hub(project, supervise=supervise)
    handler = type(
        "AppHandler", (Handler,), {"hub": hub, "token": token or secrets.token_urlsafe(24)}
    )

    class AppServer(http.server.ThreadingHTTPServer):
        def server_close(self) -> None:
            hub.stop.set()
            for editor in list(hub.studios.values()):
                editor.close()
            hub.previews.close()
            super().server_close()

    server = AppServer(("127.0.0.1", port), handler)
    hub.port = hub.previews.app_port = server.server_port
    return server


def register(add: Any) -> None:
    def handler(args: argparse.Namespace) -> Result:
        from forge import cli
        from forge.config import ConfigError

        cli._human_only(args, "app")
        try:
            project: Project | None = cli._project(args)
        except (ConfigError, FileNotFoundError):
            project = None  # started outside a project: the page lists the known ones
        try:
            server = make_server(project, args.port, supervise=True)
        except OSError as exc:
            return Result.fail(f"Cannot listen on port {args.port}: {exc}", 2)
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        if project is None:
            url += "#gallery"
        print(f"forge app: {url}  (Ctrl-C stops it)", flush=True)
        if not args.no_open:
            threading.Timer(0.3, webbrowser.open, args=(url,)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return Result(True, "forge app stopped.", data={"url": url})

    for name, text in (
        ("app", "Open forge's app in the browser: every project, kept running."),
        ("ui", "The same as `forge app`."),
    ):
        p = add(name, handler, text)
        p.add_argument("--port", type=int, default=8765, help="the port on 127.0.0.1 (0: any)")
        p.add_argument("--no-open", action="store_true", help="do not open the browser")
