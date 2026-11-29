"""The interactive section of ``CLAUDE.md`` and ``AGENTS.md``.

A person who opens Claude Code or Codex in the project gets a helper that
orients them, refines beads and assigns them, and never implements. The text
sits between two markers so that ``forge update`` can replace it and leave
everything else in the file alone.
"""

from __future__ import annotations

import hashlib
import re
from importlib import resources
from pathlib import Path

from forge.config import Config

BEGIN = "<!-- BEGIN FORGE INTERACTIVE -->"
END = "<!-- END FORGE INTERACTIVE -->"
OLD_BEGIN = "<!-- BEGIN LOOP INTERACTIVE -->"
OLD_END = "<!-- END LOOP INTERACTIVE -->"
DEFAULT_HEADING = "# Project Instructions for AI Agents"
BEADS_MARK = "<!-- BEGIN BEADS INTEGRATION"
_BEADS_HEADING = re.compile(r"^##\s+Beads\b")
_FENCE = re.compile(r"^\s*(```|~~~)")


def render(cfg: Config) -> str:
    """The section for this project, markers included, without a final newline."""
    text = resources.files("forge.prompts").joinpath("interactive.md").read_text()
    values = {
        "{coder}": cfg.agents.coder,
        "{reviewer}": cfg.agents.reviewer,
        "{human}": cfg.project.human,
        "{account}": cfg.ship.github_account or "<account>",
    }
    for key, value in values.items():
        text = text.replace(key, value)
    return text.strip()


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def markers_intact(text: str) -> bool:
    """Exactly one BEGIN and one END of the forge section, in that order."""
    return text.count(BEGIN) == 1 and text.count(END) == 1 and text.index(BEGIN) < text.index(END)


def has_markers(text: str) -> bool:
    return any(m in text for m in (BEGIN, END, OLD_BEGIN, OLD_END))


def broken(text: str) -> str:
    """What is wrong with the markers in ``text``, or "" when they are fine
    (or there are none). Both the forge and the old loop markers count."""
    for begin, end, name in ((BEGIN, END, "FORGE"), (OLD_BEGIN, OLD_END, "LOOP")):
        nb, ne = text.count(begin), text.count(end)
        if nb == 0 and ne == 0:
            continue
        if nb != 1 or ne != 1:
            return f"expected one {begin} and one {end}, found {nb} and {ne}"
        if text.index(begin) > text.index(end):
            return f"the {name} END marker comes before the BEGIN marker"
    return ""


def block(text: str) -> str | None:
    """The forge section in ``text`` (markers included), or None."""
    if not markers_intact(text):
        return None
    return text[text.index(BEGIN) : text.index(END) + len(END)]


def block_sha(path: Path) -> str | None:
    try:
        current = block(path.read_text())
    except OSError:
        return None
    return sha(current) if current is not None else None


def _replace(text: str, begin: str, end: str, section: str) -> str:
    start = text.index(begin)
    stop = text.index(end) + len(end)
    return text[:start] + section + text[stop:]


def _insert_at(lines: list[str]) -> int:
    """The line index where a new section goes: after the first H1 outside a
    code fence (and its intro paragraph), before any beads block."""
    fenced = False
    h1 = -1
    beads = len(lines)
    for i, line in enumerate(lines):
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        if h1 < 0 and line.startswith("# "):
            h1 = i
        if line.startswith(BEADS_MARK) or _BEADS_HEADING.match(line):
            beads = min(beads, i)
    if h1 < 0:
        return 0
    pos = h1 + 1
    while pos < len(lines) and not lines[pos].strip():
        pos += 1
    while pos < len(lines) and lines[pos].strip() and not lines[pos].startswith(("#", "<!--")):
        pos += 1
    return min(pos, beads) if beads > h1 else pos


def _insert(text: str, section: str) -> str:
    lines = text.split("\n")
    pos = _insert_at(lines)
    head = "\n".join(lines[:pos]).rstrip("\n")
    tail = "\n".join(lines[pos:]).lstrip("\n")
    parts = [p for p in (head, section, tail.rstrip("\n")) if p]
    return "\n\n".join(parts) + "\n"


def install(path: Path, cfg: Config) -> str:
    """Put the section into ``path``. Returns "created", "added", "replaced"
    or "unchanged". Raises ``ValueError`` when the markers in the file are broken."""
    section = render(cfg)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{DEFAULT_HEADING}\n\n{section}\n")
        return "created"
    text = path.read_text()
    problem = broken(text)
    if problem:
        raise ValueError(f"{path.name}: {problem}. Fix the markers by hand.")
    if markers_intact(text):
        new = _replace(text, BEGIN, END, section)
        outcome = "replaced"
    elif OLD_BEGIN in text:
        new = _replace(text, OLD_BEGIN, OLD_END, section)
        outcome = "replaced"
    else:
        new = _insert(text, section)
        outcome = "added"
    if new == text:
        return "unchanged"
    path.write_text(new)
    return outcome


def is_current(path: Path, cfg: Config) -> bool:
    try:
        current = block(path.read_text())
    except OSError:
        return False
    return current == render(cfg)
