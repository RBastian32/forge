"""Task descriptions shared by planning, scheduling and routing."""

from __future__ import annotations

import json
import unicodedata
from pathlib import PurePosixPath
from typing import Any

from forge.beads import Bead

TYPES = ("fix", "feature", "refactor")
TYPE_KEY = "forge.work_type"
FILES_KEY = "forge.writes"
CHECKS = ("prototype", "validation")
PHASE = "forge.checkpoint"
CHECK = "forge.check"
EVIDENCE = "forge.observation"
OUTCOME = "forge.outcome"
INPUTS = "forge.checkpoint_inputs"


def classify(bead: Bead) -> str:
    explicit = bead.metadata.get(TYPE_KEY, "")
    if explicit in TYPES:
        return explicit
    if bead.issue_type == "bug":
        return "fix"
    if bead.issue_type == "feature":
        return "feature"
    verb = bead.title.casefold().split(maxsplit=1)
    if not verb:
        return ""
    first = verb[0].rstrip(":")
    if first in ("fix", "repair", "resolve", "correct"):
        return "fix"
    if first in ("refactor", "extract", "rename", "reorganize", "simplify"):
        return "refactor"
    if first in ("add", "implement", "introduce", "build"):
        return "feature"
    return ""


def details(item: dict[str, Any]) -> dict[str, Any]:
    kind = item.get("work_type", "")
    if kind not in ("", *TYPES):
        raise ValueError("work_type must be fix, feature or refactor")
    paths = item.get("writes", [])
    if not isinstance(paths, list):
        raise ValueError("writes must be a list of relative paths")
    files = []
    for path in paths:
        if (
            not isinstance(path, str)
            or not path.strip()
            or path != path.strip()
            or not path.isprintable()
            or any(c in path for c in "*?[]:\\")
            or not PurePosixPath(path).parts
            or PurePosixPath(path).is_absolute()
            or ".." in PurePosixPath(path).parts
        ):
            raise ValueError("writes needs literal project-relative file or folder paths")
        files.append(str(PurePosixPath(path)))
    checkpoints: dict[str, str] = {}
    for field in CHECKS:
        if field not in item:
            continue
        text = item[field]
        if not isinstance(text, str) or not text.strip() or len(text) > 1000:
            raise ValueError(f"{field} needs a specific check (1–1000 characters)")
        checkpoints[field] = text.strip()
    if len(checkpoints) > 1:
        raise ValueError("use separate tasks for prototype and validation")
    return {"work_type": kind, "writes": sorted(set(files)), **checkpoints}


def metadata(task: dict[str, Any]) -> dict[str, str]:
    result = {}
    if task.get("work_type"):
        result[TYPE_KEY] = task["work_type"]
    if task.get("writes"):
        result[FILES_KEY] = json.dumps(task["writes"], ensure_ascii=False)
    for field in CHECKS:
        if task.get(field):
            result[PHASE] = field
            result[CHECK] = task[field]
    return result


def checkpoint_inputs(ordered: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Which experiments inform each task, including indirect prerequisites."""
    inputs: dict[str, list[str]] = {}
    checks = {t["key"] for t in ordered if any(t.get(k) for k in CHECKS)}
    for task in ordered:
        keys: dict[str, None] = {}
        for dep in task["depends_on"]:
            keys.update(dict.fromkeys(inputs[dep]))
            if dep in checks:
                keys[dep] = None
        inputs[task["key"]] = list(keys)
    return inputs


def with_inputs(task: dict[str, Any], inputs: list[str], made: dict[str, str]) -> dict[str, str]:
    meta = metadata(task)
    if inputs:
        meta[INPUTS] = " ".join(made[key] for key in inputs)
    return meta


def observation(bead: Bead) -> str:
    """Keep the original check next to the result when passing context on."""
    meta = bead.metadata
    check = meta.get(CHECK, "")
    if not check:
        return ""
    outcome = meta.get(OUTCOME, "pending")
    evidence = meta.get(EVIDENCE, "")
    return f"Check {bead.id}: {check}\nResult ({outcome}): {evidence}"


def check_line(task: dict[str, Any]) -> str:
    for field in CHECKS:
        if task.get(field):
            return f"{field.capitalize()} · human check after merge: {task[field]}"
    return ""


def schedule(ordered: list[dict[str, Any]]) -> list[list[str]]:
    """Add overlap dependencies in topological order. Return the earliest parallel groups."""
    waves: list[list[str]] = []
    levels: dict[str, int] = {}
    owners: dict[PurePosixPath, str] = {}
    for item in ordered:
        key = item["key"]
        paths = [
            PurePosixPath(unicodedata.normalize("NFC", p).casefold())
            for p in item.get("writes", [])
        ]
        dependencies = item["depends_on"]
        for previous, owner in owners.items():
            if owner not in dependencies and any(
                p.is_relative_to(previous) or previous.is_relative_to(p) for p in paths
            ):
                dependencies.append(owner)
        for path in paths:
            owners[path] = key
        level = max((levels[d] + 1 for d in dependencies), default=0)
        levels[key] = level
        if level == len(waves):
            waves.append([])
        waves[level].append(key)
    return waves


def describe(waves: list[list[str]]) -> str:
    return "Parallel groups (subject to available workers)\n" + "\n".join(
        f"  {i}. {', '.join(keys)}" for i, keys in enumerate(waves, 1)
    )


def declared_paths(bead: Bead) -> tuple[PurePosixPath, ...]:
    """Compare independent tasks using the same path rules as the plan builder."""
    try:
        writes = details({"writes": json.loads(bead.metadata.get(FILES_KEY, "[]"))})["writes"]
    except (ValueError, TypeError):
        return ()
    return tuple(PurePosixPath(unicodedata.normalize("NFC", p).casefold()) for p in writes)


def overlaps(wanted: tuple[PurePosixPath, ...], other: Bead) -> bool:
    return any(
        p.is_relative_to(path) or path.is_relative_to(p)
        for path in declared_paths(other)
        for p in wanted
    )
