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
import contextlib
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
WAITING_KINDS = ("broken-main", "spec-question", "parked", "plan", "merge", "verify", "blocked")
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

FORGE_VERBS = (
    (r"handoff\b", "Handed the work off for review"),
    (r"park\b", "Stopped to ask a question"),
    (r"block\b", "Reported that the main branch itself is broken"),
    (r"dispute\b", "Disputed a finding of the review"),
    (r"discovered\b", "Filed something it found for later"),
    (r"findings submit\b", "Submitted the review"),
    (r"rulings submit\b", "Submitted its rulings on the review"),
    (r"plan submit\b", "Submitted the plan"),
    (r"note\b", "Left a note on the task"),
)


def _segments(command: str) -> list[str]:
    """The commands of a shell line, each without leading ``VAR=value``."""
    from forge.watch import _ENV_PREFIX, _SPLIT

    flat = " ".join(command.split())
    return [_ENV_PREFIX.sub("", part.strip()) for part in _SPLIT.split(flat) if part.strip()]


def _runs(segments: list[str], command: str) -> bool:
    """Whether the shell line runs ``command`` (a project's own gate, test or
    proving command): each of that command's steps starts one of the line's
    steps. Reading the script (``cat scripts/gate.sh``) is not running it."""
    template = command.split("{")[0].strip()
    wanted = _segments(template)
    if not wanted:
        return False
    return all(any(seg == w or seg.startswith(w + " ") for seg in segments) for w in wanted)


def step(
    event: dict[str, Any], *, gate: str = "", tests: str = "", prove: str = "", cwd: str = ""
) -> str:
    """What one recorded step of a session was, as a short sentence."""
    from forge.watch import SHELL_TOOLS, classify_tool

    if event.get("type") == "message":
        said = " ".join(str(event.get("text") or "").split())
        if said.startswith(("{", "```json")) and re.search(
            r'"(rulings|findings|decision|tier|problems|verdict|summary)"', said
        ):
            return "Gave its answer to forge"
        return f"“{clip(said, 300)}”"
    tool, detail = str(event.get("tool") or ""), str(event.get("detail") or "")
    if tool in ("StructuredOutput", "structured_output") or detail.lstrip().startswith(
        '{"decision"'
    ):
        return "Gave its answer to forge"
    wrapper = re.match(r"""^\S*(?:zsh|bash|sh) -l?c (['"])(.*)\1$""", detail, re.DOTALL)
    if wrapper:  # Codex runs every command through a login shell
        tool, detail = "Bash", wrapper.group(2)
    else:  # the same, cut short before its closing quote
        cut = re.match(r"""^\S*(?:zsh|bash|sh) -l?c ['"]?(.*)$""", detail, re.DOTALL)
        if cut:
            tool, detail = "Bash", cut.group(1)
    if tool in SHELL_TOOLS or tool == "":
        flat = " ".join(detail.split())
        segments = _segments(flat)
        if any(
            re.match(r"^(?:python3?|node|perl|ruby) (?:- ?<<|-c\b|-e\b)", seg)
            for seg in segments[:1]
        ):
            return "Ran a short script of its own"
        # The project's own commands, most specific first. A command is run
        # when it starts a step of the line, not when its name is mentioned.
        if prove and _runs(segments, prove):
            return "Ran a test that proves (or fails to prove) a finding"
        if gate and _runs(segments, gate) and not flat.startswith("FAST=1"):
            return "Ran the project's full check"
        if (tests and _runs(segments, tests)) or (gate and _runs(segments, gate)):
            return "Ran the tests"
        for seg in segments:
            call = re.match(r"^(?:uv run )?forge (.+)$", seg)
            if call and "--help" not in seg and not re.search(r"\s-h\b", seg):
                for pattern, sentence in FORGE_VERBS:
                    if re.match(pattern, call.group(1)):
                        return sentence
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
        return "Used a forge command"
    if kind == "agent":
        return f"Started a helper: {clip(what, 90)}"
    return f"Ran a command: {clip(what, 100)}"


# ---- gathering ------------------------------------------------------------------------

# What does not change is asked of bd once: a closed bead's title and rounds,
# a bead's title, and which beads a bead waits for. A view is redrawn every few
# seconds, and bd is the same database the run itself works in.
_KEPT: dict[tuple[str, str, str], Any] = {}


