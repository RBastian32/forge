"""What forge is doing, in plain words, for a terminal.

Two views, each drawn again every few seconds:

``forge board``
    The project's status on one screen: how far the run is, what waits for
    you, what is being worked on and by whom, what waits its turn, what was
    finished, what the lead decided, and how full the usage windows are.

``forge agent <seat>``
    One seat of the team (``coder-1``, ``review``, ``lead``): who sits there,
    which task they are on, since when, and what they did step by step, as
    sentences ("Read the task's tests", "Ran the tests", "Handed the work off
    for review") and in the agent's own words.

Both came from the first look at the terminal layout on a real run: the old
panes printed tool calls and state names ("git look", "merge-wait", "r1"), and
it took reading them closely to see what was going on. Everything here is
derived from what forge already records; ``gather`` reads, ``render`` is pure.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import time
from typing import Any

from forge.api import Project, Result
from forge.records import read_json

SEAT_ROLES = {
    "tester": "writing the tests for",
    "coder": "coding",
    "reviewer": "reviewing",
    "judge": "ruling on the review of",
    "planner": "planning",
    "classifier": "sizing",
    "lead": "deciding a question on",
}
WAITING_KINDS = ("broken-main", "spec-question", "parked", "plan", "merge", "blocked")
BAR = 24


# ---- small helpers -------------------------------------------------------------------


def model_name(label: str) -> str:
    """ "cc/claude-sonnet-5-5" -> "Claude Sonnet"."""
    low = label.lower()
    for key, name in (
        ("opus", "Claude Opus"),
        ("sonnet", "Claude Sonnet"),
        ("haiku", "Claude Haiku"),
        ("fable", "Claude Fable"),
        ("codex", "Codex"),
        ("gpt", "Codex"),
        ("agy", "Gemini"),
        ("gemini", "Gemini"),
        ("local", "the local model"),
    ):
        if key in low:
            return name
    return label or "a model"


def ago(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 60:
        return "under a minute"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60:02d} min"


def clock(ts: Any) -> str:
    from forge.watch import parse_ts

    when = parse_ts(ts)
    return time.strftime("%H:%M", time.localtime(when)) if when else "--:--"


def clip(text: Any, width: int) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= width else flat[: max(1, width - 1)].rstrip() + "…"


def title_of(title: str) -> str:
    """A bead's title as a heading: "core: text on the screen" -> "Text on the screen"."""
    text = re.sub(r"^[a-z][a-z0-9 _-]{0,12}:\s+", "", title.strip())
    return text[:1].upper() + text[1:] if text else title


def wrap(text: str, width: int, indent: str) -> list[str]:
    import textwrap

    return textwrap.wrap(
        " ".join(text.split()),
        width=max(20, width),
        initial_indent=indent,
        subsequent_indent=indent,
    ) or [indent]


# ---- one step of an agent, as a sentence ---------------------------------------------


