"""Live and replayed views of forge sessions: one line per tool call.

``forge watch`` follows the project's event stream (every running session at
once), ``forge watch --file LOG`` replays one session log, and
``forge watch --summary LOG`` prints what one log says about its session as a
JSON object. The line classifier and the bead detection come from
loop-engineering's ``watch.py``; the three stream parsers are the engines'.

Everything printed goes through a ``Writer``, so tests can capture the lines.
Costs are always shown as estimates ("est.").
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import json
import re
import shutil
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from forge.api import Project, Result
from forge.events import Totals

HEADER_TYPES = ("forge.session", "loop.session", "ralph.session")
STATUS_SECONDS = 120.0
MESSAGE_WIDTH = 96
NO_CLOCK = "--:--:--"

# ---- small helpers ---------------------------------------------------------------------


def clip(text: str, width: int) -> str:
    """One printable line of at most ``width`` characters (control characters become spaces)."""
    flat = "".join(c if c.isprintable() else " " for c in text)
    if width <= 0:
        return ""
    if len(flat) <= width:
        return flat
    return flat[: width - 3] + "..." if width > 3 else flat[:width]


def parse_ts(value: Any) -> float | None:
    """Epoch seconds from an epoch number or an ISO timestamp; None when it is neither."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value).timestamp()
        except ValueError:
            try:
                return float(value)
            except ValueError:
                return None
    return None


def fmt_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    if minutes:
        return f"{minutes}m{secs:02d}s"
    return f"{secs}s"


def fmt_tokens(count: int) -> str:
    return f"{count / 1000:.1f}k"


def clock_of(ts: str) -> str:
    return ts[11:19] if len(ts) >= 19 and ts[10] == "T" else NO_CLOCK


# ---- classifying tool calls ------------------------------------------------------------

Classified = tuple[str, str, str]  # (kind, label, detail)

_ENV_PREFIX = re.compile(r"^(?:\w+=\S+;?\s+)+")
_SPLIT = re.compile(r"&&|\|\||;|\|")
PATH_RE = re.compile(
    r"(?:[\w.\-]+/)+[\w.\-]+\.\w+|\b\w[\w.\-]*\.(?:py|md|toml|yaml|yml|json|sh|sql)\b"
)
RANGE_RE = re.compile(r"'(\d+),(\d+)p'|-n\s*(\d+)")

# (kind, label, pattern) against one command segment; the first rule that matches
# any segment wins, so a chain reports its most specific step.
COMMAND_RULES: list[tuple[str, str, str]] = [
    (
        "state",
        "state",
        r"^(?:uv run )?forge (?:handoff|park|block|dispute|discovered|findings submit"
        r"|rulings submit|plan submit)\b",
    ),
    ("bead", "claim", r"^bd update\b.*--claim"),
    ("bead", "bead info", r"^bd (?:show|ready|list)\b"),
    ("bead", "note", r"^bd note\b"),
    ("bead", "file bead", r"^bd create\b"),
    ("git", "merge", r"^git (?:-C \S+ )?merge\b"),
    ("git", "rebase", r"^git (?:-C \S+ )?rebase\b"),
    ("format", "format", r"^(?:uv run )?(?:ruff format|black)\b"),
    ("lint", "lint", r"^(?:uv run )?(?:ruff check|mypy|flake8|eslint|pyright)\b"),
    (
        "test",
        "tests",
        r"^(?:uv run )?(?:python -m )?pytest\b|^(?:npm|pnpm|yarn) (?:run )?test\b"
        r"|^go test\b|^cargo test\b|^(?:\./)?scripts/check\.sh\b",
    ),
    ("git", "commit", r"^git (?:-C \S+ )?commit\b"),
    ("git", "branch", r"^git (?:-C \S+ )?(?:checkout -b|switch -c)\b"),
    ("git", "git look", r"^git (?:-C \S+ )?(?:diff|log|show|status|branch)\b"),
    ("git", "git", r"^git\b"),
    ("read", "read", r"^(?:sed -n|cat|head|tail|wc -l|nl)\b"),
    ("search", "search", r"^(?:grep|rg|ag|fd)\b"),
    ("search", "explore", r"^(?:ls|find|tree)\b"),
    ("shell", "shell", r"."),
]
_COMPILED = [(k, label, re.compile(p)) for k, label, p in COMMAND_RULES]