def _kept(project: Project, what: str, bead_id: str) -> Any:
    key = (str(project.cfg.primary), what, bead_id)
    if key not in _KEPT:
        try:
            bead = project.tracker.show(bead_id)
        except Exception:  # noqa: BLE001 - a title is a nicety; ask again next time
            return None
        for name, value in (
            ("title", bead.title),
            ("round", int(bead.round or 0)),
            ("deps", [d.id for d in bead.dependencies if d.dep_type == "blocks" and d.id]),
        ):
            _KEPT[(key[0], name, bead_id)] = value
    return _KEPT.get(key)


def run_of(project: Project) -> tuple[dict[str, Any], bool]:
    """``run.json`` and whether that forge run is really going (its process lives)."""
    from forge.ui import _alive

    run = read_json(project.store.run_path, {}) or {}
    return run, bool(run.get("running")) and _alive(run.get("pid"))


def usage_rows(cfg: Any, now: float) -> list[dict[str, Any]]:
    """How full the subscriptions are, from what is already written down. A
    view never starts a program to find out: Gemini's figure is the reading
    forge run keeps for every process on this machine."""
    from forge import usage as usage_mod

    meter = _METERS.setdefault(str(cfg.primary), usage_mod.Usage(cfg))
    rows = []
    for provider in ("claude", "codex", "agy"):
        quota = usage_mod.peek_agy_shared(now) if provider == "agy" else meter.quota(provider)
        rows.append(
            {
                "provider": provider,
                "five_hour": quota.active_five_hour(now),
                "weekly": quota.active_weekly(now),
                "hot": quota.hot_reason(
                    now, cfg.rate_limits.five_hour_threshold, cfg.rate_limits.weekly_threshold
                ),
            }
        )
    return rows


_METERS: dict[str, Any] = {}
FORGE_JOBS = {
    "merge": "merging",
    "maingate": "checking the main branch after",
    "mutation": "testing the tests of",
}


