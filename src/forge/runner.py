"""Running one session: process group, wall-clock watchdog, log, totals.

Each session is a child process in its own process group. The watchdog
compares the wall clock with the start time, so time the Mac spends asleep
counts (a monotonic timer stops during sleep, which once let a session run
12h52m against a 2h limit). Past the limit the recorded group gets INT, then
KILL after a grace period. Only groups started here are ever signalled.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from forge.engines.base import Engine, Launch
from forge.events import Event, Totals
from forge.records import now_iso

HEADER_TYPE = "forge.session"
POLL_SECONDS = 0.5
DRAIN_SECONDS = 5.0


@dataclass
class SessionResult:
    session_id: str
    exit_code: int  # 124: stopped by the watchdog; 130: interrupted by forge stopping
    timed_out: bool
    interrupted: bool
    started: float
    ended: float
    totals: Totals
    log_path: Path
    structured: Any = None
    stderr_tail: str = ""
    header: dict[str, Any] = field(default_factory=dict)

    @property
    def wall_seconds(self) -> float:
        return max(0.0, self.ended - self.started)

    @property
    def crashed(self) -> bool:
        """The engine itself failed (as opposed to finishing, or being stopped)."""
        if self.timed_out or self.interrupted:
            return False
        return self.exit_code != 0 or not self.totals.finished


def stop_group(
    pgid: int,
    grace: float,
    *,
    proc: subprocess.Popen[bytes] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """INT the process group, then KILL it if it is still there after ``grace``.

    ``proc`` is the group's leader: it is reaped while waiting, because a
    leader that has exited but not been reaped still counts as a live group
    and would make every stop wait out the whole grace period.
    """
    try:
        os.killpg(pgid, signal.SIGINT)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.time() + grace
    while time.time() < deadline:
        if proc is not None:
            proc.poll()
        if not group_alive(pgid):
            return
        sleep(0.2)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGKILL)


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def run_session(
    engine: Engine,
    launch: Launch,
    *,
    session_id: str,
    cwd: Path,
    env: dict[str, str],
    log_path: Path,
    header: dict[str, Any],
    timeout: int = 0,
    kill_grace: float = 60.0,
    keep_awake: bool = False,
    on_event: Callable[[Event], None] | None = None,
    on_start: Callable[[int], None] | None = None,
    stop: threading.Event | None = None,
    clock: Callable[[], float] = time.time,
) -> SessionResult:
    """Run ``launch`` to the end and return what happened.

    The log gets a header line first (engine, model, role, bead, start), then
    the engine's stream exactly as it arrived. ``on_start`` receives the
    process group id as soon as it exists.
    """
    argv = list(launch.argv)
    if keep_awake and shutil.which("caffeinate"):
        argv = ["caffeinate", "-i", *argv]
    started = clock()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    head = {"type": HEADER_TYPE, "session": session_id, "started": now_iso(started), **header}
    totals = Totals()
    stderr_path = log_path.with_suffix(".stderr")

    with log_path.open("w", encoding="utf-8") as log, stderr_path.open("wb") as err:
        log.write(json.dumps(head) + "\n")
        log.flush()
        try:
            proc = subprocess.Popen(
                argv,
                cwd=cwd,
                env={**env, **launch.env},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=err,
                start_new_session=True,  # its own process group, led by proc.pid
            )
        except OSError as exc:
            totals.errors.append(f"could not start {argv[0]}: {exc}")
            return SessionResult(
                session_id,
                127,
                False,
                False,
                started,
                clock(),
                totals,
                log_path,
                stderr_tail=str(exc),
                header=head,
            )
        pgid = proc.pid
        if on_start is not None:
            on_start(pgid)

        def pump() -> None:
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.decode("utf-8", errors="replace")
                log.write(line if line.endswith("\n") else line + "\n")
                log.flush()
                _feed(engine, line, totals, on_event)

        reader = threading.Thread(target=pump, name=f"pump-{session_id}", daemon=True)
        reader.start()

        timed_out = interrupted = False
        while True:
            try:
                proc.wait(timeout=POLL_SECONDS)
                break
            except subprocess.TimeoutExpired:
                pass
            if timeout and clock() - started >= timeout:
                timed_out = True
                stop_group(pgid, kill_grace, proc=proc)
                proc.wait()
                break
            if stop is not None and stop.is_set():
                interrupted = True
                stop_group(pgid, min(kill_grace, 10.0), proc=proc)
                proc.wait()
                break
        # Children the session left behind hold the pipe open; they are in the
        # recorded group, so they go too.
        reader.join(DRAIN_SECONDS)
        if reader.is_alive() or group_alive(pgid):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pgid, signal.SIGKILL)
            reader.join(DRAIN_SECONDS)

    code = 124 if timed_out else 130 if interrupted else proc.returncode
    stderr_tail = ""
    with contextlib.suppress(OSError):
        stderr_tail = stderr_path.read_text(errors="replace")[-2000:]
        if not stderr_tail.strip():
            stderr_path.unlink()
    return SessionResult(
        session_id=session_id,
        exit_code=code,
        timed_out=timed_out,
        interrupted=interrupted,
        started=started,
        ended=clock(),
        totals=totals,
        log_path=log_path,
        structured=engine.structured(totals, launch),
        stderr_tail=stderr_tail,
        header=head,
    )


def _feed(
    engine: Engine, line: str, totals: Totals, on_event: Callable[[Event], None] | None
) -> None:
    """Fold one line of the stream. A bad line or a parser bug never stops a session."""
    line = line.strip()
    if not line.startswith("{"):
        return
    try:
        obj = json.loads(line)
        events = engine.parse(obj) if isinstance(obj, dict) else []
    except Exception:  # noqa: BLE001 - see docstring
        return
    for event in events:
        totals.add(event)
        if on_event is not None:
            with contextlib.suppress(Exception):
                on_event(event)


def replay(engine: Engine, log_path: Path) -> tuple[dict[str, Any], Totals]:
    """Read a finished log back into its header and totals."""
    header: dict[str, Any] = {}
    totals = Totals()
    with log_path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            stripped = line.strip()
            if not header and stripped.startswith("{") and HEADER_TYPE in stripped[:40]:
                with contextlib.suppress(json.JSONDecodeError):
                    header = json.loads(stripped)
                    continue
            _feed(engine, line, totals, None)
    return header, totals