def step(
    event: dict[str, Any], *, gate: str = "", tests: str = "", prove: str = "", cwd: str = ""
) -> str:
    """What one recorded step of a session was, as a short sentence."""
    from forge.watch import classify_tool

    if event.get("type") == "message":
        said = " ".join(str(event.get("text") or "").split())
        if said.startswith(("{", "```json")) and re.search(
            r'"(rulings|findings|decision|tier|problems|verdict)"', said
        ):
            return "Gave its answer to forge"
        return f"“{clip(said, 300)}”"
    tool, detail = str(event.get("tool") or ""), str(event.get("detail") or "")
    if tool in ("StructuredOutput", "structured_output") or detail.lstrip().startswith(
        '{"decision"'
    ):
        return "Gave its answer to forge"
    first_prove = prove.split()[0] if prove.split() else ""
    if first_prove and first_prove in detail:
        return "Ran a test that proves (or fails to prove) a finding"
    wrapper = re.match(r"""^\S*(?:zsh|bash|sh) -l?c (['"])(.*)\1$""", detail, re.DOTALL)
    if wrapper:  # Codex runs every command through a login shell
        tool, detail = "Bash", wrapper.group(2)
    else:  # the same, cut short before its closing quote
        cut = re.match(r"""^\S*(?:zsh|bash|sh) -l?c ['"]?(.*)$""", detail, re.DOTALL)
        if cut:
            tool, detail = "Bash", cut.group(1)
    flat = " ".join(detail.split())
    if re.match(r"^(?:python3?|node|perl|ruby) (?:- ?<<|-c\b|-e\b)", flat):
        return "Ran a short script of its own"
    first_gate = gate.split()[0] if gate.split() else ""
    first_tests = tests.split()[0] if tests.split() else ""
    if first_gate and first_gate in flat and "FAST=1" not in flat:
        return "Ran the project's full check"
    if (first_tests and first_tests in flat) or (first_gate and first_gate in flat):
        return "Ran the tests"
    forge_call = re.search(
        r"\bforge (handoff|park|block|dispute|discovered|findings|rulings|plan|note)\b", flat
    )
    if forge_call:
        return {
            "handoff": "Handed the work off for review",
            "park": "Stopped to ask a question",
            "block": "Reported that the main branch itself is broken",
            "dispute": "Disputed a finding of the review",
            "discovered": "Filed something it found for later",
            "findings": "Submitted the review",
            "rulings": "Submitted its rulings on the review",
            "plan": "Submitted the plan",
            "note": "Left a note on the task",
        }[forge_call.group(1)]
    kind, label, what = classify_tool(tool, detail, cwd)
    what = what.replace(cwd.rstrip("/") + "/", "") if cwd else what
    if kind == "read":
        return f"Read {clip(what, 110)}"
    if kind == "edit":
        return f"{'Wrote' if label.startswith('write') else 'Edited'} {clip(what, 110)}"
    if kind == "search":
        return f"Searched the project: {clip(what, 100)}"
    if kind == "test":
        return "Ran the tests"
    if kind in ("lint", "format"):
        return "Checked the code's style and types"
    if kind == "git":
        return {
            "commit": "Committed its changes",
            "merge": "Merged a branch",
            "rebase": "Moved its work onto the newest main branch",
            "branch": "Started a branch for the task",
            "git look": "Looked at what has changed (git)",
        }.get(label, "Used git")
    if kind == "bead":
        return "Looked the task up" if label == "bead info" else "Updated the task's record"
    if kind == "state":
        return "Told forge how far it is"
    if kind == "agent":
        return f"Started a helper: {clip(what, 90)}"
    return f"Ran a command: {clip(what, 100)}"


# ---- gathering ------------------------------------------------------------------------


