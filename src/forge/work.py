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
    return {"work_type": kind, "writes": sorted(set(files))}


def metadata(task: dict[str, Any]) -> dict[str, str]:
    result = {}
    if task.get("work_type"):
        result[TYPE_KEY] = task["work_type"]
    if task.get("writes"):
        result[FILES_KEY] = json.dumps(task["writes"], ensure_ascii=False)
    return result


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
