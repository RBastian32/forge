"""The read-only looks an experiment may take, and the kit that proposes them.

A probe reads files in a disposable copy of a sample and reports what it
found: the items of a listing, or a measurement on a table. It writes nothing
and starts nothing. Its arguments are whole numbers and names: the name of a
file inside the sample or of a column, used only to find that file or column.
An investigation plan can name a probe from ``PROBES`` and nothing else: there
is no probe that runs a command.

Two families are registered. ``portal.*`` lists what a page, an outline or an
export shows. ``table.*`` measures tables of records, whatever they record
(``tables``).

Each probe runs in its own process (``python -m forge.discovery.probes``), so
that the time limit is a real one. Text in a sample is data: it is copied into
the result and never acted on.

The sample a portal kit understands (fictional, no account involved)::

    page.json      what the page shows: {"after_ms": 30, "children": [...]}, where
                   a child is {"file": "<id>"} or {"folder": "<name>", "children": [...]}
    outline.json   what the structured outline lists: {"items": [{"id", "path"}]}
    export/manifest.json   an export file, in the outline's form
"""

from __future__ import annotations

import json
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from forge.discovery import tables

Blocked = tables.Blocked  # the source could not be reached: neither a pass nor a failure


@dataclass(frozen=True)
class Probe:
    reads: str
    run: Callable[[Path, dict[str, Any]], dict[str, Any]]
    # Each argument is a whole number between these two; the first is the default.
    args: dict[str, tuple[int, int]]
    # Arguments that are names, all required: "file" is a place inside the
    # sample, any other the name of a column.
    names: tuple[str, ...] = ()
    # What it reports: the "items" of a listing, or a "measure" on a table.
    kind: str = "items"


# What one look may return. A sample is small, and so is what is said about it.
MAX_ITEMS = 2000
MAX_NAME = 200
MAX_PATH = 1000


def _load(path: Path, what: str) -> dict[str, Any]:
    if not path.is_file():
        raise Blocked(f"the sample has no {what} ({path.name})")
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is not an object")
    if data.get("access", "ok") != "ok":
        raise Blocked(f"the {what} refused access")
    return data


def _name(value: Any, limit: int = MAX_NAME) -> str:
    """An id or a folder's name, unchanged. One that is not text or is too
    long is refused, never converted or shortened: two different names must
    not come out the same."""
    if not isinstance(value, str):
        raise ValueError("an id or a name is not text")
    if len(value) > limit:
        raise ValueError(f"a name is longer than {limit} characters")
    return value


def _add(items: list[dict[str, str]], ident: Any, path: str) -> None:
    if len(items) >= MAX_ITEMS:
        raise ValueError(f"too many items: more than {MAX_ITEMS} in one look")
    if ident == "":
        raise ValueError("an item has an empty id")
    items.append({"id": _name(ident), "path": path})


def _page(sample: Path, args: dict[str, Any]) -> dict[str, Any]:
    data = _load(sample / "page.json", "page")
    if not isinstance(data.get("children"), list):
        raise ValueError("page.json is not a page: it has no list of children")
    wait, expand = args["wait_ms"], args["expand"]
    limits = PROBES["portal.page"].args
    # The reader really waits, as a page reader would. The time limit applies.
    time.sleep(wait / 1000)
    if wait < int(data.get("after_ms", 0)):
        # Not a look at the page yet: nothing can be concluded from its emptiness.
        longer = min(limits["wait_ms"][1], max(wait * 4, 200))
        deeper = {**args, "wait_ms": longer} if longer > wait else None
        why = "the page was still loading"
        return {"items": [], "note": why, "ready": False, "more": {"args": deeper, "why": why}}
    items: list[dict[str, str]] = []
    closed = 0

    def walk(children: Any, path: list[str], depth: int) -> None:
        nonlocal closed
        if not isinstance(children, list):
            raise ValueError("page.json: children is not a list")
        where = _name("/".join(path), MAX_PATH)
        for node in children:
            if isinstance(node, dict) and "file" in node:
                _add(items, node["file"], where)
            elif isinstance(node, dict) and "folder" in node:
                if depth < expand:
                    if "children" not in node:
                        # Not an empty folder: one that does not say what is in it.
                        raise ValueError("page.json: a folder does not list its children")
                    walk(node["children"], [*path, _name(node["folder"])], depth + 1)
                else:
                    closed += 1
            else:
                raise ValueError("page.json: a child is neither a file nor a folder")

    walk(data["children"], [], 0)
    if not closed:
        return {"items": items, "note": "every folder was open", "ready": True, "more": None}
    why = f"{closed} folder{'s' if closed > 1 else ''} still closed"
    # At the deepest level this probe goes, the look is still not a finished one.
    deeper = {**args, "expand": expand + 1} if expand < limits["expand"][1] else None
    return {"items": items, "note": why, "ready": True, "more": {"args": deeper, "why": why}}