def gather(project: Project) -> dict[str, Any]:
    """Everything the board shows. Reads only."""
    from forge import lead, spend, ui
    from forge.queueview import blockers_of
    from forge.watch import parse_ts

    cfg, store = project.cfg, project.store
    snap = ui.snapshot(project)
    run = read_json(store.dir / "run.json") or {}
    started = parse_ts(run.get("started")) or 0.0
    running = bool(snap.get("running"))
    events = store.events_so_far()
    since = [e for e in events if (parse_ts(e.get("ts")) or 0.0) >= started] if started else []
    merged_at = {str(e.get("bead")): str(e.get("ts")) for e in since if e.get("type") == "merge"}
    open_beads = {b.id: b for b in project.tracker.list()}
    cards = {c["id"]: c for lane in snap["board"] for c in lane["beads"]}
    live = {str(s.get("bead")): s for s in run.get("sessions") or [] if running}

    working: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []
    idle: list[dict[str, Any]] = []
    for bead_id, bead in open_beads.items():
        card = cards.get(bead_id, {})
        session = live.get(bead_id)
        item: dict[str, Any] = {
            "id": bead_id,
            "title": title_of(bead.title),
            "tier": card.get("tier") or "",
            "round": int(card.get("round") or 0),
            "state": str(card.get("state") or ""),
        }
        if session:
            role = str(session.get("role") or "")
            item.update(
                who=cfg.agent_name(role) if role in SEAT_ROLES else role,
                doing="fixing what the review found in"
                if role == "coder" and item["state"] == "returned"
                else SEAT_ROLES.get(role, role),
                since=str(session.get("started") or ""),
                model=model_name(str(session.get("label") or "")),
            )
            working.append(item)
        elif not bead.assignee:
            idle.append(item)
        elif item["state"] in ("new", "blocked", "planned") and bead.open_blockers:
            # `bd list` names no blockers; ask for this bead's own.
            ids = blockers_of(project, bead_id)
            item["after"] = [title_of(open_beads[i].title) if i in open_beads else i for i in ids]
            waiting.append(item)
        else:
            item["note"] = _between(str(item["state"]), cfg)
            waiting.append(item)

    on = lead.is_on(cfg)
    needs: list[dict[str, Any]] = []
    with_lead: list[dict[str, Any]] = []
    for row in snap.get("inbox") or []:
        if row.get("kind") not in WAITING_KINDS:
            continue
        asked = open_beads.get(str(row.get("bead")))
        mine = False
        if on and asked is not None:
            stop, why = lead.triage(project, asked)
            mine = stop is not None and not why
        entry = {
            "id": row.get("bead"),
            "title": title_of(str(row.get("title") or "")),
            "why": str(row.get("why") or ""),
            "kind": row.get("kind"),
        }
        (with_lead if mine else needs).append(entry)
    later = sum(1 for row in snap.get("inbox") or [] if row.get("kind") in ("follow-up", "merged"))

    done: list[dict[str, Any]] = [
        {
            "id": bead_id,
            "title": title_of(str(cards.get(bead_id, {}).get("title") or bead_id)),
            "at": ts,
            "round": int(cards.get(bead_id, {}).get("round") or 0),
        }
        for bead_id, ts in merged_at.items()
    ]
    done.sort(key=lambda d: str(d["at"]), reverse=True)
    decided = [r for r in lead.decisions(project) if (parse_ts(r.get("ts")) or 0.0) >= started]
    today = spend.Ledger(__import__("pathlib").Path(cfg.spend.ledger).expanduser()).spent_today()
    return {
        "project": cfg.project.name,
        "human": cfg.project.human,
        "running": running,
        "started": str(run.get("started") or ""),
        "lead_on": on,
        "lead_name": cfg.agents.lead,
        "working": working,
        "waiting": waiting,
        "idle": idle,
        "needs": needs,
        "with_lead": with_lead,
        "later": later,
        "done": done,
        "decided": decided,
        "spent_today": float(today.get("all", 0.0)),
        "cap_today": float(cfg.spend.per_day_usd),
        "usage": snap.get("usage") or [],
    }


def _between(state: str, cfg: Any) -> str:
    return {
        "new": "next in line for a coder",
        "coding": "waits for a free coder",
        "returned": f"goes back to {cfg.agents.coder} with the review's findings",
        "rebase": f"{cfg.agents.coder} has to bring it up to date with main",
        "review": f"waits for {cfg.agents.reviewer} to review it",
        "rebased": "waits for a second look after it was brought up to date",
        "judge": "the review's findings wait for a ruling",
        "merge-wait": "passed review; being merged",
        "merge": "passed review; its pull request waits to be merged",
        "parked": "stopped with a question",
        "escalated": "stopped with a question about the specification",
        "plan-review": "its plan waits for approval",
        "planning": "being planned",
    }.get(state, state)


# ---- the board ------------------------------------------------------------------------


