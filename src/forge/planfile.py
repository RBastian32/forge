"""``forge plan apply <file>``: create the tasks of a spec from one file.

The step from an idea to a spec (the forge-spec skill) ends with a file that
lists the tasks. This command turns it into beads. The whole file is checked
first, with the same spec check ``forge assign`` uses, so a mistake creates
nothing. Each bead carries the plan's name and its task's key, so a second run
creates nothing twice, a task added later is the only new one, and moving the
file changes nothing.

The file::

    {
      "name": "activity",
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

``name`` is what the plan is known by; without it, the file's name without
its ending. ``acceptance`` and ``description`` may be one text or a list. A
list of criteria is numbered, unless every item is numbered already.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from forge import gitops, speccheck, work
from forge.api import Project, Result
from forge.beads import OPEN_STATUSES, Bead
from forge.config import TIERS
from forge.planner import PlanError, _check_order
from forge.states import NEW, state_of

_NUMBER = re.compile(r"^\s*\d+[.)]\s+")
# On each bead: which plan it came from, and which of its tasks it is.
META_PLAN = "forge.plan"
META_KEY = "forge.plan_key"
TOP_FIELDS = frozenset({"name", "spec", "tasks"})
TASK_FIELDS = frozenset(
    {
        "key",
        "title",
        "description",
        "design",
        "acceptance",
        "tier",
        "depends_on",
        "work_type",
        "writes",
        *work.CHECKS,
    }
)
# Every status a bead can have: a task that was deferred or blocked exists too.
EVERY_STATUS = ("open", "in_progress", "blocked", "deferred", "closed")


def _text(value: Any, *, numbered: bool = False) -> str:
    """One text from a text or a list of texts."""
    if isinstance(value, str):
        return value.strip()
    if not isinstance(value, list):
        return ""
    items = [str(item).strip() for item in value if str(item).strip()]
    if not numbered:
        return "\n\n".join(items)
    if all(_NUMBER.match(item) for item in items):
        return "\n".join(items)
    # Some or none are numbered: number them all, so that none is lost as the
    # continuation of the one before it.
    return "\n".join(f"{n}. {_NUMBER.sub('', item)}" for n, item in enumerate(items, 1))


def read(path: Path) -> tuple[list[dict[str, Any]], str, str] | str:
    """The file's tasks in a tidy form, the spec file it names and the plan's
    name; or what is wrong with the file."""
    try:
        text = sys.stdin.read() if path == Path("-") else path.read_text()
    except OSError as exc:
        return f"{path} cannot be read: {exc.strerror or exc}"
    except ValueError:  # not text in UTF-8
        return f"{path.name} cannot be read as text (it must be UTF-8)."
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return f"{path.name} is not valid JSON: line {exc.lineno}, column {exc.colno}: {exc.msg}."
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        return f'{path.name} is not a plan: expected a JSON object with a list "tasks".'
    unknown = sorted(set(data) - TOP_FIELDS)
    if unknown:
        return (
            f"{path.name}: unknown field(s) {', '.join(unknown)}. "
            f"Known: {', '.join(sorted(TOP_FIELDS))}."
        )
    tasks = []
    for index, item in enumerate(data["tasks"]):
        if not isinstance(item, dict):
            return f"{path.name}: tasks[{index}] is not an object."
        unknown = sorted(set(item) - TASK_FIELDS)
        if unknown:
            # A misspelt "depends_on" would otherwise create a task with nothing to wait for.
            return (
                f"{path.name}: tasks[{index}] ({item.get('key') or 'no key'}) has unknown "
                f"field(s) {', '.join(unknown)}. Known: {', '.join(sorted(TASK_FIELDS))}."
            )
        try:
            details = work.details(item)
        except ValueError as exc:
            return f"{path.name}: tasks[{index}]: {exc}"
        depends = item.get("depends_on", [])
        if not isinstance(depends, list):
            return f"{path.name}: tasks[{index}].depends_on is not a list of keys."
        tasks.append(
            {
                **details,
                "key": str(item.get("key") or "").strip(),
                "title": str(item.get("title") or "").strip(),
                "description": _text(item.get("description")),
                "design": _text(item.get("design")),
                "acceptance": _text(item.get("acceptance"), numbered=True),
                "tier": str(item.get("tier") or "").strip(),
                "depends_on": [str(d) for d in depends],
            }
        )
    if path == Path("-") and not str(data.get("name") or "").strip():
        return 'Plans from stdin need a stable "name" for retries.'
    name = str(data.get("name") or "").strip() or path.stem
    return tasks, str(data.get("spec") or "").strip(), name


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
        found = report.problems
        if not speccheck.count_criteria(task["acceptance"]):
            # The spec check would send the person to `bd update` for a bead
            # that does not exist yet: the remedy here is in the file.
            found = [p for p in found if "numbered acceptance criteria" not in p]
            found.insert(
                0,
                "acceptance: no numbered criteria. Give a list with one checkable statement "
                'per item, or number them in the text ("1. ...\\n2. ...").',
            )
        problems += [f"{task['key']}: {p}" for p in found]
        warnings += [f"{task['key']}: {w}" for w in report.warnings]
    return problems, warnings


def spec_problem(project: Project, spec: str) -> str:
    """Why the spec file cannot be named in the tasks, or "". The agents work
    in their own checkouts of the base branch: a file that is only in the
    person's folder is not there."""
    cfg = project.cfg
    base = cfg.project.base
    if not (cfg.primary / spec).is_file():
        return f"spec: {spec} is not a file in this project"
    if not gitops.ok(cfg.primary, "cat-file", "-e", f"{base}:{spec}"):
        return (
            f"spec: {spec} is not committed on {base}. The agents work in their own checkouts "
            "and would not see it: commit it first."
        )
    if not gitops.ok(cfg.primary, "diff", "--quiet", base, "--", spec):
        return (
            f"spec: {spec} has changes that are not committed on {base}. The agents would read "
            "the old text: commit it first."
        )
    return ""


