"""Planning an epic: split or not, contracts, child beads, integration.

``forge plan <epic>`` asks for a plan. A planner session on a strong model
decides whether the epic splits cleanly. If it does, the session commits the
contracts (interfaces and failing tests) on the epic's branch and returns the
pieces; the human reviews the plan and approves it; forge then creates one
child bead per piece. Children build against the epic branch, each with its
own gate and no model review, and merge into the epic branch. When all are
merged, one integration review checks the joins, and the epic branch merges
like any bead. If the epic does not split cleanly, it stays one bead on the
hard tier.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from forge import actions, gitops, work
from forge.api import Project, Result
from forge.beads import (
    LABEL_PLANNED,
    META_BASE,
    META_BRANCH,
    META_GATE,
    Bead,
    NotFound,
    Update,
)
from forge.config import TIERS
from forge.records import read_json, write_json_atomic
from forge.states import InvalidTransition, state_of, tier_update

PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["split", "reason", "children", "integration"],
    "additionalProperties": False,
    "properties": {
        "split": {"type": "boolean"},
        "reason": {"type": "string"},
        "children": {
            "type": "array",
            "items": {
                "type": "object",
                "required": [
                    "key",
                    "title",
                    "description",
                    "acceptance",
                    "tier",
                    "gate",
                    "prototype",
                    "validation",
                    "depends_on",
                    "work_type",
                    "writes",
                ],
                "additionalProperties": False,
                "properties": {
                    "key": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "acceptance": {"type": "string"},
                    "tier": {"type": "string", "enum": list(TIERS)},
                    "gate": {"type": "string"},
                    "prototype": {"type": ["string", "null"]},
                    "validation": {"type": ["string", "null"]},
                    "work_type": {"type": "string", "enum": ["", *work.TYPES]},
                    "writes": {"type": "array", "items": {"type": "string"}},
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "integration": {"type": "string"},
    },
}


MAX_CHILDREN = 12


class PlanError(ValueError):
    pass


def epic_branch(epic_id: str) -> str:
    return f"epic/{epic_id}"


def plan_path(project: Project, epic_id: str) -> Any:
    return project.store.bead_dir(epic_id) / "plan.json"


def load(project: Project, epic_id: str) -> dict[str, Any] | None:
    data = read_json(plan_path(project, epic_id))
    return data if isinstance(data, dict) else None


def validate(data: Any) -> dict[str, Any]:
    """Check a plan and return it in a tidy form. Raises ``PlanError`` naming
    the first problem."""
    if not isinstance(data, dict) or not isinstance(data.get("split"), bool):
        raise PlanError("expected a JSON object with 'split' set to true or false")
    reason = " ".join(str(data.get("reason") or "").split())
    if not reason:
        raise PlanError("'reason' is required: say why the epic does or does not split")
    if not data["split"]:
        return {"split": False, "reason": reason, "children": [], "integration": ""}
    raw = data.get("children")
    if not isinstance(raw, list) or len(raw) < 2:
        raise PlanError("a split needs at least two children (one piece is no split)")
    if len(raw) > MAX_CHILDREN:
        raise PlanError(
            f"{len(raw)} children is too fine a split (at most {MAX_CHILDREN}); merge pieces "
            "that belong together"
        )
    children: list[dict[str, Any]] = []
    keys: set[str] = set()
    for index, item in enumerate(raw):
        where = f"children[{index}]"
        if not isinstance(item, dict):
            raise PlanError(f"{where}: expected an object")
        allowed = PLAN_SCHEMA["properties"]["children"]["items"]["properties"]
        unknown = set(item) - set(allowed)
        if unknown:
            raise PlanError(f"{where}: unknown fields {', '.join(sorted(unknown))}")
        child = {
            k: str(item.get(k) or "").strip()
            for k in ("key", "title", "description", "acceptance", "tier", "gate")
        }
        for field in ("key", "title", "description", "acceptance", "gate"):
            if not child[field]:
                raise PlanError(f"{where}.{field}: required")
        if child["tier"] not in TIERS:
            raise PlanError(f"{where}.tier: must be one of {', '.join(TIERS)}")
        if child["key"] in keys:
            raise PlanError(f"{where}.key: '{child['key']}' is used twice")
        keys.add(child["key"])
        try:
            # Strict model output names all fields. Hand-written plans may omit them.
            details = work.details(
                {k: v for k, v in item.items() if k not in work.CHECKS or v is not None}
            )
        except ValueError as exc:
            raise PlanError(f"{where}: {exc}") from exc
        depends = item.get("depends_on", [])
        if not isinstance(depends, list):
            raise PlanError(f"{where}.depends_on: expected a list of keys")
        children.append({**child, **details, "depends_on": [str(d) for d in depends]})
    for child in children:
        for dep in child["depends_on"]:
            if dep not in keys:
                raise PlanError(f"{child['key']} depends on '{dep}', which is not a child key")
            if dep == child["key"]:
                raise PlanError(f"{child['key']} depends on itself")
    waves = work.schedule(_check_order(children))
    integration = str(data.get("integration") or "").strip()
    if not integration:
        raise PlanError("'integration' is required: name the joins to check at the end")
    return {
        "split": True,
        "reason": reason,
        "children": children,
        "waves": waves,
        "integration": integration,
    }


def _check_order(children: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Children in an order where each comes after what it depends on."""
    done: list[str] = []
    left = list(children)
    while left:
        ready = [c for c in left if all(d in done for d in c["depends_on"])]
        if not ready:
            raise PlanError(
                "the children depend on each other in a circle: "
                + ", ".join(c["key"] for c in left)
            )
        for child in ready:
            done.append(child["key"])
            left.remove(child)
    by_key = {c["key"]: c for c in children}
    return [by_key[k] for k in done]


