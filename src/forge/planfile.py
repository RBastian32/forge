"""``forge plan apply <file>``: create the tasks of a spec from one file.

The step from an idea to a spec (the forge-spec skill) ends with a file that
lists the tasks. This command turns it into beads. The whole file is checked
first, with the same spec check ``forge assign`` uses, so a mistake creates
nothing; and what was created is remembered, so a second run creates nothing
twice and a task added later is the only new one.

The file::

    {
      "spec": "docs/spec/activity.md",
      "tasks": [
        {
          "key": "steps",
          "title": "core: count steps",
          "description": "What to build and why. Supported: ...",
          "acceptance": ["After 10 peaks the count is 10", "LOOK: the page reads well"],
          "tier": "standard",
          "depends_on": []
        }
      ]
    }

``acceptance`` and ``description`` may be one text or a list. A list of
criteria is numbered, unless its items are numbered already.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from forge import speccheck
from forge.api import Project, Result
from forge.beads import Bead, NotFound
from forge.config import TIERS
from forge.planner import PlanError, _check_order
from forge.records import read_json, write_json_atomic

_NUMBER = re.compile(r"^\s*\d+[.)]\s")


def _text(value: Any, *, numbered: bool = False) -> str:
    """One text from a text or a list of texts."""
    if isinstance(value, str):
        return value.strip()
    if not isinstance(value, list):
        return ""
    items = [str(item).strip() for item in value if str(item).strip()]
    if not numbered:
        return "\n\n".join(items)
    if any(_NUMBER.match(item) for item in items):
        return "\n".join(items)
    return "\n".join(f"{n}. {item}" for n, item in enumerate(items, 1))


def read(path: Path) -> tuple[list[dict[str, Any]], str] | str:
    """The file's tasks in a tidy form and the spec file it names, or what is
    wrong with the file."""
    from forge.engines.base import extract_json

    try:
        data = extract_json(path.read_text())
    except OSError as exc:
        return f"{path} cannot be read: {exc.strerror or exc}"
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        return f'{path.name} is not a plan: expected a JSON object with a list "tasks".'
    tasks = []
    for index, item in enumerate(data["tasks"]):
        if not isinstance(item, dict):
            return f"{path.name}: tasks[{index}] is not an object."
        depends = item.get("depends_on") or []
        if not isinstance(depends, list):
            return f"{path.name}: tasks[{index}].depends_on is not a list of keys."
        tasks.append(
            {
                "key": str(item.get("key") or "").strip(),
                "title": str(item.get("title") or "").strip(),
                "description": _text(item.get("description")),
                "design": _text(item.get("design")),
                "acceptance": _text(item.get("acceptance"), numbered=True),
                "tier": str(item.get("tier") or "").strip(),
                "depends_on": [str(d) for d in depends],
            }
        )
    return tasks, str(data.get("spec") or "").strip()


def problems_of(tasks: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """Everything that is wrong (nothing is created then), and the warnings."""
    problems: list[str] = []
    warnings: list[str] = []
    if not tasks:
        return ["The file has no tasks."], []
    keys: set[str] = set()
    for index, task in enumerate(tasks):
        name = task["key"] or f"tasks[{index}]"
        if not task["key"]:
            problems.append(f"{name}: key: required (a short name the other tasks refer to)")
        elif task["key"] in keys:
            problems.append(f"{name}: key: '{task['key']}' is used twice")
        keys.add(task["key"])
        for field in ("title", "description", "acceptance"):
            if not task[field]:
                problems.append(f"{name}: {field}: required")
        if task["tier"] not in TIERS:
            problems.append(f"{name}: tier: must be one of {', '.join(TIERS)}")
    for task in tasks:
        for dep in task["depends_on"]:
            if dep not in keys:
                problems.append(f"{task['key']}: depends on '{dep}', which is not a key here")
            elif dep == task["key"]:
                problems.append(f"{task['key']}: depends on itself")
    if problems:
        return problems, []
    try:
        _check_order(tasks)
    except PlanError as exc:
        return [str(exc)], []
    for task in tasks:
        report = speccheck.check(_as_bead(task))
        problems += [f"{task['key']}: {p}" for p in report.problems]
        warnings += [f"{task['key']}: {w}" for w in report.warnings]
    return problems, warnings


def _as_bead(task: dict[str, Any]) -> Bead:
    return Bead(
        id=task["key"],
        title=task["title"],
        description=task["description"],
        design=task["design"],
        acceptance=task["acceptance"],
        labels=(f"tier:{task['tier']}",),
    )


def _ledger(project: Project) -> Path:
    return project.cfg.state_dir / "applied-plans.json"


def _name(project: Project, path: Path) -> str:
    """What a file is remembered by: its place in the project, else its full path."""
    full = path.resolve()
    try:
        return str(full.relative_to(project.cfg.primary.resolve()))
    except ValueError:
        return str(full)


def _existing(project: Project, name: str) -> dict[str, str]:
    """The tasks of this file that were created before and are still there."""
    saved = read_json(_ledger(project))
    made = (saved or {}).get(name) if isinstance(saved, dict) else None
    found: dict[str, str] = {}
    for key, bead_id in (made or {}).items():
        try:
            project.tracker.show(str(bead_id))
        except NotFound:
            continue
        found[str(key)] = str(bead_id)
    return found


def _remember(project: Project, name: str, made: dict[str, str]) -> None:
    saved = read_json(_ledger(project))
    data = saved if isinstance(saved, dict) else {}
    data[name] = made
    write_json_atomic(_ledger(project), data)


def _line(task: dict[str, Any]) -> str:
    criteria = speccheck.count_criteria(task["acceptance"])
    look = len(speccheck.look_items(task["acceptance"]))
    parts = [task["tier"], f"{criteria} criteria"]
    if look:
        parts.append(f"{look} for you to look at")
    if task["depends_on"]:
        parts.append("after " + ", ".join(task["depends_on"]))
    return f"{task['key']}: {task['title']}  ({'; '.join(parts)})"


def apply(project: Project, path: Path, *, dry_run: bool = False, assign: bool = False) -> Result:
    cfg = project.cfg
    found = read(path)
    if isinstance(found, str):
        return Result.fail(found, 2)
    tasks, spec = found
    problems, warnings = problems_of(tasks)
    if spec and not (cfg.primary / spec).is_file():
        problems.append(f"spec: {spec} is not a file in this project")
    if problems:
        listing = "\n".join(f"  - {p}" for p in problems)
        return Result.fail(
            f"{path.name} has {len(problems)} thing(s) to put right; nothing was created:\n"
            f"{listing}",
            2,
            problems=problems,
        )
    ordered = _check_order(tasks)
    name = _name(project, path)
    existing = _existing(project, name)
    todo = [t for t in ordered if t["key"] not in existing]
    noted = "\nFor you to check:\n" + "\n".join(f"  - {w}" for w in warnings) if warnings else ""
    if dry_run:
        head = f"Would create {len(todo)} task(s) from {path.name}"
        if existing:
            head += f" ({len(existing)} exist already and are left as they are)"
        listing = "\n".join(f"  {_line(t)}" for t in todo)
        return Result(
            True,
            f"{head}:\n{listing}{noted}" if todo else f"{head}.{noted}",
            data={"would_create": [t["key"] for t in todo], "existing": existing},
        )
    made = dict(existing)
    created: dict[str, str] = {}
    for task in todo:
        description = task["description"]
        if spec and spec not in description:
            description += f"\n\nThe specification this task belongs to: `{spec}`."
        bead = project.tracker.create(
            task["title"],
            description=description,
            design=task["design"],
            acceptance=task["acceptance"],
            labels=[f"tier:{task['tier']}"],
            blocked_by=[made[d] for d in task["depends_on"]],
        )
        made[task["key"]] = created[task["key"]] = bead.id
        _remember(project, name, made)  # at once: an interrupted run goes on from here
    assigned: list[str] = []
    if assign:
        for bead_id in created.values():
            if speccheck.assign(project, bead_id).ok:
                assigned.append(bead_id)
    if not created:
        text = (
            f"{path.name}: nothing new. All {len(existing)} task(s) exist already and are left "
            "as they are (a change to a task in the file is not carried over)."
        )
    else:
        ids = ", ".join(f"{bead_id} ({key})" for key, bead_id in created.items())
        text = f"Created {len(created)} task(s) from {path.name}: {ids}."
        if existing:
            text += f" {len(existing)} existed already."
        if assigned:
            text += f" Assigned {len(assigned)} to {cfg.agents.coder}."
            text += " Read them against the plan before a long run: forge lead check"
        else:
            text += (
                " Next: forge lead check (reads them against the plan), then forge assign <id> "
                "for each, or this command again with --assign."
            )
    return Result(
        True,
        text + noted,
        data={"created": created, "existing": existing, "warnings": warnings},
    )