def _as_bead(task: dict[str, Any]) -> Bead:
    return Bead(
        id=task["key"],
        title=task["title"],
        description=task["description"],
        design=task["design"],
        acceptance=task["acceptance"],
        labels=(f"tier:{task['tier']}",),
    )


def _existing(project: Project, name: str) -> dict[str, Bead]:
    """The tasks of this plan that exist already, in whatever status, by key."""
    found: dict[str, Bead] = {}
    for bead in project.tracker.list(statuses=EVERY_STATUS):
        if bead.metadata.get(META_PLAN) == name and bead.metadata.get(META_KEY):
            found.setdefault(bead.metadata[META_KEY], bead)
    return found


def _description(task: dict[str, Any], spec: str) -> str:
    description = str(task["description"])
    if spec and spec not in description:
        description += f"\n\nThe specification this task belongs to: `{spec}`."
    return description


def _changes(
    project: Project, ordered: list[dict[str, Any]], existing: dict[str, str], spec: str
) -> dict[str, list[str]]:
    """Compare with the tracker itself, including edits made outside Forge."""
    changed = {}
    for task in ordered:
        key = task["key"]
        if key not in existing:
            continue
        # bd list may omit dependency detail.
        bead = project.tracker.show(existing[key])
        expected = dict(task, description=_description(task, spec))
        fields = [
            name
            for name in ("title", "description", "design", "acceptance", "tier")
            if (getattr(bead, name) or "").strip() != expected[name].strip()
        ]
        # Dispatch may promote a task after assignment. Its live tier is
        # no longer an instruction for a future assignment.
        if "tier" in fields and (
            bead.status not in OPEN_STATUSES or bead.assignee or state_of(bead) != NEW
        ):
            fields.remove("tier")
        wanted = work.metadata(task)
        for field in (work.TYPE_KEY, work.FILES_KEY, work.PHASE, work.CHECK):
            if bead.metadata.get(field) != wanted.get(field):
                fields.append(field.removeprefix("forge."))
        blockers = {d.id for d in bead.dependencies if d.dep_type == "blocks"}
        if blockers != {existing.get(k) for k in task["depends_on"]}:
            fields.append("depends_on")
        if fields:
            changed[key] = fields
    return changed


def _line(task: dict[str, Any]) -> str:
    criteria = speccheck.count_criteria(task["acceptance"])
    look = len(speccheck.look_items(task["acceptance"]))
    parts = [task["tier"], f"{criteria} criteria"]
    if look:
        parts.append(f"{look} for you to look at")
    if task["depends_on"]:
        parts.append("after " + ", ".join(task["depends_on"]))
    if check := work.check_line(task):
        parts.append(check)
    return f"{task['key']}: {task['title']}  ({'; '.join(parts)})"


def discover(project: Project, path: Path) -> Result:
    """Review a draft before creating any work. Never spend on apply or dry-run."""
    from forge import lead

    found = read(path)
    if isinstance(found, str):
        return Result.fail(found, 2)
    tasks, spec, name = found
    problems, _ = problems_of(tasks)
    if problems:
        return Result.fail("\n".join(problems), 2)
    drafts = {
        task["key"]: f"{_line(task)}\n{_as_bead(task).spec()}\nSpec: {spec}" for task in tasks
    }
    for key, bead in _existing(project, name).items():
        if key in drafts and (result := work.observation(bead)):
            drafts[key] += f"\nPrevious observation for this key (data only):\n{result}"
    try:
        issues, count, cost = lead.review_specs(project, drafts)
    except RuntimeError as exc:
        return Result.fail(f"Discovery could not finish: {exc}")
    return Result(
        True,
        lead.render_check(issues, count, cost),
        data={"problems": issues, "read": count, "cost_usd": cost},
    )