def _listed(path: Path, what: str) -> dict[str, Any]:
    data = _load(path, what)
    rows = data.get("items")
    if not isinstance(rows, list) or not all(isinstance(r, dict) and "id" in r for r in rows):
        raise ValueError(f"{path.name}: expected a list of items, each with an id")
    items: list[dict[str, str]] = []
    for row in rows:
        _add(items, row["id"], _name(row.get("path", ""), MAX_PATH))
    return {"items": items, "note": "", "ready": True, "more": None}


PROBES: dict[str, Probe] = {
    "portal.page": Probe(
        "the page as a reader sees it, after waiting wait_ms and opening folders expand deep",
        _page,
        {"wait_ms": (0, 2000), "expand": (0, 8)},
    ),
    "portal.outline": Probe(
        "the structured outline", lambda s, a: _listed(s / "outline.json", "outline"), {}
    ),
    "portal.export": Probe(
        "an export file", lambda s, a: _listed(s / "export" / "manifest.json", "export"), {}
    ),
    "table.survey": Probe(
        "every table (CSV) in the sample: its rows, its columns and what each column holds",
        tables.survey,
        {},
        kind="measure",
    ),
    "table.rate": Probe(
        "how far apart the rows of a table are along a column that counts time",
        tables.rate,
        {},
        names=("file", "column"),
        kind="measure",
    ),
    "table.compare": Probe(
        "how the outcome column differs between the options in the by column, and which other "
        "columns differ along with the option; with matched 1, only on the rows where those "
        "other columns agree",
        tables.compare,
        {"matched": (0, 1)},
        names=("file", "outcome", "by"),
        kind="measure",
    ),
}
MAX_TEXT = 200
_PLACE = re.compile(r"[^/\\]+(/[^/\\]+)*")


def _named(key: str, value: Any) -> str:
    """What is wrong with a name given as an argument, or ""."""
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT:
        return f"{key} must be a name of at most {MAX_TEXT} characters"
    if not value.isprintable():
        return f"{key} must be printable text"
    parts = value.split("/")
    if key == "file" and (not _PLACE.fullmatch(value) or ".." in parts or "." in parts):
        return "file must be a place inside the sample"
    return ""


def kind(name: str) -> str:
    """What the probe reports: "items", "measure", or "" when there is no such probe."""
    return PROBES[name].kind if name in PROBES else ""


def arguments(name: str, given: Any) -> dict[str, Any] | str:
    """The probe's arguments with defaults filled in, or what is wrong with them."""
    allowed, named = PROBES[name].args, PROBES[name].names
    if not isinstance(given, dict):
        return "args must be an object"
    if unknown := sorted(set(given) - set(allowed) - set(named)):
        known = ", ".join(sorted([*allowed, *named])) or "none"
        return f"unknown argument(s) {', '.join(str(u)[:40] for u in unknown)} (known: {known})"
    out: dict[str, Any] = {}
    for key in named:
        if key not in given:
            return f"{key}: required"
        if wrong := _named(key, given[key]):
            return wrong
        out[key] = given[key]
    for key, (low, high) in allowed.items():
        value = given.get(key, low)
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            return f"{key} must be a whole number from {low} to {high}"
        out[key] = value
    return out


def catalog() -> str:
    """The probes in words, for whoever drafts a plan."""
    lines = []
    for name, probe in PROBES.items():
        parts = [f"{k} (a name)" for k in probe.names]
        parts += [f"{k} ({lo}–{hi})" for k, (lo, hi) in probe.args.items()]
        args = ", ".join(parts) or "none"
        lines.append(f"- {name}: reads {probe.reads}. Arguments: {args}.")
    return "\n".join(lines)


