"""A fake ``bd`` that follows the part of the CLI contract forge uses.

It keeps its beads in a JSON file (``$FAKE_BD_DB``, or ``.beads/fake.json``
under the cwd) through ``forge.testing.MemoryTracker``. The contract test in
``test_tracker_contract.py`` runs the same checks against this and the real
``bd``, which keeps the fake honest.

Failure injection: if ``$FAKE_BD_FAIL`` names a file holding a number N > 0,
the call fails with a lock error and the number is decreased.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

from forge.beads import Bead, NotFound, StaleGuard, Update
from forge.testing import MemoryTracker


def _row(bead: Bead) -> dict:
    row = asdict(bead)
    row["acceptance_criteria"] = row.pop("acceptance")
    row["labels"] = list(bead.labels)
    row["dependencies"] = [
        {"id": d.id, "status": d.status, "labels": list(d.labels), "dependency_type": d.dep_type}
        for d in bead.dependencies
    ]
    if not bead.parent:
        row.pop("parent")
    return row


def _take(args: list[str], flag: str, default: str | None = None) -> str | None:
    """Remove ``flag VALUE`` (or ``flag=VALUE``) from args and return VALUE."""
    for i, a in enumerate(args):
        if a == flag:
            value = args[i + 1]
            del args[i : i + 2]
            return value
        if a.startswith(flag + "="):
            del args[i]
            return a.split("=", 1)[1]
    return default


def _take_all(args: list[str], flag: str) -> list[str]:
    values = []
    while (v := _take(args, flag)) is not None:
        values.append(v)
    return values


def _flag(args: list[str], flag: str) -> bool:
    if flag in args:
        args.remove(flag)
        return True
    return False


def main(argv: list[str]) -> int:
    fail_file = os.environ.get("FAKE_BD_FAIL")
    if fail_file and Path(fail_file).exists():
        left = int(Path(fail_file).read_text().strip() or 0)
        if left > 0:
            Path(fail_file).write_text(str(left - 1))
            print("Error: database is locked by another bd process", file=sys.stderr)
            return 1
    db = Path(os.environ.get("FAKE_BD_DB") or Path.cwd() / ".beads" / "fake.json")
    db.parent.mkdir(parents=True, exist_ok=True)
    prefix = os.environ.get("FAKE_BD_PREFIX", "tst")
    tracker = MemoryTracker(prefix=prefix, path=db)
    args = list(argv)
    as_json = _flag(args, "--json")
    if not args:
        print("usage: bd <command>", file=sys.stderr)
        return 1
    cmd, args = args[0], args[1:]
    try:
        if cmd == "show":
            bead = tracker.show(args[0])
            print(json.dumps([_row(bead)]))
        elif cmd in ("list", "ready"):
            _flag(args, "--flat")
            _flag(args, "--all")
            _take(args, "-n")
            statuses = (_take(args, "--status") or "open,in_progress").split(",")
            assignee = _take(args, "--assignee")
            labels = _take_all(args, "--label")
            parent = _take(args, "--parent")
            if cmd == "ready":
                ready = tracker.ready_ids()
                beads = [b for b in tracker.list(statuses=("open",)) if b.id in ready]
            else:
                beads = tracker.list(
                    statuses=statuses, assignee=assignee, labels=labels, parent=parent
                )
            print(json.dumps([_row(b) for b in beads]))
        elif cmd == "update":
            bead_id = args.pop(0)
            _flag(args, "--force")
            metadata = dict(kv.split("=", 1) for kv in _take_all(args, "--set-metadata"))
            priority = _take(args, "--priority")
            change = Update(
                assignee=_take(args, "--assignee"),
                status=_take(args, "--status"),
                remove_labels=tuple(_take_all(args, "--remove-label")),
                add_labels=tuple(_take_all(args, "--add-label")),
                note=_take(args, "--append-notes"),
                if_assignee=_take(args, "--if-assignee"),
                metadata=metadata,
                title=_take(args, "--title"),
                description=_take(args, "--description"),
                design=_take(args, "--design"),
                acceptance=_take(args, "--acceptance"),
                priority=int(priority) if priority is not None else None,
            )
            if args:
                print(f"Error: unknown flag: {args[0]}", file=sys.stderr)
                return 1
            # The real bd lets only the holder reassign an in-progress bead.
            current = tracker.show(bead_id)
            actor = os.environ.get("BEADS_ACTOR", "")
            if (
                change.assignee is not None
                and change.assignee != current.assignee
                and current.status == "in_progress"
                and current.assignee
                and current.assignee != actor
            ):
                print(
                    f'cannot reassign {bead_id}: held by "{current.assignee}" (in_progress)',
                    file=sys.stderr,
                )
                return 1
            tracker.update(bead_id, change)
            print(f"✓ Updated issue: {bead_id}")
        elif cmd == "create":
            title = _take(args, "--title") or ""
            if not title:
                print("Error: title required", file=sys.stderr)
                return 1
            _flag(args, "--silent")
            _flag(args, "--no-inherit-labels")
            labels = [x for x in (_take(args, "--labels") or "").split(",") if x]
            deps = [x for x in (_take(args, "--deps") or "").split(",") if x]
            metadata = json.loads(_take(args, "--metadata") or "{}")
            bead = tracker.create(
                title,
                issue_type=_take(args, "--type") or "task",
                description=_take(args, "--description") or "",
                design=_take(args, "--design") or "",
                acceptance=_take(args, "--acceptance") or "",
                labels=labels,
                parent=_take(args, "--parent") or "",
                assignee=_take(args, "--assignee") or "",
                priority=int(_take(args, "--priority") or 2),
                blocked_by=[d.removeprefix("blocked-by:") for d in deps],
                metadata=metadata,
            )
            if args:
                print(f"Error: unknown flag: {args[0]}", file=sys.stderr)
                return 1
            print(bead.id)
        elif cmd == "dep" and args[:1] == ["add"]:
            tracker.add_dep(args[1], args[2])
            print("✓ Added dependency")
        else:
            print(f"Error: unknown command {cmd}", file=sys.stderr)
            return 1
        (db.parent / "last-touched").write_text(cmd)
    except NotFound as exc:
        print(f'Error resolving: no issue found matching "{exc}"', file=sys.stderr)
        if as_json:
            print(json.dumps({"error": "no issues found matching the provided IDs"}))
        return 1
    except StaleGuard as exc:
        print(f"Error updating: {exc}", file=sys.stderr)
        return 13
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
