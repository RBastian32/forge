"""The projects forge knows on this machine: ``~/.forge/projects.json``.

``forge init``, ``forge migrate`` and ``forge app`` add the project they are
run in, so the app can offer every project in one place. The file is a list of
paths with a name; a project whose folder or ``forge.toml`` is gone is left
out when the list is read, and nothing else about a project lives here.
"""

from __future__ import annotations

import contextlib
import re
import time
from pathlib import Path
from typing import Any

from forge import config as config_mod
from forge.records import read_json, write_json_atomic


def path() -> Path:
    return Path.home() / ".forge" / "projects.json"


def _rows() -> list[dict[str, Any]]:
    data = read_json(path(), [])
    return (
        [r for r in data if isinstance(r, dict) and r.get("path")] if isinstance(data, list) else []
    )


def add(primary: Path | str, name: str = "") -> None:
    """Remember a project. Adding it again only refreshes its name."""
    where = str(Path(primary).resolve())
    known = _rows()
    since = next((r.get("added") for r in known if r.get("path") == where), None)  # keeps its place
    rows = [r for r in known if r.get("path") != where]
    rows.append({"path": where, "name": name or Path(where).name, "added": since or time.time()})
    with contextlib.suppress(OSError):  # a read-only home must not stop init or the app
        path().parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(path(), rows)


def remove(primary: Path | str) -> None:
    where = str(Path(primary).resolve())
    rows = [r for r in _rows() if r.get("path") != where]
    with contextlib.suppress(OSError):
        write_json_atomic(path(), rows)


def _key(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "project"
    key, n = base, 2
    while key in taken:
        key, n = f"{base}-{n}", n + 1
    return key


def known() -> list[dict[str, str]]:
    """``[{"key", "name", "path"}]`` for every remembered project that still
    exists, oldest first. The key is short, stable and safe in a URL."""
    out: list[dict[str, str]] = []
    taken: set[str] = set()
    for row in sorted(_rows(), key=lambda r: float(r.get("added") or 0)):
        where = Path(str(row["path"]))
        if not (where / config_mod.CONFIG_NAME).is_file():
            continue
        key = _key(str(row.get("name") or where.name), taken)
        taken.add(key)
        out.append({"key": key, "name": str(row.get("name") or where.name), "path": str(where)})
    return out