SHELL_TOOLS = {"Bash", "bash", "shell", "run_command", "execute_command"}
FILE_VERBS = {
    "Read": "read",
    "read_file": "read",
    "view_file": "read",
    "Edit": "edit",
    "MultiEdit": "edit",
    "edit": "edit",
    "edit_file": "edit",
    "replace_file_content": "edit",
    "multi_replace_file_content": "edit",
    "sed_file": "edit",
    "Write": "write",
    "write_file": "write",
    "write_to_file": "write",
    "NotebookEdit": "write",
    "notebook_edit": "write",
}
CHANGE_VERBS = {"edit", "write"}
SEARCH_TOOLS = {"Grep", "Glob", "grep_search", "find_by_name", "list_dir", "LS"}


def _strip_cwd(text: str, cwd: str) -> str:
    """Paths inside the session's worktree are shown relative to it."""
    root = cwd.rstrip("/") + "/"
    return text.replace(root, "") if cwd else text


def _targets(command: str) -> str:
    return ", ".join(dict.fromkeys(PATH_RE.findall(command)))


def _read_detail(command: str) -> str:
    files = _targets(command) or command[:60]
    if match := RANGE_RE.search(command):
        low, high, single = match.groups()
        return f"{files}:{low}-{high}" if low else f"{files}:{single}"
    return files


def classify_command(command: str, cwd: str = "") -> Classified:
    """(kind, label, detail) for a shell command, whichever engine ran it.

    The command is split on ``&&``, ``||``, ``;`` and ``|``; leading
    ``VAR=value`` assignments are dropped; each rule sees the whole line and
    each segment, so ``cd x && uv run pytest -q`` is a test run while a word
    inside a grep argument is not.
    """
    flat = " ".join(command.split())
    bare = _ENV_PREFIX.sub("", flat)
    segments = [bare, *(part.strip() for part in _SPLIT.split(bare))]
    segments = [_ENV_PREFIX.sub("", s) for s in segments]
    for kind, label, pattern in _COMPILED:
        if any(pattern.search(segment) for segment in segments):
            detail = _read_detail(bare) if kind in ("read", "search") else bare
            return kind, label, _strip_cwd(clip(detail, MESSAGE_WIDTH), cwd)
    return "shell", "shell", _strip_cwd(clip(bare, MESSAGE_WIDTH), cwd)


def classify_tool(tool: str, detail: str, cwd: str = "") -> Classified:
    """(kind, label, detail) for one tool call as the engines report it."""
    if tool in SHELL_TOOLS or tool == "":
        command = " ".join(detail.split())
        if not command:
            return "shell", "shell", ""
        return classify_command(command, cwd)
    verb = FILE_VERBS.get(tool)
    if verb is not None:
        rel = _strip_cwd(detail, cwd)
        first = rel.split(",")[0].strip()
        if first.startswith("tests/"):
            area = "tests"
        elif first.startswith(("src/", "scripts/")):
            area = "code"
        else:
            area = "file"
        kind = "edit" if verb in CHANGE_VERBS else "read"
        return kind, f"{verb} {area}", clip(rel, MESSAGE_WIDTH)
    if tool in SEARCH_TOOLS:
        return "search", tool.lower(), clip(_strip_cwd(detail, cwd), MESSAGE_WIDTH)
    if tool == "Skill":
        return "skill", "skill", "/" + detail.lstrip("/")
    if tool in ("Task", "Agent"):
        return "agent", "agent", clip(detail, MESSAGE_WIDTH)
    return "tool", tool.lower(), clip(_strip_cwd(detail, cwd), MESSAGE_WIDTH)


# ---- detecting the bead of an old log --------------------------------------------------

HASH = r"-[a-z0-9]{3,8}(?:\.\d+)*"
ANY_PREFIX = r"[a-z][a-z0-9_-]*"
_COMMIT_START = re.compile(r"(?:^|&&|;|\n)\s*git commit\b")


@functools.cache
def _bead_patterns(prefix: str) -> tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]:
    bead = (re.escape(prefix) if prefix else ANY_PREFIX) + HASH
    claim = re.compile(rf"bd update\s+({bead})\b")
    review = re.compile(
        rf"""bd note\s+({bead})\s+["']?Review round \d+ (?:started|restarted|resumed)"""
    )
    tag = re.compile(rf"\[({bead})\]")
    return claim, review, tag


def bead_in(command: str, prefix: str = "") -> str | None:
    """The bead a command names beyond doubt: a claim, a review-round note, or the
    ``[id]`` tag of a git commit. Anything else that mentions a bead is a guess."""
    claim, review, tag = _bead_patterns(prefix)
    if found := review.search(command):
        return found.group(1)
    if "--claim" in command and (found := claim.search(command)):
        return found.group(1)
    if (start := _COMMIT_START.search(command)) and (found := tag.search(command, start.start())):
        return found.group(1)
    return None