# ---- commands -----------------------------------------------------------------


def request(project: Project, epic_id: str, *, why: str = "") -> Result:
    """``forge plan <epic>``: ask for a plan. The dispatcher runs the session."""
    bead = project.tracker.show(epic_id)
    if not bead.is_epic:
        return Result.fail(
            f"{epic_id} is a {bead.issue_type}, not an epic. Only epics are planned; assign an "
            "ordinary bead to the coder instead.",
            2,
        )
    if not (bead.description.strip() or bead.acceptance.strip()):
        return Result.fail(f"{epic_id} has no description to plan from. Refine it first.", 2)
    try:
        actions.transition(project, bead, "plan-request", "human", reason=why)
    except InvalidTransition as exc:
        return Result.fail(f"{epic_id}: {exc}", 2)
    _set_aside(project, epic_id)
    return Result(
        True,
        f"{epic_id} is queued for planning. `forge run` starts the planner; you will be asked "
        "to review the plan.",
        data={"bead": epic_id, "state": "planning"},
    )


def _set_aside(project: Project, epic_id: str) -> None:
    """A new plan was asked for: the old one must not be mistaken for it.

    The stored plan is renamed, and child beads an interrupted approve may have
    created from it are closed, so that neither is reused.
    """
    path = plan_path(project, epic_id)
    if path.exists():
        path.rename(path.with_name(f"plan-replaced-{time.strftime('%Y%m%d-%H%M%S')}.json"))
    created = project.store.bead_state(epic_id).get("children") or {}
    for child_id in created.values():
        try:
            child = project.tracker.show(child_id)
        except NotFound:
            continue
        if child.status != "closed":
            project.tracker.update(
                child_id,
                Update(status="closed", note="Closed: the plan this piece came from was replaced."),
            )
    if created:
        project.store.set_bead_state(epic_id, children={}, approval_digest=None)


def submit(project: Project, epic_id: str, data: Any, *, session: str = "") -> Result:
    """Store a plan for an epic that is being planned. Does not move the bead."""
    bead = project.tracker.show(epic_id)
    if state_of(bead) not in ("planning", "plan-review"):
        return Result.fail(f"{epic_id} is in state '{state_of(bead)}', not being planned.", 2)
    try:
        plan = validate(data)
    except PlanError as exc:
        return Result.fail(f"The plan is not usable: {exc}", 2)
    write_json_atomic(plan_path(project, epic_id), plan)
    project.store.wake()
    pieces = len(plan["children"])
    text = f"a split into {pieces} pieces" if plan["split"] else "one bead, no split"
    return Result(
        True,
        f"Plan recorded for {epic_id}: {text}. End the session.",
        data={"bead": epic_id, "split": plan["split"], "children": pieces},
    )


