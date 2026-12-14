"""``forge run``: the one long-running process that owns a project.

It reads the bead states, decides the next job for each free slot, starts a
session for it in the right worktree, and applies the outcome. Everything a
session used to spend turns on (which bead, which branch, what happened last
time, the cost note, the handoff bookkeeping) is done here in code.

The loop keeps nothing only in memory: beads are in bd, everything else is in
``.forge/state``, and ``run.json`` says what is running right now.
"""

from __future__ import annotations

import contextlib
import fcntl
import functools
import json
import os
import queue
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from forge import (
    actions,
    brief,
    engines,
    findings,
    gitops,
    lead,
    mergequeue,
    planner,
    ratelimit,
    review,
    sandbox,
    testsfirst,
    work,
)
from forge import remote as remote_mod
from forge.api import Project
from forge.beads import (
    LABEL_BROKEN_MAIN,
    LABEL_PLANNED,
    Bead,
    StaleGuard,
    TrackerBusy,
    TrackerError,
    Update,
    sort_key,
)
from forge.config import TIERS, Route, parse_duration
from forge.engines.base import SessionSpec
from forge.events import Event
from forge.gate import run_gate
from forge.ratelimit import Limits, format_wait, provider_of
from forge.records import now_iso, read_json, write_json_atomic
from forge.routing import Choice, Router
from forge.runner import SessionResult, run_session
from forge.states import NEW, InvalidTransition, state_of, tier_update
from forge.usage import Usage

# Finish work in flight before starting new work: rulings, then reviews, then
# fixes, then continuing, then new beads. Within a rank, bd priority decides.
RANK = {"judge": 0, "review": 1, "returned": 2, "rebase": 2, "coding": 3, "blocked": 4, NEW: 4}
NO_PROGRESS_BEFORE_PROMOTION = 2
REVIEW_RETRIES = 1
# How long "nothing left to do" must hold before the human is told.
IDLE_CONFIRM = 20.0


def job_rank(job: Job) -> int:
    """A decision that unblocks work comes before any other session."""
    return -1 if job.kind == "lead" else RANK.get(state_of(job.bead), 9)


TIER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["tier", "reason"],
    "additionalProperties": False,
    "properties": {
        "tier": {"type": "string", "enum": list(TIERS)},
        "reason": {"type": "string"},
    },
}


@dataclass
class Job:
    kind: str  # "code", "review", "judge", "classify", "plan" or "merge"
    role: str
    bead: Bead
    tier: str
    route_role: str = ""  # the routing-table entry, when it differs from the role
    slot: str = ""
    worktree: Path | None = None
    choice: Choice | None = None
    session_id: str = ""
    started: float = 0.0
    pgid: int = 0
    remaining_usd: float | None = None
    integration_inputs: dict[str, str] | None = None
    state_before: str = ""
    tier_before: str = ""
    stop_key: str = ""  # a lead job: the stop the lead was shown

    @property
    def route(self) -> Route:
        assert self.choice is not None and self.choice.route is not None
        return self.choice.route


class AlreadyRunning(Exception):
    pass


class Settled(Exception):
    """Preparing a job settled it: no session is needed (the message says how)."""


class PrepareError(Exception):
    """A session cannot be started for this bead as things stand."""