def agent_of_dir(log_dir: Path) -> str:
    """The agent an old log directory belongs to: alice-sessions -> Alice, else Ralph."""
    name = log_dir.name.removesuffix("-sessions")
    if name in ("", "loop", log_dir.name):
        return "Ralph"
    return name.capitalize()


# ---- lines and the writer --------------------------------------------------------------


@dataclass
class Line:
    kind: str
    label: str
    text: str
    ts: str = ""
    slot: str = ""
    bead: str = ""
    session: str = ""
    event: str = ""  # the event-stream type this line came from, if any

    @property
    def tag(self) -> str:
        return " ".join(part for part in (self.slot, self.bead) if part)

    def render(self) -> str:
        label = f">> {self.label.upper()}" if self.kind == "state" else self.label
        return clip(f"{clock_of(self.ts)} {self.tag:<15} {label:<10} {self.text}".rstrip(), 4000)

    def to_dict(self) -> dict[str, Any]:
        return {
            "time": clock_of(self.ts) if self.ts else "",
            "ts": self.ts,
            "slot": self.slot,
            "bead": self.bead,
            "session": self.session,
            "kind": self.kind,
            "label": self.label,
            "text": self.text,
            "event": self.event,
        }


class Writer:
    """Where lines go: kept (for tests and the TUI) and written to ``out`` if there is one."""

    def __init__(
        self, out: TextIO | None = None, *, as_json: bool = False, keep: int | None = 5000
    ) -> None:
        self.out = out
        self.as_json = as_json
        self.lines: deque[str] = deque(maxlen=keep)
        self.records: deque[Line] = deque(maxlen=keep)
        self.screens: list[str] = []

    def emit(self, line: Line) -> None:
        text = json.dumps(line.to_dict()) if self.as_json else line.render()
        self.records.append(line)
        self.lines.append(text)
        self.write(text)

    def write(self, text: str) -> None:
        if self.out is not None:
            try:
                self.out.write(text + "\n")
                self.out.flush()
            except BrokenPipeError:
                raise KeyboardInterrupt from None

    def screen(self, text: str) -> None:
        """Replace what is shown with ``text`` (the queue view)."""
        self.screens.append(text)
        if self.out is not None:
            clear = "\x1b[2J\x1b[H" if getattr(self.out, "isatty", lambda: False)() else "\n"
            self.out.write(clear + text + "\n")
            self.out.flush()


# ---- describing events -----------------------------------------------------------------


def _fmt_until(until: Any) -> str:
    epoch = parse_ts(until)
    return time.strftime("%H:%M", time.localtime(epoch)) if epoch is not None else "?"


def describe_event(ev: dict[str, Any], cwd: str = "") -> tuple[str, str, str]:
    """(kind, label, text) for one record of the event stream."""
    kind = str(ev.get("type") or "?")
    bead = str(ev.get("bead") or "")
    if kind == "session_started":
        effort = f" @{ev['effort']}" if ev.get("effort") else ""
        what = ev.get("kind") or ev.get("role") or ""
        return (
            "start",
            "start",
            f"{what} {ev.get('label', '')}{effort} (tier {ev.get('tier') or '?'})".strip(),
        )
    if kind == "tool_call":
        return classify_tool(str(ev.get("tool") or ""), str(ev.get("detail") or ""), cwd)
    if kind == "message":
        text = " ".join(str(ev.get("text") or "").split())
        return "say", "say", clip(text, MESSAGE_WIDTH)
    if kind == "state_changed":
        move = f"{ev.get('source') or '?'} -> {ev.get('target') or '?'}"
        rnd = f" round {ev['round']}" if ev.get("round") else ""
        reason = f": {clip(str(ev['reason']), 60)}" if ev.get("reason") else ""
        return "state", str(ev.get("action") or "state"), f"{move}{rnd} by {ev.get('by')}{reason}"
    if kind == "finding":
        flag = "demoted" if ev.get("demoted") else "proposed" if ev.get("proposed") else "noted"
        text = f"r{ev.get('round', '?')} {ev.get('severity', '?')} {flag}: {ev.get('title', '')}"
        return "finding", "finding", clip(f"{text} ({ev.get('where', '')})", MESSAGE_WIDTH)
    if kind == "ruling":
        return (
            "ruling",
            "ruling",
            clip(f"r{ev.get('round', '?')} {ev.get('ruling')}: {ev.get('title', '')}", 120),
        )
    if kind == "promotion":
        why = f" ({clip(str(ev['reason']), 60)})" if ev.get("reason") else ""
        return "promotion", "promote", f"{ev.get('source')} -> {ev.get('target')}{why}"
    if kind == "rate_limit":
        counted = "" if ev.get("counted_as_session", True) else ", not a session"
        return (
            "limit",
            "LIMIT",
            f"{ev.get('provider', '?')} until {_fmt_until(ev.get('until'))}{counted}",
        )
    if kind == "merge":
        sha = str(ev.get("sha") or "")[:9]
        return "merge", "merge", f"{ev.get('branch') or bead} -> {ev.get('base') or '?'} {sha}"
    if kind == "gate":
        verdict = "passed" if ev.get("passed") else "FAILED"
        return "gate", "gate", f"{ev.get('where', '?')} {verdict} in {ev.get('seconds', '?')}s"
    if kind == "notice":
        return "notice", "notice", clip(str(ev.get("text") or ""), 160)
    if kind == "decision":
        return "decision", "decision", clip(f"{ev.get('outcome')}: {ev.get('text', '')}", 120)
    if kind == "session_ended":
        return "end", "end", f"{ev.get('outcome', '?')}: {session_note(ev)}"
    return "event", kind, clip(json.dumps(ev, default=str), 120)


