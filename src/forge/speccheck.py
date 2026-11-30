"""A spec check before a bead can be assigned to a coder."""

from __future__ import annotations

import re
from dataclasses import dataclass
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


@dataclass
class SpecReport:
    ok: bool
    problems: list[str]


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
    return SpecReport(not problems, problems)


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
    return Result(
        True, message, data={"bead": bead_id, "assignee": name, "problems": report.problems}
    )


def cmd_assign(args: Any) -> Result:
    from forge import cli

    cli._human_only(args, "assign")
    return assign(cli._project(args), args.bead, force=args.force)


def cmd_spec(args: Any) -> Result:
    from forge import cli

    project = cli._project(args)
    report = check(project.tracker.show(args.bead))
    if report.ok:
        return Result(True, f"{args.bead} has a complete spec.", data={"problems": []})
    text = "\n".join(f"- {p}" for p in report.problems)
    return Result.fail(text, 1, problems=report.problems)


def register(add: Any) -> None:
    p = add("assign", cmd_assign, "Human: assign a bead to the coder after a spec check.")
    p.add_argument("bead")
    p.add_argument("--force", action="store_true", help="assign even if the spec check fails")
    p = add("spec", cmd_spec, "Check that a bead has a description, criteria, tier and scope.")
    p.add_argument("bead")