def render_board(data: dict[str, Any], width: int = 100, now: float | None = None) -> list[str]:
    from forge.watch import parse_ts

    now = time.time() if now is None else now
    width = max(60, width)
    inner = width - 4
    out: list[str] = []

    def head(text: str) -> None:
        out.extend(["", f" {text}"])

    state = "running" if data["running"] else "NOT RUNNING (start it with: forge run)"
    lead_text = (
        f"{data['lead_name']} answers questions" if data["lead_on"] else "questions come to you"
    )
    out.append(f" FORGE  {data['project']}   {state}   {lead_text}")
    out.append(" " + "─" * (width - 2))

    done, working, waiting = len(data["done"]), len(data["working"]), len(data["waiting"])
    asked = len(data["needs"]) + len(data["with_lead"])
    total = done + working + waiting
    filled = round(BAR * done / total) if total else 0
    bar = "█" * filled + "░" * (BAR - filled)
    out.append(f" This run  {bar}  {done} of {total} tasks done")
    parts = []
    if working:
        parts.append(f"{working} being worked on")
    if waiting - asked > 0:
        parts.append(f"{waiting - asked} waiting their turn")
    if asked:
        parts.append(f"{asked} stopped with a question")
    if parts:
        out.append(" " * 11 + " · ".join(parts))
    began = parse_ts(data["started"])
    line = f" Started {clock(data['started'])} ({ago(now - began)} ago)" if began else " "
    cap = f" of ${data['cap_today']:.0f}" if data["cap_today"] else ""
    out.append(f"{line} · spent today ${data['spent_today']:.2f}{cap} (est., every project)")

    head("NEEDS YOU")
    if not data["needs"]:
        tail = ""
        if data["with_lead"]:
            tail = f" {data['lead_name']} is looking at {len(data['with_lead'])} question(s)."
        out.append("   Nothing." + tail)
    for item in data["needs"]:
        out.append(f"   {clip(item['title'], inner - 12)}  ({item['id']})")
        out.extend(wrap(_plain_why(item["why"]), inner - 4, "       "))
        out.append(f'       Answer it with: forge inbox   or   forge decide {item["id"]} "..."')
    if data["later"]:
        out.append(
            f"   Not urgent: {data['later']} item(s) to look over when you have time (forge inbox)."
        )

    head("BEING WORKED ON")
    if not data["working"] and not data["with_lead"]:
        out.append("   Nothing right now.")
    for item in data["working"]:
        since = parse_ts(item.get("since"))
        took = f" · {ago(now - since)}" if since else ""
        rnd = f" (round {item['round']})" if item["round"] > 1 else ""
        out.append(f"   {clip(item['title'], inner - 12)}  ({item['id']})")
        out.append(
            f"       {item['who']} is {item['doing']} it{rnd}{took} · {item.get('model', '')}"
        )
    for item in data["with_lead"]:
        if any(w["id"] == item["id"] for w in data["working"]):
            continue
        out.append(f"   {clip(item['title'], inner - 12)}  ({item['id']})")
        out.append(f"       stopped with a question; {data['lead_name']} takes it next")

    rest = [w for w in data["waiting"] if not any(n["id"] == w["id"] for n in data["needs"])]
    rest = [w for w in rest if not any(n["id"] == w["id"] for n in data["with_lead"])]
    head("WAITING THEIR TURN")
    if not rest:
        out.append("   Nothing.")
    for item in rest:
        out.append(f"   {clip(item['title'], inner - 12)}  ({item['id']})")
        if item.get("after"):
            out.extend(
                wrap(
                    "starts when these are done: " + "; ".join(item["after"]), inner - 4, "       "
                )
            )
        else:
            out.append(f"       {item.get('note', '')}")
    if data["idle"]:
        ids = ", ".join(i["id"] for i in data["idle"][:6])
        out.append(f"   Not handed to the team: {len(data['idle'])} ({ids}); see forge inbox.")

    head("DONE IN THIS RUN")
    if not data["done"]:
        out.append("   Nothing yet.")
    for item in data["done"][:8]:
        how = "passed review first time" if item["round"] <= 1 else f"{item['round']} review rounds"
        out.append(f"   ✓ {clock(item['at'])}  {clip(item['title'], inner - 40)}  · {how}")
    if len(data["done"]) > 8:
        out.append(f"   … and {len(data['done']) - 8} more.")

    if data["lead_on"] or data["decided"]:
        head(f"WHAT {data['lead_name'].upper()} DECIDED FOR YOU   (all of it: forge decisions)")
        if not data["decided"]:
            out.append("   Nothing yet: nothing has stopped.")
        for row in data["decided"][-4:]:
            passed = row.get("decision") == "escalate"
            verb = {
                "pick": "chose",
                "answer": "answered",
                "accept": "accepted the work as it is",
                "review": "sent it back to review",
                "fix": "had it fixed",
                "close": "closed it",
            }.get(str(row.get("decision")), str(row.get("decision")))
            what = (
                f"passed to you: {row.get('reason')}"
                if passed
                else f"{verb}: {row.get('text') or row.get('reason')}"
            )
            name = title_of(str(row.get("title") or "")) or str(row.get("bead"))
            out.append(f"   {clock(row.get('ts'))}  {clip(name, inner - 22)}  ({row.get('bead')})")
            out.extend(wrap(what, inner - 4, "       ")[:3])

    head("USAGE OF YOUR SUBSCRIPTIONS")
    names = {"claude": "Claude", "codex": "Codex", "agy": "Gemini"}
    if not data["usage"]:
        out.append("   not known")
    for row in data["usage"]:
        five, week = row.get("five_hour"), row.get("weekly")
        name = names.get(str(row.get("provider")), str(row.get("provider")))
        if five is None and week is None:
            out.append(f"   {name:<7} not known")
        else:
            hot = "   FULL, waiting" if row.get("hot") else ""
            out.append(
                f"   {name:<7} {_bar(five)} {_pct(five):>4} of 5 hours   "
                f"{_bar(week)} {_pct(week):>4} of the week{hot}"
            )
    return [line[:width] for line in out]


