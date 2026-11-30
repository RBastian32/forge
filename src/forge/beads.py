"""Beads: the record, the tracker interface, and the real ``bd`` driver.

forge reads and writes beads only through ``Tracker``. ``BdTracker`` runs the
``bd`` CLI with JSON output. Every transition is one ``bd update`` call that
changes labels, assignee, status and notes together, so a bead is never seen
half-moved.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

LOOP = "loop:"
ROUND = "round:"
TIER = "tier:"
META_BASE = "forge.base"  # the branch a bead's work starts from and merges into
META_GATE = "forge.gate"  # a gate command that replaces the project's for this bead
META_BRANCH = "forge.branch"  # the bead's work branch, once it exists
LABEL_FOLLOW_UP = "forge:follow-up"
LABEL_BROKEN_MAIN = "broken-main"
LABEL_PLANNED = "forge:planned"
LABEL_DROPPED = "forge:dropped"

OPEN_STATUSES: tuple[str, ...] = ("open", "in_progress")


class TrackerError(Exception):
    """bd failed in a way a retry did not fix."""


class TrackerBusy(TrackerError):
    """bd could not be reached (single-writer lock held). Not the same as "no work"."""


class NotFound(TrackerError):
    pass


class StaleGuard(TrackerError):
    """An ``if_assignee`` guard no longer held; nothing was written."""


@dataclass(frozen=True)
class Dep:
    id: str
    status: str
    labels: tuple[str, ...] = ()
    dep_type: str = "blocks"


@dataclass(frozen=True)
class Bead:
    id: str
    title: str = ""
    description: str = ""
    design: str = ""
    acceptance: str = ""
    notes: str = ""
    status: str = "open"
    priority: int = 2
    issue_type: str = "task"
    assignee: str = ""
    labels: tuple[str, ...] = ()
    parent: str = ""
    metadata: dict[str, str] = field(default_factory=dict)
    dependencies: tuple[Dep, ...] = ()
    created_at: str = ""

    def _label_value(self, prefix: str) -> str | None:
        for label in self.labels:
            if label.startswith(prefix):
                return label[len(prefix) :]
        return None

    @property
    def loop(self) -> str | None:
        """The ``loop:<state>`` value, or None for a bead forge has not touched."""
        return self._label_value(LOOP)

    @property
    def round(self) -> int:
        value = self._label_value(ROUND)
        return int(value) if value and value.isdigit() else 0

    @property
    def tier(self) -> str | None:
        return self._label_value(TIER)

    @property
    def is_epic(self) -> bool:
        return self.issue_type == "epic"

    @property
    def open_blockers(self) -> tuple[Dep, ...]:
        return tuple(
            d for d in self.dependencies if d.dep_type == "blocks" and d.status != "closed"
        )

    def spec(self) -> str:
        """Description, design and acceptance criteria as one text."""
        parts = [f"## {self.title}"]
        for heading, text in (
            ("Description", self.description),
            ("Design", self.design),
            ("Acceptance criteria", self.acceptance),
        ):
            if text.strip():
                parts.append(f"### {heading}\n{text.strip()}")
        return "\n\n".join(parts)


@dataclass(frozen=True)
class Update:
    """One atomic change to a bead. Unset fields are left alone."""

    assignee: str | None = None
    status: str | None = None
    add_labels: tuple[str, ...] = ()
    remove_labels: tuple[str, ...] = ()
    note: str | None = None
    if_assignee: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)
    title: str | None = None
    description: str | None = None
    design: str | None = None
    acceptance: str | None = None
    priority: int | None = None

    def is_empty(self) -> bool:
        return self == Update() or self == Update(if_assignee=self.if_assignee)


class Tracker(Protocol):
    def show(self, bead_id: str) -> Bead: ...

    def list(
        self,
        *,
        statuses: Sequence[str] = OPEN_STATUSES,
        assignee: str | None = None,
        labels: Sequence[str] = (),
        parent: str | None = None,
    ) -> list[Bead]: ...

    def ready_ids(self) -> set[str]:
        """Ids of open beads with no open blocker."""
        ...

    def update(self, bead_id: str, change: Update) -> Bead: ...

    def create(
        self,
        title: str,
        *,
        issue_type: str = "task",
        description: str = "",
        design: str = "",
        acceptance: str = "",
        labels: Sequence[str] = (),
        parent: str = "",
        assignee: str = "",
        priority: int = 2,
        blocked_by: Sequence[str] = (),
        metadata: dict[str, str] | None = None,
    ) -> Bead: ...

    def add_dep(self, bead_id: str, blocker_id: str) -> None: ...

    def change_token(self) -> float:
        """A number that changes when the database may have changed."""
        ...


def bead_from_json(row: dict[str, Any]) -> Bead:
    deps = tuple(
        Dep(
            id=str(d.get("id", "")),
            status=str(d.get("status", "open")),
            labels=tuple(d.get("labels") or ()),
            dep_type=str(d.get("dependency_type", "blocks")),
        )
        for d in row.get("dependencies") or ()
        if isinstance(d, dict)
    )
    metadata = row.get("metadata") or {}
    return Bead(
        id=str(row["id"]),
        title=str(row.get("title", "")),
        description=str(row.get("description", "")),
        design=str(row.get("design", "")),
        acceptance=str(row.get("acceptance_criteria", "")),
        notes=str(row.get("notes", "")),
        status=str(row.get("status", "open")),
        priority=int(row.get("priority", 2)),
        issue_type=str(row.get("issue_type", "task")),
        assignee=str(row.get("assignee", "") or ""),
        labels=tuple(row.get("labels") or ()),
        parent=str(row.get("parent", "") or ""),
        metadata={str(k): str(v) for k, v in metadata.items()}
        if isinstance(metadata, dict)
        else {},
        dependencies=deps,
        created_at=str(row.get("created_at", "")),
    )


def sort_key(bead: Bead) -> tuple[int, str, str]:
    """Priority first (0 is highest), then oldest, then id."""
    return (bead.priority, bead.created_at, bead.id)


_NOT_FOUND = ("not found", "no issues found", "no issue found")
_PERMANENT = (
    "cannot reassign",
    "invalid ",
    " required",
    "unknown flag",
    "unknown command",
    "unknown shorthand",
    "if any flags in the group",
    "accepts ",
)


class BdTracker:
    """Drives the ``bd`` CLI in the primary checkout.

    bd's embedded database allows one writer. A call that fails for any reason
    other than "not found" or a stale guard is retried with back-off; after the
    last try a read raises ``TrackerBusy`` so callers can tell "bd is down"
    from "there is no work".
    """

    def __init__(
        self,
        cwd: Path,
        *,
        actor: str = "forge",
        bd: str = "bd",
        retries: int = 4,
        backoff: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cwd = cwd
        self.actor = actor
        self.bd = bd
        self.retries = retries
        self.backoff = backoff
        self._sleep = sleep

    # ---- plumbing --------------------------------------------------------
    def _run(self, args: Sequence[str], actor: str = "") -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["BEADS_ACTOR"] = actor or self.actor
        env.pop("BD_LAST_TOUCHED_FALLBACK", None)
        return subprocess.run(
            [self.bd, *args],
            cwd=self.cwd,
            env=env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )

    def _call(self, args: Sequence[str], actor: str = "") -> str:
        last = ""
        for attempt in range(self.retries):
            try:
                proc = self._run(args, actor)
            except FileNotFoundError:
                raise TrackerError(f"{self.bd} is not installed or not on PATH") from None
            if proc.returncode == 0:
                return proc.stdout
            last = (proc.stderr or proc.stdout).strip()
            if proc.returncode == 13:
                raise StaleGuard(last)
            lowered = last.lower()
            if any(text in lowered for text in _NOT_FOUND):
                raise NotFound(last)
            if any(text in lowered for text in _PERMANENT):
                # bd understood the request and refused it; a retry cannot help.
                raise TrackerError(f"bd {args[0]} refused: {last}")
            if attempt + 1 < self.retries:
                self._sleep(self.backoff * (attempt + 1))
        raise TrackerBusy(f"bd {' '.join(args[:2])} failed after {self.retries} tries: {last}")

    def _json(self, args: Sequence[str]) -> Any:
        out = self._call([*args, "--json"])
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            raise TrackerError(f"bd {args[0]} did not print JSON: {out[:200]!r}") from None

    # ---- Tracker ------------------------------------------------------------
    def show(self, bead_id: str) -> Bead:
        rows = self._json(["show", bead_id])
        if not isinstance(rows, list) or not rows:
            raise NotFound(f"{bead_id} not found")
        return bead_from_json(rows[0])

    def list(
        self,
        *,
        statuses: Sequence[str] = OPEN_STATUSES,
        assignee: str | None = None,
        labels: Sequence[str] = (),
        parent: str | None = None,
    ) -> list[Bead]:
        args = ["list", "--flat", "-n", "0", "--status", ",".join(statuses)]
        if "closed" in statuses:
            args.append("--all")
        if assignee:
            args += ["--assignee", assignee]
        for label in labels:
            args += ["--label", label]
        if parent:
            args += ["--parent", parent]
        rows = self._json(args) or []
        beads = [bead_from_json(r) for r in rows if r.get("issue_type") != "event"]
        return sorted(beads, key=sort_key)

    def ready_ids(self) -> set[str]:
        rows = self._json(["ready", "-n", "0"]) or []
        return {str(r["id"]) for r in rows}

    def update(self, bead_id: str, change: Update) -> Bead:
        args = ["update", bead_id]
        if change.assignee is not None:
            args += ["--assignee", change.assignee]
        if change.status is not None:
            args += ["--status", change.status]
        for label in change.remove_labels:
            args += ["--remove-label", label]
        for label in change.add_labels:
            args += ["--add-label", label]
        if change.note:
            args += ["--append-notes", change.note]
        if change.if_assignee is not None:
            args += ["--if-assignee", change.if_assignee]
        for key, value in change.metadata.items():
            args += ["--set-metadata", f"{key}={value}"]
        if change.title is not None:
            args += ["--title", change.title]
        if change.description is not None:
            args += ["--description", change.description]
        if change.design is not None:
            args += ["--design", change.design]
        if change.acceptance is not None:
            args += ["--acceptance", change.acceptance]
        if change.priority is not None:
            args += ["--priority", str(change.priority)]
        if len(args) > 2 and not change.is_empty():
            # bd lets only the current holder reassign an in-progress bead, so a
            # guarded reassignment runs as the holder named in the guard.
            holder = change.if_assignee if change.assignee is not None else ""
            self._call(args, actor=holder or "")
        return self.show(bead_id)

    def create(
        self,
        title: str,
        *,
        issue_type: str = "task",
        description: str = "",
        design: str = "",
        acceptance: str = "",
        labels: Sequence[str] = (),
        parent: str = "",
        assignee: str = "",
        priority: int = 2,
        blocked_by: Sequence[str] = (),
        metadata: dict[str, str] | None = None,
    ) -> Bead:
        args = ["create", "--title", title, "--silent", "--type", issue_type]
        args += ["--priority", str(priority)]
        if description:
            args += ["--description", description]
        if design:
            args += ["--design", design]
        if acceptance:
            args += ["--acceptance", acceptance]
        if labels:
            args += ["--labels", ",".join(labels)]
        if parent:
            args += ["--parent", parent, "--no-inherit-labels"]
        if assignee:
            args += ["--assignee", assignee]
        if blocked_by:
            args += ["--deps", ",".join(f"blocked-by:{b}" for b in blocked_by)]
        if metadata:
            args += ["--metadata", json.dumps(metadata)]
        bead_id = self._call(args).strip().splitlines()[-1].strip()
        return self.show(bead_id)

    def add_dep(self, bead_id: str, blocker_id: str) -> None:
        self._call(["dep", "add", bead_id, blocker_id])

    def change_token(self) -> float:
        return db_mtime(self.cwd / ".beads")


def db_mtime(beads_dir: Path) -> float:
    """The newest modification time among bd's database files.

    A write always touches these; a read touches some of them too, which only
    costs the dispatcher one extra look.
    """
    newest = 0.0
    candidates: list[Path] = [beads_dir / "last-touched", beads_dir / "issues.jsonl"]
    embedded = beads_dir / "embeddeddolt"
    if embedded.is_dir():
        for db in embedded.iterdir():
            candidates.append(db / ".dolt" / "noms" / "manifest")
            candidates.append(db / ".dolt" / "noms" / "journal.idx")
    for path in candidates:
        try:
            newest = max(newest, path.stat().st_mtime)
        except OSError:
            continue
    return newest


def labels_with(labels: Iterable[str], prefix: str) -> tuple[str, ...]:
    return tuple(label for label in labels if label.startswith(prefix))