def session_note(row: dict[str, Any]) -> str:
    """The cost note of a session record without its "Session cost:" prefix."""
    from forge.dispatcher import cost_note

    full = {"agent": "", "label": "", "turns": 0, **row}
    return cost_note(full).removeprefix("Session cost: ")


# ---- following a file ------------------------------------------------------------------


class FileTail:
    """Complete new lines of a file that is being appended to.

    A partial last line is held back until its newline arrives. A file that does
    not exist yet is waited for (and then read from its start); a file that gets
    shorter is read again from the start.
    """

    def __init__(self, path: Path, *, from_start: bool = True) -> None:
        self.path = path
        self.pos = 0
        self.buf = b""
        self._to_end = not from_start
        self._started = False

    def poll(self) -> list[str]:
        try:
            size = self.path.stat().st_size
        except OSError:
            self._to_end = False  # a file that appears later is new: read it whole
            return []
        if not self._started:
            self._started = True
            if self._to_end:
                self.pos = size
                return []
        if size < self.pos:
            self.pos, self.buf = 0, b""
        if size == self.pos:
            return []
        try:
            with self.path.open("rb") as fh:
                fh.seek(self.pos)
                data = fh.read(size - self.pos)
        except OSError:
            return []
        self.pos += len(data)
        *whole, self.buf = (self.buf + data).split(b"\n")
        return [w.decode("utf-8", errors="replace") for w in whole if w.strip()]


@dataclass
class SessionInfo:
    session: str
    slot: str = ""
    bead: str = ""
    role: str = ""
    title: str = ""
    label: str = ""
    worktree: str = ""
    started: float = 0.0
    log: str = ""


class Live:
    """A running session's totals, folded from its log as it grows."""

    def __init__(self, info: SessionInfo) -> None:
        self.info = info
        self.tail = FileTail(Path(info.log)) if info.log else None
        self.engine: Any = None
        self.engine_name = "claude"
        self.totals = Totals()
        self.last_tool = ""

    def feed(self) -> None:
        if self.tail is None:
            return
        from forge import engines

        for raw in self.tail.poll():
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if obj.get("type") == "forge.session":
                self.engine_name = str(obj.get("engine") or "claude")
                self.engine = None
                continue
            if self.engine is None:
                try:
                    self.engine = engines.get(self.engine_name)
                except ValueError:
                    self.engine = engines.get("claude")
            try:
                events = self.engine.parse(obj)
            except Exception:  # noqa: BLE001 - a parser bug must not stop the view
                continue
            for event in events:
                self.totals.add(event)
                if event.kind == "tool":
                    _, label, detail = classify_tool(event.tool, event.detail, self.info.worktree)
                    self.last_tool = clip(f"{label} {detail}".strip(), 60)

    def cost_text(self, prices_path: str = "") -> str:
        return live_cost(self.engine_name, self.totals, prices_path)

    def elapsed(self, now: float) -> float:
        return max(0.0, now - self.info.started) if self.info.started else 0.0


def live_cost(engine_name: str, totals: Totals, prices_path: str = "") -> str:
    """Cost so far, as an estimate. Before the closing event only the output tokens
    are priced, so the figure is a lower bound and ends in ``+``."""
    if engine_name == "claude-local":
        return "$0.00 est. (local)"
    if totals.cost_usd is not None:
        return f"${totals.cost_usd:.2f} est."
    if engine_name == "codex" or not totals.model:
        return "cost n/a"
    from forge.engines import pricing

    try:
        value = pricing.estimate(totals.model, output=totals.output_tokens, prices_path=prices_path)
    except (OSError, ValueError):
        value = None
    return f"${value:.2f}+ est." if value is not None else "cost n/a"