def _bar(value: Any, cells: int = 10) -> str:
    if not isinstance(value, (int, float)):
        return "░" * cells
    filled = max(0, min(cells, round(cells * float(value) / 100)))
    return "█" * filled + "░" * (cells - filled)


def _pct(value: Any) -> str:
    return f"{float(value):.0f}%" if isinstance(value, (int, float)) else "?"


def _plain_why(why: str) -> str:
    text = re.sub(r"^Parked by forge:\s*", "forge stopped it: ", why.strip())
    text = re.sub(r"^Parked by (\S+):\s*", r"\1 asks: ", text)
    return re.sub(r"^Escalated to \S+:\s*", "The review and the task disagree: ", text)


# ---- one seat --------------------------------------------------------------------------


def seats(cfg: Any) -> list[str]:
    return [*(f"coder-{i + 1}" for i in range(len(cfg.coder_worktrees()))), "review", "lead"]


def gather_seat(project: Project, seat: str, lines: int = 200) -> dict[str, Any]:
    """What one seat is doing now, or did last."""
    cfg, store = project.cfg, project.store
    slot = "aux" if seat == "lead" else seat
    run = read_json(store.dir / "run.json") or {}
    live = [s for s in run.get("sessions") or [] if s.get("slot") == slot and run.get("running")]
    session = live[0] if live else None
    events = store.events_so_far()
    last = None
    if session is None:
        ended = [e for e in events if e.get("type") == "session_ended" and e.get("slot") == slot]
        last = ended[-1] if ended else None
    sid = str((session or last or {}).get("session") or "")
    mine = [
        e for e in events if e.get("session") == sid and e.get("type") in ("tool_call", "message")
    ]
    tests = cfg.tests.command.split("{")[0].strip() if cfg.tests.command else ""
    cwd = str((session or {}).get("worktree") or "")
    steps = grouped(
        [
            {
                "at": str(e.get("ts") or ""),
                "text": step(
                    e,
                    gate=cfg.project.gate,
                    tests=tests,
                    prove=cfg.review.repro_command,
                    cwd=cwd,
                ),
            }
            for e in mine[-lines:]
        ]
    )
    row = session or last or {}
    role = str(row.get("role") or "")
    title = str(row.get("title") or "")
    if not title and row.get("bead"):
        try:
            title = project.tracker.show(str(row["bead"])).title
        except Exception:  # noqa: BLE001 - a title is a nicety
            title = ""
    return {
        "seat": seat,
        "working": session is not None,
        "running": bool(run.get("running")),
        "who": cfg.agent_name(role) if role in SEAT_ROLES else "",
        "doing": SEAT_ROLES.get(role, role),
        "bead": str(row.get("bead") or ""),
        "title": title_of(title) if title else "",
        "since": str((session or {}).get("started") or ""),
        "ended": str((last or {}).get("ts") or ""),
        "outcome": str((last or {}).get("outcome") or ""),
        "model": model_name(str(row.get("label") or "")),
        "steps": steps,
        "count": len(mine),
    }