def conclude(project: Project, epic: Bead, *, session: str = "") -> str:
    """After the planner session: move the epic on. Returns ``plan-review``,
    ``single`` or ``missing`` (no plan was stored)."""
    plan = load(project, epic.id)
    if plan is None:
        return "missing"
    branch = epic_branch(epic.id)
    if not plan["split"]:
        actions.transition(
            project,
            epic,
            "plan-single",
            "forge",
            reason=plan["reason"],
            session=session,
            extra=Update(metadata={META_BRANCH: branch}),
        )
        fresh = project.tracker.show(epic.id)
        project.tracker.update(
            epic.id, tier_update(fresh, "hard", "Tier hard: an epic that does not split.")
        )
        return "single"
    pieces = len(plan["children"])
    actions.transition(
        project,
        epic,
        "plan-submitted",
        "forge",
        reason=f"{pieces} pieces. Review with: forge plan show {epic.id}; then "
        f"forge plan approve {epic.id}",
        session=session,
        extra=Update(metadata={META_BRANCH: branch}),
    )
    return "plan-review"


def show(project: Project, epic_id: str) -> Result:
    epic = project.tracker.show(epic_id)
    plan = load(project, epic_id)
    if plan is None:
        return Result.fail(f"{epic_id} has no plan yet. Ask for one with: forge plan {epic_id}", 2)
    branch = epic_branch(epic_id)
    lines = [f"Plan for {epic_id}: {epic.title}", ""]
    if not plan["split"]:
        lines += ["Stays one bead on the hard tier.", "", f"Why: {plan['reason']}"]
        return Result(True, "\n".join(lines), data={"plan": plan})
    lines += [f"Splits into {len(plan['children'])} pieces. {plan['reason']}", ""]
    base = actions.base_of(project, epic)
    if gitops.is_repo(project.cfg.primary) and gitops.branch_exists(project.cfg.primary, branch):
        stat = gitops.diff_stat(project.cfg.primary, base, branch)
        lines += [f"Contracts on `{branch}` (git diff {base}...{branch}):", stat or "  (none)", ""]
    try:
        plan = validate(plan)
    except PlanError as exc:
        return Result.fail(f"Invalid plan: {exc}", 2)
    lines.extend([work.describe(plan["waves"]), ""])
    for child in _check_order(plan["children"]):
        after = f" (after {', '.join(child['depends_on'])})" if child["depends_on"] else ""
        lines += [
            f"- {child['key']} [{child['tier']}]{after}: {child['title']}",
            f"    gate: {child['gate']}",
        ]
        if check := work.check_line(child):
            lines.append(f"    {check}")
        if child.get("writes"):
            lines.append("    writes: " + ", ".join(child["writes"]))
        lines += [f"    {row}" for row in child["acceptance"].splitlines() if row.strip()]
    lines += ["", f"Integration review will check: {plan['integration']}", ""]
    lines.append(
        f"Approve with `forge plan approve {epic_id}`, or send it back with "
        f'`forge plan reject {epic_id} "<what to change>"`. You can edit '
        f"{plan_path(project, epic_id)} first."
    )
    return Result(True, "\n".join(lines), data={"plan": plan, "branch": branch})


