"""The bead state machine, as data.

``RULES`` lists every transition: the action, the states it may start from,
who may make it, where the bead goes, and what happens to the assignee, the
bd status, the review round and the notes. ``plan()`` turns one rule into one
atomic ``Update``. Nothing here talks to bd or git.

The ``loop:<state>`` and ``round:<n>`` labels are the scheme loop-engineering
used, so existing beads and tools read them unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass

from forge import work
from forge.beads import LOOP, ROUND, TIER, Bead, Update, labels_with
from forge.config import TIERS, Config

# A bead forge has not touched yet has no loop label; in the tables it is NEW.
NEW = "new"

STATES: tuple[str, ...] = (
    "coding",  # a coder is working, or will continue
    "review",  # waiting for, or in, a review round
    "judge",  # the reviewer proposed a blocking finding; rulings pending
    "returned",  # confirmed blocking findings; the coder fixes them
    "rebase",  # the branch conflicts with its base; the coder rebases
    "rebased",  # rebase done; code checks whether the diff changed
    "merge-wait",  # passed; waiting in the merge queue (local mode)
    "merge",  # passed; the pull request waits for the human (pr mode)
    "verify",  # merged, still blocks consumers until a person verifies the result
    "accept",  # merged and closed; the human looks it over (local mode)
    "escalated",  # a spec question for the human
    "parked",  # needs the human for another reason
    "blocked",  # the base branch fails the gate
    "planning",  # an epic waits for, or is in, a planner session
    "plan-review",  # an epic's plan waits for the human
    "planned",  # an epic whose children are being built
    "done",
)

# Who works on a bead in each state. "human" states are the approval points.
WAITING_ON: dict[str, str] = {
    NEW: "coder",
    "coding": "coder",
    "review": "reviewer",
    "judge": "judge",
    "returned": "coder",
    "rebase": "coder",
    "rebased": "forge",
    "merge-wait": "forge",
    "merge": "human",
    "accept": "human",
    "verify": "human",
    "escalated": "human",
    "parked": "human",
    "blocked": "coder",
    "planning": "planner",
    "plan-review": "human",
    "planned": "forge",
    "done": "nobody",
}

AGENT_ROLES = frozenset({"coder", "reviewer", "judge", "planner", "tester"})
FORGE = "forge"  # the dispatcher and other code acting on its own
HUMAN = "human"


class InvalidTransition(Exception):
    pass


@dataclass(frozen=True)
class Rule:
    action: str
    sources: tuple[str, ...]
    roles: tuple[str, ...]
    target: str  # a state; "PASS" means merge-wait in local mode and merge in pr mode
    assignee: str  # a role name, or "keep"
    status: str = "in_progress"  # or "open", "closed", "keep"
    round_change: int = 0
    note: str = ""


PASS = "PASS"

RULES: tuple[Rule, ...] = (
    # ---- coding ----
    Rule("claim", (NEW, "blocked"), (FORGE,), "coding", "coder", note="Claimed for {coder}"),
    Rule(
        "handoff",
        ("coding", "returned"),
        ("coder",),
        "review",
        "reviewer",
        round_change=1,
        note="Handed off by {coder} for review round {round}. {reason}",
    ),
    Rule(
        "handoff-gate-only",
        ("coding", "returned"),
        ("coder",),
        PASS,
        "PASS",
        note="Gate passed; no model review for this bead (contract tests are the spec). {reason}",
    ),
    Rule(
        "handoff",
        ("rebase",),
        ("coder",),
        "rebased",
        "reviewer",
        note="Rebased by {coder}. {reason}",
    ),
    Rule(
        "resume",
        ("parked", "escalated", "returned", "rebase", "coding"),
        (FORGE,),
        "coding",
        "coder",
        note="{coder} continues. {reason}",
    ),
    *(
        Rule(
            "park",
            sources,
            (role, FORGE),
            "parked",
            "human",
            status="keep",
            note="Parked by {actor}: {reason}",
        )
        for role, sources in (
            ("coder", ("coding", "returned", "rebase", NEW)),
            ("tester", ("coding",)),  # a spec too unclear to write tests from
            ("reviewer", ("review", "rebased", "merge-wait", "merge")),
            ("judge", ("judge",)),
            ("planner", ("planning", "planned", "plan-review")),
        )
    ),
    Rule(
        "block",
        ("coding", "returned", "rebase", NEW),
        ("coder", FORGE),
        "blocked",
        "coder",
        status="open",
        note="Blocked: {base} fails the gate. {reason}",
    ),
    # ---- review ----
    Rule(
        "to-judge",
        ("review",),
        (FORGE,),
        "judge",
        "judge",
        note="Review round {round}: {reason}",
    ),
    Rule(
        "pass",
        ("review", "judge", "rebased"),
        (FORGE,),
        PASS,
        "PASS",
        note="Review round {round} passed. {reason}",
    ),
    Rule(
        "return",
        ("judge", "review"),
        (FORGE,),
        "returned",
        "coder",
        note="Returned to {coder} after review round {round}. {reason}",
    ),
    Rule(
        "escalate",
        ("judge", "review"),
        (FORGE,),
        "escalated",
        "human",
        note="Escalated to {human} after review round {round}: {reason}",
    ),
    Rule(
        "rereview",
        ("rebased", "parked", "escalated"),
        (FORGE, HUMAN),
        "review",
        "reviewer",
        note="Review round {round} resumed. {reason}",
    ),
    # ---- merge ----
    Rule(
        "need-rebase",
        ("merge-wait", "merge"),
        (FORGE,),
        "rebase",
        "coder",
        note="Rebase needed: {reason}",
    ),
    Rule(
        "merged",
        ("merge-wait",),
        (FORGE,),
        "accept",
        "human",
        status="closed",
        note="Merged into {base}. {reason}",
    ),
    Rule(
        "pr-merged",
        ("merge",),
        (FORGE, HUMAN),
        "done",
        "keep",
        status="closed",
        note="Pull request merged. {reason}",
    ),
    Rule(
        "verified",
        ("verify",),
        (HUMAN,),
        "done",
        "keep",
        status="closed",
        note="Verified by {human}: {reason}",
    ),
    Rule(
        "check-failed",
        ("verify",),
        (HUMAN,),
        "verify",
        "keep",
        note="Check failed for {human}: {reason}",
    ),
    Rule("done", ("accept",), (HUMAN, FORGE), "done", "keep", status="keep", note="Accepted."),
    # ---- the human decides ----
    Rule(
        "decide-fix",
        ("escalated", "parked", "blocked", "accept", "verify", "merge", "merge-wait"),
        (HUMAN,),
        "coding",
        "coder",
        note="Decision from {human}: {reason}",
    ),
    Rule(
        "decide-accept",
        ("escalated", "parked", "judge", "returned"),
        (HUMAN,),
        PASS,
        "PASS",
        note="Decision from {human}: {reason}",
    ),
    Rule(
        "drop",
        (NEW, "parked", "escalated", "blocked", "plan-review", "returned"),
        (HUMAN,),
        "done",
        "keep",
        status="closed",
        note="Dropped by {human}: {reason}",
    ),
    # ---- epics ----
    Rule(
        "plan-request",
        (NEW, "plan-review", "parked"),
        (HUMAN, FORGE),
        "planning",
        "planner",
        status="open",
        note="Planning requested. {reason}",
    ),
    Rule(
        "plan-submitted",
        ("planning",),
        (FORGE,),
        "plan-review",
        "human",
        status="open",
        note="Plan ready for {human}: {reason}",
    ),
    Rule(
        "plan-single",
        ("planning",),
        (FORGE,),
        "coding",
        "coder",
        note="The planner keeps this as one bead: {reason}",
    ),
    Rule(
        "plan-approved",
        ("plan-review",),
        (HUMAN,),
        "planned",
        "planner",
        note="Plan approved by {human}. {reason}",
    ),
    Rule(
        "integrate",
        ("planned",),
        (FORGE,),
        "review",
        "reviewer",
        round_change=1,
        note="All children merged; integration review round {round}.",
    ),
)


@dataclass(frozen=True)
class Planned:
    """What a transition will do: the bd update and where the bead ends up."""

    action: str
    source: str
    target: str
    round: int
    assignee: str
    update: Update
    note: str


def state_of(bead: Bead) -> str:
    return bead.loop or NEW


def actions_for(state: str, role: str) -> list[str]:
    seen: list[str] = []
    for rule in RULES:
        if state in rule.sources and role in rule.roles and rule.action not in seen:
            seen.append(rule.action)
    return seen


def _find(action: str, state: str, role: str) -> Rule:
    by_action = [r for r in RULES if r.action == action]
    if not by_action:
        raise InvalidTransition(f"unknown action {action!r}")
    in_state = [r for r in by_action if state in r.sources]
    if not in_state:
        allowed = sorted({s for r in by_action for s in r.sources})
        raise InvalidTransition(
            f"cannot {action} a bead in state '{state}' (only from: {', '.join(allowed)})"
        )
    for rule in in_state:
        if role in rule.roles:
            return rule
    who = sorted({x for r in in_state for x in r.roles})
    raise InvalidTransition(
        f"the {role} cannot {action} a bead in state '{state}' (allowed: {', '.join(who)})"
    )


def plan(
    bead: Bead,
    action: str,
    role: str,
    cfg: Config,
    *,
    reason: str = "",
    actor: str = "",
    status: str | None = None,
    extra: Update | None = None,
) -> Planned:
    """The single update that performs ``action`` on ``bead``.

    Raises ``InvalidTransition`` with a message that names the state when the
    action is not allowed from the bead's state for this role.
    """
    source = state_of(bead)
    if bead.status == "closed" and action not in ("done", "decide-fix"):
        raise InvalidTransition(f"{bead.id} is closed")
    rule = _find(action, source, role)

    target = rule.target
    assignee_role = rule.assignee
    checkpoint = action in ("merged", "pr-merged") and bool(bead.metadata.get(work.CHECK))
    if checkpoint:
        target, assignee_role = "verify", "human"
    if target == PASS:
        # In local mode forge merges itself. A bead whose base is not the
        # project's base (a planned child of an epic) merges into that branch
        # locally in every mode; only the epic itself becomes a pull request.
        own_base = bead.metadata.get("forge.base") or cfg.project.base
        local = cfg.ship.mode == "local" or own_base != cfg.project.base
        target = "merge-wait" if local else "merge"
        assignee_role = "reviewer" if local else "human"
    new_round = bead.round + rule.round_change
    assignee = bead.assignee if assignee_role == "keep" else cfg.agent_name(assignee_role)

    note = rule.note.format(
        coder=cfg.agents.coder,
        reviewer=cfg.agents.reviewer,
        human=cfg.project.human,
        base=bead.metadata.get("forge.base", cfg.project.base),
        round=new_round,
        reason=reason.strip(),
        actor=actor or (cfg.agent_name(role) if role in AGENT_ROLES else role),
    ).strip()

    remove = [x for x in labels_with(bead.labels, LOOP) if x != f"{LOOP}{target}"]
    add = [f"{LOOP}{target}"] if f"{LOOP}{target}" not in bead.labels else []
    if new_round != bead.round:
        remove += list(labels_with(bead.labels, ROUND))
        add.append(f"{ROUND}{new_round}")

    new_status: str | None = rule.status if status is None else status
    if checkpoint:
        new_status = "in_progress"
    if new_status == "keep" or new_status == bead.status:
        new_status = None
    if action == "decide-fix" and bead.status == "closed":
        new_status = "in_progress"

    extra = extra or Update()
    update = Update(
        assignee=assignee if assignee != bead.assignee else None,
        if_assignee=bead.assignee,
        status=new_status,
        add_labels=tuple(add) + extra.add_labels,
        remove_labels=tuple(remove) + extra.remove_labels,
        note=note + (f"\n{extra.note}" if extra.note else ""),
        metadata=extra.metadata,
    )
    return Planned(
        action=action,
        source=source,
        target=target,
        round=new_round,
        assignee=assignee,
        update=update,
        note=note,
    )


# ---- tiers -----------------------------------------------------------------


def next_tier(tier: str) -> str | None:
    """The tier above ``tier``, or None at the top."""
    index = TIERS.index(tier) if tier in TIERS else TIERS.index("standard")
    return TIERS[index + 1] if index + 1 < len(TIERS) else None


def tier_update(bead: Bead, tier: str, note: str) -> Update:
    return Update(
        remove_labels=tuple(x for x in labels_with(bead.labels, TIER) if x != f"{TIER}{tier}"),
        add_labels=(f"{TIER}{tier}",),
        note=note,
    )
