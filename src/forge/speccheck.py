"""A spec check before a bead can be assigned to a coder."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from forge.api import Project, Result
from forge.beads import Bead, StaleGuard, TrackerError, Update

_CRITERION = re.compile(r"^\s*\d+[.)]\s+\S", re.MULTILINE)
_SCOPE_WORDS = (
    "supported",
    "in scope",
    "out of scope",
    "not in scope",
    "range",
    "up to",
    "at most",
    "at least",
    "between ",
    "only for",
    "does not need to",
    "not required",
)
TIERS = ("trivial", "standard", "hard")
# A criterion that starts with this is the person's to check by eye after the
# merge: the tester writes no test for it and a review cannot block on it.
LOOK = "LOOK:"
_START = re.compile(r"^\s*(\d+)[.)]\s+(.*)$")
_MARK = re.compile(r"^look:\s*", re.IGNORECASE)
# Words that nearly always mean a judgment no test can make. Deliberately few:
# `forge lead check` reads the criteria with a model and finds the rest.
_BY_EYE = re.compile(
    r"\b(looks?|readable|legible|neat|tidy|visually|by eye|feels?|easy to read|pleasant|"
    r"intuitive|user-friendly)\b",
    re.IGNORECASE,
)


@dataclass
class SpecReport:
    ok: bool
    problems: list[str]
    # Worth putting right, but never a reason to refuse an assignment.
    warnings: list[str] = field(default_factory=list)


def criteria(acceptance: str) -> list[tuple[str, str]]:
    """Each numbered criterion as (number, text). A criterion runs until the
    next numbered line, so one written over several lines is kept whole."""
    found: list[tuple[str, list[str]]] = []
    for line in (acceptance or "").splitlines():
        start = _START.match(line)
        if start:
            found.append((start.group(1), [start.group(2).strip()]))
        elif found and line.strip():
            found[-1][1].append(line.strip())
    return [(number, " ".join(part for part in parts if part)) for number, parts in found]


def count_criteria(acceptance: str) -> int:
    return len(criteria(acceptance))


_CITED = re.compile(
    r"\b(?:acceptance(?:\s+criteri(?:on|a))?|criteri(?:on|a)|ac)\s*#?\s*(\d+)", re.I
)


def cites_look(spec: str, acceptance: str) -> bool:
    """True when ``spec``, the criterion a review finding says is broken, is one
    marked for the person. Such a finding cannot block."""
    marked = {
        number: " ".join(_MARK.sub("", text).lower().split())
        for number, text in criteria(acceptance)
        if _MARK.match(text)
    }
    if not marked:
        return False
    said = " ".join((spec or "").lower().split())
    cited = set(_CITED.findall(said))
    if cited:
        return cited <= set(marked)  # every criterion it names is the person's
    if "look:" in said:
        return True
    return any(
        text and (text in said or (len(said) > 15 and said in text)) for text in marked.values()
    )


def look_items(acceptance: str) -> list[str]:
    """The criteria marked for the person, as "<number>. <what to look at>"."""
    return [
        f"{number}. {_MARK.sub('', text)}"
        for number, text in criteria(acceptance)
        if _MARK.match(text)
    ]


def by_eye(acceptance: str) -> list[str]:
    """A warning for each unmarked criterion that reads like a judgment by eye,
    and one when every criterion is marked."""
    found = criteria(acceptance)
    warnings = []
    for number, text in found:
        word = None if _MARK.match(text) else _BY_EYE.search(text)
        if word:
            warnings.append(
                f'Criterion {number} reads like a judgment by eye ("{word.group(0)}"), which no '
                "test can decide. Make it measurable (a size, a count, a comparison a test can "
                f"make), or start it with `{LOOK}` and it is listed for you to check after the "
                "merge."
            )
    if found and all(_MARK.match(text) for _, text in found):
        warnings.append(
            f"Every criterion is marked `{LOOK}`, so no test will check this bead. Add at least "
            "one criterion a test can decide."
        )
    return warnings


def has_criteria(bead: Bead) -> bool:
    return bool(_CRITERION.search(bead.acceptance or ""))


def check(bead: Bead, *, require_tier: bool = True) -> SpecReport:
    problems: list[str] = []
    if not bead.description.strip():
        problems.append(
            "The bead has no description. Add one with "
            '`bd update <id> --description "what to build and why"`.'
        )
    if not bead.is_epic:
        if not _CRITERION.search(bead.acceptance or ""):
            problems.append(
                "The bead has no numbered acceptance criteria. Add them with "
                '`bd update <id> --acceptance "1. ...\\n2. ..."`, one checkable statement per '
                "line, so the reviewer knows what done means."
            )
        if require_tier and bead.tier not in TIERS:
            problems.append(
                "The bead has no tier label. Add one of tier:trivial, tier:standard or "
                "tier:hard with `bd update <id> --add-label tier:standard`."
            )
        text = " ".join((bead.description, bead.design, bead.acceptance)).lower()
        # A trivial bead (a constant, a rename, a typo) has no range of inputs
        # to name; the first real run parked one for exactly that.
        if bead.tier != "trivial" and not any(word in text for word in _SCOPE_WORDS):
            problems.append(
                "The bead does not say which inputs or cases are supported. Say what is in "
                "and out of scope, so that edge cases outside the range are not blocking in "
                'review. For example: "Supported: files up to 10 MB; larger files do not '
                'need to work."'
            )
    warnings = [] if bead.is_epic else by_eye(bead.acceptance)
    return SpecReport(not problems, problems, warnings)


def assign(project: Project, bead_id: str, *, to: str = "coder", force: bool = False) -> Result:
    if to != "coder":
        return Result.fail(f'Assigning to "{to}" is not supported; only "coder" is.', 2)
    bead = project.tracker.show(bead_id)
    if bead.is_epic:
        return Result.fail(
            f"{bead_id} is an epic and cannot be assigned. Plan it with `forge plan {bead_id}`.", 2
        )
    mode = project.cfg.spec.check
    report = check(bead) if mode != "off" else SpecReport(True, [])
    listing = "\n".join(f"  - {p}" for p in report.problems)
    if mode == "require" and report.problems and not force:
        return Result.fail(
            f"{bead_id} is not ready to assign:\n{listing}\n"
            "Fix these, or override with `forge assign --force`.",
            2,
            problems=report.problems,
        )
    name = project.cfg.agent_name(to)
    human = project.cfg.project.human
    if mode == "off":
        how = "spec check skipped"
    elif not report.problems:
        how = "spec check passed"
    elif force:
        how = "spec check overridden"
    else:
        how = "spec check warned"
    try:
        project.tracker.update(
            bead_id,
            Update(
                assignee=name,
                if_assignee=bead.assignee,
                note=f"Assigned to {name} by {human}; {how}",
            ),
        )
    except StaleGuard:
        return Result.fail(f"{bead_id} changed while it was being assigned; try again.", 1)
    except TrackerError as exc:
        return Result.fail(f"Could not assign {bead_id}: {exc}", 1)
    message = f"Assigned {bead_id} to {name}."
    if report.problems and mode == "warn":
        message += f"\nSpec warnings:\n{listing}"
    if report.warnings:
        message += "\nFor you to check:\n" + "\n".join(f"  - {w}" for w in report.warnings)
    return Result(
        True,
        message,
        data={
            "bead": bead_id,
            "assignee": name,
            "problems": report.problems,
            "warnings": report.warnings,
        },
    )


def cmd_assign(args: Any) -> Result:
    from forge import cli

    cli._human_only(args, "assign")
    return assign(cli._project(args), args.bead, force=args.force)


def cmd_spec(args: Any) -> Result:
    from forge import cli

    project = cli._project(args)
    report = check(project.tracker.show(args.bead))
    noted = "\n".join(f"- {w}" for w in report.warnings)
    if report.ok:
        text = f"{args.bead} has a complete spec."
        if noted:
            text += f"\nFor you to check:\n{noted}"
        return Result(True, text, data={"problems": [], "warnings": report.warnings})
    text = "\n".join(f"- {p}" for p in report.problems)
    if noted:
        text += f"\nAlso:\n{noted}"
    return Result.fail(text, 1, problems=report.problems, warnings=report.warnings)


def register(add: Any) -> None:
    p = add("assign", cmd_assign, "Human: assign a bead to the coder after a spec check.")
    p.add_argument("bead")
    p.add_argument("--force", action="store_true", help="assign even if the spec check fails")
    p = add("spec", cmd_spec, "Check that a bead has a description, criteria, tier and scope.")
    p.add_argument("bead")