def approve(project: Project, epic_id: str) -> Result:
    """Create the child beads and let the workers start."""
    cfg = project.cfg
    epic = project.tracker.show(epic_id)
    raw = load(project, epic_id)
    if raw is None:
        return Result.fail(f"{epic_id} has no plan to approve.", 2)
    try:
        plan = validate(raw)  # the human may have edited the file
    except PlanError as exc:
        return Result.fail(f"The plan is not usable: {exc}", 2)
    if not plan["split"]:
        return Result.fail(f"{epic_id} is not split; there is nothing to approve.", 2)
    if state_of(epic) != "plan-review":
        return Result.fail(
            f"{epic_id} is in state '{state_of(epic)}', not waiting for approval.", 2
        )
    branch = epic_branch(epic_id)
    if not gitops.branch_exists(cfg.primary, branch):
        return Result.fail(
            f"The contracts branch {branch} does not exist, so the pieces would have nothing to "
            f'build against. Send the plan back: forge plan reject {epic_id} "<why>"',
            2,
        )
    saved = project.store.bead_state(epic_id)
    created: dict[str, str] = dict(saved.get("children") or {})
    # Dependencies on existing tracker children cannot be rewritten by a retry.
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    if created and saved.get("approval_digest") != digest:
        return Result.fail(
            "Cannot verify that this is the plan used for the existing children. "
            f'Restore the original plan or replan with forge plan reject {epic_id} "<why>".',
            2,
        )
    ordered = _check_order(plan["children"])
    inputs = work.checkpoint_inputs(ordered)
    for child in ordered:
        if child["key"] in created:
            continue  # made by an earlier, interrupted approve
        bead = project.tracker.create(
            child["title"],
            description=child["description"]
            + f"\n\nPart of {epic_id} ({epic.title}). The interfaces and the failing tests for "
            f"this piece are already on `{branch}`; build against them and do not change them "
            "unless they are wrong.",
            acceptance=child["acceptance"],
            labels=[f"tier:{child['tier']}", LABEL_PLANNED],
            parent=epic_id,
            assignee=cfg.agents.coder,
            priority=epic.priority,
            blocked_by=[created[d] for d in child["depends_on"]],
            metadata={
                META_BASE: branch,
                META_GATE: child["gate"],
                actions.META_REVIEW: "gate",
                **work.with_inputs(child, inputs[child["key"]], created),
            },
        )
        created[child["key"]] = bead.id
        project.store.set_bead_state(epic_id, children=created, approval_digest=digest)
    actions.transition(
        project,
        epic,
        "plan-approved",
        "human",
        reason=f"{len(created)} child beads: {', '.join(created.values())}",
    )
    return Result(
        True,
        f"{epic_id}: plan approved; created {', '.join(created.values())}. Workers start on the "
        "next pass of forge run.",
        data={"bead": epic_id, "children": created},
    )


def reject(project: Project, epic_id: str, why: str) -> Result:
    if not why.strip():
        return Result.fail('Say what to change: forge plan reject <epic> "<what to change>"', 2)
    result = request(project, epic_id, why=f"The plan was sent back: {why.strip()}")
    if result.ok:
        project.store.set_bead_state(epic_id, plan_feedback=why.strip())
        result.message = f"{epic_id}: plan sent back to the planner."
    return result


# ---- the dispatcher's steps -----------------------------------------------------


def children_left(project: Project, epic: Bead) -> list[Bead]:
    """The epic's planned children that are not closed yet."""
    return [b for b in project.tracker.list(parent=epic.id) if LABEL_PLANNED in b.labels]


def ready_to_integrate(project: Project, epic: Bead) -> bool:
    created = project.store.bead_state(epic.id).get("children") or {}
    return bool(created) and not children_left(project, epic) and not unmerged(project, epic)


def unmerged(project: Project, epic: Bead) -> list[str]:
    """Pieces that are closed (or gone) without ever having been merged into
    the epic branch. An epic must not integrate around a missing piece."""
    created = project.store.bead_state(epic.id).get("children") or {}
    missing: list[str] = []
    for key, child_id in created.items():
        try:
            child = project.tracker.show(child_id)
        except NotFound:
            missing.append(f"{child_id} ({key}) no longer exists")
            continue
        if child.status == "closed" and not project.store.bead_state(child_id).get("merged_sha"):
            missing.append(f"{child_id} ({key}) was closed without being merged")
        elif (
            child.status == "closed"
            and child.metadata.get(work.CHECK)
            and child.metadata.get(work.OUTCOME) != "pass"
        ):
            missing.append(f"{child_id} ({key}) closed without a passing observation")
    return missing


def integrate(project: Project, epic: Bead) -> None:
    """All children are merged into the epic branch: hand it to the reviewer."""
    branch = epic_branch(epic.id)
    head = gitops.head(project.cfg.primary, branch)
    project.store.set_bead_state(epic.id, head=head, branch=branch, integration=True)
    actions.transition(project, epic, "integrate", "forge")