class Follower:
    """Follows ``events.jsonl`` and prints a line for each event, for all sessions at once."""

    def __init__(
        self,
        project: Project,
        writer: Writer,
        *,
        bead: str = "",
        slot: str = "",
        from_start: bool = False,
        status_every: float = STATUS_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.project = project
        self.writer = writer
        self.bead = bead
        self.slot = slot
        self.clock = clock
        self.status_every = status_every
        self.tail = FileTail(project.store.events_path, from_start=from_start)
        self.known: dict[str, SessionInfo] = {}
        self.running: dict[str, Live] = {}
        self.last_status = clock()
        self._run_mtime = -1.0

    # -- the sessions running now (run.json)
    def refresh_run(self, force: bool = False) -> None:
        path = self.project.store.run_path
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = -1.0
        if not force and mtime == self._run_mtime:
            return
        self._run_mtime = mtime
        from forge.records import read_json

        data = read_json(path, {})
        rows = data.get("sessions") if isinstance(data, dict) else None
        current: dict[str, Live] = {}
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or not row.get("session"):
                continue
            info = SessionInfo(
                session=str(row["session"]),
                slot=str(row.get("slot") or ""),
                bead=str(row.get("bead") or ""),
                role=str(row.get("role") or ""),
                title=str(row.get("title") or ""),
                label=str(row.get("label") or ""),
                worktree=str(row.get("worktree") or ""),
                started=parse_ts(row.get("started")) or self.clock(),
                log=str(row.get("log") or ""),
            )
            self.known[info.session] = info
            current[info.session] = self.running.get(info.session) or Live(info)
        self.running = current

    def info_for(self, session: str) -> SessionInfo | None:
        if session and session not in self.known:
            self.refresh_run(force=True)
        return self.known.get(session)

    # -- one event
    def event_line(self, ev: dict[str, Any]) -> Line | None:
        kind = str(ev.get("type") or "")
        session = str(ev.get("session") or "")
        if kind == "session_started" and session:
            prior = self.known.get(session)
            self.known[session] = SessionInfo(
                session=session,
                slot=str(ev.get("slot") or ""),
                bead=str(ev.get("bead") or ""),
                role=str(ev.get("role") or ""),
                label=str(ev.get("label") or ""),
                worktree=prior.worktree if prior else "",
                title=prior.title if prior else "",
                log=str(ev.get("log") or ""),
            )
        info = self.info_for(session)
        label_kind, label, text = describe_event(ev, info.worktree if info else "")
        return Line(
            kind=label_kind,
            label=label,
            text=text,
            ts=str(ev.get("ts") or ""),
            slot=str(ev.get("slot") or (info.slot if info else "")),
            bead=str(ev.get("bead") or (info.bead if info else "")),
            session=session,
            event=kind,
        )

    def wanted(self, ev: dict[str, Any], line: Line) -> bool:
        if self.bead and ev.get("bead") != self.bead and line.bead != self.bead:
            return False
        return not (self.slot and line.slot != self.slot)

    def totals_line(self, live: Live) -> Line:
        t, info = live.totals, live.info
        now = self.clock()
        text = (
            f"{t.turns} turns, {t.tools} tools, {fmt_tokens(t.output_tokens)} out, "
            f"{live.cost_text(str(self.project.cfg.paths.prices))}, "
            f"{fmt_duration(live.elapsed(now))} running"
        )
        return Line(
            "totals",
            "totals",
            text,
            ts=time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)),
            slot=info.slot,
            bead=info.bead,
            session=info.session,
        )

    def poll(self) -> int:
        """Read what is new and print it. Returns the number of lines printed."""
        self.refresh_run()
        for live in list(self.running.values()):
            live.feed()
        printed = 0
        for raw in self.tail.poll():
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            line = self.event_line(ev)
            if line is not None and self.wanted(ev, line):
                self.writer.emit(line)
                printed += 1
        if self.clock() - self.last_status >= self.status_every:
            self.last_status = self.clock()
            for live in self.running.values():
                line = self.totals_line(live)
                if self.wanted({"bead": live.info.bead}, line):
                    self.writer.emit(line)
                    printed += 1
        return printed

    def header_lines(self) -> list[str]:
        """One pinned line per running session (the TUI)."""
        now = self.clock()
        out = []
        for live in self.running.values():
            info, t = live.info, live.totals
            if self.bead and info.bead != self.bead or self.slot and info.slot != self.slot:
                continue
            last = f" | last: {live.last_tool}" if live.last_tool else ""
            out.append(
                f"{info.slot or '-'} {info.bead} {info.title} | {info.label} | "
                f"{fmt_duration(live.elapsed(now))} | {t.turns} turns | "
                f"{live.cost_text(str(self.project.cfg.paths.prices))}{last}"
            )
        return out or ["no sessions running"]

    def run(
        self,
        stop: threading.Event,
        interval: float = 0.5,
        *,
        max_polls: int = 0,
        after: Callable[[], None] | None = None,
    ) -> None:
        polls = 0
        while not stop.is_set():
            self.poll()
            if after is not None:
                after()
            polls += 1
            if max_polls and polls >= max_polls:
                return
            if stop.wait(interval):
                return


