"""Test doubles that follow the same contracts as the real things.

``MemoryTracker`` implements ``Tracker`` in memory, optionally saved to a JSON
file so that several processes (the dispatcher, and the ``forge`` commands that
fake engines run) see the same beads. ``tests/fakes/bd`` is a fake ``bd``
binary built on it, and a contract test runs the same checks against the real
``bd``.
"""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from forge.beads import (
    OPEN_STATUSES,
    Bead,
    Dep,
    NotFound,
    StaleGuard,
    TrackerError,
    Update,
    sort_key,
)


class MemoryTracker:
    def __init__(
        self, prefix: str = "tst", path: Path | None = None, *, actor: str = "forge"
    ) -> None:
        self.prefix = prefix
        self.path = path
        self.actor = actor
        self._beads: dict[str, Bead] = {}
        self._deps: dict[str, list[str]] = {}
        self._counter = 0
        self._children: dict[str, int] = {}
        self._tick = 0.0
        self.writes = 0  # how many changing calls were made (for tests)
        if path and path.exists():
            self._load()

    # ---- persistence ---------------------------------------------------
    def _load(self) -> None:
        assert self.path
        data = json.loads(self.path.read_text() or "{}")
        self._beads = {}
        for row in data.get("beads", []):
            row["labels"] = tuple(row.get("labels", ()))
            row["dependencies"] = ()
            self._beads[row["id"]] = Bead(**row)
        self._deps = data.get("deps", {})
        self._counter = data.get("counter", 0)
        self._children = data.get("children", {})
        self._tick = data.get("tick", 0.0)

    def _save(self) -> None:
        self.writes += 1
        self._tick += 1
        if not self.path:
            return
        rows = []
        for bead in self._beads.values():
            row = asdict(bead)
            row.pop("dependencies")
            rows.append(row)
        data = {
            "beads": rows,
            "deps": self._deps,
            "counter": self._counter,
            "children": self._children,
            "tick": self._tick,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        os.replace(tmp, self.path)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Reload, run, and save under a file lock when file-backed."""
        if not self.path:
            yield
            return
        lock = self.path.with_suffix(".lock")
        with lock.open("w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            if self.path.exists():
                self._load()
            yield

    # ---- helpers -----------------------------------------------------------
    def _with_deps(self, bead: Bead) -> Bead:
        deps = tuple(
            Dep(id=b, status=self._beads[b].status, labels=self._beads[b].labels)
            for b in self._deps.get(bead.id, [])
            if b in self._beads
        )
        return replace(bead, dependencies=deps)

    def _get(self, bead_id: str) -> Bead:
        try:
            return self._beads[bead_id]
        except KeyError:
            raise NotFound(f"Issue {bead_id} not found") from None

    # ---- Tracker -----------------------------------------------------------
    def show(self, bead_id: str) -> Bead:
        with self._locked():
            return self._with_deps(self._get(bead_id))

    def list(
        self,
        *,
        statuses: Sequence[str] = OPEN_STATUSES,
        assignee: str | None = None,
        labels: Sequence[str] = (),
        parent: str | None = None,
    ) -> list[Bead]:
        with self._locked():
            out = []
            for bead in self._beads.values():
                if bead.status not in statuses:
                    continue
                if assignee and bead.assignee != assignee:
                    continue
                if any(label not in bead.labels for label in labels):
                    continue
                if parent and bead.parent != parent:
                    continue
                out.append(self._with_deps(bead))
            return sorted(out, key=sort_key)

    def ready_ids(self) -> set[str]:
        with self._locked():
            return {
                b.id
                for b in self._beads.values()
                if b.status == "open" and not self._with_deps(b).open_blockers
            }

    def update(self, bead_id: str, change: Update) -> Bead:
        with self._locked():
            bead = self._get(bead_id)
            if change.if_assignee is not None and bead.assignee != change.if_assignee:
                raise StaleGuard(
                    f'assignee mismatch: {bead_id} is held by "{bead.assignee}", '
                    f'expected "{change.if_assignee}"'
                )
            # Like the real bd: only the holder may reassign an in-progress bead.
            # A guarded update runs as the holder named in the guard.
            acting = change.if_assignee if change.if_assignee is not None else self.actor
            if (
                change.assignee is not None
                and change.assignee != bead.assignee
                and bead.status == "in_progress"
                and bead.assignee
                and bead.assignee != acting
            ):
                raise TrackerError(
                    f'bd update refused: cannot reassign {bead_id}: held by "{bead.assignee}" '
                    "(in_progress)"
                )
            labels = [x for x in bead.labels if x not in change.remove_labels]
            for label in change.add_labels:
                if label not in labels:
                    labels.append(label)
            fields: dict[str, Any] = {"labels": tuple(sorted(labels))}
            if change.assignee is not None:
                fields["assignee"] = change.assignee
            if change.status is not None:
                fields["status"] = change.status
            if change.note:
                fields["notes"] = f"{bead.notes}\n{change.note}" if bead.notes else change.note
            if change.metadata:
                fields["metadata"] = {**bead.metadata, **change.metadata}
            for name in ("title", "description", "design", "acceptance", "priority"):
                value = getattr(change, name)
                if value is not None:
                    fields[name] = value
            self._beads[bead_id] = replace(bead, **fields)
            if not change.is_empty():
                self._save()
            return self._with_deps(self._beads[bead_id])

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
        with self._locked():
            if parent:
                self._get(parent)
                n = self._children.get(parent, 0) + 1
                self._children[parent] = n
                bead_id = f"{parent}.{n}"
            else:
                self._counter += 1
                bead_id = f"{self.prefix}-{self._counter:03d}"
            bead = Bead(
                id=bead_id,
                title=title,
                description=description,
                design=design,
                acceptance=acceptance,
                issue_type=issue_type,
                assignee=assignee,
                labels=tuple(sorted(labels)),
                parent=parent,
                priority=priority,
                metadata=dict(metadata or {}),
                created_at=f"2026-01-01T00:00:{self._counter + sum(self._children.values()):02d}Z",
            )
            self._beads[bead_id] = bead
            for blocker in blocked_by:
                self._get(blocker)
                self._deps.setdefault(bead_id, []).append(blocker)
            self._save()
            return self._with_deps(bead)

    def add_dep(self, bead_id: str, blocker_id: str) -> None:
        with self._locked():
            self._get(bead_id)
            self._get(blocker_id)
            deps = self._deps.setdefault(bead_id, [])
            if blocker_id not in deps:
                deps.append(blocker_id)
            self._save()

    def change_token(self) -> float:
        if self.path:
            try:
                return self.path.stat().st_mtime
            except OSError:
                return 0.0
        return self._tick