# ---- the kit: a first plan from what a sample contains ------------------------------


def understands(sample: Path) -> bool:
    return any(
        (sample / name).is_file() for name in ("page.json", "outline.json", "export/manifest.json")
    )


def draft(problem: str) -> dict[str, Any]:
    """An investigation of a portal-like sample: which source lists every item?

    The alternatives are listed cheapest first. Nothing here says which one is
    right: the observations decide, and a source the sample lacks stays untested.
    """
    return {
        "problem": problem,
        "scope": "Which source lists every item in a sample like this one",
        "decisions": [
            {"id": "source", "question": "Which source should be read to list every item?"},
            {
                "id": "fallback",
                "question": "What happens where that source is missing or incomplete?",
            },
        ],
        "assumptions": [
            {
                "id": "first-view-complete",
                "belief": "The page as first shown already lists every item.",
                "disproved_by": "A deeper look finds something the first view did not show.",
                "if_false": "The reader has to open every folder, or use a source that lists "
                "nested items.",
            },
            {
                "id": "waiting-reveals",
                "belief": "An item that is missing appears when the reader waits longer.",
                "disproved_by": "A longer wait lists the same items.",
                "if_false": "Waiting is not the fix: look inside closed folders or at another "
                "source.",
            },
            {
                "id": "outline-complete",
                "belief": "The structured outline lists every item the page shows.",
                "disproved_by": "The page reader reaches an item the outline does not list.",
                "if_false": "Do not rely on the outline alone: read the page, or use both and "
                "show the gap.",
            },
        ],
        "alternatives": [
            {
                "id": "outline",
                "name": "Read the structured outline",
                "why": "One read-only request lists the items with their folders. No clicking.",
                "drawback": "Another course may restrict it, leave items out or use another "
                "format.",
            },
            {
                "id": "page",
                "name": "Open folders in the page reader",
                "why": "It sees what a person sees, including items an outline leaves out.",
                "drawback": "Slower, and it needs another test whenever the page layout changes.",
            },
            {
                "id": "export",
                "name": "Import an export file",
                "why": "One complete file, where the site offers it.",
                "drawback": "A person downloads it again for every sync.",
            },
        ],
        "checks": [
            {
                "id": "first-look",
                "question": "What does the page list before anything is opened?",
                "via": "page",
                "tests": "first-view-complete",
                "probe": "portal.page",
                "args": {"wait_ms": 60, "expand": 0},
                "prediction": "Nothing is left to open: every item is already listed.",
                "expect": {"op": "complete"},
                "deepen": True,
            },
            {
                "id": "wait-longer",
                "question": "Does a longer wait list more items?",
                "via": "page",
                "tests": "waiting-reveals",
                "probe": "portal.page",
                "args": {"wait_ms": 240, "expand": 0},
                "prediction": "The longer wait lists more items than the first look.",
                "expect": {"op": "more_than", "than": "first-look"},
            },
            {
                "id": "read-outline",
                "question": "Does the outline list everything the page reader reached?",
                "via": "outline",
                "tests": "outline-complete",
                "probe": "portal.outline",
                "args": {},
                "prediction": "The outline lists every item the page reader reached.",
                "expect": {"op": "covers", "than": "page"},
            },
            {
                "id": "read-export",
                "question": "Is there an export, and what does it list?",
                "via": "export",
                "probe": "portal.export",
                "args": {},
                "prediction": "An export lists at least one item.",
                "expect": {"op": "some"},
            },
        ],
    }


def main(argv: list[str]) -> int:
    """One probe, for the experiment runner: the request on stdin, the result on stdout."""
    name = argv[0] if argv else ""
    if name not in PROBES:
        sys.stderr.write(f"unknown probe: {name!r}\n")
        return 2
    try:
        request = json.loads(sys.stdin.read())
        args = arguments(name, request.get("args", {}))
        if isinstance(args, str):
            raise ValueError(args)
        result = PROBES[name].run(Path(request["sample"]), args)
    except Blocked as exc:
        result = {"blocked": str(exc)}
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as exc:
        sys.stderr.write(f"{type(exc).__name__}: {exc}\n")
        return 1
    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