def grouped(steps: list[dict[str, str]]) -> list[dict[str, str]]:
    """Steps in a row that are the same kind become one line: six reads are
    "Read 9 files: a.cpp, b.hpp, ...", three test runs are "Ran the tests (3 times)"."""
    out: list[dict[str, Any]] = []
    for item in steps:
        text = item["text"]
        files = _files(text) if text.startswith("Read ") else []
        last = out[-1] if out else None
        if last is not None and files and last.get("files") is not None:
            for name in files:
                if name not in last["files"]:
                    last["files"].append(name)
            continue
        if last is not None and not files and last["text"] == text and last.get("files") is None:
            last["times"] = int(last.get("times") or 1) + 1
            continue
        out.append({"at": item["at"], "text": text, "files": files if files else None})
    done = []
    for item in out:
        text = item["text"]
        if item.get("files"):
            names = item["files"]
            shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
            text = f"Read {len(names)} file{'s' if len(names) != 1 else ''}: {shown}"
        elif int(item.get("times") or 1) > 1:
            text = f"{text} ({item['times']} times)"
        done.append({"at": item["at"], "text": text})
    return done


def _files(read_sentence: str) -> list[str]:
    names = []
    for part in read_sentence[5:].split(","):
        part = part.strip()
        if part.endswith(("…", "...")):
            continue  # a name that was cut short says nothing
        name = part.split(":")[0].rsplit("/", 1)[-1]
        if name and name not in names:
            names.append(name)
    return names


SEAT_TITLES = {"review": "REVIEW", "lead": "LEAD"}
OUTCOMES = {
    "ok": "finished",
    "crash": "the session failed",
    "timeout": "ran out of time",
    "limit": "was cut short by a usage limit",
    "outage": "was cut short by an outage",
    "max_turns": "ran out of steps",
    "budget": "ran out of its budget",
    "interrupted": "was stopped",
}


