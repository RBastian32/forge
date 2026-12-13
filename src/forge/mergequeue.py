"""The merge queue: one merge at a time, tested before it lands.

A bead that passed review waits in ``merge-wait``. The queue takes the oldest
one, merges its branch into a detached copy of the base in the merge worktree
and runs the gate on that merged tree. Only if that passes does the base
branch move, and it moves to exactly the commit that was tested: the primary
checkout fast-forwards to it (after the old preconditions: on the base branch,
no modified tracked files), or, for an epic branch that is checked out
nowhere, the branch ref is updated.

A conflict, or a gate that fails only on the merged tree, sends the bead back
to the coder as ``rebase``.
"""

from __future__ import annotations

import contextlib
import subprocess
from dataclasses import dataclass

from forge import actions, findings, gitops
from forge.api import Project
from forge.beads import META_BRANCH, Bead, sort_key
from forge.states import InvalidTransition


@dataclass
class MergeOutcome:
    status: str  # "merged", "busy", "conflict", "gate-failed", "parked", "retry"
    detail: str = ""
    sha: str = ""


def primary_busy_reason(project: Project, base: str) -> str:
    """Why nothing can be merged into the primary checkout now, or ""."""
    primary = project.cfg.primary
    branch = gitops.current_branch(primary)
    if branch != base:
        return f"the primary checkout is on {branch}, not {base}"
    dirty = gitops.dirty_files(primary)
    if dirty:
        return "the primary checkout has modified tracked files: " + ", ".join(dirty[:5])
    return ""


def identity(cwd: object) -> list[str]:
    """``-c`` options that give git an author when the repository has none."""
    from pathlib import Path

    assert isinstance(cwd, Path)
    name = gitops.git(cwd, "config", "user.name", check=False).stdout.strip()
    email = gitops.git(cwd, "config", "user.email", check=False).stdout.strip()
    if name and email:
        return []
    return ["-c", "user.name=forge", "-c", "user.email=forge@localhost"]


def queue_order(project: Project, beads: list[Bead]) -> list[Bead]:
    """Beads in ``merge-wait``, the one that has waited longest first."""
    waiting = [b for b in beads if b.loop == "merge-wait"]

    def since(bead: Bead) -> tuple[float, tuple[int, str, str]]:
        return (
            float(project.store.bead_state(bead.id).get("merge_wait_since") or 0.0),
            sort_key(bead),
        )

    return sorted(waiting, key=since)


def merge_one(project: Project, bead: Bead) -> MergeOutcome:
    """Try to merge one bead. Safe to call again after "busy" or "retry"."""
    cfg, store = project.cfg, project.store
    primary = cfg.primary
    saved = store.bead_state(bead.id)
    base = actions.base_of(project, bead)
    branch = bead.metadata.get(META_BRANCH) or str(saved.get("branch") or "")
    if not branch or not gitops.branch_exists(primary, branch):
        return _park(project, bead, f"its branch {branch or '(unknown)'} does not exist")
    head = gitops.head(primary, branch)
    if gitops.branch_exists(primary, base):
        hits = actions.scan_for_secrets(project, primary, base, head)
        if hits:
            from forge import secretscan

            return _park(
                project, bead, "a possible secret is in the change. " + secretscan.describe(hits)
            )
    reviewed = str(saved.get("reviewed_head") or "")
    if reviewed and reviewed != head:
        return _park(
            project,
            bead,
            f"{branch} changed after it was reviewed (reviewed {reviewed[:9]}, now {head[:9]})",
        )
    if not gitops.branch_exists(primary, base):
        return _park(project, bead, f"its base branch {base} does not exist")
    in_primary = gitops.current_branch(primary) == base
    if base == cfg.project.base or in_primary:
        busy = primary_busy_reason(project, base)
        if busy:
            return MergeOutcome("busy", busy)
    if not in_primary:
        # The base (an epic branch) will be moved by updating its ref. That
        # must not happen under a worktree that has it checked out: its files
        # would silently fall behind the branch.
        with project.checkout_lock:
            for tree in gitops.worktrees(primary):
                if tree.branch != base:
                    continue
                if gitops.dirty_files(tree.path, untracked=True):
                    return MergeOutcome(
                        "busy", f"{base} is checked out in {tree.path} with uncommitted changes"
                    )
                if cfg.slots.dynamic and not project.manages_coder(tree.path):
                    return MergeOutcome("busy", f"{base} is in an unmanaged worktree: {tree.path}")
                gitops.checkout_detached(tree.path, "HEAD")
    base_sha = gitops.head(primary, base)

    # The trial merge, on a detached copy of the base.
    worktree = cfg.merge_worktree()
    gitops.ensure_worktree(primary, worktree, base_sha)
    gitops.git(worktree, "merge", "--abort", check=False)
    gitops.git(worktree, "reset", "--quiet", "--hard")
    gitops.git(worktree, "clean", "-fdq")
    gitops.checkout_detached(worktree, base_sha)
    message = f"Merge {branch}: {bead.title} [{bead.id}]"
    merged = gitops.git(
        worktree,
        *identity(worktree),
        "merge",
        "--no-ff",
        "--no-edit",
        "-m",
        message,
        head,
        check=False,
    )
    if merged.returncode != 0:
        files = gitops.git(
            worktree, "diff", "--name-only", "--diff-filter=U", check=False
        ).stdout.split()
        gitops.git(worktree, "merge", "--abort", check=False)
        listed = ", ".join(files[:8]) or "see git merge output"
        return _send_back(project, bead, "conflict", f"{branch} conflicts with {base} in: {listed}")
    trial = gitops.head(worktree)
    gate, _ = actions.gate_with_rerun(
        project,
        actions.gate_of(project, bead),
        worktree,
        sha=trial,
        runner=actions.gate_runner(project, bead),
    )
    store.event(
        "gate",
        bead=bead.id,
        where="merge",
        passed=gate.passed,
        sha=trial,
        seconds=round(gate.seconds, 1),
    )
    if not gate.passed:
        store.set_bead_state(bead.id, last_gate_tail=gate.tail, gate_failures=1)
        return _send_back(
            project,
            bead,
            "gate-failed",
            f"the gate passes on {branch} but fails once it is merged with {base} "
            f"({gate.summary()})",
        )

    # The real merge: the base moves to the commit that was just tested.
    if gitops.head(primary, base) != base_sha:
        return MergeOutcome("retry", f"{base} moved during the trial merge")
    if in_primary:
        busy = primary_busy_reason(project, base)
        if busy:
            return MergeOutcome("busy", busy)
        gitops.git(primary, "merge", "--quiet", "--ff-only", trial)
    else:
        gitops.git(primary, "update-ref", f"refs/heads/{base}", trial, base_sha)

    open_findings = len(findings.non_blocking_list(store.bead_dir(bead.id)))
    extra = (
        f" {open_findings} non-blocking findings: forge findings list {bead.id}"
        if open_findings
        else ""
    )
    try:
        actions.transition(
            project,
            bead,
            "merged",
            "forge",
            reason=f"{branch} merged as {trial[:9]}.{extra}",
        )
    except InvalidTransition as exc:
        return MergeOutcome("parked", f"merged as {trial[:9]}, but: {exc}", trial)
    store.event(
        "merge", bead=bead.id, branch=branch, base=base, sha=trial, non_blocking=open_findings
    )
    store.set_bead_state(bead.id, merged_sha=trial, gate_failures=0)
    _retire_branch(project, branch, trial)
    if cfg.ship.push and base == cfg.project.base:
        # The work goes to the project's repository as it is merged. A push
        # that fails is said and tried again with the next merge; it never
        # undoes or holds a merge.
        from forge import github

        try:
            pushed, detail = github.push_base(primary, base)
        except (OSError, subprocess.SubprocessError) as exc:
            pushed, detail = False, str(exc)
        if detail:
            store.event("push", bead=bead.id, base=base, ok=pushed, detail=detail[:300])
    if base != cfg.project.base:
        # A planned child: nobody needs to accept it one by one. The epic is
        # reviewed as a whole.
        with contextlib.suppress(InvalidTransition):
            actions.transition(project, bead.id, "done", "forge")
    return MergeOutcome("merged", f"{branch} -> {base} as {trial[:9]}", trial)