def gather(project: Project) -> dict[str, Any]:
    """Everything the board shows. Reads only, and asks bd for the open beads
    and the merged ones once each."""
    from forge import actions, inbox, lead, spend
    from forge.states import state_of
    from forge.watch import parse_ts

    cfg, store = project.cfg, project.store
    now = time.time()
    run, running = run_of(project)
    started = parse_ts(run.get("started")) or 0.0
    events = store.events_so_far()
    since = [e for e in events if (parse_ts(e.get("ts")) or 0.0) >= started] if started else []
    merged_at = {str(e.get("bead")): str(e.get("ts")) for e in since if e.get("type") == "merge"}
    open_list = project.tracker.list()
    open_beads = {b.id: b for b in open_list}
    live: dict[str, dict[str, Any]] = {}
    for session in run.get("sessions") or [] if running else []:
        live.setdefault(str(session.get("bead")), session)

    on = lead.is_on(cfg)
    needs: list[dict[str, Any]] = []
    with_lead: list[dict[str, Any]] = []
    later = {"follow-up": 0, "merged": 0}
    for row in inbox.collect(project, open_list):
        if row.kind not in WAITING_KINDS:
            later[row.kind] = later.get(row.kind, 0) + 1
            continue
        asked = open_beads.get(row.bead)
        mine = False
        if on and asked is not None:
            stop, why = lead.triage(project, asked)
            mine = stop is not None and not why
        entry = {
            "id": row.bead,
            "title": title_of(row.title),
            "why": row.why,
            "kind": row.kind,
            "command": row.command,
        }
        (with_lead if mine else needs).append(entry)
    stopped = {n["id"] for n in needs} | {n["id"] for n in with_lead}

    working: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []
    idle: list[dict[str, Any]] = []
    for bead_id, bead in open_beads.items():
        state = state_of(bead)
        item: dict[str, Any] = {
            "id": bead_id,
            "title": title_of(bead.title),
            "tier": actions.tier_of(bead) if bead.tier else "",
            "round": int(bead.round or 0),
            "state": state,
        }
        session = live.get(bead_id)
        if session:
            item.update(_who(cfg, session, state))
            working.append(item)
        elif bead_id in stopped:
            continue  # shown under what needs the person, or with the lead
        elif not bead.assignee:
            idle.append(item)
        else:
            deps = _kept(project, "deps", bead_id) if bead.open_blockers else []
            after = [d for d in deps or [] if d in open_beads]
            if state in ("new", "blocked", "planned") and after:
                item["after"] = [title_of(open_beads[d].title) for d in after]
            else:
                item["note"] = _between(state, cfg)
            waiting.append(item)
    for bead_id, session in live.items():  # forge's own work on the main branch
        if bead_id not in open_beads and session.get("role") == "forge":
            own: dict[str, Any] = {
                "id": bead_id,
                "title": "The main branch",
                "tier": "",
                "round": 0,
                "state": "",
                "task": False,
            }
            own.update(_who(cfg, session, ""))
            working.append(own)

    done: list[dict[str, Any]] = [
        {
            "id": bead_id,
            "title": title_of(str(_kept(project, "title", bead_id) or bead_id)),
            "at": ts,
            "round": int(_kept(project, "round", bead_id) or 0),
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
        "usage": usage_rows(cfg, now),
    }


def _who(cfg: Any, session: dict[str, Any], state: str) -> dict[str, Any]:
    """Who works on a task and what they do there, from a row of ``run.json``."""
    role = str(session.get("role") or "")
    if role == "forge":
        who, doing = "forge", FORGE_JOBS.get(str(session.get("kind")), "working on")
    else:
        who = cfg.agent_name(role) if role in SEAT_ROLES else role or "somebody"
        doing = SEAT_ROLES.get(role, "working on")
        if role == "coder" and state == "returned":
            doing = "fixing what the review found in"
        if role == "coder" and state == "rebase":
            doing = "bringing up to date with the main branch:"
    label = str(session.get("label") or "")
    return {
        "who": who,
        "doing": doing,
        "since": str(session.get("started") or ""),
        "model": model_name(label) if label else "",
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
        "planned": "its pieces are being built",
        "blocked": "waits until the main branch is repaired",
    }.get(state, "waits its turn")


# ---- the board ------------------------------------------------------------------------


QUESTIONS = ("parked", "spec-question")
# How a board that is too tall for its pane is shortened, step by step: the
# lists at the bottom first. The top (progress, what needs you, who works on
# what) is what must stay on the screen.
SHRINK: tuple[tuple[str, int], ...] = (
    ("done", 4),
    ("decided_lines", 1),
    ("decided", 2),
    ("waiting", 6),
    ("done", 2),
    ("usage", 0),
    ("waiting", 3),
    ("decided", 1),
    ("done", 0),
    ("waiting", 1),
    ("decided", 0),
    ("waiting", 0),
)


def render_board(
    data: dict[str, Any], width: int = 100, now: float | None = None, height: int = 0
) -> list[str]:
    """The board as plain lines. With ``height`` (the pane's lines) the lower
    lists are shortened until it fits."""
    limits = {"done": 8, "decided": 4, "decided_lines": 3, "waiting": 12, "usage": 1}
    out = _board(data, width, now, limits)
    for name, value in SHRINK:
        if not height or len(out) <= height:
            break
        if limits[name] > value:
            limits[name] = value
            out = _board(data, width, now, limits)
    return out


def _board(
    data: dict[str, Any], width: int, now: float | None, limits: dict[str, int]
) -> list[str]:
    from forge.watch import parse_ts

    now = time.time() if now is None else now
    width = max(30, width)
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

    tasks = [w for w in data["working"] if w.get("task", True)]
    busy = {w["id"] for w in tasks}
    asked = [n for n in [*data["needs"], *data["with_lead"]] if n["id"] not in busy]
    questions = [n for n in asked if n["kind"] in QUESTIONS]
    others = [n for n in asked if n["kind"] not in QUESTIONS]
    done, working, waiting = len(data["done"]), len(tasks), len(data["waiting"])
    total = done + working + waiting + len(asked)
    filled = round(BAR * done / total) if total else 0
    bar = "█" * filled + "░" * (BAR - filled)
    out.append(f" This run  {bar}  {done} of {total} tasks done")
    parts = []
    if working:
        parts.append(f"{working} being worked on")
    if waiting:
        parts.append(f"{waiting} waiting their turn")
    if questions:
        parts.append(f"{len(questions)} stopped with a question")
    if others:
        parts.append(f"{len(others)} waiting for you")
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
        out.extend(wrap(_plain_why(item["why"]), inner - 4, "       ")[:6])
        todo = " ".join(str(item.get("command") or "forge inbox").split())
        out.extend(wrap(f"What to do: {todo}", inner - 4, "       ")[:2])
    later = data["later"] if isinstance(data["later"], dict) else {"other": int(data["later"])}
    quiet = []
    if later.get("follow-up"):
        quiet.append(f"{later['follow-up']} suggestion(s) to fix or close")
    if later.get("merged"):
        quiet.append(f"{later['merged']} merged task(s) to look over")
    if later.get("other"):
        quiet.append(f"{later['other']} item(s) to look over")
    if quiet:
        out.append(f"   Not urgent: {' and '.join(quiet)} (forge inbox).")

    head("BEING WORKED ON")
    if not data["working"] and not data["with_lead"]:
        out.append("   Nothing right now.")
    for item in data["working"]:
        since = parse_ts(item.get("since"))
        took = f" · {ago(now - since)}" if since else ""
        rnd = f" (round {item['round']})" if item["round"] > 1 else ""
        on_model = f" · {item['model']}" if item.get("model") else ""
        name = f"({item['id']})" if item.get("task", True) else ""
        out.append(f"   {clip(item['title'], inner - 12)}  {name}".rstrip())
        it = "" if str(item["doing"]).endswith(":") else " it"
        doing = str(item["doing"]).rstrip(":")
        out.append(f"       {item['who']} is {doing}{it}{rnd}{took}{on_model}")
    for item in data["with_lead"]:
        if item["id"] in busy:
            continue
        out.append(f"   {clip(item['title'], inner - 12)}  ({item['id']})")
        out.append(f"       stopped with a question; {data['lead_name']} takes it next")

    head("WAITING THEIR TURN")
    if not data["waiting"]:
        out.append("   Nothing.")
    for item in data["waiting"][: limits["waiting"]]:
        out.append(f"   {clip(item['title'], inner - 12)}  ({item['id']})")
        if item.get("after"):
            out.extend(
                wrap(
                    "starts when these are done: " + "; ".join(item["after"]), inner - 4, "       "
                )[:2]
            )
        else:
            out.append(f"       {item.get('note', '')}")
    hidden = len(data["waiting"]) - limits["waiting"]
    if hidden > 0:
        shown = "… and" if limits["waiting"] else "  "
        out.append(f"   {shown} {hidden} more (forge status lists them).".replace("    ", "   "))
    if data["idle"]:
        ids = ", ".join(i["id"] for i in data["idle"][:6])
        out.append(f"   Not handed to the team: {len(data['idle'])} ({ids}); see forge inbox.")

    head("DONE IN THIS RUN")
    if not data["done"]:
        out.append("   Nothing yet.")
    for item in data["done"][: limits["done"]]:
        how = "passed review first time" if item["round"] <= 1 else f"{item['round']} review rounds"
        out.append(f"   ✓ {clock(item['at'])}  {clip(item['title'], inner - 40)}  · {how}")
    hidden = len(data["done"]) - limits["done"]
    if hidden > 0:
        out.append(f"   … and {hidden} more." if limits["done"] else f"   {hidden} task(s).")

    if data["lead_on"] or data["decided"]:
        head(f"WHAT {data['lead_name'].upper()} DECIDED FOR YOU   (all of it: forge decisions)")
        if not data["decided"]:
            out.append("   Nothing yet: nothing has stopped.")
        elif not limits["decided"]:
            out.append(f"   {len(data['decided'])} decision(s).")
        for row in data["decided"][-limits["decided"] :] if limits["decided"] else []:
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
            out.extend(wrap(what, inner - 4, "       ")[: limits["decided_lines"]])
            if row.get("look") and not passed:
                marked = f"Look at this: {row.get('look')}"
                out.extend(wrap(marked, inner - 4, "       ")[: limits["decided_lines"]])

    if limits["usage"]:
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
    return fit(out, width)


def fit(lines: list[str], width: int) -> list[str]:
    """No line wider than ``width``, and no text lost: a line that is too long
    goes on in the next line, indented under where it began. (A rule of dashes
    is simply shortened.)"""
    import textwrap

    out: list[str] = []
    for line in lines:
        if len(line) <= width:
            out.append(line)
            continue
        body = line.strip()
        if body and set(body) <= {"─"}:
            out.append(line[:width])
            continue
        indent = line[: len(line) - len(line.lstrip(" "))]
        # A list entry ("✓ 22:56  Title") continues under its text, others a step in.
        hang = indent + ("  " if len(indent) < 7 else "")
        out.extend(
            textwrap.wrap(
                body,
                width=max(12, width),
                initial_indent=indent,
                subsequent_indent=hang,
                break_long_words=True,
                break_on_hyphens=False,
            )
        )
    return out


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
    coders = [f"coder-{i + 1}" for i in range(len(cfg.coder_worktrees(expanded=True)))]
    return [*coders, *cfg.reviewer_slots(expanded=True), "tester", "lead", "judge"]


SEAT_OF_ROLE = {
    "lead": ("lead",),
    "review": ("reviewer", "judge"),
    "tester": ("tester",),
    "judge": ("judge",),
}
TESTS_FIRST = {
    "proved": "they failed before the code existed, as they should",
    "not-proved": "they passed before the code existed, so they prove nothing",
    "no-tests": "no test file was found in the change",
    "error": "whether they failed first could not be checked",
}


def gather_seat(project: Project, seat: str, lines: int = 200) -> dict[str, Any]:
    """What one seat is doing now, or did last. Asks bd for a task's title at
    most once."""
    cfg, store = project.cfg, project.store
    slot = "aux" if seat == "lead" else seat
    is_review = seat in cfg.reviewer_slots(expanded=True)
    roles = SEAT_OF_ROLE.get("review" if is_review else seat, ("coder", "planner"))

    def mine(row: dict[str, Any]) -> bool:
        # The tester has no desk of its own: it writes a task's tests at the
        # coder's desk before the coder starts. Its seat follows it there.
        if seat in ("tester", "judge"):  # the judge rules at the reviewer's desk
            return row.get("role") == seat
        return row.get("slot") == slot and row.get("role") in roles

    run, running = run_of(project)
    live = [s for s in run.get("sessions") or [] if mine(s)] if running else []
    session = live[0] if live else None
    events = store.events_so_far()
    last = None
    if session is None and not is_review:
        ended = [e for e in events if e.get("type") == "session_ended" and mine(e)]
        last = ended[-1] if ended else None
    review: dict[str, Any] = {}
    if is_review:
        # The seat is the reviewer's. The judge sits down for a few seconds to
        # rule on the reviewer's findings; that is a line here, not a take-over.
        judge = cfg.agent_name("judge")
        reviewers = [s for s in live if s.get("role") == "reviewer"]
        session = (reviewers or live or [None])[0]
        if session is not None and session.get("role") == "judge":
            review["ruling"] = judge
        if session is None:
            # The ruling may have used a different free slot. Associate it
            # with the latest review of that task, never a later round.
            last = None
            rulings: dict[str, str] = {}
            for e in reversed(events):
                if e.get("type") != "session_ended":
                    continue
                task = str(e.get("bead") or "")
                if e.get("role") == "judge":
                    rulings.setdefault(task, str(e.get("ts") or ""))
                elif e.get("role") == "reviewer":
                    if e.get("slot") == slot:
                        last = e
                        if task in rulings:
                            review["ruled"] = {"who": judge, "at": rulings[task]}
                        break
                    rulings.pop(task, None)
    sid = str((session or last or {}).get("session") or "")
    steps_of = [
        e for e in events if e.get("session") == sid and e.get("type") in ("tool_call", "message")
    ]
    tests = cfg.tests.command.split("{")[0].strip() if cfg.tests.command else ""
    # Paths are shown from the seat's own work folder, also once it is idle.
    cwd = str((session or {}).get("worktree") or "")
    if not cwd:
        folders = {
            f"coder-{i + 1}": str(w) for i, w in enumerate(cfg.coder_worktrees(expanded=True))
        }
        folders.update(
            zip(
                cfg.reviewer_slots(expanded=True),
                map(str, cfg.reviewer_worktrees(expanded=True)),
                strict=True,
            )
        )
        cwd = folders.get(seat) or str(cfg.worktree_root / slot)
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
                ).replace(str(cfg.primary) + "/", ""),
            }
            for e in steps_of[-lines:]
        ]
    )
    row = session or last or {}
    role = str(row.get("role") or "")
    title = str(row.get("title") or "")
    if not title and row.get("bead"):
        title = str(_kept(project, "title", str(row["bead"])) or "")
    extra: dict[str, Any] = {}
    if seat == "tester":
        extra["also"] = [
            f"{title_of(str(s.get('title') or ''))} ({s.get('bead')})" for s in live[1:]
        ]
        extra["tests"] = _tests_written(project, events, run)
    elif seat == "judge":
        extra["rulings"] = _rulings(project, events, run)
    elif seat.startswith("coder-") and session is None:
        # Somebody else is at this desk: the tester, writing the task's tests.
        there = [
            s
            for s in (run.get("sessions") or [] if running else [])
            if s.get("slot") == slot and s.get("role") == "tester"
        ]
        if there:
            extra["waiting_for"] = {
                "who": cfg.agent_name("tester"),
                "task": f"{title_of(str(there[0].get('title') or ''))} ({there[0].get('bead')})",
            }
    if is_review and (session or last):
        role = "reviewer"  # the pane is the reviewer's, whoever sat down last
    return {
        **extra,
        **review,
        "seat": seat,
        "working": session is not None,
        "running": running,
        "who": cfg.agent_name(role) if role in SEAT_ROLES else "",
        "doing": SEAT_ROLES.get(role, role),
        "bead": str(row.get("bead") or ""),
        "title": title_of(title) if title else "",
        "since": str((session or {}).get("started") or ""),
        "ended": str((last or {}).get("ts") or ""),
        "outcome": str((last or {}).get("outcome") or ""),
        "model": model_name(str(row.get("label") or "")),
        "steps": steps,
        "count": len(steps_of),
    }