# ---- the full-screen view --------------------------------------------------------------


def render_frame(headers: list[str], body: list[str], cols: int, rows: int) -> list[str]:
    """The screen as a list of lines, none wider than ``cols - 1`` and at most ``rows`` of them."""
    width = max(1, cols - 1)  # the last column stays empty: writing it would wrap
    rows = max(1, rows)
    n_head = min(len(headers), max(0, rows - 2))
    frame = [clip(h, width) for h in headers[:n_head]]
    if n_head:
        frame.append("-" * width)
    room = rows - len(frame)
    if room > 0 and body:
        frame += [clip(b, width) for b in body[-room:]]
    return frame[:rows]


class Tui(Writer):
    """A Writer that redraws a pinned header and the newest lines on every ``draw``."""

    def __init__(
        self, out: TextIO, size: Callable[[], tuple[int, int]] | None = None, keep: int = 500
    ) -> None:
        super().__init__(out, keep=keep)
        self._size = size or _terminal_size
        self.headers: list[str] = []

    def write(self, text: str) -> None:  # lines appear on the next draw
        pass

    def start(self) -> None:
        assert self.out is not None
        self.out.write("\x1b[?1049h\x1b[?25l")
        self.out.flush()

    def stop(self) -> None:
        assert self.out is not None
        self.out.write("\x1b[?25h\x1b[?1049l")
        self.out.flush()

    def draw(self, headers: list[str] | None = None) -> None:
        if headers is not None:
            self.headers = headers
        try:
            cols, rows = self._size()
        except (OSError, ValueError):
            cols, rows = 80, 24
        frame = render_frame(self.headers, list(self.lines), cols, rows)
        assert self.out is not None
        self.out.write("\x1b[H" + "\n".join(f"{line}\x1b[K" for line in frame) + "\x1b[J")
        self.out.flush()


def _terminal_size() -> tuple[int, int]:
    size = shutil.get_terminal_size((80, 24))
    return size.columns, size.lines


# ---- replaying a log -------------------------------------------------------------------


@dataclass
class Replay:
    header: dict[str, Any]
    engine: str
    lines: list[Line]
    totals: Totals
    bead: str
    agent: str
    path: Path
    has_header: bool = False
    detected: bool = False  # the bead came from the commands, not from a header
    sniffed: bool = field(default=False)


def replay_file(path: Path, prefix: str = "", default_agent: str = "") -> Replay:
    """Read a session log of any of the three engines, with or without a header."""
    from forge import engines

    header: dict[str, Any] = {}
    parsed: list[dict[str, Any]] = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            raw = raw.strip()
            if not raw.startswith("{"):
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if not header and not parsed and obj.get("type") in HEADER_TYPES:
                header = obj
            else:
                parsed.append(obj)

    sniffed = False
    name = str(header.get("engine") or "")
    if not name:
        if header:
            name = "claude"  # an old loop.session line without an engine reads as Claude
        else:
            name = engines.sniff(parsed[0]) if parsed else "claude"
            sniffed = True
    try:
        engine = engines.get(name)
    except ValueError:
        name, engine = "claude", engines.get("claude")

    totals = Totals()
    lines: list[Line] = []
    slot = str(header.get("slot") or "")
    bead = str(header.get("bead") or "")
    from_header = bool(bead)
    cwd = str(header.get("cwd") or "")
    started = str(header.get("started") or "")
    if header:
        what = " ".join(
            str(x) for x in (header.get("role"), header.get("label") or header.get("model")) if x
        )
        extra = f" - {header['title']}" if header.get("title") else ""
        lines.append(
            Line(
                "session",
                "session",
                clip((what or name) + extra, 120),
                ts=started,
                slot=slot,
                bead=bead,
            )
        )
    for obj in parsed:
        try:
            events = engine.parse(obj)
        except Exception:  # noqa: BLE001 - one odd line must not stop a replay
            continue
        for e in events:
            totals.add(e)
            if e.kind == "init":
                cwd = e.cwd or cwd
                if not header:
                    lines.append(Line("session", "session", clip(f"{e.model} in {e.cwd}", 120)))
            elif e.kind == "tool":
                if not from_header and not bead and e.tool in SHELL_TOOLS | {"shell"}:
                    bead = bead_in(e.detail, prefix) or ""
                kind, label, detail = classify_tool(e.tool, e.detail, cwd)
                lines.append(Line(kind, label, detail, slot=slot))
            elif e.kind == "tool_failed":
                lines.append(Line("failed", "FAILED", clip(_strip_cwd(e.detail, cwd), 96)))
            elif e.kind == "text" and e.detail.strip():
                lines.append(Line("say", "say", clip(" ".join(e.detail.split()), MESSAGE_WIDTH)))
            elif e.kind == "error":
                lines.append(Line("error", "error", clip(" ".join(e.detail.split()), 120)))
            elif e.kind == "result":
                lines.append(
                    Line("result", "result", e.subtype or ("error" if e.is_error else "done"))
                )
            elif e.kind == "rate" and e.rate is not None and e.rate.rejected:
                lines.append(Line("limit", "LIMIT", clip(e.rate.message or e.rate.window, 96)))
    for line in lines:
        line.bead = line.bead or bead
        line.slot = line.slot or slot
    named = path.parent.name.endswith("-sessions") and path.parent.name != "loop-sessions"
    agent = str(header.get("agent") or "") or (
        agent_of_dir(path.parent) if named else default_agent or agent_of_dir(path.parent)
    )
    return Replay(
        header=header,
        engine=name,
        lines=lines,
        totals=totals,
        bead=bead,
        agent=agent,
        path=path,
        has_header=bool(header),
        detected=bool(bead) and not from_header,
        sniffed=sniffed,
    )


