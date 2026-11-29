"""``.forge/lessons.md``: short rules the coder reads every session.

Each finding the judge confirms (ruling ``blocks``) becomes one line, so the
same mistake does not come back. The file is separate from the judge's
precedents (``.forge/precedents.md``), which record the human's rulings.
It is plain Markdown that can be edited by hand; forge only appends.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any

from forge.api import Result
from forge.config import Config
from forge.findings import Finding, Review

HEADER = """# Lessons

Rules from review findings that the judge confirmed. The coder reads them at the
start of every session so the same mistake does not come back. One rule per
line, newest last. You can edit this file by hand: remove a rule that no longer
holds or reword one. forge only appends.

"""

MAX_RULE = 240

_TAG = re.compile(r"\s*\[[^\[\]]*\]\s*$")
_LINE_REF = re.compile(r"(?<=\w):\d+(?:\s*[-–]\s*\d+)?|\b[Ll]ines?\s+\d+(?:\s*[-–]\s*\d+)?\b")


def path(cfg: Config) -> Path:
    return cfg.forge_dir / "lessons.md"


def _rule_lines(text: str) -> list[tuple[int, str]]:
    """(index in the file's lines, the rule) for every ``- `` line."""
    found = []
    for i, line in enumerate(text.splitlines()):
        stripped = line.strip()
        if stripped.startswith("- ") and stripped[2:].strip():
            found.append((i, stripped[2:].strip()))
    return found


def _read(cfg: Config) -> str:
    try:
        return path(cfg).read_text()
    except FileNotFoundError:
        return ""


def load(cfg: Config, limit: int | None = None) -> list[str]:
    """The rules, oldest first. ``limit`` keeps the newest N."""
    rules = [rule for _, rule in _rule_lines(_read(cfg))]
    if limit is None:
        return rules
    return rules[-limit:] if limit > 0 else []


def as_rule(text: str) -> str:
    """One line, whitespace collapsed, cut at a sentence end when it is long."""
    flat = " ".join(text.split())
    if len(flat) <= MAX_RULE:
        return flat
    cut = flat[:MAX_RULE]
    stop = max(cut.rfind(". "), cut.rfind("; "))
    if stop > MAX_RULE // 2:
        return cut[: stop + 1].strip()
    return cut.rstrip() + "…"


def _key(rule: str) -> str:
    return " ".join(_TAG.sub("", rule).lower().split())


def add(cfg: Config, rule: str, *, bead: str = "", source: str = "") -> str:
    """Append one rule. Returns the line written, or "" when it is empty or
    already there (ignoring case, spacing and the bead tag)."""
    text = as_rule(rule)
    if not text:
        return ""
    existing = _read(cfg)
    if _key(text) in {_key(r) for _, r in _rule_lines(existing)}:
        return ""
    tags = ", ".join(t for t in (bead, source) if t)
    line = f"- {text}" + (f" [{tags}]" if tags else "")
    target = path(cfg)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not existing:
        existing = HEADER
        target.write_text(existing)
    with target.open("a") as fh:
        if not existing.endswith("\n"):
            fh.write("\n")
        fh.write(line + "\n")
    return line


def remove(cfg: Config, number: int) -> str:
    """Remove rule ``number`` (1-based, as in ``load``). Returns it, or ""."""
    text = _read(cfg)
    rules = _rule_lines(text)
    if not 1 <= number <= len(rules):
        return ""
    index, rule = rules[number - 1]
    lines = text.splitlines()
    del lines[index]
    path(cfg).write_text("\n".join(lines) + "\n")
    return rule


def _plain(text: str) -> str:
    """No line numbers, no stray spaces, no final full stop."""
    text = _LINE_REF.sub("", text)
    text = " ".join(text.split())
    text = re.sub(r"\s+([,;:.)])", r"\1", text)
    return text.strip().rstrip(".").strip()


def _area(file: str) -> str:
    file = file.strip().lstrip("./")
    if not file:
        return ""
    head, _, rest = file.partition("/")
    return f"{head}/" if rest else head


def from_finding(finding: Finding) -> str:
    """A short, general rule from a confirmed finding. No model call: the title,
    the judge's reason when it adds something, and the area in parentheses."""
    title = _plain(finding.title)
    if not title:
        return ""
    reason = _plain(finding.ruling_reason)
    rule = title
    if reason and reason.lower() not in title.lower() and title.lower() not in reason.lower():
        rule = f"{title}: {reason}"
    elif reason and title.lower() in reason.lower() and len(reason) > len(title):
        rule = reason
    area = _area(finding.file)
    return f"{rule} ({area})" if area else rule


def record_review(cfg: Config, bead_id: str, review: Review) -> list[str]:
    """Add a lesson for every finding the judge ruled as blocking."""
    added = []
    for finding in review.findings:
        if finding.ruling != "blocks":
            continue
        line = add(cfg, from_finding(finding), bead=bead_id)
        if line:
            added.append(line)
    return added


def render(cfg: Config) -> str:
    """A section for the session brief; empty when there are no lessons."""
    rules = load(cfg, limit=cfg.lessons.max_in_prompt)
    if not rules:
        return ""
    body = "\n".join(f"- {r}" for r in rules)
    return (
        "## Lessons from earlier reviews in this project\n\n"
        f"{body}\n\n"
        "Reviewers confirmed these problems in earlier work. Check your changes against "
        "them so you do not repeat them.\n"
    )


def _handler(args: argparse.Namespace) -> Result:
    from forge import cli

    cfg = cli._project(args).cfg
    action = args.action or "show"
    if action == "show":
        rules = load(cfg)
        if not rules:
            return Result(True, "No lessons yet.", data={"lessons": []})
        message = "\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1))
        return Result(True, message, data={"lessons": rules, "path": str(path(cfg))})
    cli._human_only(args, f"lessons {action}")
    if action == "add":
        if not args.value:
            raise cli.UsageError('forge lessons add "<rule>"')
        line = add(cfg, args.value, source="human")
        if not line:
            return Result(True, "That lesson is already there.", data={"added": ""})
        return Result(True, f"Added: {line[2:]}", data={"added": line})
    if not (args.value and args.value.isdigit()):
        raise cli.UsageError("forge lessons remove <number>")
    removed = remove(cfg, int(args.value))
    if not removed:
        return Result.fail(f"No lesson number {args.value}.", 1)
    return Result(True, f"Removed: {removed}", data={"removed": removed})


def register(add_command: Any) -> None:
    p = add_command("lessons", _handler, "Show or edit the lessons the coder reads each session.")
    p.add_argument("action", nargs="?", default="show", choices=("show", "add", "remove"))
    p.add_argument("value", nargs="?", help='add: the rule; remove: its number (see "show")')