def render_seat(
    data: dict[str, Any], width: int = 80, height: int = 30, now: float | None = None
) -> list[str]:
    from forge.watch import parse_ts

    now = time.time() if now is None else now
    width = max(40, width)
    name = SEAT_TITLES.get(data["seat"], data["seat"].replace("-", " ").upper())
    who = f" · {data['who']}" if data["who"] else ""
    status = "working" if data["working"] else "idle"
    out = [f" {name}{who}   {status}", " " + "─" * (width - 2)]
    task = f"{data['title']} ({data['bead']})" if data["bead"] else ""
    if data["working"]:
        since = parse_ts(data["since"])
        out.extend(wrap(f"{data['who']} is {data['doing']}: {task}", width - 2, " "))
        took = f"{ago(now - since)} so far" if since else ""
        out.append(
            f" Started {clock(data['since'])} · {took} · {data['model']} · {data['count']} steps"
        )
        out.append("")
        out.append(" What it has done, newest last")
    elif data["bead"]:
        what = OUTCOMES.get(data["outcome"], data["outcome"] or "finished")
        out.extend(
            wrap(
                f"Nothing right now. Last: {data['who']} was {data['doing']} {task}; "
                f"{what} at {clock(data['ended'])}.",
                width - 2,
                " ",
            )
        )
        if not data["running"]:
            out.append(" forge is not running.")
        out.append("")
        out.append(" What it did then")
    else:
        out.append(" Nothing yet." + ("" if data["running"] else " forge is not running."))
        return out
    room = max(3, height - len(out) - 1)
    entries: list[list[str]] = []
    for item in data["steps"]:
        import textwrap

        entry = textwrap.wrap(
            " ".join(item["text"].split()),
            width=max(20, width - 2),
            initial_indent=f"   {clock(item['at'])}  ",
            subsequent_indent=" " * 10,
        )[:4]
        entries.append(entry or [f"   {clock(item['at'])}"])
    body: list[str] = []
    for entry in reversed(entries):  # the newest that fit, whole entries only
        if len(body) + len(entry) > room:
            break
        body = entry + body
    out.extend(body)
    return [line[:width] for line in out]


# ---- commands --------------------------------------------------------------------------


def _draw(lines: list[str], watch: bool) -> None:
    tty = sys.stdout.isatty()
    lead_in = "\x1b[2J\x1b[H" if watch and tty else ""
    sys.stdout.write(lead_in + "\n".join(lines) + "\n")
    sys.stdout.flush()


def _loop(make: Any, paint: Any, watch: bool, interval: float) -> Result:
    """Draw once, or again whenever what is shown has changed. On a real
    terminal the lines are framed and coloured (``style``); a pipe gets them plain."""
    from forge import style

    previous: list[str] | None = None
    fancy = style.wanted()
    try:
        while True:
            size = shutil.get_terminal_size((100, 40))
            edge = 2 if fancy else 0
            try:
                lines = make(size.columns - edge, size.lines - edge)
                if fancy:
                    lines = paint(lines, size.columns)
            except Exception as exc:  # noqa: BLE001 - a view must not die on one bad read
                lines = [f" (could not read the project just now: {exc})"]
            if lines != previous:
                _draw(lines, watch)
                previous = lines
            if not watch:
                return Result(True, "")
            time.sleep(max(0.5, interval))
    except (KeyboardInterrupt, BrokenPipeError):
        return Result(True, "")


def register(add: Any) -> None:
    from forge import style

    def board(args: argparse.Namespace) -> Result:
        from forge import cli

        project = cli._project(args)
        if args.json:
            return Result(True, "", data=gather(project))
        return _loop(
            lambda w, _h: render_board(gather(project), w),
            style.paint_board,
            args.watch,
            args.interval,
        )

    p = add(
        "board", board, "The project's status in plain words: progress, who does what, what waits."
    )
    p.add_argument("--watch", action="store_true", help="keep the screen up to date")
    p.add_argument("--interval", type=float, default=3.0, help="seconds between updates")

    def agent(args: argparse.Namespace) -> Result:
        from forge import cli

        project = cli._project(args)
        known = seats(project.cfg)
        if args.seat not in known:
            return Result.fail(f"No seat {args.seat!r}. The seats are: {', '.join(known)}.", 2)
        if args.json:
            return Result(True, "", data=gather_seat(project, args.seat))
        return _loop(
            lambda w, h: render_seat(gather_seat(project, args.seat), w, h),
            style.paint_seat,
            args.watch,
            args.interval,
        )

    p = add("agent", agent, "What one seat of the team is doing, step by step, in sentences.")
    p.add_argument("seat", help="coder-1, coder-2, ..., review or lead")
    p.add_argument("--watch", action="store_true", help="keep the screen up to date")
    p.add_argument("--interval", type=float, default=2.0, help="seconds between updates")