def summarize(
    path: Path,
    cfg: Any = None,
    *,
    sessions: list[dict[str, Any]] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """What one session log says about its session."""
    from forge.config import Route
    from forge.dispatcher import cost_note

    prefix = cfg.project.bead_prefix if cfg is not None else ""
    rep = replay_file(path, prefix, default_agent=cfg.agents.coder if cfg is not None else "")
    t, header = rep.totals, rep.header
    model = t.model or str(header.get("model") or "")
    route = Route(engine=rep.engine, model=model)  # type: ignore[arg-type]
    label = str(header.get("label") or route.label())
    cost: float | None
    if cfg is not None:
        from forge import engines

        cost, cost_kind = engines.get(rep.engine).cost(t, route, cfg)
    else:
        cost, cost_kind = (t.cost_usd, "reported") if t.cost_usd is not None else (None, "unknown")
    elapsed = _elapsed(path, header, t.finished, sessions, now)
    out: dict[str, Any] = {
        "session": str(header.get("session") or path.stem),
        "bead": rep.bead or None,
        "agent": rep.agent,
        "engine": rep.engine,
        "model": model,
        "label": label,
        "cost": cost,
        "cost_kind": cost_kind,
        "elapsed": elapsed,
        "turns": t.turns,
        "tools": t.tools,
        "output": t.output_tokens,
        "thinking": t.thinking_tokens,
        "context": t.context_tokens,
        "cached": t.cached_tokens,
        "finished": t.finished,
        "log": str(path),
    }
    note = None
    if t.finished:
        note = cost_note(
            {
                "agent": rep.agent,
                "label": label,
                "cost_usd": cost,
                "cost_kind": cost_kind,
                "wall_seconds": elapsed or 0,
                "turns": t.turns,
            }
        )
        if elapsed is None:
            note = note.replace(", 0m00s wall", "")
    out["note"] = note
    return out


def _elapsed(
    path: Path,
    header: dict[str, Any],
    finished: bool,
    sessions: list[dict[str, Any]] | None,
    now: float | None,
) -> float | None:
    for row in sessions or []:
        same = row.get("log") == str(path) or row.get("session") == header.get("session")
        if same and isinstance(row.get("wall_seconds"), (int, float)):
            return float(row["wall_seconds"])
    started = parse_ts(header.get("started"))
    if started is None:
        return None
    if finished:
        with contextlib.suppress(OSError):
            return max(0.0, path.stat().st_mtime - started)
    return max(0.0, (now if now is not None else time.time()) - started)


def footer_text(summary: dict[str, Any]) -> str:
    bead = summary["bead"] or "no bead found"
    body = (
        f"{summary['turns']} turns, {summary['tools']} tools, {fmt_tokens(summary['output'])} out, "
        f"{fmt_tokens(summary['thinking'])} think, {summary['context'] // 1000}k ctx "
        f"({summary['cached'] // 1000}k cached)"
    )
    note = summary["note"] or "not finished: no cost note"
    return f"-- {summary['label']} on {bead}: {body}\n-- {note}"


# ---- the command -----------------------------------------------------------------------


def _out(args: argparse.Namespace, *, tui: bool = False) -> Writer:
    if tui:
        return Tui(sys.stdout)
    return Writer(sys.stdout, as_json=bool(getattr(args, "json", False)))


def newest_finished_log(project: Project) -> Path | None:
    """The newest session log that no running session is still writing."""
    from forge.records import read_json

    state = read_json(project.cfg.state_dir / "run.json", {}) or {}
    rows = state.get("sessions", []) if state.get("running") else []
    live = {str(row.get("log") or "") for row in rows}
    logs = [
        p
        for p in project.cfg.logs_dir.glob("*.jsonl")
        if p.is_file() and not p.is_symlink() and str(p) not in live
    ]
    return max(logs, key=lambda p: p.stat().st_mtime, default=None)


def cmd_watch(args: argparse.Namespace) -> Result:
    from forge import cli
    from forge.config import ConfigError

    try:
        project = cli._project(args)
    except ConfigError:
        if not (args.summary or args.file):
            raise
        # Reading one log needs no project: use the built-in settings.
        from forge import evaljudge
        from forge.api import Project

        project = Project.for_config(evaljudge.fallback_config())
    if args.replay:
        newest = newest_finished_log(project)
        if newest is None:
            return Result.fail(f"No finished session log in {project.cfg.logs_dir}.", 1)
        args.file = str(newest)
    if args.summary or args.file:
        target = Path(args.summary or args.file).expanduser()
        if not target.is_file():
            return Result.fail(f"No such log: {target}", 2)
        if args.summary:
            summary = summarize(target, project.cfg, sessions=list(project.store.sessions()))
            return Result(True, json.dumps(summary, indent=2), data=summary)
        rep = replay_file(
            target, project.cfg.project.bead_prefix, default_agent=project.cfg.agents.coder
        )
        writer = _out(args)
        for line in rep.lines:
            writer.emit(line)
        summary = summarize(target, project.cfg, sessions=list(project.store.sessions()))
        return Result(True, footer_text(summary), data={"summary": summary})

    use_tui = bool(args.tui) and sys.stdout.isatty() and not args.json
    writer = _out(args, tui=use_tui)
    follower = Follower(
        project, writer, bead=args.bead or "", slot=args.slot or "", from_start=args.from_start
    )
    stop = threading.Event()
    if args.no_follow:
        follower.poll()
        return Result(True, "")
    try:
        if isinstance(writer, Tui):
            writer.start()
            try:
                follower.run(
                    stop, args.interval, after=lambda: writer.draw(follower.header_lines())
                )
            finally:
                writer.stop()
        else:
            follower.run(stop, args.interval)
    except KeyboardInterrupt:
        stop.set()
        raise
    return Result(True, "")


def register(add: Any) -> None:
    p = add("watch", cmd_watch, "Follow the running sessions, one line per tool call.")
    p.add_argument("--from-start", action="store_true", help="print the whole event stream first")
    p.add_argument("--bead", metavar="ID", help="only this bead")
    p.add_argument("--slot", metavar="NAME", help="only this slot (coder-1, review, ...)")
    p.add_argument("--file", metavar="LOG", help="replay one session log, then print its totals")
    p.add_argument("--replay", action="store_true", help="replay the newest finished session log")
    p.add_argument("--summary", metavar="LOG", help="print one JSON object about a session log")
    p.add_argument("--tui", action="store_true", help="a full-screen view (needs a terminal)")
    p.add_argument("--no-follow", action="store_true", help="print what is there and stop")
    p.add_argument("--interval", type=float, default=0.5, metavar="SECONDS", help=argparse.SUPPRESS)

    p = add("queue", cmd_queue, "Show running sessions, limits and the queue; --watch redraws.")
    p.add_argument("--watch", action="store_true", help="redraw when the queue changes")
    p.add_argument("--interval", type=float, default=5.0, metavar="SECONDS")


def cmd_queue(args: argparse.Namespace) -> Result:
    from forge import cli, queueview

    project = cli._project(args)
    if not args.watch:
        return queueview.queue_result(project)
    stop = threading.Event()
    writer = Writer(sys.stdout)
    queueview.status_watch(project, args.interval, stop, writer)
    return Result(True, "")


def status_watch(
    project: Project,
    interval: float,
    stop: threading.Event,
    writer: Writer,
    *,
    max_draws: int = 0,
) -> None:
    """Redraw the queue every ``interval`` seconds (``queue.sh --watch``)."""
    from forge import queueview

    queueview.status_watch(project, interval, stop, writer, max_draws=max_draws)