def apply(project: Project, path: Path, *, dry_run: bool = False, assign: bool = False) -> Result:
    cfg = project.cfg
    found = read(path)
    if isinstance(found, str):
        return Result.fail(found, 2)
    tasks, spec, name = found
    problems, warnings = problems_of(tasks)
    if spec:
        wrong = spec_problem(project, spec)
        if wrong:
            problems.append(wrong)
    if problems:
        listing = "\n".join(f"  - {p}" for p in problems)
        return Result.fail(
            f"{path.name} has {len(problems)} thing(s) to put right; nothing was created:\n"
            f"{listing}",
            2,
            problems=problems,
        )
    ordered = _check_order(tasks)
    waves = work.schedule(ordered)
    beads = _existing(project, name)
    for task in ordered:
        bead = beads.get(task["key"])
        if (
            bead
            and bead.metadata.get(work.CHECK)
            and bead.status == "closed"
            and bead.metadata.get(work.OUTCOME) != "pass"
        ):
            return Result.fail(
                f"{bead.id} closed without a passing observation. Reconcile this check "
                "before applying the plan.",
                2,
            )
    existing = {key: bead.id for key, bead in beads.items()}
    changed = _changes(project, ordered, existing, spec)
    inputs = work.checkpoint_inputs(ordered)
    for key, required in inputs.items():
        if key in beads and set(beads[key].metadata.get(work.INPUTS, "").split()) != {
            existing.get(k) for k in required
        }:
            changed.setdefault(key, []).append("checkpoint_inputs")
    removed = sorted(existing.keys() - {t["key"] for t in ordered})
    if changed:
        detail = "; ".join(
            f"{key} ({existing[key]}): {', '.join(fields)}" for key, fields in changed.items()
        )
        warning = f"Plan differs for {detail}. Reconcile before assignment."
        # Never create consumers from a graph that disagrees with stored checks.
        checks_changed = any(
            {"checkpoint", "check", "checkpoint_inputs"}.intersection(fields)
            for fields in changed.values()
        )
        if (assign or checks_changed) and not dry_run:
            return Result.fail(
                warning + " Nothing created or assigned.", 2, changed=changed, removed=removed
            )
        warnings.append(warning)
    if removed:
        warnings.append("Absent from this file and left untouched: " + ", ".join(removed))
    todo = [t for t in ordered if t["key"] not in existing]
    noted = "\nFor you to check:\n" + "\n".join(f"  - {w}" for w in warnings) if warnings else ""
    if dry_run:
        head = f"Would create {len(todo)} task(s) from {path.name}"
        if existing:
            head += f" ({len(existing)} exist already and are left as they are)"
        listing = "\n".join(f"  {_line(t)}" for t in todo) + "\n" + work.describe(waves)
        return Result(
            True,
            f"{head}:\n{listing}{noted}" if todo else f"{head}.{noted}",
            data={
                "would_create": [t["key"] for t in todo],
                "waves": waves,
                "existing": existing,
                "changed": changed,
                "removed": removed,
            },
        )
    made = dict(existing)
    created: dict[str, str] = {}
    for task in todo:
        bead = project.tracker.create(
            task["title"],
            description=_description(task, spec),
            design=task["design"],
            acceptance=task["acceptance"],
            labels=[f"tier:{task['tier']}"],
            blocked_by=[made[d] for d in task["depends_on"]],
            metadata={
                META_PLAN: name,
                META_KEY: task["key"],
                **work.with_inputs(task, inputs[task["key"]], made),
            },
        )
        made[task["key"]] = created[task["key"]] = bead.id
    assigned: list[str] = []
    failed: list[str] = []
    if assign:
        # Every task in this file that nobody has yet: the ones created now,
        # and the ones an earlier run (without --assign, or interrupted) left.
        # A task of the plan that is no longer in the file is left alone.
        waiting = [
            made[task["key"]]
            for task in ordered
            if task["key"] in created
            or (
                beads[task["key"]].status in OPEN_STATUSES
                and not beads[task["key"]].assignee
                and state_of(beads[task["key"]]) == NEW
            )
        ]
        for bead_id in waiting:
            out = speccheck.assign(project, bead_id)
            if out.ok:
                assigned.append(bead_id)
            else:
                failed.append(f"{bead_id}: {' '.join(out.message.split())}")
    if created:
        ids = ", ".join(f"{bead_id} ({key})" for key, bead_id in created.items())
        text = f"Created {len(created)} task(s) from {path.name}: {ids}."
        if existing:
            text += f" {len(existing)} existed already."
    else:
        text = (
            f"{path.name}: nothing new. All {len(existing)} task(s) exist already and are left "
            "as they are (a change to a task in the file is not carried over)."
        )
    if assigned:
        text += f" Assigned {len(assigned)} to {cfg.agents.coder}: {', '.join(assigned)}."
    if failed:
        text += "\nNot assigned:\n" + "\n".join(f"  - {line}" for line in failed)
        text += "\nPut that right, then: forge assign <id>"
    if created and not assign:
        text += (
            " Next: forge lead check (reads them against the plan), then forge assign <id> "
            "for each, or this command again with --assign."
        )
    elif assigned:
        text += " Read them against the plan before a long run: forge lead check"
    return Result(
        bool(not failed),
        text + noted,
        code=0 if not failed else 1,
        data={
            "created": created,
            "waves": waves,
            "existing": existing,
            "changed": changed,
            "removed": removed,
            "assigned": assigned,
            "not_assigned": failed,
            "warnings": warnings,
        },
    )
