"""``forge ui``: the first screen of the app, served from this machine.

A small web page on ``http://127.0.0.1:<port>`` that shows what forge is doing
for one project and lets the human do the three things that reach them: answer
a question, look over merged work, and assign a bead. It is a view over what
the commands already give (``status``, ``inbox``, ``stats``, the usage windows,
the event stream), so nothing here knows more than the command line does.

It listens on the loopback address only, and every change needs the token the
page was served with, so another web page open in the browser cannot post to it.
"""

from __future__ import annotations

import argparse
import http.server
import json
import secrets
import threading
import time
import webbrowser
from importlib import resources
from typing import Any

from forge import actions, inbox, speccheck, stats
from forge.api import Project, Result
from forge.records import read_json
from forge.usage import Usage

EVENT_TYPES = (
    "state_changed",
    "session_started",
    "session_ended",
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
RECENT = 60
PROVIDERS = ("claude", "codex", "agy")


def snapshot(project: Project, *, usage: Usage | None = None) -> dict[str, Any]:
    """Everything the page shows, in one object."""
    cfg, store = project.cfg, project.store
    now = time.time()
    run = read_json(store.run_path, {}) or {}
    running = bool(run.get("running")) and _alive(run.get("pid"))
    beads = actions.status(project).data.get("beads", [])
    items = [
        {
            "kind": item.kind,
            "bead": item.bead,
            "title": item.title,
            "why": item.why,
            "command": item.command,
            "since": item.since,
            "extra": item.extra,
        }
        for item in inbox.collect(project)
    ]
    sessions = list(store.sessions())
    events = list(store.events())
    figures = stats.compute(sessions, events)
    meter = usage or Usage(cfg)
    windows = []
    for provider in PROVIDERS:
        quota = meter.quota(provider)
        windows.append(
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
    recent = [e for e in events if e.get("type") in EVENT_TYPES][-RECENT:]
    return {
        "project": cfg.project.name,
        "human": cfg.project.human,
        "now": now,
        "running": running,
        "sessions": run.get("sessions", []) if running else [],
        "beads": beads,
        "inbox": items,
        "usage": windows,
        "cost": figures["cost"]["total"],
        "by_role": figures["cost"]["by_role"],
        "outcomes": figures["outcomes"],
        "review_rounds": figures["review_rounds"],
        "events": list(reversed(recent)),
    }


def _alive(pid: Any) -> bool:
    import os

    try:
        os.kill(int(pid), 0)
    except (TypeError, ValueError, ProcessLookupError):
        return False
    except PermissionError:
        return True
    return True


def act(project: Project, action: str, body: dict[str, Any]) -> Result:
    """One change asked for from the page."""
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

    p = add("ui", handler, "Open the app's first screen for this project in the browser.")
    p.add_argument("--port", type=int, default=8765, help="the port on 127.0.0.1 (0: any free)")
    p.add_argument("--no-open", action="store_true", help="do not open the browser")
