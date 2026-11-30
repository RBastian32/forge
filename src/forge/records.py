"""Files under ``.forge/state/``: the event stream, session records, run state.

Everything forge knows that is not in bd is in these files, so a restart or a
second front end loses nothing. Appends are single ``write`` calls on a file
opened with ``O_APPEND``, which keeps lines whole when several processes write.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Iterator
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

EVENT_TYPES = (
    "session_started",
    "session_ended",
    "tool_call",
    "state_changed",
    "finding",
    "ruling",
    "promotion",
    "rate_limit",
    "merge",
    "notice",
    "decision",
    "gate",
    "message",
    "check",
)


def now_iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(row, ensure_ascii=False, default=_default) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def _default(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (set, frozenset, tuple)):
        return list(value)
    return str(value)


def read_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    """Every well-formed line of ``path``. A torn last line is skipped."""
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict):
                    yield row
    except FileNotFoundError:
        return


class Tail:
    """A JSONL file that only grows, read once and then only for what was added.

    The app asks for the whole event stream every two seconds; reading the file
    from the start each time costs more with every line written. A file that
    was replaced or cut short is read again from the start.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.rows: list[dict[str, Any]] = []
        self._offset = 0
        self._file: tuple[int, int] | None = None
        self._lock = threading.Lock()

    def read(self) -> list[dict[str, Any]]:
        """Every well-formed line so far. The list is shared: do not change it."""
        with self._lock:
            try:
                stat = self.path.stat()
            except OSError:
                self.rows, self._offset, self._file = [], 0, None
                return self.rows
            file = (stat.st_dev, stat.st_ino)
            if file != self._file or stat.st_size < self._offset:
                self.rows, self._offset, self._file = [], 0, file
            if stat.st_size > self._offset:
                with self.path.open("rb") as fh:
                    fh.seek(self._offset)
                    chunk = fh.read()
                whole = chunk.rfind(b"\n") + 1  # a line still being written waits
                for line in chunk[:whole].splitlines():
                    try:
                        row = json.loads(line)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        continue
                    if isinstance(row, dict):
                        self.rows.append(row)
                self._offset += whole
            return self.rows


def write_json_atomic(path: Path, data: Any, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w") as fh:
        json.dump(data, fh, indent=2, default=_default)
        fh.write("\n")
    os.replace(tmp, path)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):  # missing, unreadable, not UTF-8, or not JSON
        return default


class Store:
    """The files of one project's ``.forge/state`` directory."""

    def __init__(self, state_dir: Path) -> None:
        self.dir = state_dir
        self._tails: dict[Path, Tail] = {}

    def _tail(self, path: Path) -> list[dict[str, Any]]:
        if path not in self._tails:
            self._tails[path] = Tail(path)
        return self._tails[path].read()

    def events_so_far(self) -> list[dict[str, Any]]:
        """The event stream as a list that is only added to between calls: for
        a caller that asks again and again (the app). Do not change the list."""
        return self._tail(self.events_path)

    def sessions_so_far(self) -> list[dict[str, Any]]:
        """The session records, read like ``events_so_far``."""
        return self._tail(self.sessions_path)

    # ---- paths ----
    @property
    def events_path(self) -> Path:
        return self.dir / "events.jsonl"

    @property
    def sessions_path(self) -> Path:
        return self.dir / "sessions.jsonl"

    @property
    def run_path(self) -> Path:
        return self.dir / "run.json"

    @property
    def wake_path(self) -> Path:
        return self.dir / "wake"

    def bead_dir(self, bead_id: str) -> Path:
        return self.dir / "beads" / bead_id

    # ---- the event stream ----
    def event(self, type: str, **fields: Any) -> dict[str, Any]:
        """Append one event. Every event has ``ts`` and ``type``."""
        row = {"ts": now_iso(), "type": type, **{k: v for k, v in fields.items() if v is not None}}
        append_jsonl(self.events_path, row)
        return row

    def events(self) -> Iterator[dict[str, Any]]:
        return read_jsonl(self.events_path)

    # ---- one record per real session ----
    def session_record(self, row: dict[str, Any]) -> None:
        append_jsonl(self.sessions_path, row)

    def sessions(self) -> Iterator[dict[str, Any]]:
        return read_jsonl(self.sessions_path)

    # ---- waking the dispatcher ----
    def wake(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.wake_path.write_text(now_iso() + "\n")

    def wake_token(self) -> float:
        try:
            return self.wake_path.stat().st_mtime
        except OSError:
            return 0.0

    # ---- per-bead working state ----
    def bead_state(self, bead_id: str) -> dict[str, Any]:
        data = read_json(self.bead_dir(bead_id) / "state.json", {})
        return data if isinstance(data, dict) else {}

    def set_bead_state(self, bead_id: str, **changes: Any) -> dict[str, Any]:
        data = self.bead_state(bead_id)
        data.update(changes)
        write_json_atomic(self.bead_dir(bead_id) / "state.json", data)
        return data