def _tests_written(
    project: Project, events: list[dict[str, Any]], run: dict[str, Any]
) -> list[dict[str, Any]]:
    """The tests written first in this run, newest first: for which task, how
    many files, and what the check of "did they fail before the code existed"
    said (the last word on each task)."""
    from forge.watch import parse_ts

    started = parse_ts(run.get("started")) or 0.0
    since = [e for e in events if (parse_ts(e.get("ts")) or 0.0) >= started] if started else events
    checked = {
        str(e.get("bead")): str(e.get("status") or "")
        for e in since
        if e.get("type") == "check" and e.get("what") == "tests-first"
    }
    out = []
    for e in since:
        if e.get("type") != "tests_written":
            continue
        bead = str(e.get("bead"))
        files = [str(f).rsplit("/", 1)[-1] for f in e.get("files") or []]
        out.append(
            {
                "bead": bead,
                "title": title_of(str(_kept(project, "title", bead) or bead)),
                "at": str(e.get("ts") or ""),
                "files": files,
                "check": checked.get(bead, ""),
            }
        )
    return out[::-1]


def _rulings(
    project: Project, events: list[dict[str, Any]], run: dict[str, Any]
) -> list[dict[str, Any]]:
    """The judge's rulings in this run, newest first."""
    from forge.watch import parse_ts

    started = parse_ts(run.get("started")) or 0.0
    since = [e for e in events if (parse_ts(e.get("ts")) or 0.0) >= started] if started else events
    return [
        {
            "bead": str(e.get("bead")),
            "at": str(e.get("ts") or ""),
            "id": str(e.get("id") or ""),
            "ruling": str(e.get("ruling") or "").replace("_", " "),
            "title": " ".join(str(e.get("title") or "").split()),
            "reason": " ".join(str(e.get("reason") or "").split()),
        }
        for e in since
        if e.get("type") == "ruling"
    ][::-1]