def _retire_branch(project: Project, branch: str, merged_sha: str) -> None:
    """Free the merged branch: detach any worktree that still has it checked
    out (a clean one), then delete it."""
    with project.checkout_lock:
        primary = project.cfg.primary
        for tree in gitops.worktrees(primary):
            if tree.branch == branch and tree.path != primary.resolve():
                if not project.manages_coder(tree.path) or gitops.dirty_files(
                    tree.path, untracked=True
                ):
                    return  # someone left work there; keep the branch
                gitops.checkout_detached(tree.path, merged_sha)
        gitops.git(primary, "branch", "--quiet", "-d", branch, check=False)


def _park(project: Project, bead: Bead, why: str) -> MergeOutcome:
    try:
        actions.transition(project, bead, "park", "forge", reason=f"cannot merge: {why}")
    except InvalidTransition as exc:
        return MergeOutcome("parked", f"{why}; {exc}")
    return MergeOutcome("parked", why)


def _send_back(project: Project, bead: Bead, status: str, why: str) -> MergeOutcome:
    project.store.set_bead_state(bead.id, session_note=f"The merge was not possible: {why}.")
    try:
        actions.transition(project, bead, "need-rebase", "forge", reason=why)
    except InvalidTransition as exc:
        return MergeOutcome("parked", f"{why}; {exc}")
    return MergeOutcome(status, why)


def check_rebased(project: Project, bead: Bead) -> str:
    """After the coder's rebase: back to the queue if the change itself is the
    same as what was reviewed, else to the reviewer. Returns "pass" or "review"."""
    cfg, store = project.cfg, project.store
    saved = store.bead_state(bead.id)
    base = actions.base_of(project, bead)
    branch = bead.metadata.get(META_BRANCH) or str(saved.get("branch") or "")
    head = gitops.head(cfg.primary, branch)
    gate_only = bead.metadata.get(actions.META_REVIEW) == "gate"
    before = str(saved.get("reviewed_patch") or "")
    same = gate_only or (bool(before) and gitops.patch_id(cfg.primary, base, head) == before)
    if same:
        actions.transition(
            project,
            bead,
            "pass",
            "forge",
            reason="The rebase did not change the diff; no new review needed.",
        )
        store.set_bead_state(bead.id, reviewed_head=head, head=head, merge_wait_since=_now())
        return "pass"
    actions.transition(project, bead, "rereview", "forge", reason="The rebase changed the diff.")
    store.set_bead_state(bead.id, head=head)
    return "review"


def _now() -> float:
    import time

    return time.time()