class Dispatcher:
    def __init__(
        self,
        project: Project,
        *,
        notify: Callable[..., None] | None = None,
        report: Callable[[dict[str, Any]], Any] | None = None,
        log: Callable[[str], None] | None = None,
        clock: Callable[[], float] = time.time,
        router: Router | None = None,
    ) -> None:
        self.project = project
        self.cfg = project.cfg
        self.tracker = project.tracker
        self.store = project.store
        # State changes are reported to the human from the event stream, so a
        # change made by an agent's command, by the human or by forge itself is
        # reported the same way. Only events written after start-up count.
        self._report = report
        self._events_at = self._events_size()
        self.clock = clock
        self._notify = notify
        self._log = log or (lambda text: print(text, flush=True))
        self.limits = Limits(self.cfg.state_dir / "limits.json")
        self.usage = Usage(self.cfg, clock=clock)
        self.router = router or Router(
            self.cfg, self.limits, hot=self.usage.hot, headroom=self.usage.headroom, clock=clock
        )
        self._preflight: dict[tuple[str, str], tuple[float, str]] = {}
        self.stop = threading.Event()
        self.running: dict[str, Job] = {}  # by slot
        self.done: queue.Queue[tuple[Job, Any]] = queue.Queue()
        self._said: dict[str, float] = {}
        self._outages: dict[str, int] = {}  # by provider: outages in a row
        self._worked = False  # something was started since the last "nothing left" notice
        self._idle_seen = False
        self._counter = 0
        self._next_wake: float | None = None
        self._tokens: tuple[float, float] = (0.0, 0.0)
        self._bd_down = False
        self._loop_error = ""
        self._lock_fh: Any = None
        self.sessions_started = 0
        self.session_cap = 0  # 0: no cap on the number of sessions to start
        self.hold_merges = False  # leave passed beads in the merge queue
        self._open: dict[str, Bead] = {}  # the open beads of the current pass, by id
        self._merge_hold: dict[str, float] = {}  # bead -> do not retry its merge before
        self._tested_main = ""  # the base commit forge's last merge produced and gated
        self.draining = False  # `forge drain`: stop once the running sessions are done
        from forge.spend import Ledger

        self.ledger = Ledger(Path(self.cfg.spend.ledger).expanduser())
        self._config_seen = self._config_mtime()
        self.remote: remote_mod.Remote | None = None  # set in pr mode
        self.started_at = clock()

    # ---- talking ---------------------------------------------------------------
    def log(self, text: str) -> None:
        self._log(f"{time.strftime('%H:%M:%S', time.localtime(self.clock()))} {text}")

    def say_once(self, key: str, text: str, *, every: float = 1800.0) -> bool:
        """Log ``text`` unless the same thing was said recently."""
        now = self.clock()
        if now - self._said.get(key, -1e12) < every:
            return False
        self._said[key] = now
        self.log(text)
        return True

    def notify(self, text: str, *, sound: bool = False, bead: str = "") -> None:
        """One message to the human (Telegram when configured). Never raises.
        During quiet hours it is delivered without sound."""
        from forge import control

        if sound and control.in_quiet_hours(self.cfg.quiet.hours, self.clock()):
            sound = False
        self.store.event("notice", text=text, bead=bead or None, sound=sound or None)
        if self._notify is not None:
            with contextlib.suppress(Exception):
                self._notify(text, sound=sound, bead=bead)

    # ---- the loop ----------------------------------------------------------------
    def acquire_lock(self) -> None:
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        path = self.cfg.state_dir / "run.lock"
        fh = path.open("a+")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.seek(0)
            pid = fh.read().strip() or "?"
            fh.close()
            raise AlreadyRunning(
                f"forge run is already running for {self.cfg.project.name} (pid {pid})."
            ) from None
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()
        self._lock_fh = fh

    def install_signals(self) -> None:
        def handler(signum: int, frame: Any) -> None:
            if self.stop.is_set():
                raise KeyboardInterrupt
            self.log(f"stopping (signal {signum}); interrupting running sessions")
            self.stop.set()

        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, handler)

    def run(self, *, once: bool = False, max_sessions: int = 0) -> int:
        """Run until stopped. ``once``: return when there is nothing left to
        start and nothing running (used by tests and for a single pass)."""
        if self.cfg.ship.mode == "pr" and self.remote is None:
            # Stops here, before any session, if the account is not set up.
            self.remote = remote_mod.Remote(self.project, remote_mod.pin_account(self.cfg))
        self.acquire_lock()
        sandbox.ensure_shim(self.cfg.state_dir)
        self.log(self.startup_line())
        try:
            self.session_cap = max_sessions
            while not self.stop.is_set():
                try:
                    did = self.tick()
                    self._loop_error = ""
                except Exception as exc:  # noqa: BLE001 - the loop must outlive any one error
                    did = 0
                    self._loop_error = repr(exc)
                    if self.say_once(
                        f"loop:{exc!r}", f"error in the dispatcher loop: {exc!r}", every=300
                    ):
                        self.store.event("notice", text=f"dispatcher error: {exc!r}")
                if did:
                    continue
                if once and not self.running:
                    break
                if self.draining and not self.running:
                    from forge import control

                    self.log("drained: every running session has finished; stopping")
                    control.resume(self.project)  # the next forge run starts normally
                    break
                self.wait()
        finally:
            self.shutdown()
        if self.stop.is_set():
            return 130
        # A single pass that could not even read the beads did not succeed.
        return 75 if once and (self._bd_down or self._loop_error) else 0

    def startup_line(self) -> str:
        cfg = self.cfg
        from forge import __version__

        ship = f"pr as {cfg.ship.github_account}" if cfg.ship.mode == "pr" else "local"
        line = (
            f"forge {__version__} run: {cfg.project.name} ({cfg.primary}); ship {ship}; "
            f"{cfg.slots.coder_limit} coder slots; {cfg.slots.reviewer_limit} review slots; "
            f"session limit {cfg.session.timeout}; "
            f"lead {'on' if lead.is_on(cfg) else 'off'}; logs {cfg.logs_dir}"
        )
        try:
            from forge.setup import update

            drift = update.drift_line(cfg)
        except Exception:  # noqa: BLE001 - a hint only
            drift = ""
        return line + (f"\n{drift}" if drift else "")

    def shutdown(self) -> None:
        if self.running:
            self.stop.set()
            deadline = time.time() + 30
            while self.running and time.time() < deadline:
                try:
                    job, result = self.done.get(timeout=0.5)
                except queue.Empty:
                    continue
                self._finish_safely(job, result)
        self.report_events()
        self.write_run_state(stopped=True)
        if self._lock_fh is not None:
            with contextlib.suppress(OSError):
                # Leave no pid behind: the number will belong to another process.
                self._lock_fh.seek(0)
                self._lock_fh.truncate()
                self._lock_fh.flush()
                fcntl.flock(self._lock_fh, fcntl.LOCK_UN)
                self._lock_fh.close()
            self._lock_fh = None

    def wait(self) -> None:
        """Sleep until something may have changed: a session ended, a forge
        command or bd touched its files, a limit ran out, or the slow poll."""
        check = max(parse_duration(self.cfg.dispatch.wake_check), 0.05)
        poll = parse_duration(self.cfg.dispatch.poll)
        deadline = self.clock() + poll
        if self._next_wake is not None:
            deadline = min(deadline, self._next_wake)
        while not self.stop.is_set():
            try:
                item = self.done.get(timeout=check)
            except queue.Empty:
                pass
            else:
                self.done.put(item)
                return
            if self.clock() >= deadline:
                return
            if self._current_tokens() != self._tokens:
                return

    def _current_tokens(self) -> tuple[float, float]:
        try:
            return (self.store.wake_token(), self.tracker.change_token())
        except Exception:  # noqa: BLE001 - a stat failure must not stop the loop
            return self._tokens

    def _config_mtime(self) -> float:
        try:
            return (self.cfg.primary / "forge.toml").stat().st_mtime
        except OSError:
            return 0.0

    def reload_config(self) -> None:
        """Pick up an edited forge.toml for the next job, without a restart (the
        old loop re-read its prompt and overlay before every session). A file
        that does not load is reported and the running configuration is kept."""
        from forge import config as config_mod

        mtime = self._config_mtime()
        if mtime == self._config_seen:
            return
        self._config_seen = mtime
        try:
            cfg = config_mod.load(self.cfg.primary / "forge.toml")
        except config_mod.ConfigError as exc:
            self.log(f"forge.toml changed but does not load; keeping the old settings:\n{exc}")
            self.notify(
                "forge.toml changed but has errors; forge keeps the old settings", sound=True
            )
            return
        self.cfg = cfg
        self._preflight.clear()
        self.project.cfg = cfg
        self.router.cfg = cfg
        self.usage.cfg = cfg
        self.ledger.path = Path(cfg.spend.ledger).expanduser()
        self.log("forge.toml changed: the new settings apply from the next job")

    def _events_size(self) -> int:
        try:
            return self.store.events_path.stat().st_size
        except OSError:
            return 0

    def report_events(self) -> None:
        """Hand every state change written since the last pass to the reporter
        (Telegram). A failure to report never disturbs the loop."""
        if self._report is None:
            self._events_at = self._events_size()
            return
        try:
            with self.store.events_path.open("rb") as fh:
                fh.seek(self._events_at)
                chunk = fh.read()
        except OSError:
            return
        # Only whole lines: a line still being written is read next time.
        whole = chunk[: chunk.rfind(b"\n") + 1]
        self._events_at += len(whole)
        for line in whole.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("type") == "state_changed":
                if event.get("target") in ("parked", "escalated") and lead.is_on(self.cfg):
                    # The lead looks first. The person is asked if the stop is
                    # passed on, cannot be looked at, or the lead is turned off
                    # (tell_person).
                    continue
                with contextlib.suppress(Exception):
                    self._report(event)

    def tick(self, *, allow_start: bool = True) -> int:
        """One pass: collect finished sessions, do code-only steps, start jobs.
        Returns how many things happened."""
        did = self.reap()
        self.report_events()
        self.reload_config()
        try:
            beads = self.tracker.list()
            ready = self.tracker.ready_ids()
        except TrackerBusy as exc:
            if not self._bd_down:
                self.log(f"bd is unavailable ({exc}); waiting, not treating it as no work")
            self._bd_down = True
            return did
        except TrackerError as exc:
            self.say_once("bd-error", f"bd error: {exc}")
            return did
        self._bd_down = False
        self._tokens = self._current_tokens()
        self._next_wake = None
        try:
            moved = self.housekeeping(beads, ready)
        except (TrackerError, gitops.GitError) as exc:
            self.say_once(f"housekeeping:{exc}", f"error in a code step: {exc}")
            moved = 0
        if moved:
            return did + moved
        if not self.stop.is_set():
            did += self.start_checks(beads) or self.start_merge(beads)
        held = self.held_back()
        if not self.stop.is_set():
            self.pass_on(beads)
        if allow_start and not self.stop.is_set() and not held:
            did += self.schedule(beads, ready)
        self.write_run_state()
        if allow_start and not held and not self.stop.is_set():
            self.note_idle(beads, did)
        return did

    def note_idle(self, beads: list[Bead], did: int) -> None:
        """Tell the human, once, when the run has nothing left that it can do:
        everything is merged, or everything open waits for them. On the first
        real project the run stood finished for forty minutes before anybody
        looked."""
        if did or self.running or not self.done.empty():
            self._worked = self._worked or bool(did) or bool(self.running)
            self._idle_seen = False
            return
        if not self._worked or self._next_wake is not None:
            return  # nothing was done yet, or forge is waiting on a limit or a hold
        if not self._idle_seen:
            # Believe it only when it still holds a moment later.
            self._idle_seen = True
            self._next_wake = self.clock() + IDLE_CONFIRM
            return
        from forge import inbox

        name = self.cfg.project.name
        # If bd is busy just now this raises, and the next pass tries again:
        # the notice is only counted as given once it was.
        waiting = inbox.collect(self.project)
        needs = [i for i in waiting if i.kind != "merged"]
        if not needs:
            rest = [b for b in beads if not b.is_epic]
            text = (
                f"forge has finished in {name}: everything that was assigned is merged."
                if not rest
                else f"forge has nothing more to start in {name}: {len(rest)} bead(s) are open "
                "but not assigned or not ready (`forge status`)."
            )
            text += self._to_look_at(waiting)
        else:
            ids = ", ".join(dict.fromkeys(i.bead for i in needs[:6]))
            more = f" and {len(needs) - 6} more" if len(needs) > 6 else ""
            text = (
                f"forge has stopped in {name}: {len(needs)} thing(s) wait for you ({ids}{more}). "
                "Nothing else can go on until then. See them with: forge inbox"
            )
        self._worked = self._idle_seen = False
        self.log(f"idle     {text}")
        self.notify(text, sound=True)

    def _to_look_at(self, waiting: list[Any]) -> str:
        """What no test checked in this run, for the closing notice: merged
        work with a criterion marked for the person, and decisions the lead
        marked. Empty when there is neither."""
        from forge import lead
        from forge.watch import parse_ts

        parts = []
        merged = sum(1 for i in waiting if i.kind == "merged" and i.extra.get("look"))
        if merged:
            parts.append(f"{merged} merged task(s) with something only you can check (forge inbox)")
        marked = sum(
            1
            for row in lead.decisions(self.project)
            if row.get("look")
            and row.get("decision") != "escalate"
            and (parse_ts(row.get("ts")) or 0.0) >= self.started_at
        )
        if marked:
            parts.append(f"{marked} decision(s) of the lead (forge decisions)")
        return f" To look at: {', '.join(parts)}." if parts else ""

    def held_back(self) -> bool:
        """True when no new session may start now: `forge pause`, `forge drain`,
        or quiet hours with ``pause_sessions``. Running sessions and merges
        carry on."""
        from forge import control

        state = control.read(self.store)
        self.draining = state.drain
        if state.stops_new_sessions:
            what = "draining" if state.drain else "paused"
            why = f": {state.reason}" if state.reason else ""
            self.say_once(
                f"held:{what}:{state.since}", f"{what}{why}; no new sessions start", every=3600
            )
            return True
        quiet = self.cfg.quiet
        if quiet.pause_sessions and control.in_quiet_hours(quiet.hours, self.clock()):
            self.say_once(
                "held:quiet", f"quiet hours ({quiet.hours}); no new sessions start", every=3600
            )
            return True
        return False

    # ---- code-only steps -----------------------------------------------------------
    def housekeeping(self, beads: list[Bead], ready: set[str]) -> int:
        """Transitions that need no session. Later milestones add the merge
        queue and the rebase check here."""
        moved = 0
        busy = {job.bead.id for job in self.running.values()}
        for bead in beads:
            if bead.id in busy:
                continue
            state = state_of(bead)
            role = self.cfg.role_of(bead.assignee)
            try:
                if state in ("parked", "escalated") and role == "coder":
                    # The human answered in a note and reassigned with bd, the
                    # way loop-engineering worked.
                    actions.transition(
                        self.project, bead, "resume", "forge", reason="reassigned by the human"
                    )
                    self.store.set_bead_state(
                        bead.id, rounds_base=bead.round, crashes=0, no_progress=0, gate_failures=0
                    )
                    moved += 1
                elif state in ("parked", "escalated") and role == "reviewer":
                    actions.transition(
                        self.project, bead, "rereview", "forge", reason="reassigned by the human"
                    )
                    findings.supersede(self.store.bead_dir(bead.id), review.current_round(bead))
                    self.store.set_bead_state(bead.id, review_misses=0, crashes=0)
                    moved += 1
                else:
                    moved += self.code_step(bead, state)
            except (InvalidTransition, StaleGuard) as exc:
                self.say_once(f"move:{bead.id}", f"{bead.id}: {exc}")
        if self.remote is not None:
            for bead in beads:
                if bead.id not in busy:
                    try:
                        moved += self.pr_step(self.remote, bead)
                    except Exception as exc:  # noqa: BLE001 - gh or the network misbehaving
                        # must not hold up merges and sessions for other beads
                        self.say_once(f"remote:{bead.id}:{exc}", f"remote   {bead.id}: {exc}")
        return moved

    def pr_step(self, remote: remote_mod.Remote, bead: Bead) -> int:
        """pr mode: keep the bead's pull request in step with its state, and
        notice when the human has merged it."""
        cfg, store = self.cfg, self.store
        state = state_of(bead)
        if actions.base_of(self.project, bead) != cfg.project.base:
            return 0  # a planned child merges into its epic branch locally
        if state not in ("review", "judge", "returned", "escalated", "merge"):
            return 0
        saved = store.bead_state(bead.id)
        if not saved.get("head"):
            return 0
        hits = actions.scan_for_secrets(
            self.project, cfg.primary, cfg.project.base, str(saved["head"])
        )
        if hits:
            from forge import secretscan

            # Nothing is pushed. The message names the place, never the value.
            self.park(
                bead,
                "a possible secret is in the change; nothing was pushed. "
                + secretscan.describe(hits),
            )
            self.notify(
                f"{bead.id} parked: a possible secret is in its diff; nothing was pushed",
                sound=self.rings(),
                bead=bead.id,
            )
            return 1
        done = remote_mod.publish(remote, self.project, bead)
        if done:
            self.log(f"remote   {bead.id}: {done}")
        verdict = {"merge": "pass", "returned": "returned", "escalated": "escalated"}.get(state)
        if verdict and remote_mod.post_review(remote, self.project, bead, verdict):
            self.log(f"remote   {bead.id}: review comment posted ({verdict})")
        if state != "merge":
            return 0
        now = self.clock()
        if now - float(saved.get("pr_checked") or 0) < 60:
            return 0
        store.set_bead_state(bead.id, pr_checked=now)
        saved = store.bead_state(bead.id)
        pr = remote.view(int(saved.get("pr") or 0))
        if pr is None:
            return 0
        if pr.state == "MERGED":
            actions.transition(self.project, bead, "pr-merged", "forge", reason=pr.url)
            store.event("merge", bead=bead.id, base=cfg.project.base, pr=pr.number, url=pr.url)
            self.sync_primary()
            sha = pr.merged_sha
            if not sha:
                head = str(saved.get("reviewed_head") or saved.get("head") or "")
                if head and gitops.is_ancestor(cfg.primary, head, cfg.project.base):
                    sha = head
            store.set_bead_state(bead.id, merged_sha=sha)
            self.log(f"merged   {bead.id}: {pr.url}")
            return 1
        if pr.state == "CLOSED":
            # Forget it: if the bead is resumed, a new pull request is opened.
            store.set_bead_state(bead.id, pr=None, pr_url=None)
            self.park(bead, f"its pull request was closed without merging: {pr.url}")
            self.notify(f"{bead.id}: pull request closed without merging", bead=bead.id)
            return 1
        if pr.mergeable == "CONFLICTING":
            actions.transition(
                self.project,
                bead,
                "need-rebase",
                "forge",
                reason=f"the pull request conflicts with {cfg.project.base}",
            )
            return 1
        return 0

    def sync_primary(self) -> None:
        """After a pull request was merged: bring the primary checkout's base
        branch up to date, if that can be done without touching anyone's work."""
        assert self.remote is not None
        cfg = self.cfg
        base = cfg.project.base
        try:
            self.remote.fetch(base)
            if mergequeue.primary_busy_reason(self.project, base):
                self.say_once(
                    "sync", f"{base} is merged on GitHub; pull it when the primary checkout is free"
                )
                return
            gitops.git(cfg.primary, "merge", "--quiet", "--ff-only", f"origin/{base}")
        except (remote_mod.RemoteError, gitops.GitError) as exc:
            self.say_once(f"sync:{exc}", f"could not fast-forward {base}: {exc}")

    def code_step(self, bead: Bead, state: str) -> int:
        """States handled entirely in code."""
        if state == "planned":
            if planner.children_left(self.project, bead):
                return 0
            missing = planner.unmerged(self.project, bead)
            if missing:
                self.park(bead, "a piece of the plan is missing: " + "; ".join(missing))
                self.notify(
                    f"{bead.id} parked: a piece of its plan is missing",
                    sound=self.rings(),
                    bead=bead.id,
                )
                return 1
            if planner.ready_to_integrate(self.project, bead):
                planner.integrate(self.project, bead)
                self.log(f"epic     {bead.id}: all pieces merged; integration review")
                return 1
            return 0
        if state == "rebased":
            verdict = mergequeue.check_rebased(self.project, bead)
            self.log(f"rebased  {bead.id}: {verdict}")
            return 1
        if state in ("review", "judge"):
            # Findings or rulings that are already stored for this commit (a
            # session submitted them and something failed afterwards, or the
            # human submitted a file) are acted on without another session.
            stored = findings.load(self.store.bead_dir(bead.id), review.current_round(bead))
            head = str(self.store.bead_state(bead.id).get("head") or "")
            if stored is None or not head or stored.head != head:
                return 0
            if state == "review":
                verdict = review.conclude_review(self.project, bead)
            elif stored.judged:
                verdict = review.conclude_judge(self.project, bead)
            else:
                return 0
            self.log(f"{state:<8} {bead.id}: {verdict} (from stored findings)")
            return 0 if verdict == "missing" else 1
        return 0

    # ---- background checks that share the merge worktree -----------------------------
    def _background(self, kind: str, bead: Bead, work: Callable[[], Any], line: str) -> int:
        """Run ``work`` in a thread in the merge slot (one at a time: these all
        use the merge worktree)."""
        job = Job(kind, "forge", bead, actions.tier_of(bead), slot="merge")
        job.started = self.clock()
        self.running["merge"] = job
        self.log(line)

        def target() -> None:
            try:
                outcome: Any = work()
            except BaseException as exc:  # noqa: BLE001 - reported by the main loop
                outcome = exc
            self.done.put((job, outcome))

        threading.Thread(target=target, name=f"{kind}-{bead.id}", daemon=True).start()
        return 1

    def start_checks(self, beads: list[Bead]) -> int:
        """Start a check that must run before the next merge, if one is due:
        the gate on a base branch that moved, or mutation testing."""
        if "merge" in self.running or self.hold_merges:
            return 0
        cfg = self.cfg
        if cfg.project.gate_main:
            started = self.check_main()
            if started:
                return started
        if cfg.mutation.enabled:
            from forge import mutation

            busy = {job.bead.id for job in self.running.values()}
            for bead in beads:
                if bead.id in busy or state_of(bead) not in ("merge-wait", "merge"):
                    continue
                if not mutation.applies(cfg, actions.tier_of(bead)):
                    continue
                saved = self.store.bead_state(bead.id)
                head = str(saved.get("reviewed_head") or saved.get("head") or "")
                if not head or saved.get("mutation_head") == head:
                    continue
                return self._background(
                    "mutation",
                    bead,
                    functools.partial(self.run_mutation, bead, head),
                    f"mutation {bead.id}: testing the tests of a tier-{actions.tier_of(bead)} bead",
                )
        return 0

    def run_mutation(self, bead: Bead, head: str) -> str:
        """Mutation testing of a reviewed bead; survivors become findings that
        do not block. Runs in the merge worktree, in its own thread."""

        try:
            return self._run_mutation(bead, head)
        except Exception as exc:  # noqa: BLE001 - a broken check must not hold the merges
            # Recorded for this commit, so that it is not tried again on every
            # pass with every merge waiting behind it.
            self.store.set_bead_state(
                bead.id,
                mutation_head=head,
                mutation={"status": "error", "survivors": 0, "detail": repr(exc)[:500]},
            )
            self.store.event(
                "check", bead=bead.id, what="mutation", status="error", passed=False, survivors=0
            )
            with contextlib.suppress(TrackerError):
                self.tracker.update(
                    bead.id,
                    Update(note=f"Mutation testing could not run ({exc!r}); the merge goes on."),
                )
            return f"error: {exc!r}"

    def _run_mutation(self, bead: Bead, head: str) -> str:
        from forge import mutation

        cfg, store = self.cfg, self.store
        worktree = cfg.merge_worktree()
        base = actions.base_of(self.project, bead)
        gitops.ensure_worktree(cfg.primary, worktree, head)
        gitops.git(worktree, "merge", "--abort", check=False)
        gitops.git(worktree, "reset", "--quiet", "--hard")
        gitops.git(worktree, "clean", "-fdq")
        gitops.checkout_detached(worktree, head)
        result = mutation.run(
            worktree,
            base,
            command=cfg.mutation.command,
            results=cfg.mutation.results,
            timeout=parse_duration(cfg.mutation.timeout),
            test_patterns=cfg.tests.patterns,
        )
        bead_dir = store.bead_dir(bead.id)
        round_no = review.current_round(bead)
        added = 0
        if result.status == "ok" and result.survivors:
            current = findings.load(bead_dir, round_no) or findings.Review(
                bead=bead.id, round=round_no, head=head, base=base, reviewer="mutation testing"
            )
            new = mutation.as_findings(
                result.survivors,
                round_no=round_no,
                start=len(current.findings) + 1,
                max_findings=cfg.mutation.max_findings,
            )
            current.findings.extend(new)
            findings.save(bead_dir, current)
            added = len(new)
            for f in new:
                store.event(
                    "finding",
                    bead=bead.id,
                    round=round_no,
                    id=f.id,
                    severity=f.severity,
                    reported=f.reported_severity,
                    proposed=False,
                    where=f.where(),
                    title=f.title,
                    source="mutation",
                )
        store.set_bead_state(
            bead.id,
            mutation_head=head,
            mutation={
                "status": result.status,
                "survivors": len(result.survivors),
                "detail": result.detail[:500],
            },
        )
        if result.status == "ok":
            note = (
                f"Mutation testing: {len(result.survivors)} mutant(s) survive; {added} "
                f"non-blocking finding(s) added (forge findings list {bead.id})."
                if result.survivors
                else "Mutation testing: no mutant survives."
            )
            with contextlib.suppress(TrackerError):
                self.tracker.update(bead.id, Update(note=note))
        store.event(
            "check",
            bead=bead.id,
            what="mutation",
            status=result.status,
            passed=result.status == "ok" and not result.survivors,
            survivors=len(result.survivors),
        )
        return f"{result.status}, {len(result.survivors)} survivors"

    def check_main(self) -> int:
        """The base branch moved by something other than forge's own tested
        merge (a commit by hand, a pull request merged on GitHub): run the gate
        on it, and file the broken-main bug at once if it fails."""
        cfg = self.cfg
        base = cfg.project.base
        try:
            sha = gitops.head(cfg.primary, base)
        except gitops.GitError:
            return 0
        path = cfg.state_dir / "main.json"
        seen = read_json(path, {}) or {}
        if seen.get("sha") == sha:
            return 0
        if sha == self._tested_main:
            # forge's own merge: the gate ran on exactly this commit.
            write_json_atomic(path, {"sha": sha, "passed": True, "by": "merge"})
            return 0
        marker = Bead(id=f"({base})", title=f"gate on {base}")

        def unchecked(why: str) -> str:
            # Recorded for this commit so that it is not tried on every pass,
            # and said out loud: nobody should think this commit was gated.
            write_json_atomic(path, {"sha": sha, "passed": None, "by": "gate", "error": why})
            self.store.event("gate", where="main", passed=False, sha=sha, error=why[:300])
            self.notify(
                f"{base} moved to {sha[:9]} and forge could not gate it ({why[:200]}). "
                "It is not checked again until it moves; run the gate yourself."
            )
            return f"not checked: {why}"

        def work() -> str:
            try:
                result = actions.verify_base(self.project, base, cfg.project.gate)
            except Exception as exc:  # noqa: BLE001 - see unchecked()
                return unchecked(repr(exc))
            if result.timed_out:
                return unchecked(f"the gate timed out after {result.seconds:.0f}s")
            write_json_atomic(path, {"sha": sha, "passed": result.passed, "by": "gate"})
            self.store.event(
                "gate",
                where="main",
                passed=result.passed,
                sha=sha,
                seconds=round(result.seconds, 1),
            )
            if result.passed:
                return "passed"
            bug = actions.file_broken_main(
                self.project,
                base,
                result,
                f"Found by forge's gate on {base} after it moved to {sha[:9]}.",
            )
            self.notify(
                f"{base} fails the gate at {sha[:9]}. {bug.id} is filed for it "
                f"(assigned to {cfg.agents.coder}).",
                sound=True,
                bead=bug.id,
            )
            self.store.wake()
            return f"FAILED; {bug.id}"

        return self._background("maingate", marker, work, f"gate     {base} moved to {sha[:9]}")

    def start_merge(self, beads: list[Bead]) -> int:
        """Start the next merge, if none is running. Merges run one at a time
        in their own thread, because the gate on the merged tree takes a while."""
        if "merge" in self.running or self.hold_merges:
            return 0
        busy = {job.bead.id for job in self.running.values()}
        now = self.clock()
        for bead in mergequeue.queue_order(self.project, beads):
            hold = self._merge_hold.get(bead.id, 0.0)
            if hold > now:
                self._next_wake = hold if self._next_wake is None else min(self._next_wake, hold)
                continue
            if bead.id in busy:
                continue
            base = actions.base_of(self.project, bead)
            if base == self.cfg.project.base:
                reason = mergequeue.primary_busy_reason(self.project, base)
                if reason:
                    self.say_once(f"primary:{reason}", f"merge    waiting: {reason}", every=600)
                    continue
            job = Job("merge", "forge", bead, actions.tier_of(bead), slot="merge")
            job.started = self.clock()
            self.running["merge"] = job
            self.log(f"merge    {bead.id}: trial merge into {base} and gate")

            def target(job: Job = job) -> None:
                try:
                    outcome: Any = mergequeue.merge_one(self.project, job.bead)
                except BaseException as exc:  # noqa: BLE001 - reported by the main loop
                    outcome = exc
                self.done.put((job, outcome))

            threading.Thread(target=target, name=f"merge-{bead.id}", daemon=True).start()
            return 1
        return 0

    def finish_merge(self, job: Job, outcome: Any) -> None:
        bead = job.bead
        if isinstance(outcome, BaseException):
            self.log(f"merge    {bead.id}: error: {outcome!r}")
            failures = int(self.store.bead_state(bead.id).get("merge_errors", 0)) + 1
            self.store.set_bead_state(bead.id, merge_errors=failures)
            if failures >= self.cfg.session.max_failures:
                self.store.set_bead_state(bead.id, merge_errors=0)
                self.park(
                    self.tracker.show(bead.id), f"the merge failed {failures} times: {outcome}"
                )
                self.notify(
                    f"{bead.id} parked: the merge keeps failing ({outcome})",
                    sound=self.rings(),
                    bead=bead.id,
                )
            return
        self.log(f"merge    {bead.id}: {outcome.status}: {outcome.detail}")
        if outcome.status == "merged":
            self.store.set_bead_state(bead.id, merge_errors=0)
            if actions.base_of(self.project, bead) == self.cfg.project.base:
                self._tested_main = outcome.sha  # gated as part of the merge
        elif outcome.status == "parked":
            self.notify(
                f"{bead.id} parked: cannot merge ({outcome.detail})",
                sound=self.rings(),
                bead=bead.id,
            )
        elif outcome.status in ("busy", "retry"):
            # Try again in a while, not on the very next pass: the thing in the
            # way (a checkout in use, a base that just moved) needs time.
            wait = 60.0 if outcome.status == "busy" else 5.0
            self._merge_hold[bead.id] = self.clock() + wait
        if outcome.status == "busy":
            self.say_once(
                f"primary:{outcome.detail}", f"merge    waiting: {outcome.detail}", every=600
            )

    # ---- choosing jobs ---------------------------------------------------------------
    def job_for(self, bead: Bead, ready: set[str]) -> Job | None:
        state = state_of(bead)
        role = self.cfg.role_of(bead.assignee)
        tier = actions.tier_of(bead)
        if (state in ("parked", "escalated") or not bead.assignee) and (
            lead.wanted(self.project, bead) is not None
        ):
            # What would wait for the human goes to the lead first (when it is on).
            return Job("lead", "lead", bead, tier)
        if bead.is_epic:
            # An epic is planned first. Once it is a single bead (no split) or
            # its children are merged, it moves through the same states as any
            # bead, on the hard tier and with the integration reviewer.
            if state == "planning":
                return Job("plan", "planner", bead, "hard")
            if state in (NEW, "blocked", "plan-review", "planned"):
                return None
            tier = "hard"
            if state == "review" and role == "reviewer":
                return Job("review", "reviewer", bead, tier, route_role="integration")
        if LABEL_PLANNED in bead.labels and bead.parent and state in (NEW, "blocked"):
            # A planned piece starts only once its plan is approved (an approve
            # that was interrupted may have created it early).
            parent = self._open.get(bead.parent)
            if parent is None or state_of(parent) != "planned":
                return None
        if state in (NEW, "blocked"):
            if role == "coder" and bead.status == "open" and bead.id in ready:
                if bead.tier is None and not self.store.bead_state(bead.id).get("classified"):
                    # No tier yet: a cheap session suggests one before any coding.
                    return Job("classify", "classifier", bead, tier)
                return self.first_job(bead, tier)
            return None
        if state == "coding" and role == "coder":
            return self.first_job(bead, tier)
        if state in ("returned", "rebase") and role == "coder":
            return Job("code", "coder", bead, tier)
        if state == "review" and role == "reviewer":
            if self.cfg.slots.dynamic and self.store.bead_state(bead.id).get("integration_inputs"):
                return Job("review", "reviewer", bead, tier, route_role="integration")
            return Job("review", "reviewer", bead, tier)
        if state == "judge":
            return Job("judge", "judge", bead, tier)
        return None

    def first_job(self, bead: Bead, tier: str) -> Job:
        """A bead that is about to be coded: on the tiers that ask for it, a
        tester writes its tests first, once, before any coder session."""
        saved = self.store.bead_state(bead.id)
        wanted = (
            tier in self.cfg.tests.tester
            and not saved.get("tests_by")
            and not saved.get("coder_provider")  # work that was under way stays as it is
            and not bead.is_epic
            and LABEL_PLANNED not in bead.labels  # a planned piece has contract tests
        )
        if wanted:
            return Job("test", "tester", bead, tier)
        return Job("code", "coder", bead, tier)

    def pair_fields(self, job: Job) -> dict[str, str]:
        if not self.cfg.slots.dynamic or job.kind not in ("test", "code", "review", "judge"):
            return {}
        return {"pair": job.bead.id, "review_type": job.route_role or "standard"}

    def slots_for(self, job: Job) -> list[str]:
        if job.kind in ("code", "plan", "test"):
            return [f"coder-{i}" for i in range(1, self.cfg.slots.coder_limit + 1)]
        if job.kind in ("review", "judge"):
            return self.cfg.reviewer_slots(expanded=True)
        return ["aux"]

    def free_slot(self, job: Job, taken: set[str] | None = None) -> str | None:
        occupied = self.running.keys() if taken is None else taken
        free = [name for name in self.slots_for(job) if name not in occupied]
        if not free:
            return None
        if job.kind in ("code", "plan", "test", "review"):
            key = "review_slot" if job.kind == "review" else "slot"
            previous = self.store.bead_state(job.bead.id).get(key)
            if previous in free:
                free.remove(previous)
                free.insert(0, previous)
        return next((slot for slot in free if self.slot_available(slot)), None)

    def slot_available(self, slot: str) -> bool:
        if slot == "aux":
            return True
        path = self.slot_path(slot)
        if not self.needs_marker(path):
            return True
        if path.is_symlink():
            return False
        if not path.exists():
            return True
        if not gitops.owns_worker(self.cfg.primary, path):
            return False
        return not slot.startswith("review") or gitops.current_branch(path) == "HEAD"

    def needs_marker(self, path: Path) -> bool:
        return path in self.cfg.reviewer_worktrees(expanded=True)[1:] or (
            self.cfg.slots.dynamic and path not in self.cfg.all_worktrees()
        )

    def slot_path(self, slot: str) -> Path:
        if slot.startswith("coder-"):
            return self.cfg.coder_worktrees(expanded=True)[int(slot.split("-")[1]) - 1]
        if slot.startswith("review-"):
            return self.cfg.reviewer_worktrees(expanded=True)[int(slot.split("-")[1]) - 1]
        return self.cfg.reviewer_worktree()

    def write_owner(self, job: Job, reserved: list[Job]) -> str:
        """Protect declared writes even across separately submitted plans."""
        if not self.cfg.slots.dynamic or job.kind not in ("test", "code", "plan"):
            return ""
        wanted = work.declared_paths(job.bead)
        branch = job.bead.metadata.get("forge.branch")
        if not wanted and not branch:
            return ""

        def conflicts(other: Bead) -> bool:
            return bool(branch and branch == other.metadata.get("forge.branch")) or (
                bool(wanted) and work.overlaps(wanted, other)
            )

        # A task still owns its files between test/code/review and merge.
        # Already-claimed tasks must be allowed to finish if dynamic mode was
        # enabled with several overlapping branches in flight.
        if state_of(job.bead) in (NEW, "blocked"):
            for b in self._open.values():
                if b.id == job.bead.id or state_of(b) not in (
                    "coding",
                    "planning",
                    "returned",
                    "review",
                    "judge",
                    "merge-wait",
                    "merge",
                    "rebased",
                    "rebase",
                ):
                    continue
                if conflicts(b):
                    return b.id
        for other in reserved:
            if other.bead.id == job.bead.id or other.kind not in (
                "test",
                "code",
                "plan",
                "merge",
                "review",
                "judge",
            ):
                continue
            if conflicts(other.bead):
                return other.bead.id
        return ""

    def integration_wait(self, job: Job) -> str:
        """A remotely merged prerequisite may not have reached this checkout yet."""
        bead = job.bead
        # An external tracker close (or drop) is not a successful observation.
        for source in bead.metadata.get(work.INPUTS, "").split():
            try:
                upstream = self.tracker.show(source)
            except TrackerError as exc:
                return f"cannot read checkpoint {source}: {exc}"
            if upstream.status != "closed" or upstream.metadata.get(work.OUTCOME) != "pass":
                return f"waiting for a verified result from {source}"
        if (
            not self.cfg.slots.dynamic
            or job.kind not in ("code", "test")
            or bead.is_epic
            or bead.parent
        ):
            return ""
        try:
            # List output can omit the dependency details.
            deps = self.tracker.show(bead.id).dependencies
            inputs = {}
            for dep in deps:
                if dep.dep_type != "blocks" or dep.status != "closed":
                    continue
                sha = self.store.bead_state(dep.id).get("merged_sha")
                if sha:
                    base = actions.base_of(self.project, bead)
                    if not gitops.is_ancestor(self.cfg.primary, str(sha), base):
                        return f"waiting for {dep.id} ({str(sha)[:12]}) to reach {base}"
                    inputs[dep.id] = str(sha)
            job.integration_inputs = inputs
        except (TrackerError, gitops.GitError) as exc:
            return f"cannot check dependencies: {exc}"
        return ""

    def schedule(self, beads: list[Bead], ready: set[str]) -> int:
        self._open = {b.id: b for b in beads}
        busy = {job.bead.id for job in self.running.values()}
        jobs = [j for b in beads if b.id not in busy and (j := self.job_for(b, ready))]
        jobs.sort(key=lambda j: (job_rank(j), sort_key(j.bead)))
        started = 0
        for job in jobs:
            if self.session_cap and self.sessions_started >= self.session_cap:
                break
            slot = self.free_slot(job)
            if slot is None or self.write_owner(job, list(self.running.values())):
                continue
            if wait := self.integration_wait(job):
                self.say_once(f"inputs:{job.bead.id}", f"wait     {job.bead.id}: {wait}")
                continue
            if self.spec_blocked(job):
                continue
            choice = self.route_for(job)
            if choice.route is None:
                self._waiting(job, choice)
                if job.kind == "lead":
                    self.lead_delayed(job, choice.note or "no model is free for it")
                continue
            problem = self.preflight(choice.route)
            if choice.route.engine == "freehand":
                from forge.engines.freehand import UNAVAILABLE

                if not problem and state_of(job.bead) == "rebase":
                    problem = f"{UNAVAILABLE}: a rebase requires Git"
                if problem.startswith(UNAVAILABLE):
                    replacement = self.router.freehand_fallback(choice.route, problem)
                    if replacement and replacement.route:
                        choice = replacement
                        problem = self.preflight(replacement.route)
            assert choice.route is not None
            if problem:
                if self.say_once(
                    f"preflight:{problem}", f"cannot use {choice.route.label()}: {problem}"
                ):
                    self.notify(f"forge cannot use {choice.route.label()}: {problem}")
                if job.kind == "lead":
                    self.lead_delayed(job, problem)
                continue
            said = choice.note and self.say_once(
                f"route:{job.role}:{choice.note}", choice.note, every=6 * 3600
            )
            if said and choice.source not in (
                "balance",
                "adaptive",
            ):  # balancing is routine: logged only
                self.notify(choice.note)
            if self.over_budget(job, choice):
                if job.kind == "lead":
                    self.lead_delayed(job, "the budget is used up")
                continue
            job.slot, job.choice = slot, choice
            if self.start(job):
                started += 1
        return started

    def route_for(self, job: Job, *, preview: bool = False) -> Choice:
        """Use the same routing policy for a queued job and a real start."""
        avoid = self.coded_on(job)
        choice = self.router.standard(job.route_role or job.role, job.tier, avoid=avoid)
        if job.kind != "code":
            return choice
        choice = self.cheap_first(job, choice, preview=preview)
        if state_of(job.bead) == "rebase" or (
            self.cfg.routing.ladder.strip()
            and self.store.bead_state(job.bead.id).get("rung") == actions.RUNG_UP
        ):
            return choice
        return self.router.consider(
            choice,
            job.tier,
            avoid=avoid,
            work_type=work.classify(job.bead),
            preflight=self.preflight,
        )

    def cheap_first(self, job: Job, choice: Choice, *, preview: bool = False) -> Choice:
        """``[routing] ladder``: a standard bead whose tests were written first
        gets its first try from a cheaper model. The tests say when it is done,
        so a failed try is found by running them, and the bead then moves to
        the tier's own coder (``actions.promote``)."""
        spec = self.cfg.routing.ladder.strip()
        if not spec or job.kind != "code" or job.tier != "standard":
            return choice
        if choice.route is None or choice.source == "override":  # waiting, or set by hand
            return choice
        saved = self.store.bead_state(job.bead.id)
        if saved.get("tests_by") in (None, "", "none") or saved.get("rung") == actions.RUNG_UP:
            return choice
        from forge import routes

        try:
            cheap = routes.parse_spec(spec, "coder")
        except routes.RouteError as exc:
            if not preview:
                self.say_once("ladder:bad", f"[routing] ladder is ignored: {exc}")
            return choice
        if self.router._blocked(cheap)[0]:  # at its limit: the usual coder goes first
            return choice
        if provider_of(cheap.engine) != provider_of(choice.route.engine):
            # The scheduler sent this job to another subscription to spread the
            # load. The cheap try replaces a dearer model of its own provider;
            # it does not pull work back.
            return choice
        if not preview and saved.get("rung") != actions.RUNG_CHEAP:
            self.store.set_bead_state(job.bead.id, rung=actions.RUNG_CHEAP)
            self.log(f"ladder   {job.bead.id}: first try on {cheap.label()}")
        return Choice(cheap, "ladder", provider=provider_of(cheap.engine), wanted=choice.route)

    def coded_on(self, job: Job) -> str:
        """The provider a job should stay off: for a review or a ruling, the
        one that wrote the code; for the coder, the one that wrote the tests."""
        saved = self.store.bead_state(job.bead.id)
        if job.kind in ("review", "judge"):
            return str(saved.get("coder_provider") or "")
        if job.kind == "code":
            by = str(saved.get("tests_by") or "")
            return "" if by == "none" else by
        return ""

    def over_budget(self, job: Job, choice: Choice) -> bool:
        """The spend caps (per bead, per day, per account; shared by every
        project on this machine), and the rule that a heavy bead does not start
        on a usage window that is nearly full."""
        from forge import spend

        cfg = self.cfg
        assert choice.route is not None
        provider = provider_of(choice.route.engine)
        now = self.clock()
        allowed = self.store.bead_state(job.bead.id).get("budget_extra")
        verdict = spend.check(
            cfg,
            self.ledger,
            bead=job.bead.id,
            provider=provider,
            now=now,
            # The lead decides about a bead that is over its budget; its own
            # short session is not held to that bead's cap (the day's cap holds).
            extra=float("inf")
            if job.kind == "lead"
            else float(allowed)
            if isinstance(allowed, (int, float))
            else 0.0,
        )
        job.remaining_usd = verdict.remaining_usd
        # A FreeHand session or its substitute needs exclusive use of the
        # allowance until its actual cost is recorded in this dispatcher.
        for other in self.running.values():
            if not other.choice or not (choice.uses_freehand or other.choice.uses_freehand):
                continue
            if cfg.spend.per_day_usd or (
                spend._cap(cfg, provider) and provider_of(other.route.engine) == provider
            ):
                return True
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        for warning in verdict.warnings:
            if self.say_once(
                f"budget-warn:{day}:{warning.split(':')[0]}", f"budget   {warning}", every=86400
            ):
                self.notify(f"Budget warning: {warning}", sound=True)
        if not verdict.allowed:
            if verdict.needs_human:
                parked = self.park(
                    job.bead,
                    f"budget: {verdict.reason}. Raise [spend] per_bead_usd, or "
                    "decide what to do with the bead",
                )
                if parked:
                    self.notify(
                        f"{job.bead.id} parked: {verdict.reason}",
                        sound=self.rings(),
                        bead=job.bead.id,
                    )
                elif self.say_once(
                    f"budget-held:{job.bead.id}",
                    f"budget   {job.bead.id} ({state_of(job.bead)}): {verdict.reason}; "
                    "no session for it",
                    every=86400,
                ):
                    self.notify(
                        f"{job.bead.id} gets no session: {verdict.reason}. Raise "
                        "[spend] per_bead_usd to let it go on.",
                        bead=job.bead.id,
                    )
                return True
            until = verdict.wait_until
            if until is not None:
                self._next_wake = until if self._next_wake is None else min(self._next_wake, until)
            if self.say_once(
                f"budget:{day}:{verdict.reason}",
                f"budget   {verdict.reason}; no session on that account until tomorrow",
                every=86400,
            ):
                self.notify(
                    f"Budget reached: {verdict.reason}. forge waits until tomorrow.", sound=True
                )
            return True
        if job.kind == "code" and job.tier == "hard" and cfg.spend.heavy_waits_when_nearly_full:
            hot = self.usage.hot(provider) if choice.route.engine != "claude-local" else ""
            if hot:
                quota = self.usage.quota(provider)
                reset = quota.weekly_resets_at if hot.startswith("weekly") else None
                until = reset or quota.five_hour_resets_at or now + 900
                if hot.startswith("weekly") and not reset:
                    until = now + 3600  # the weekly reset is unknown: look again in an hour
                if until > now:
                    self._next_wake = (
                        until if self._next_wake is None else min(self._next_wake, until)
                    )
                known = bool(reset or (not hot.startswith("weekly") and quota.five_hour_resets_at))
                clock = time.strftime("%a %H:%M", time.localtime(until))
                when = (
                    f"it starts after the reset (about {clock})"
                    if known
                    else (
                        "the reset time is not known, so forge looks again later; set "
                        "[spend] heavy_waits_when_nearly_full = false to start it anyway"
                    )
                )
                if self.say_once(
                    f"heavy:{provider}:{job.bead.id}:{hot.split(' at ')[0]}",
                    f"waiting  {job.bead.id}: a hard bead does not start while {provider}'s "
                    f"{hot}; {when}",
                    every=6 * 3600,
                ) and hot.startswith("weekly"):
                    self.notify(
                        f"{job.bead.id} (hard) waits: {provider}'s {hot}; {when}.",
                        bead=job.bead.id,
                    )
                return True
        return False

    def preview(self) -> list[dict[str, Any]]:
        """What the next pass would start, without starting or changing
        anything: the jobs in order, their routes, and what they wait for."""
        beads = self.tracker.list()
        ready = self.tracker.ready_ids()
        self._open = {b.id: b for b in beads}
        reserved = list(self.running.values())
        busy = {j.bead.id for j in reserved}
        jobs = [j for b in beads if b.id not in busy and (j := self.job_for(b, ready))]
        jobs.sort(key=lambda j: (job_rank(j), sort_key(j.bead)))
        taken = set(self.running)
        rows: list[dict[str, Any]] = []
        for job in jobs:
            choice = self.route_for(job, preview=True)
            slot = self.free_slot(job, taken)
            wait = ""
            if choice.route is None:
                wait = choice.note
            elif owner := self.write_owner(job, reserved):
                wait = f"shares files or a branch with {owner}"
            elif not slot:
                wait = "waits for a free slot"
            elif not (wait := self.integration_wait(job)):
                taken.add(slot)
                reserved.append(job)
            rows.append(
                {
                    "bead": job.bead.id,
                    "title": job.bead.title,
                    "kind": job.kind,
                    "role": job.role,
                    "tier": job.tier,
                    "state": state_of(job.bead),
                    "label": choice.route.label() if choice.route else "",
                    "effort": choice.route.effort if choice.route else "",
                    "source": choice.source,
                    **({"work_type": work.classify(job.bead)} if job.kind == "code" else {}),
                    **({"adaptive": choice.advice} if choice.advice else {}),
                    "slot": slot if slot and not wait else "",
                    "wait": wait or None,
                    "note": choice.note or None,
                }
            )
        return rows

    def spec_blocked(self, job: Job) -> bool:
        """The spec check before a bead is started for the first time: numbered
        acceptance criteria and the supported ranges. A bead that fails goes
        back to the human with what is missing, before any session is paid for."""
        cfg, bead = self.cfg, job.bead
        if cfg.spec.check == "off" or job.kind not in ("code", "classify"):
            return False
        if state_of(bead) != NEW or bead.is_epic:
            return False
        if LABEL_PLANNED in bead.labels or LABEL_BROKEN_MAIN in bead.labels:
            return False  # written by the planner, or by forge itself
        from forge import speccheck

        report = speccheck.check(bead, require_tier=False)
        if report.ok:
            return False
        problems = " ".join(report.problems)
        if cfg.spec.check == "warn":
            if not self.store.bead_state(bead.id).get("spec_warned"):
                self.store.set_bead_state(bead.id, spec_warned=True)
                self.tracker.update(bead.id, Update(note=f"Spec check (warning): {problems}"))
            return False
        actions.transition(
            self.project,
            bead,
            "park",
            "forge",
            status="open",
            reason=f"the bead is not specified well enough to start. {problems} "
            f"Fix it, then run: forge assign {bead.id}",
        )
        self.notify(f"{bead.id} was not started: its spec is incomplete. {problems}", bead=bead.id)
        self.log(f"spec     {bead.id}: parked ({len(report.problems)} problems)")
        return True

    def preflight(self, route: Route) -> str:
        """The engine's own start-up check (``fw --check``), cached for ten
        minutes per engine and model. "" when the route can be used."""
        key = (route.engine, route.model)
        now = self.clock()
        cached = self._preflight.get(key)
        if cached and now - cached[0] < 600:
            return cached[1]
        problem = engines.get(route.engine).preflight(self.cfg, route)
        self._preflight[key] = (now, problem)
        return problem

    def _waiting(self, job: Job, choice: Choice) -> None:
        until = choice.wait_until
        if until is not None:
            self._next_wake = until if self._next_wake is None else min(self._next_wake, until)
        clock = time.strftime("%H:%M", time.localtime(until)) if until else "?"
        self.say_once(
            f"wait:{choice.provider}:{clock}",
            f"waiting  {job.bead.id} ({job.role}): {choice.note}"
            + (f" (until {clock})" if until else ""),
        )

    # ---- starting a session -----------------------------------------------------------
    def new_session_id(self, job: Job) -> str:
        self._counter += 1
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock()))
        return f"{stamp}-{self._counter:03d}-{job.role}-{job.bead.id}"

    def start(self, job: Job) -> bool:
        """Prepare and start one session. Whatever goes wrong while preparing
        (git, bd, a file that cannot be written) is counted against the bead,
        never allowed to stop the loop."""
        try:
            return self._start(job)
        except Settled as done:
            if self.running.get(job.slot) is job:
                self.running.pop(job.slot)
            self.log(str(done))
            self.store.wake()
            return False
        except Exception as exc:  # noqa: BLE001 - see docstring
            if self.running.get(job.slot) is job:
                self.running.pop(job.slot)
            self.say_once(f"prepare:{job.bead.id}", f"cannot start {job.bead.id}: {exc}")
            self._prepare_failed(job, str(exc) or repr(exc))
            return False

    def _start(self, job: Job) -> bool:
        cfg = self.cfg
        job.session_id = self.new_session_id(job)
        ctx = self.prepare(job)
        assert job.worktree is not None
        # After prepare(): claiming a new bead already moved it to "coding".
        job.state_before = state_of(job.bead)
        job.tier_before = job.tier
        engine = engines.get(job.route.engine)
        budget = cfg.budget.role(job.role)
        schema = {
            "review": findings.REVIEW_SCHEMA,
            "judge": findings.RULINGS_SCHEMA,
            "classify": TIER_SCHEMA,
            "plan": planner.PLAN_SCHEMA,
            "lead": lead.LEAD_SCHEMA,
        }.get(job.kind)
        max_usd = budget.max_usd
        if (
            job.choice
            and (job.choice.uses_freehand or job.choice.source == "adaptive")
            and job.remaining_usd is not None
        ):
            max_usd = min(max_usd or job.remaining_usd, job.remaining_usd)
        spec = SessionSpec(
            session_id=job.session_id,
            role=job.role,
            bead=job.bead.id,
            prompt=brief.build(self.project, job.bead, ctx),
            route=job.route,
            cwd=job.worktree,
            cfg=cfg,
            work_dir=cfg.state_dir / "sessions" / job.session_id,
            max_turns=budget.max_turns,
            max_usd=max_usd,
            schema=schema,
            review_base=actions.base_of(self.project, job.bead) if job.kind == "review" else "",
            skills=bool(getattr(ctx, "simplify", False)),
        )
        launch = engine.launch(spec)
        if job.route.engine == "freehand":
            # Retain confinement for later rounds, including after a fallback or restart.
            self.store.set_bead_state(job.bead.id, freehand_confined=True)
        env = sandbox.session_env(
            cfg,
            role=job.role,
            bead=job.bead.id,
            session_id=job.session_id,
            worktree=job.worktree,
            shim_dir=sandbox.ensure_shim(cfg.state_dir),
        )
        header = {
            "engine": job.route.engine,
            "model": job.route.model,
            "effort": job.route.effort,
            "label": job.route.label(),
            "role": job.role,
            **self.pair_fields(job),
            "agent": cfg.agent_name(job.role),
            "bead": job.bead.id,
            "title": job.bead.title,
            "tier": job.tier,
            "round": job.bead.round,
            "slot": job.slot,
            "cwd": str(job.worktree),
            "kind": job.kind,
        }
        log_path = cfg.logs_dir / f"{job.session_id}.jsonl"
        # `tail -f .forge/logs/current-<slot>.jsonl` follows a slot, as
        # current.jsonl did for a loop.
        with contextlib.suppress(OSError):
            cfg.logs_dir.mkdir(parents=True, exist_ok=True)
            link = cfg.logs_dir / f"current-{job.slot}.jsonl"
            link.unlink(missing_ok=True)
            link.symlink_to(log_path.name)
        job.started = self.clock()
        self.running[job.slot] = job
        self.sessions_started += 1
        self.store.event(
            "session_started",
            session=job.session_id,
            bead=job.bead.id,
            role=job.role,
            kind=job.kind,
            tier=job.tier,
            slot=job.slot,
            engine=job.route.engine,
            model=job.route.model,
            effort=job.route.effort,
            label=job.route.label(),
            route_source=job.choice.source if job.choice else None,
            log=str(log_path),
        )
        self.log(
            f"start    {job.slot:<8} {job.bead.id} {job.kind:<6} {job.route.label()}"
            f"{' @' + job.route.effort if job.route.effort else ''} (tier {job.tier})"
        )
        self.write_run_state()

        def target() -> None:
            try:
                outcome: SessionResult | BaseException = run_session(
                    engine,
                    launch,
                    session_id=job.session_id,
                    cwd=job.worktree or cfg.primary,
                    env=env,
                    log_path=log_path,
                    header=header,
                    timeout=cfg.session_timeout(job.route.engine),
                    kill_grace=parse_duration(cfg.session.kill_grace),
                    keep_awake=cfg.session.keep_awake,
                    on_event=lambda event: self.on_event(job, event),
                    on_start=lambda pgid: setattr(job, "pgid", pgid),
                    stop=self.stop,
                )
                if job.route.engine == "freehand" and isinstance(outcome, SessionResult):
                    if max_usd and outcome.totals.subtype == "done":
                        cost, _ = engine.cost(outcome.totals, job.route, cfg)
                        if cost is None or cost >= max_usd:
                            outcome.totals.is_error = True
                            outcome.totals.subtype = "error_max_budget_usd"
                    # Keep the slot occupied through the gate, without blocking other jobs.
                    try:
                        self.finish_freehand(job, outcome, self.tracker.show(job.bead.id))
                    except Exception as exc:  # noqa: BLE001 - retain usage on a failed handoff
                        self.log(f"handoff  {job.bead.id} refused: {exc}")
            except BaseException as exc:  # noqa: BLE001 - reported by the main loop
                outcome = exc
            self.done.put((job, outcome))

        threading.Thread(target=target, name=job.session_id, daemon=True).start()
        # Only now is the start a success: the counter of failed starts is
        # cleared here and nowhere earlier.
        if self.store.bead_state(job.bead.id).get("prepare_failures"):
            self.store.set_bead_state(job.bead.id, prepare_failures=0)
        return True

    def _prepare_failed(self, job: Job, why: str) -> None:
        """A bead whose session cannot even be prepared, three times running,
        goes to the human instead of being retried forever."""
        count = int(self.store.bead_state(job.bead.id).get("prepare_failures", 0)) + 1
        self.store.set_bead_state(job.bead.id, prepare_failures=count)
        if count < self.cfg.session.max_failures:
            return
        self.store.set_bead_state(job.bead.id, prepare_failures=0)
        with contextlib.suppress(InvalidTransition, TrackerError):
            bead = self.tracker.show(job.bead.id)
            actions.transition(
                self.project,
                bead,
                "park",
                "forge",
                reason=f"forge could not start a session: {why}",
            )
            self.notify(
                f"{bead.id} parked: forge could not start a session ({why})",
                sound=self.rings(),
                bead=bead.id,
            )

    def on_event(self, job: Job, event: Event) -> None:
        """Called from the session's reader thread for every parsed event."""
        if event.kind == "tool":
            self.store.event(
                "tool_call",
                session=job.session_id,
                bead=job.bead.id,
                role=job.role,
                tool=event.tool,
                detail=event.detail,
            )
        elif event.kind == "text" and event.detail.strip():
            text = " ".join(event.detail.split())
            self.store.event(
                "message", session=job.session_id, bead=job.bead.id, role=job.role, text=text[:400]
            )

    # ---- preparing worktrees ---------------------------------------------------------
    def prepare(self, job: Job) -> brief.Context:
        if job.kind == "code":
            return self.prepare_code(job)
        if job.kind == "test":
            # The tester works where the coder will: on the bead's own branch.
            ctx = self.prepare_code(job)
            ctx.role = "tester"
            return ctx
        if job.kind == "plan":
            return self.prepare_plan(job)
        if job.kind == "classify":
            # The classifier reads only the bead; it gets an empty directory.
            scratch = self.cfg.state_dir / "scratch"
            scratch.mkdir(parents=True, exist_ok=True)
            job.worktree = scratch
            return brief.Context(role="classifier", tier=job.tier, route=job.route)
        if job.kind == "lead":
            # The lead reads the main checkout, where the plan and the merged
            # work are. It has no tool that changes anything.
            job.worktree = self.cfg.primary
            shown = lead.stop_of(self.project, job.bead)
            job.stop_key = shown.key() if shown is not None else ""
            return brief.Context(role="lead", tier=job.tier, route=job.route)
        return self.prepare_review(job)

    def ensure_worktree(self, path: Path, ref: str) -> None:
        # Recheck at use time: an on-demand directory could have been
        # redirected after config validation. Never force-checkout another slot.
        protected = self.needs_marker(path)
        if self.cfg.slots.dynamic or protected:
            target = path.resolve()
            folders = self.cfg.all_worktrees(expanded=True)
            if (
                path.is_symlink()
                or target == self.cfg.primary.resolve()
                or sum(p.resolve() == target for p in folders) != 1
                or any(j.worktree and j.worktree.resolve() == target for j in self.running.values())
            ):
                raise PrepareError(f"unsafe or already active worktree: {path}")
        created = gitops.ensure_worktree(self.cfg.primary, path, ref)
        if protected:
            if created:
                gitops.mark_worker(path)
            elif not gitops.owns_worker(self.cfg.primary, path):
                raise PrepareError(f"refusing to reuse an unmanaged worktree: {path}")
            if (
                path in self.cfg.reviewer_worktrees(expanded=True)
                and gitops.current_branch(path) != "HEAD"
            ):
                raise PrepareError(f"review worktree has a checked-out branch: {path}")
        if created:
            self.log(f"created worktree {path}")
            setup = self.cfg.project.setup.strip()
            if setup:
                result = run_gate(
                    setup, path, timeout=parse_duration(self.cfg.project.gate_timeout)
                )
                if not result.passed:
                    self.log(f"setup command failed in {path}: {result.summary()}")

    def save_stray_work(self, worktree: Path) -> None:
        """Commit whatever an earlier session left uncommitted, on its own
        branch, before the worktree is switched to another bead."""
        # A rebase or merge a session left half-done is abandoned first; the
        # branch's own commits are untouched by that.
        for unfinished in ("rebase", "merge", "cherry-pick"):
            if gitops.git(worktree, unfinished, "--abort", check=False).returncode == 0:
                self.log(f"abandoned an unfinished {unfinished} in {worktree.name}")
        if not gitops.dirty_files(worktree, untracked=True):
            return
        branch = gitops.current_branch(worktree)
        if branch == "HEAD":
            # Detached: there is no branch to keep the work on, so make one.
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock()))
            branch = f"forge/rescued-{worktree.name}-{stamp}"
            gitops.git(worktree, "checkout", "--quiet", "-b", branch)
        gitops.git(worktree, "add", "-A")
        gitops.git(
            worktree,
            "-c",
            "user.name=forge",
            "-c",
            "user.email=forge@localhost",
            "commit",
            "--quiet",
            "--no-verify",
            "-m",
            "wip: uncommitted work saved by forge before the worktree was reused",
        )
        self.log(f"saved uncommitted work on {branch} before reusing {worktree.name}")

    def switch_branch(self, worktree: Path, branch: str, base: str) -> None:
        with self.project.checkout_lock:
            if gitops.current_branch(worktree) == branch:
                return
            for other in gitops.worktrees(self.cfg.primary):
                if other.branch != branch or other.path == worktree.resolve():
                    continue
                if not self.project.manages_coder(other.path) or any(
                    j.worktree and j.worktree.resolve() == other.path for j in self.running.values()
                ):
                    raise PrepareError(
                        f"{branch} is in an active or unmanaged worktree: {other.path}"
                    )
                self.save_stray_work(other.path)
                gitops.checkout_detached(other.path, "HEAD")
            self.save_stray_work(worktree)
            gitops.checkout_branch(worktree, branch, create_from=base)

    def prepare_code(self, job: Job) -> brief.Context:
        cfg, bead = self.cfg, job.bead
        base = actions.base_of(self.project, bead)
        worktree = self.slot_path(job.slot)
        self.ensure_worktree(worktree, base)
        saved = self.store.bead_state(bead.id)
        branch = (
            bead.metadata.get("forge.branch")
            or saved.get("branch")
            or gitops.find_branch(cfg.primary, bead.id)
            or gitops.branch_name(bead.id, bead.title)
        )
        self.switch_branch(worktree, branch, base)
        if state_of(bead) in (NEW, "blocked"):
            actions.transition(self.project, bead, "claim", "forge", session=job.session_id)
            job.bead = self.tracker.show(bead.id)
        if job.integration_inputs is not None:
            self.store.set_bead_state(bead.id, integration_inputs=job.integration_inputs)
        self.store.set_bead_state(bead.id, slot=job.slot, branch=branch)
        job.worktree = worktree
        note = str(saved.get("session_note") or "")
        if saved.get("session_note"):
            self.store.set_bead_state(bead.id, session_note=None)
        return brief.Context(
            role="coder",
            tier=job.tier,
            route=job.route,
            worktree=worktree,
            branch=branch,
            base=base,
            session_note=note,
            dirty=bool(gitops.dirty_files(worktree, untracked=True)),
            simplify=cfg.routing.tier(job.tier).simplify and job.route.engine in ("claude", "fw"),
        )

    def prepare_plan(self, job: Job) -> brief.Context:
        """The planner works on the epic's own branch, where it commits the
        contracts that the pieces will be built against."""
        bead = job.bead
        base = actions.base_of(self.project, bead)
        worktree = self.slot_path(job.slot)
        self.ensure_worktree(worktree, base)
        branch = planner.epic_branch(bead.id)
        self.switch_branch(worktree, branch, base)
        self.store.set_bead_state(bead.id, slot=job.slot, branch=branch)
        job.worktree = worktree
        return brief.Context(
            role="planner",
            tier=job.tier,
            route=job.route,
            worktree=worktree,
            branch=branch,
            base=base,
        )

    def prepare_review(self, job: Job) -> brief.Context:
        cfg, bead = self.cfg, job.bead
        base = actions.base_of(self.project, bead)
        worktree = self.slot_path(job.slot)
        self.ensure_worktree(worktree, base)
        saved = self.store.bead_state(bead.id)
        head = str(saved.get("head") or "")
        branch = bead.metadata.get("forge.branch") or str(saved.get("branch") or "")
        if not head and branch:
            head = gitops.head(cfg.primary, branch)
            self.store.set_bead_state(bead.id, head=head)
        if not head:
            raise PrepareError(f"{bead.id} has no handed-off commit to review")
        gitops.git(worktree, "checkout", "--quiet", "--force", "--detach", head)
        gitops.git(worktree, "clean", "-fdq")
        if cfg.slots.dynamic and job.kind == "review":
            self.store.set_bead_state(bead.id, review_slot=job.slot)
        if job.kind == "review" and not saved.get(f"review_started_r{bead.round}"):
            self.tracker.update(bead.id, Update(note=f"Review round {bead.round} started"))
            self.store.set_bead_state(bead.id, **{f"review_started_r{bead.round}": True})
        job.worktree = worktree
        if job.kind == "review":
            # From round 2 the tests that proved the findings can settle the
            # round on their own, with no reviewer session.
            verdict = review.settle_by_tests(self.project, bead, worktree, session=job.session_id)
            if verdict:
                raise Settled(
                    f"review   {bead.id} round {bead.round}: {verdict} (by the proving tests)"
                )
        return brief.Context(
            role=job.role,
            tier=job.tier,
            route=job.route,
            worktree=worktree,
            branch=branch,
            base=base,
        )

    # ---- finishing a session -----------------------------------------------------------
    def reap(self) -> int:
        count = 0
        while True:
            try:
                job, result = self.done.get_nowait()
            except queue.Empty:
                return count
            self._finish_safely(job, result)
            count += 1

    def _finish_safely(self, job: Job, result: Any) -> None:
        self.running.pop(job.slot, None)
        try:
            if job.kind in ("mutation", "maingate"):
                self.log(
                    f"{job.kind:<8} {job.bead.id}: {result!r}"
                    if isinstance(result, BaseException)
                    else f"{job.kind:<8} {job.bead.id}: {result}"
                )
            elif job.kind == "merge":
                self.finish_merge(job, result)
            elif isinstance(result, BaseException):
                self.log(
                    f"error    {job.slot:<8} {job.bead.id} the session runner failed: {result!r}"
                )
                self.count_failure(job, f"the session runner failed: {result!r}", crashed=True)
            else:
                self.finish(job, result)
        except Exception as exc:  # noqa: BLE001 - one bad bead must not stop the loop
            self.log(f"error    after {job.session_id}: {exc!r}")
            self.store.event(
                "notice",
                bead=job.bead.id,
                session=job.session_id,
                text=f"error while handling the session's outcome: {exc!r}",
            )
        self.write_run_state()

    def finish(self, job: Job, result: SessionResult) -> None:
        cfg = self.cfg
        totals = result.totals
        provider = provider_of(job.route.engine)
        limit = ratelimit.detect(totals, self.clock())
        down = False
        same_outage: dict[str, Any] | None = None
        if limit is None and ratelimit.outage(totals):
            # The provider's API could not be reached. Wait and try again; this
            # is not a failed attempt at the bead.
            seen = self._outages.get(provider, 0)
            held = self.limits.active(provider, self.clock())
            if held and held.get("window") == ratelimit.OUTAGE:
                # Another session was cut by the same outage: one step of the
                # waits, not one per session.
                down, same_outage = True, held
                limit = ratelimit.Limit(None, ratelimit.OUTAGE, str(held.get("message") or ""))
            elif seen < len(ratelimit.OUTAGE_WAITS):
                self._outages[provider] = seen + 1
                down = True
                limit = ratelimit.Limit(
                    self.clock() + ratelimit.OUTAGE_WAITS[seen],
                    ratelimit.OUTAGE,
                    " ".join(totals.result_text.split())[:200] or "the API did not answer",
                )
        elif limit is None and totals.finished and not totals.is_error:
            self._outages.pop(provider, None)
        if limit is not None:
            entry = (
                {**same_outage, "new": False}
                if same_outage is not None
                else self.limits.mark(provider, limit, self.clock())
            )
            until = float(entry["until"])
            self.store.event(
                "rate_limit",
                provider=provider,
                until=until,
                bead=job.bead.id,
                session=job.session_id,
                message=limit.message,
                window=limit.window or None,
                counted_as_session=not ratelimit.only_a_limit(totals),
            )
            clock = time.strftime("%H:%M", time.localtime(until))
            wait = format_wait(until - self.clock())
            if down:
                self.log(f"outage   {provider} did not answer; trying again at {clock} ({wait})")
                if entry["new"]:
                    self.notify(
                        f"{provider} cannot be reached ({limit.message}). forge tries again "
                        f"at {clock} (in {wait}); nothing counts as failed."
                    )
            else:
                self.log(f"limit    {provider} is at its usage limit until {clock} ({wait})")
            if entry["new"] and not down:
                plan = (
                    "forge will use the fallback routes meanwhile"
                    if cfg.rate_limits.on_limit == "fallback"
                    and cfg.rate_limits.fallback.role(job.role)
                    else "forge is waiting"
                )
                self.notify(f"{provider} usage limit reached; resets {clock} (in {wait}). {plan}.")
            if ratelimit.only_a_limit(totals):
                # Not a session: no cost record, no bead note, no failure count.
                with contextlib.suppress(OSError):
                    result.log_path.rename(result.log_path.with_suffix(".limit.jsonl"))
                return
        self.record(job, result, limited=limit is not None)
        if result.interrupted:
            return
        bead = self.tracker.show(job.bead.id)
        if job.kind == "code":
            self.after_code(job, result, bead, limited=limit is not None)
        elif job.kind == "review":
            self.after_review(job, result, bead, limited=limit is not None)
        elif job.kind == "judge":
            self.after_judge(job, result, bead, limited=limit is not None)
        elif job.kind == "classify":
            self.after_classify(job, result, bead, limited=limit is not None)
        elif job.kind == "plan":
            self.after_plan(job, result, bead, limited=limit is not None)
        elif job.kind == "test":
            self.after_test(job, result, bead, limited=limit is not None)
        elif job.kind == "lead":
            self.after_lead(job, result, bead, limited=limit is not None)

    def after_test(self, job: Job, result: SessionResult, bead: Bead, *, limited: bool) -> None:
        """Record the tests the tester committed; the coder may not change them."""
        if state_of(bead) != "coding":
            self.log(f"moved    {bead.id}: coding -> {state_of(bead)}")  # the tester parked it
            return
        store, cfg = self.store, self.cfg
        saved = store.bead_state(bead.id)
        provider = provider_of(job.route.engine)
        files: dict[str, str] = {}
        head = ""
        if job.worktree is not None:
            base = actions.base_of(self.project, bead)
            try:
                head = gitops.head(job.worktree)
                names = gitops.out(
                    job.worktree, "diff", "--name-only", "--diff-filter=AM", f"{base}...HEAD"
                ).splitlines()
            except gitops.GitError:
                names = []
            for name in names:
                if testsfirst.is_test(name, cfg.tests.patterns):
                    blob = actions.blob_of(job.worktree, name)
                    if blob:
                        files[name] = blob
        if files:
            store.set_bead_state(
                bead.id, tests_by=provider, tester_files=files, tests_commit=head, tester_tries=0
            )
            store.event("tests_written", bead=bead.id, by=provider, files=sorted(files))
            with contextlib.suppress(TrackerError):
                self.tracker.update(
                    bead.id,
                    Update(
                        note=f"{cfg.agents.tester} wrote {len(files)} test file(s) before any "
                        "code: " + ", ".join(sorted(files)[:6])
                    ),
                )
            self.log(f"tests    {bead.id}: {len(files)} test file(s) written first ({provider})")
            return
        if limited:
            return  # a usage limit, not a tester without tests: try again later
        tries = int(saved.get("tester_tries", 0)) + 1
        if tries >= 2:
            # Twice without a test file: the coder starts without them.
            store.set_bead_state(bead.id, tests_by="none", tester_tries=0)
            self.log(f"tests    {bead.id}: the tester wrote no tests; the coder starts without")
        else:
            store.set_bead_state(bead.id, tester_tries=tries)

    def after_plan(self, job: Job, result: SessionResult, bead: Bead, *, limited: bool) -> None:
        if state_of(bead) != "planning":
            return
        if planner.load(self.project, bead.id) is None and result.structured is not None:
            outcome = planner.submit(
                self.project, bead.id, result.structured, session=job.session_id
            )
            if not outcome.ok:
                self.log(f"plan     {bead.id}: {outcome.message}")
        verdict = planner.conclude(self.project, bead, session=job.session_id)
        if verdict == "missing":
            self.review_missing(job, result, bead, limited=limited, what="plan")
            return
        self.store.set_bead_state(bead.id, review_misses=0, crashes=0, plan_feedback=None)
        # Free the epic branch: the pieces merge into it by moving its ref,
        # which must not happen under a checked-out worktree.
        if job.worktree is not None and verdict == "plan-review":
            self.save_stray_work(job.worktree)
            with contextlib.suppress(gitops.GitError):
                gitops.checkout_detached(job.worktree, "HEAD")
        self.log(f"plan     {bead.id}: {verdict}")
        if verdict == "plan-review":
            self.notify(
                f"Plan ready for {bead.id} ({bead.title}). Review it with: forge plan show "
                f"{bead.id}",
                sound=True,
                bead=bead.id,
            )

    def after_lead(self, job: Job, result: SessionResult, bead: Bead, *, limited: bool) -> None:
        """Carry out what the lead decided. A lead session that gives no usable
        answer is tried once more; after that the stop is the human's."""
        if limited:
            return
        # Only for the stop the lead was shown, and only if it is still the
        # lead's: while it was reading, the person may have answered, stopped
        # the bead by hand, or turned the lead off.
        stop = lead.wanted(self.project, bead)
        if stop is None or stop.key() != job.stop_key:
            self.log(f"lead     {bead.id}: the stop changed while the lead read; nothing applied")
            return
        data = result.structured if isinstance(result.structured, dict) else None
        if data is None:
            # Counted for this stop only: a miss on an earlier stop of the bead
            # does not take the second try from this one.
            before = self.store.bead_state(bead.id).get("lead_misses")
            same = isinstance(before, dict) and before.get("stop") == stop.key()
            misses = (int(before.get("n") or 0) if same and isinstance(before, dict) else 0) + 1
            if misses < 2:
                self.store.set_bead_state(bead.id, lead_misses={"stop": stop.key(), "n": misses})
                self.log(f"lead     {bead.id}: no usable decision; trying once more")
                return
            self.store.set_bead_state(bead.id, lead_misses=None)
            said = lead.escalate(self.project, bead, stop, "the lead gave no usable decision twice")
        else:
            self.store.set_bead_state(bead.id, lead_misses=None)
            said = lead.apply(self.project, bead, stop, data)
        self.log(f"lead     {bead.id}: {said}")
        if said.startswith("passed to"):
            self.tell_person(bead, stop, said)
        self.store.wake()

    def tell_person(self, bead: Bead, stop: lead.Stop, said: str) -> None:
        """A stop is the person's after all (or for now): they are told, with a
        sound and Telegram's question, once for this stop."""
        lead.mark(self.project, bead.id, announced=stop.key())
        self.notify(f"{bead.id} waits for you: {stop.why[:200]} ({said})", sound=True, bead=bead.id)
        if self._report is not None and stop.kind != "follow-up":
            with contextlib.suppress(Exception):
                self._report(
                    {
                        "type": "state_changed",
                        "bead": bead.id,
                        "target": state_of(bead),
                        "reason": stop.why,
                        "passed": True,
                    }
                )

    def pass_on(self, beads: list[Bead]) -> int:
        """See that no stop is kept from everybody.

        With the lead on, a bead that stops does not ring: the lead looks
        first. So every such stop is noted as held for the lead, and the person
        is told (once per stop) when it turns out to be theirs: stops that are
        never the lead's whatever a model says (an epic, a possible secret, a
        bead forge stopped with no answer on offer, a bead that keeps stopping)
        are passed on here without a lead session; and when the lead is turned
        off, by the command or in forge.toml, the stops that were held for it
        are announced."""
        on = lead.is_on(self.cfg)
        busy = {job.bead.id for job in self.running.values()}
        told = 0
        for bead in beads:
            if bead.id in busy or (state_of(bead) not in ("parked", "escalated") and bead.assignee):
                continue
            stop = lead.stop_of(self.project, bead)
            if stop is None or stop.kind == "follow-up" and not on:
                continue
            key = stop.key()
            saved = self.store.bead_state(bead.id).get("lead") or {}
            if saved.get("passed") == key:
                continue
            if not on:
                if saved.get("held") == key and saved.get("announced") != key:
                    self.log(f"lead     {bead.id}: the lead is off; this stop waits for the person")
                    self.tell_person(bead, stop, "the lead is off")
                    told += 1
                continue
            if stop.kind == "follow-up" and not self.cfg.lead.follow_ups:
                continue
            why = lead.must_pass(self.project, bead, stop)
            if why:
                said = lead.escalate(self.project, bead, stop, why)
                self.log(f"lead     {bead.id}: {said}")
                self.tell_person(bead, stop, said)
                told += 1
            elif saved.get("held") != key and stop.kind != "follow-up":
                lead.mark(self.project, bead.id, held=key)
        return told

    def lead_delayed(self, job: Job, why: str) -> None:
        """The lead cannot look at a stop now (its provider is at a limit, the
        day's budget is used up). The stop is not kept from the person
        meanwhile: they are told once, and whoever comes first answers it."""
        stop = lead.stop_of(self.project, job.bead)
        if stop is None or stop.kind == "follow-up":
            return
        saved = self.store.bead_state(job.bead.id).get("lead") or {}
        if saved.get("announced") == stop.key():
            return
        self.log(f"lead     {job.bead.id}: cannot look at it now ({why}); the person is told")
        self.tell_person(
            job.bead, stop, f"the lead cannot look at it now: {why}; it answers when it can"
        )

    def rings(self) -> bool:
        """Whether a bead that stops should ring for the person at once. With
        the lead on it first goes to the lead; the person hears of it only if
        it is passed on."""
        return not lead.is_on(self.cfg)

    def after_classify(self, job: Job, result: SessionResult, bead: Bead, *, limited: bool) -> None:
        """Write the suggested tier as a label and a note. A classifier that
        gives no answer costs nothing more: the bead gets the standard tier."""
        if limited or bead.tier is not None:
            return
        data = result.structured if isinstance(result.structured, dict) else {}
        tier = str(data.get("tier") or "")
        if tier in TIERS:
            reason = " ".join(str(data.get("reason") or "").split())
            note = f"Tier {tier} suggested by the classifier: {reason}".rstrip(": ")
        else:
            tier = actions.DEFAULT_TIER
            note = f"Tier {tier} by default: the classifier gave no usable answer."
        self.tracker.update(bead.id, tier_update(bead, tier, note))
        self.store.set_bead_state(bead.id, classified=True)
        self.store.event("notice", bead=bead.id, session=job.session_id, text=note)
        self.log(f"tier     {bead.id}: {tier}")
        self.store.wake()

    def outcome_of(self, result: SessionResult, limited: bool) -> str:
        if result.interrupted:
            return "interrupted"
        if result.timed_out:
            return "timeout"
        if limited:
            down = ratelimit.outage(result.totals) and ratelimit.detect(result.totals) is None
            return "outage" if down else "limit"
        if result.totals.subtype == "error_max_turns":
            return "max_turns"
        if result.totals.subtype == "error_max_budget_usd":
            return "budget"
        if result.crashed or result.totals.is_error:
            return "crash"
        return "ok"

    def record(self, job: Job, result: SessionResult, *, limited: bool) -> None:
        """One cost record and one bead note per real session."""
        cfg, totals = self.cfg, result.totals
        engine = engines.get(job.route.engine)
        cost, cost_kind = engine.cost(totals, job.route, cfg)
        outcome = self.outcome_of(result, limited)
        row: dict[str, Any] = {
            "session": job.session_id,
            "bead": job.bead.id,
            "role": job.role,
            "kind": job.kind,
            **self.pair_fields(job),
            "agent": cfg.agent_name(job.role),
            "tier": job.tier,
            "round": job.bead.round,
            "slot": job.slot,
            "engine": job.route.engine,
            "model": totals.model or job.route.model,
            "effort": job.route.effort,
            "label": job.route.label(),
            "route_source": job.choice.source if job.choice else "config",
            "started": now_iso(result.started),
            "ended": now_iso(result.ended),
            "wall_seconds": round(result.wall_seconds, 1),
            "turns": totals.turns,
            "tools": totals.tools,
            "output_tokens": totals.output_tokens,
            "thinking_tokens": totals.thinking_tokens,
            "context_tokens": totals.context_tokens,
            "cached_tokens": totals.cached_tokens,
            # Usage, not money: what the session sent, and how full the
            # provider's windows were when it ran (0-1, when the engine says).
            "first_prompt_tokens": totals.first_prompt_tokens,
            "input_tokens": totals.sent.get("input", 0),
            "cache_write_tokens": totals.sent.get("cache_write", 0),
            "cache_read_tokens": totals.sent.get("cache_read", 0),
            "five_hour": totals.rate.five_hour if totals.rate else None,
            "seven_day": totals.rate.seven_day if totals.rate else None,
            "cost_usd": cost,
            "cost_kind": cost_kind,
            "exit_code": result.exit_code,
            "outcome": outcome,
            "log": str(result.log_path),
        }
        if job.kind == "code":
            row["requested_model"] = job.route.model
            row["work_type"] = work.classify(job.bead)
            if job.choice and job.choice.advice:
                row["adaptive"] = job.choice.advice
        self.store.session_record(row)
        if job.kind == "code":
            # The check of this work should run on another provider.
            self.store.set_bead_state(job.bead.id, coder_provider=provider_of(job.route.engine))
        with contextlib.suppress(OSError):
            from forge import spend

            self.ledger.append(
                project=spend.project_key(cfg),
                bead=job.bead.id,
                provider=provider_of(job.route.engine),
                cost_usd=cost,
                session=job.session_id,
            )
        self.store.event("session_ended", **{k: v for k, v in row.items() if k not in ("log",)})
        note = cost_note(row)
        with contextlib.suppress(TrackerError):
            self.tracker.update(job.bead.id, Update(note=note))
        self.log(
            f"end      {job.slot:<8} {job.bead.id} {job.kind:<6} {outcome}: "
            f"{note.removeprefix('Session cost: ')}"
        )
        if totals.rate is not None:
            self.router_usage(provider_of(job.route.engine), totals)

    def router_usage(self, provider: str, totals: Any) -> None:
        """Remember how full the provider's windows are, for the next routing."""
        with contextlib.suppress(OSError):
            self.usage.observe(provider, totals.rate)

    # ---- outcomes ----------------------------------------------------------------------
    def count_failure(self, job: Job, why: str, *, crashed: bool) -> None:
        """A session ended without moving the bead. Crashes park the bead after
        ``session.max_failures`` in a row; sessions that ran but did not finish
        promote the tier after two, so a weak model never burns many sessions."""
        store, cfg = self.store, self.cfg
        bead = self.tracker.show(job.bead.id)
        state = store.bead_state(bead.id)
        if crashed:
            crashes = int(state.get("crashes", 0)) + 1
            store.set_bead_state(bead.id, crashes=crashes, session_note=why)
            if crashes >= cfg.session.max_failures:
                store.set_bead_state(bead.id, crashes=0)
                reason = f"{crashes} sessions in a row failed ({why})"
                self.park(bead, reason)
                self.notify(
                    f"{bead.id}: {reason}; parked for {cfg.project.human}",
                    sound=self.rings(),
                    bead=bead.id,
                )
            return
        if job.kind == "code":
            store.event("coder_stalled", bead=bead.id, session=job.session_id)
        stalled = int(state.get("no_progress", 0)) + 1
        store.set_bead_state(bead.id, no_progress=stalled, session_note=why)
        if stalled < NO_PROGRESS_BEFORE_PROMOTION:
            return
        store.set_bead_state(bead.id, no_progress=0)
        if job.kind == "code":
            new = actions.promote(self.project, bead, f"{stalled} sessions ended without a handoff")
            if new is not None:
                self.log(f"promote  {bead.id} to tier {new}: {stalled} sessions without a handoff")
                return
        self.park(bead, f"{stalled} sessions ended without finishing the {job.kind} step ({why})")
        self.notify(
            f"{bead.id} parked: no progress after {stalled} sessions",
            sound=self.rings(),
            bead=bead.id,
        )

    def park(self, bead: Bead, reason: str) -> bool:
        """Park the bead for the human. False when its state cannot be parked."""
        try:
            actions.transition(self.project, bead, "park", "forge", reason=reason)
        except InvalidTransition:
            return False
        return True

    def finish_freehand(self, job: Job, result: SessionResult, bead: Bead) -> None:
        """Only the dispatcher can commit and change tracker state."""
        from forge.engines import freehand

        if result.timed_out or result.interrupted:
            return
        if result.crashed or self.stop.is_set():
            return
        if result.totals.is_error or state_of(bead) != job.state_before or not job.worktree:
            return
        line = result.totals.result_text.strip().split("\n")[-1]
        action, _, payload = line.partition(" ")
        if action == "FORGE_PARK" and payload.strip():
            outcome = actions.park(
                self.project,
                bead.id,
                payload,
                role="coder",
                cwd=job.worktree,
                session=job.session_id,
            )
        elif action == "FORGE_HANDOFF":
            try:
                summary = freehand.commit(job.worktree, payload)
            except (ValueError, OSError, gitops.GitError) as exc:
                self.log(f"handoff  {bead.id} refused: {exc}")
                return
            outcome = actions.handoff(
                self.project,
                bead.id,
                cwd=job.worktree,
                summary=summary,
                session=job.session_id,
            )
        else:
            return
        self.log(f"freehand {bead.id}: {outcome.message}")

    def after_code(self, job: Job, result: SessionResult, bead: Bead, *, limited: bool) -> None:
        store, cfg = self.store, self.cfg
        saved = store.bead_state(bead.id)
        if (
            job.route.engine == "freehand"
            and not limited
            and (result.crashed or result.totals.subtype == "error")
        ):
            from forge.engines.freehand import UNAVAILABLE

            self._preflight[("freehand", job.route.model)] = (
                self.clock(),
                f"{UNAVAILABLE}: previous session failed",
            )
            if self.router.freehand_fallback(job.route, UNAVAILABLE):
                store.set_bead_state(
                    bead.id,
                    session_note="FreeHand failed. Check for unfinished edits.",
                )
                return
        if saved.get("block_request") and state_of(bead) in ("coding", "returned", "rebase"):
            outcome = actions.resolve_block(self.project, bead, str(saved["block_request"]))
            self.log(f"block    {bead.id}: {outcome.message}")
            if outcome.ok:
                self.notify(outcome.message, sound=True, bead=bead.id)
                return
            self.count_failure(
                job,
                "You reported that the base branch fails the gate, but forge ran the gate on "
                "the base and it passes. The failure comes from the branch.",
                crashed=False,
            )
            return
        moved = state_of(bead) != job.state_before or actions.tier_of(bead) != job.tier_before
        if moved:
            store.set_bead_state(bead.id, crashes=0, no_progress=0, session_note=None)
            self.log(
                f"moved    {bead.id}: {job.state_before} -> {state_of(bead)}"
                + (
                    f", tier {actions.tier_of(bead)}"
                    if actions.tier_of(bead) != job.tier_before
                    else ""
                )
            )
            return
        if limited:
            store.set_bead_state(
                bead.id,
                session_note="The previous session was cut short by "
                + ("an API outage" if ratelimit.outage(result.totals) else "a usage limit")
                + ". Continue from its commits.",
            )
            return
        if result.timed_out:
            limit_text = (
                cfg.local.timeout if job.route.engine == "claude-local" else cfg.session.timeout
            )
            self.notify(
                f"{cfg.agent_name(job.role)} session timed out after {limit_text} on {bead.id}",
                bead=bead.id,
            )
            self.count_failure(
                job,
                f"the previous session was stopped at the {limit_text} time "
                "limit before it handed off",
                crashed=False,
            )
        elif result.crashed:
            self.count_failure(
                job, f"the previous session failed (exit {result.exit_code})", crashed=True
            )
        else:
            why = {
                "error_max_turns": "the previous session reached its turn limit before "
                "it handed off",
                "error_max_budget_usd": "the previous session reached its budget before "
                "it handed off",
            }.get(
                result.totals.subtype,
                "the previous session ended without running forge handoff, "
                "forge park or forge block",
            )
            self.count_failure(job, why, crashed=False)

    def after_review(self, job: Job, result: SessionResult, bead: Bead, *, limited: bool) -> None:
        if state_of(bead) != "review":
            self.log(f"moved    {bead.id}: review -> {state_of(bead)}")
            return
        bead_dir = self.store.bead_dir(bead.id)
        round_no = review.current_round(bead)
        stored = findings.load(bead_dir, round_no)
        fresh = stored is not None and stored.head == str(
            self.store.bead_state(bead.id).get("head", "")
        )
        if not fresh and result.structured is not None:
            outcome = review.submit_findings(
                self.project,
                bead.id,
                result.structured,
                reviewer=job.route.label(),
                session=job.session_id,
            )
            fresh = outcome.ok
            if not outcome.ok:
                self.log(f"review   {bead.id}: {outcome.message}")
        if not fresh:
            self.review_missing(job, result, bead, limited=limited, what="findings")
            return
        self.store.set_bead_state(bead.id, review_misses=0, crashes=0)
        if job.worktree is not None:
            from forge import repro

            # A finding blocks when a test proves it: run the reviewer's tests
            # before anything is ruled.
            try:
                for line in repro.check_review(self.project, bead, job.worktree):
                    self.log(f"proof    {bead.id} {line}")
            except Exception as exc:  # noqa: BLE001 - a broken check must not lose the review
                self.log(f"proof    {bead.id}: the tests could not be checked ({exc})")
        verdict = review.conclude_review(self.project, bead, session=job.session_id)
        self.log(f"review   {bead.id} round {round_no}: {verdict}")

    def after_judge(self, job: Job, result: SessionResult, bead: Bead, *, limited: bool) -> None:
        if state_of(bead) != "judge":
            return
        current = findings.load(self.store.bead_dir(bead.id), review.current_round(bead))
        if (current is None or not current.judged) and result.structured is not None:
            outcome = review.submit_rulings(
                self.project, bead.id, result.structured, session=job.session_id
            )
            if not outcome.ok:
                self.log(f"judge    {bead.id}: {outcome.message}")
        verdict = review.conclude_judge(self.project, bead, session=job.session_id)
        if verdict == "missing":
            self.review_missing(job, result, bead, limited=limited, what="rulings")
            return
        self.store.set_bead_state(bead.id, review_misses=0, crashes=0)
        self.log(f"judge    {bead.id} round {review.current_round(bead)}: {verdict}")

    def review_missing(
        self, job: Job, result: SessionResult, bead: Bead, *, limited: bool, what: str
    ) -> None:
        """The reviewer or judge left nothing usable: try once more, then park."""
        if limited:
            return
        misses = int(self.store.bead_state(bead.id).get("review_misses", 0)) + 1
        self.store.set_bead_state(bead.id, review_misses=misses)
        why = (
            f"exit {result.exit_code}"
            if result.crashed
            else "timed out"
            if result.timed_out
            else f"no usable {what} in its output"
        )
        if misses <= REVIEW_RETRIES:
            self.log(f"{job.kind:<8} {bead.id}: no {what} ({why}); trying once more")
            return
        self.store.set_bead_state(bead.id, review_misses=0)
        label = {"review": "Review not run", "plan": "Planner gave no usable plan"}.get(
            job.kind, "Judge did not rule"
        )
        self.park(bead, f"{label}: {why} (session {job.session_id})")
        self.notify(f"{bead.id} parked: {label.lower()} ({why})", sound=self.rings(), bead=bead.id)

    # ---- run.json ------------------------------------------------------------------------
    def write_run_state(self, *, stopped: bool = False) -> None:
        now = self.clock()
        data = {
            "pid": os.getpid(),
            "project": self.cfg.project.name,
            "primary": str(self.cfg.primary),
            "started": now_iso(self.started_at),
            "updated": now_iso(now),
            "running": not stopped,
            "sessions": [
                {
                    **self.pair_fields(job),
                    "slot": job.slot,
                    "session": job.session_id,
                    "bead": job.bead.id,
                    "title": job.bead.title,
                    "role": job.role,
                    "kind": job.kind,
                    "tier": job.tier,
                    "label": job.choice.route.label() if job.choice and job.choice.route else "",
                    "effort": job.choice.route.effort if job.choice and job.choice.route else "",
                    "started": now_iso(job.started),
                    "pgid": job.pgid,
                    "worktree": str(job.worktree),
                    "log": str(self.cfg.logs_dir / f"{job.session_id}.jsonl"),
                }
                for job in self.running.values()
            ],
            "limits": {
                provider: {"until": now_iso(float(entry["until"])), "message": entry.get("message")}
                for provider, entry in self.limits.all_active(now).items()
            },
        }
        with contextlib.suppress(OSError):
            write_json_atomic(self.store.run_path, data)


def cost_note(row: dict[str, Any]) -> str:
    """The "Session cost:" bead note, in the form loop-engineering wrote."""
    cost = row.get("cost_usd")
    if row.get("cost_kind") == "local":
        money = "$0.00 (local model)"
    elif cost is None:
        money = "cost unknown"
    else:
        money = f"${cost:.2f} est."
    wall = int(row.get("wall_seconds") or 0)
    minutes, seconds = divmod(wall, 60)
    hours, minutes = divmod(minutes, 60)
    clock = f"{hours}h{minutes:02d}m" if hours else f"{minutes}m{seconds:02d}s"
    return (
        f"Session cost: {row['agent']}, {row['label']}, {money}, {clock} wall, "
        f"{row.get('turns', 0)} turns"
    )