def grouped(steps: list[dict[str, str]]) -> list[dict[str, str]]:
    """Steps in a row that are the same kind become one line: six reads are
    "Read 9 files: a.cpp, b.hpp, ...", three test runs are "Ran the tests (3 times)"."""
    out: list[dict[str, Any]] = []
    for item in steps:
        text = item["text"]
        files = _files(text) if text.startswith("Read ") else []
        last = out[-1] if out else None
        if last is not None and files and last.get("files") is not None:
            for path in files:
                if path not in last["files"]:
                    last["files"].append(path)
            continue
        if last is not None and not files and last["text"] == text and last.get("files") is None:
            last["times"] = int(last.get("times") or 1) + 1
            continue
        out.append({"at": item["at"], "text": text, "files": files if files else None})
    done = []
    for item in out:
        text = item["text"]
        if item.get("files"):
            paths = item["files"]  # every different path is one file, whatever its name
            names = [path.rsplit("/", 1)[-1] for path in paths]
            shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
            text = f"Read {len(paths)} file{'s' if len(paths) != 1 else ''}: {shown}"
        elif int(item.get("times") or 1) > 1:
            text = f"{text} ({item['times']} times)"
        done.append({"at": item["at"], "text": text})
    return done


def _files(read_sentence: str) -> list[str]:
    """The paths a "Read ..." sentence names, without line ranges."""
    paths = []
    for part in read_sentence[5:].split(","):
        part = part.strip()
        if part.endswith(("…", "...")):
            continue  # a name that was cut short says nothing
        path = part.split(":")[0]
        if path and path not in paths:
            paths.append(path)
    return paths


