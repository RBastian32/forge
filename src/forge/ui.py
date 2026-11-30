"""``forge ui``: the app's screen for one project, served from this machine.

One page on ``http://127.0.0.1:<port>``: a panel per agent with what it is
doing right now, a board of the beads (who has what, what is finished), what
needs the human with enough around each question to answer it, the usage left
on each subscription, and a chat with a planning helper that writes and
assigns beads with the person.

It is a view over what the commands already give (``status``, ``inbox``,
``stats``, the usage windows, the event stream), so nothing here knows more
than the command line does. It listens on the loopback address only, and every
change needs the token the page was served with, so another web page open in
the browser cannot post to it.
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

from forge import actions, engines, inbox, sandbox, speccheck, stats
from forge.api import Project, Result
from forge.beads import Bead, TrackerError
from forge.config import Route
from forge.engines.base import SessionSpec
from forge.records import read_json, write_json_atomic
from forge.runner import run_session
from forge.usage import Usage

FEED_TYPES = (
    "state_changed",
    "merge",
    "finding",
    "ruling",
    "repro",
    "repro_round",
    "tests_written",
    "promotion",
    "rate_limit",
    "notice",
)
LIVE_TYPES = ("tool_call", "message")
RECENT = 40
LINES = 7  # of live activity per agent panel
PROVIDERS = ("claude", "codex", "agy")
ROLE_WORDS = {
    "tester": "writing the tests",
    "coder": "coding",
    "reviewer": "reviewing",
    "judge": "ruling on findings",
    "planner": "planning",
    "classifier": "sizing the bead",
}
# Board columns, in order, and the states that fall in each.
COLUMNS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("queued", "Queued", ("new", "blocked", "planning", "planned")),
    ("building", "Building", ("coding", "returned", "rebase")),
    ("review", "In review", ("review", "judge", "rebased", "merge-wait")),
    ("you", "Needs you", ("escalated", "parked", "plan-review", "merge")),
    ("done", "Done", ("accept", "done")),
)
DONE_SHOWN = 6


# ---- what the page shows ---------------------------------------------------------------


def snapshot(project: Project, *, usage: Usage | None = None) -> dict[str, Any]:
    """Everything the page shows, in one object."""
    cfg, store = project.cfg, project.store
    now = time.time()
    run = read_json(store.run_path, {}) or {}
    running = bool(run.get("running")) and _alive(run.get("pid"))
    live = run.get("sessions", []) if running else []
    sessions = list(store.sessions())
    events = list(store.events())
    figures = stats.compute(sessions, events)
    open_beads = actions.status(project).data.get("beads", [])
    return {
        "project": cfg.project.name,
        "human": cfg.project.human,
        "now": now,
        "running": running,
        "agents": agents(project, live, events, sessions),
        "board": board(project, open_beads, live, figures["cost"]["by_bead"]),
        "inbox": needs_you(project),
        "usage": windows(cfg, usage or Usage(cfg), now),
        "totals": totals(figures, open_beads),
        "feed": list(reversed([e for e in events if e.get("type") in FEED_TYPES][-RECENT:])),
        "chat": Chat(project).state(),
        "repo": remote_url(cfg.primary),
    }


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
    slots = [f"coder-{i + 1}" for i in range(len(cfg.coder_worktrees()))]
    roster: list[tuple[str, str]] = [("tester", "")]
    roster += [("coder", slot) for slot in slots]
    roster += [("reviewer", ""), ("judge", "")]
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
    project: Project, open_beads: list[dict[str, Any]], live: list[dict[str, Any]], costs: Any
) -> list[dict[str, Any]]:
    """The beads by stage: queued, building, in review, needs you, done."""
    cfg = project.cfg
    working = {
        str(s.get("bead")): {
            "who": cfg.agent_name(str(s.get("role") or "coder")),
            "doing": ROLE_WORDS.get(str(s.get("role")), str(s.get("role"))),
        }
        for s in live
    }
    columns: dict[str, list[dict[str, Any]]] = {key: [] for key, _, _ in COLUMNS}
    stage = {state: key for key, _, states in COLUMNS for state in states}
    for row in open_beads:
        key = stage.get(str(row.get("state")), "queued")
        card = _card(row, working, costs)
        card["state"] = row.get("state")
        waiting = str(row.get("waiting_on") or "")
        if key == "queued":
            card["note"] = {
                "blockers": "waits for another bead",
                "refine": "not assigned yet",
                "plan": "an epic: not planned yet",
                "planner": "being planned",
                "forge": "its pieces are being built",
            }.get(waiting, "next in line")
        elif key == "building" and not card["who"]:
            card["note"] = (
                "waits for a free coder" if row.get("state") == "coding" else "to be fixed"
            )
        elif key == "review" and not card["who"]:
            card["note"] = (
                "being merged" if row.get("state") == "merge-wait" else "waits for review"
            )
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
        card["note"] = "merged" + (", to look over" if bead.loop == "accept" else "")
        columns["done"].append(card)
    return [
        {
            "key": key,
            "title": title,
            "beads": columns[key],
            "more": max(0, len(finished) - DONE_SHOWN),
        }
        if key == "done"
        else {"key": key, "title": title, "beads": columns[key], "more": 0}
        for key, title, _ in COLUMNS
    ]


def needs_you(project: Project) -> list[dict[str, Any]]:
    """What waits for the human, each with what is needed to answer it."""
    cfg = project.cfg
    out = []
    for item in inbox.collect(project):
        row: dict[str, Any] = {
            "kind": item.kind,
            "bead": item.bead,
            "title": item.title,
            "why": item.why,
            "command": item.command,
            "since": item.since,
            "extra": item.extra,
        }
        if item.kind in ("parked", "spec-question"):
            try:
                bead = project.tracker.show(item.bead)
            except TrackerError:
                bead = None
            asked_by, _, question = item.why.partition(": ")
            who = asked_by.replace("Parked by ", "").replace("Escalated to ", "").strip()
            row["question"] = question.strip() or item.why
            row["asked_by"] = who if question else ""
            row["by_forge"] = who == "forge"
            if bead is not None:
                row["tier"] = bead.tier or ""
                row["description"] = _short(bead.description, 600)
                row["acceptance"] = bead.acceptance.strip()[:1200]
            row["after"] = (
                f"Your answer is added to the bead and {cfg.agents.coder} continues with it. "
                "Nothing else waits on this."
            )
        out.append(row)
    return out


def windows(cfg: Any, meter: Usage, now: float) -> list[dict[str, Any]]:
    rows = []
    for provider in PROVIDERS:
        quota = meter.quota(provider)
        rows.append(
            {
                "provider": provider,
                "five_hour": quota.active_five_hour(now),
                "five_hour_resets_at": quota.five_hour_resets_at,
                "weekly": quota.active_weekly(now),
                "weekly_resets_at": quota.weekly_resets_at,
                "headroom": quota.headroom(now),
                "hot": meter.hot(provider),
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
- You turn what {human} wants into beads with `bd create` (a description, a design when it \
helps, numbered acceptance criteria, the supported range of inputs, the failure behaviour, \
and a tier label: tier:trivial, tier:standard or tier:hard), set the order with dependencies, \
and check each one with `forge spec <id>`. Show {human} the bead in plain words before you \
create it, and create or assign only when {human} says yes.
- Assign a ready bead with `forge assign <id>`; a large piece of work is an epic planned \
with `forge plan <id>`. `forge status` and `forge inbox` say what is going on.
- Never invent a requirement: when {human} has not said, ask.

What the project is set up as:

{facts}
"""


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
        return {
            "messages": data["messages"][-60:],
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
        # The helper acts for the person: it may assign and plan.
        env = sandbox.session_env(
            cfg, role="human", bead="", session_id=session_id, worktree=cfg.primary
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


def run_control(project: Project, what: str) -> Result:
    """Start or stop ``forge run`` for the project."""
    cfg = project.cfg
    base = [sys.executable, "-m", "forge"]
    if what == "start":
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
    if action == "decide":
        outcome = str(body.get("outcome") or "") or None
        if outcome not in (None, "accept", "fix", "review"):
            return Result.fail("outcome must be accept, fix or review", 2)
        return actions.decide(
            project, bead, str(body.get("text") or ""), outcome=outcome, via="app"
        )
    if action == "done":
        return actions.done(project, bead)
    if action == "assign":
        return speccheck.assign(project, bead, force=bool(body.get("force")))
    return Result.fail(f"unknown action {action!r}", 2)


def page() -> str:
    return resources.files("forge.data").joinpath("ui.html").read_text()


class Handler(http.server.BaseHTTPRequestHandler):
    project: Project
    token: str
    usage: Usage

    def _send(self, code: int, body: bytes, kind: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data: Any) -> None:
        self._send(code, json.dumps(data).encode(), "application/json")

    def do_GET(self) -> None:  # noqa: N802 - the base class's name
        if self.path in ("/", "/index.html"):
            html = page().replace("__FORGE_TOKEN__", self.token)
            self._send(200, html.encode(), "text/html; charset=utf-8")
        elif self.path == "/api/snapshot":
            try:
                self._json(200, snapshot(self.project, usage=self.usage))
            except Exception as exc:  # noqa: BLE001 - the page shows the reason and keeps polling
                self._json(500, {"error": str(exc) or repr(exc)})
        else:
            self._json(404, {"error": "not found"})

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
        try:
            result = act(self.project, self.path.rsplit("/", 1)[-1], body)
        except Exception as exc:  # noqa: BLE001 - said on the page, never a dead server
            self._json(500, {"ok": False, "message": str(exc) or repr(exc)})
            return
        self._json(200 if result.ok else 400, {"ok": result.ok, "message": result.message})

    def log_message(self, *args: object) -> None:
        pass


def make_server(
    project: Project, port: int = 0, *, token: str | None = None
) -> http.server.ThreadingHTTPServer:
    """A server for ``project`` on the loopback address (port 0: any free port)."""
    handler = type(
        "ProjectHandler",
        (Handler,),
        {
            "project": project,
            "token": token or secrets.token_urlsafe(24),
            "usage": Usage(project.cfg),
        },
    )
    return http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)


def register(add: Any) -> None:
    def handler(args: argparse.Namespace) -> Result:
        from forge import cli

        cli._human_only(args, "ui")
        project = cli._project(args)
        try:
            server = make_server(project, args.port)
        except OSError as exc:
            return Result.fail(f"Cannot listen on port {args.port}: {exc}", 2)
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        print(f"forge ui for {project.cfg.project.name}: {url}  (Ctrl-C stops it)", flush=True)
        if not args.no_open:
            threading.Timer(0.3, webbrowser.open, args=(url,)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return Result(True, "forge ui stopped.", data={"url": url})

    p = add("ui", handler, "Open the app's screen for this project in the browser.")
    p.add_argument("--port", type=int, default=8765, help="the port on 127.0.0.1 (0: any free)")
    p.add_argument("--no-open", action="store_true", help="do not open the browser")