SEAT_TITLES = {"review": "REVIEW", "lead": "LEAD", "tester": "TESTER", "judge": "JUDGE"}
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
    width = max(24, width)
    name = SEAT_TITLES.get(data["seat"], data["seat"].replace("-", " ").upper())
    who = f" · {data['who']}" if data["who"] else ""
    status = "working" if data["working"] else "idle"
    out = [f" {name}{who}   {status}", " " + "─" * (width - 2)]
    task = f"{data['title']} ({data['bead']})" if data["bead"] else ""
    if data["working"]:
        since = parse_ts(data["since"])
        doing = f"{data['who']} is {data['doing']}: {task}"
        if data.get("ruling"):
            doing = f"{data['ruling']} is ruling on {data['who']}'s findings for: {task}"
        out.extend(wrap(doing, width - 2, " "))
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
        ruled = data.get("ruled")
        if ruled:
            out.extend(
                wrap(
                    f"{ruled['who']} then ruled on the findings at {clock(ruled['at'])}.",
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
    waiting = data.get("waiting_for")
    if waiting:  # the tester is at this desk
        note = wrap(
            f"Now waiting for {waiting['who']}'s tests on: {waiting['task']}", width - 2, " "
        )
        out[2:2] = [*note, ""]
    if not data["working"] and not data["bead"]:
        return fit(out + _seat_extra(data, width, height - len(out) - 1), width)
    for other in data.get("also") or []:
        out[3:3] = wrap(f"Also writing the tests for: {other}", width - 2, " ")
    # A seat with a list of its own (the tester's tests, the judge's rulings):
    # while it works, the list and the steps share the room; while it is idle
    # the list comes first, and the steps of its last job get what is left.
    has_list = data.get("tests") is not None or data.get("rulings") is not None
    share = (height - len(out)) // 2 if data["working"] else height - len(out) + 1
    extra = _seat_extra(data, width, max(0, share)) if has_list else []
    height -= len(extra)
    room = height - len(out) - 1
    if has_list and room < 2:
        # No room for steps: the heading for them goes too.
        while out and out[-1].strip() in ("", "What it has done, newest last", "What it did then"):
            out.pop()
        return fit(out + extra, width)
    room = max(3, room)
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
    return fit(out + extra, width)


def _seat_extra(data: dict[str, Any], width: int, room: int) -> list[str]:
    """For the tester: the tests written in this run; for the judge: its
    rulings. As many as there is room for, the newest first."""
    rulings = data.get("rulings")
    if rulings is not None:
        if room < 3:
            return []
        out = ["", " Rulings in this run"]
        if not rulings:
            return [*out, "   None yet."]

        def listed(title_lines: int, reason_lines: int) -> tuple[list[str], int]:
            lines: list[str] = []
            for index, item in enumerate(rulings):
                entry = wrap(
                    f"{clock(item['at'])} {item['bead']} {item['ruling']}: {item['title']}",
                    width - 2,
                    "   ",
                )
                if len(entry) > title_lines:
                    entry = entry[:title_lines]
                    entry[-1] = entry[-1][: width - 4].rstrip() + " …"
                entry.extend(wrap(item["reason"], width - 2, " " * 9)[:reason_lines])
                more = 1 if index + 1 < len(rulings) else 0
                if len(out) + len(lines) + len(entry) + more > room:
                    return [*lines, f"   … and {len(rulings) - index} more."], index
                lines.extend(entry)
            return lines, len(rulings)

        # With little room: shorter entries, so that more rulings are seen.
        best: list[str] = []
        for shape in ((2, 2), (1, 1), (1, 0)):
            best, shown = listed(*shape)
            if shown == len(rulings):
                break
        return out + best
    tests = data.get("tests")
    if tests is None or room < 3:
        return []
    out = ["", " Tests written in this run"]
    if not tests:
        return [*out, "   None yet."]
    for item in tests:
        count = len(item["files"])
        named = ", ".join(item["files"][:3]) + (" …" if count > 3 else "")
        entry = [
            f"   {clock(item['at'])}  {clip(item['title'], width - 22)}  ({item['bead']})",
            *wrap(f"{count} file{'s' if count != 1 else ''}: {named}", width - 2, " " * 10)[:2],
        ]
        if item.get("check"):
            entry.extend(
                wrap(TESTS_FIRST.get(item["check"], item["check"]), width - 2, " " * 10)[:2]
            )
        if len(out) + len(entry) > room:
            left = len(tests) - tests.index(item)
            out.append(f"   … and {left} more.")
            break
        out.extend(entry)
    return out


# ---- commands --------------------------------------------------------------------------


ALT_ON, ALT_OFF = "\x1b[?1049h\x1b[?25l", "\x1b[?25h\x1b[?1049l"


def _draw(lines: list[str], full_screen: bool, rows: int = 0) -> None:
    """Write one drawing. On the full-screen buffer it replaces the last one
    in place: from the top, each line cleared to its end, and whatever was
    below erased. It never fills the last row, which would scroll the pane."""
    if not full_screen:
        sys.stdout.write("\n".join(lines) + "\n")
        sys.stdout.flush()
        return
    if rows:
        lines = lines[: max(1, rows - 1)]
    sys.stdout.write("\x1b[H" + "\x1b[K\n".join(lines) + "\x1b[K\x1b[J")
    sys.stdout.flush()


def _loop(make: Any, paint: Any, watch: bool, interval: float, frames: int = 2) -> Result:
    """Draw once, or again whenever what is shown has changed. On a real
    terminal the lines are framed and coloured (``style``); a pipe gets them
    plain. ``frames``: the lines the frames add, kept free in the pane.

    A watching view on a terminal uses the terminal's own full-screen buffer,
    as an editor does. That buffer keeps no scroll-back, so an earlier drawing
    (made, say, before the pane was split and re-wrapped by the terminal)
    cannot stay behind above the new one.
    """
    from forge import style

    previous: tuple[Any, list[str]] | None = None
    fancy = style.wanted()
    full_screen = watch and sys.stdout.isatty()
    if full_screen:
        sys.stdout.write(ALT_ON)
    try:
        while True:
            size = shutil.get_terminal_size((100, 40))
            try:
                # The pane's last column stays free: a character written there
                # makes many terminals wrap the line.
                cols = max(20, size.columns - 1)
                if fancy:
                    lines = paint(make(cols - 2, size.lines - frames), cols)
                else:
                    lines = make(cols, size.lines)
            except Exception as exc:  # noqa: BLE001 - a view must not die on one bad read
                lines = [f" (could not read the project just now: {exc})"]
            shown = ((size.columns, size.lines), lines)
            if shown != previous:  # also when only the pane's size changed
                _draw(lines, full_screen, size.lines)
                previous = shown
            if not watch:
                return Result(True, "")
            time.sleep(max(0.5, interval))
    except (KeyboardInterrupt, BrokenPipeError):
        return Result(True, "")
    finally:
        if full_screen:
            with contextlib.suppress(Exception):
                sys.stdout.write(ALT_OFF)
                sys.stdout.flush()


class Fresh:
    """The board's data, gathered again only when the project changed (a forge
    command or bd wrote something) or it has grown old. Between those the same
    data is drawn again, so that "3 min" becomes "4 min" without asking bd."""

    def __init__(self, project: Project, max_age: float = 30.0) -> None:
        self.project = project
        self.max_age = max_age
        self.data: dict[str, Any] | None = None
        self.token: Any = None
        self.at = 0.0

    def get(self) -> dict[str, Any]:
        try:
            run, running = run_of(self.project)
            # run.json is rewritten on every pass of forge run; what matters
            # here is which sessions it lists.
            token: Any = (
                self.project.store.wake_token(),
                self.project.tracker.change_token(),
                running,
                tuple(str(s.get("session") or s.get("kind")) for s in run.get("sessions") or []),
            )
        except Exception:  # noqa: BLE001 - when in doubt, look again
            token = time.time()
        now = time.time()
        if self.data is None or token != self.token or now - self.at >= self.max_age:
            self.data = gather(self.project)
            self.token, self.at = token, now
        return self.data


def register(add: Any) -> None:
    from forge import style

    def board(args: argparse.Namespace) -> Result:
        from forge import cli

        project = cli._project(args)
        if args.json:
            return Result(True, "", data=gather(project))
        fresh = Fresh(project)
        # Each framed section takes one line more than its plain heading.
        return _loop(
            lambda w, h: render_board(fresh.get(), w, height=h),
            style.paint_board,
            args.watch,
            args.interval,
            frames=8,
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
    p.add_argument("seat", help="coder-1, review, review-2, tester, judge or lead")
    p.add_argument("--watch", action="store_true", help="keep the screen up to date")
    p.add_argument("--interval", type=float, default=2.0, help="seconds between updates")
