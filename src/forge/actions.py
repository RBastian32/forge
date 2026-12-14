"""The state commands: the only way a bead moves.

Each function validates the transition against ``states.RULES``, does the git
and gate work the step needs, and applies one atomic update. Agents reach
these through ``forge handoff``, ``forge park`` and so on; the dispatcher and
the human use the same functions.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from forge import gitops, work
from forge.api import Project, Result
from forge.beads import (
    LABEL_BROKEN_MAIN,
    LABEL_DROPPED,
    META_BASE,
    META_BRANCH,
    META_GATE,
    Bead,
    StaleGuard,
    TrackerError,
    Update,
)
from forge.config import TIERS, parse_duration
from forge.gate import GateResult, run_gate
from forge.records import read_json, write_json_atomic
from forge.states import (
    NEW,
    WAITING_ON,
    InvalidTransition,
    Planned,
    next_tier,
    plan,
    state_of,
    tier_update,
)

SECRET_SCAN_COMMITS = 200  # the newest commits of a branch that are scanned
META_REVIEW = "forge.review"  # "gate" for planned children: no model review
GATE_FAILURES_BEFORE_PROMOTION = 2
DEFAULT_TIER = "standard"


def base_of(project: Project, bead: Bead) -> str:
    return bead.metadata.get(META_BASE) or project.cfg.project.base


def gate_of(project: Project, bead: Bead) -> str:
    return bead.metadata.get(META_GATE) or project.cfg.project.gate


def branch_belongs(branch: str, bead_id: str) -> bool:
    """A bead's work branch is ``feat/<slug>-<id>``; an epic's is ``epic/<id>``."""
    return branch.endswith(f"-{bead_id}") or branch == f"epic/{bead_id}"


def tier_of(bead: Bead) -> str:
    return bead.tier if bead.tier in TIERS else DEFAULT_TIER


def transition(
    project: Project,
    bead: Bead | str,
    action: str,
    role: str,
    *,
    reason: str = "",
    actor: str = "",
    status: str | None = None,
    extra: Update | None = None,
    session: str = "",
) -> Planned:
    """Apply one transition, record it in the event stream, wake the dispatcher.

    Raises ``InvalidTransition`` when the state machine refuses it.
    """
    if isinstance(bead, str):
        bead = project.tracker.show(bead)
    planned = plan(
        bead, action, role, project.cfg, reason=reason, actor=actor, status=status, extra=extra
    )
    project.tracker.update(bead.id, planned.update)
    project.store.event(
        "state_changed",
        bead=bead.id,
        action=action,
        by=role,
        source=planned.source,
        target=planned.target,
        round=planned.round,
        assignee=planned.assignee,
        reason=reason.strip() or None,
        session=session or None,
    )
    project.store.wake()
    return planned


# ---- tests written first -------------------------------------------------------


def blob_of(cwd: Path, path: str, ref: str = "HEAD") -> str:
    """The git blob id of ``path`` at ``ref`` ("" when it is not there)."""
    proc = gitops.git(cwd, "rev-parse", "--verify", "--quiet", f"{ref}:{path}", check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def changed_tester_files(project: Project, bead_id: str, cwd: Path) -> list[str]:
    """The tests the tester wrote that the branch no longer holds unchanged."""
    files = project.store.bead_state(bead_id).get("tester_files") or {}
    return sorted(path for path, blob in files.items() if blob_of(cwd, path) != blob)


# ---- promotion ---------------------------------------------------------------


RUNG_CHEAP, RUNG_UP = "cheap", "up"


def on_cheap_rung(project: Project, bead_id: str) -> bool:
    """True while a bead is on its first, cheaper try ([routing] ladder)."""
    return project.store.bead_state(bead_id).get("rung") == RUNG_CHEAP


def promote(project: Project, bead: Bead, why: str) -> str | None:
    """Move ``bead`` up one tier. Returns the new tier, or None at the top.

    A bead on its first, cheaper try moves to its tier's own coder instead:
    the tier stays, and the next step up from there is the next tier.
    """
    old = tier_of(bead)
    if on_cheap_rung(project, bead.id):
        project.store.set_bead_state(bead.id, rung=RUNG_UP, gate_failures=0, no_progress=0)
        project.tracker.update(
            bead.id, Update(note=f"The cheaper first try did not finish it ({why}); "
                            f"the {old} tier's own coder takes over.")
        )  # fmt: skip
        project.store.event(
            "promotion", bead=bead.id, source=f"{old}, cheaper first try", target=old, reason=why
        )
        project.store.wake()
        return old
    new = next_tier(old)
    if new is None:
        return None
    note = f"Promoted from tier {old} to {new}: {why}"
    project.tracker.update(bead.id, tier_update(bead, new, note))
    project.store.set_bead_state(bead.id, gate_failures=0, no_progress=0)
    project.store.event("promotion", bead=bead.id, source=old, target=new, reason=why)
    project.store.wake()
    return new


def set_tier(project: Project, bead_id: str, tier: str, *, by: str = "human") -> Result:
    if tier not in TIERS:
        return Result.fail(f"tier must be one of {', '.join(TIERS)} (got {tier!r})", 2)
    bead = project.tracker.show(bead_id)
    project.tracker.update(bead_id, tier_update(bead, tier, f"Tier set to {tier} by {by}."))
    project.store.event("notice", bead=bead_id, text=f"tier set to {tier} by {by}")
    project.store.wake()
    return Result(True, f"{bead_id}: tier {tier}", data={"bead": bead_id, "tier": tier})


# ---- handoff -----------------------------------------------------------------


def _save_summary(project: Project, bead_id: str, round_no: int, summary: str) -> None:
    if summary.strip():
        folder = project.store.bead_dir(bead_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"summary-r{round_no}.md").write_text(summary.strip() + "\n")


def gate_runner(project: Project, bead: Bead) -> Callable[..., GateResult]:
    """Apply the same boundary at handoff, test proof, and trial merge."""
    if project.store.bead_state(bead.id).get("freehand_confined"):
        from forge.engines.freehand import confined_gate

        return confined_gate
    return run_gate


def handoff(
    project: Project,
    bead_id: str,
    *,
    role: str = "coder",
    cwd: Path,
    summary: str = "",
    session: str = "",
) -> Result:
    """The coder's last step: check the branch, run the gate, hand the bead on.

    Exit codes: 0 handed off; 2 refused or the gate failed once (fix it and run
    the command again); 3 stop now (the bead was promoted or parked).
    """
    cfg, tracker, store = project.cfg, project.tracker, project.store
    bead = tracker.show(bead_id)
    state = state_of(bead)
    gate_only = bead.metadata.get(META_REVIEW) == "gate" and state != "rebase"
    action = "handoff-gate-only" if gate_only else "handoff"
    try:
        plan(bead, action, role, cfg)
    except InvalidTransition as exc:
        return Result.fail(f"{bead_id}: {exc}", 2)

    base = base_of(project, bead)
    if not gitops.is_repo(cwd):
        return Result.fail(f"{cwd} is not a git checkout", 2)
    if gitops.is_primary(cwd):
        return Result.fail(
            "This is the primary checkout. Work and hand off from your worktree, never here.", 2
        )
    branch = gitops.current_branch(cwd)
    if branch in ("HEAD", base):
        return Result.fail(
            f"You are on '{branch}', not on the bead's work branch. Check it out first.", 2
        )
    expected = bead.metadata.get(META_BRANCH, "")
    if expected and branch != expected:
        return Result.fail(
            f"{bead_id} is being built on '{expected}', but you are on '{branch}'. "
            "Check out the bead's branch first.",
            2,
        )
    if not expected and not branch_belongs(branch, bead_id):
        return Result.fail(
            f"'{branch}' is not {bead_id}'s branch (its name must end in -{bead_id}).", 2
        )
    dirty = gitops.dirty_files(cwd)
    if dirty:
        listed = ", ".join(dirty[:8])
        return Result.fail(f"Commit your work first. Uncommitted changes: {listed}", 2)
    changed = changed_tester_files(project, bead_id, cwd)
    if changed:
        origin = str(store.bead_state(bead_id).get("tests_commit") or "")
        restore = f" Restore them with: git checkout {origin[:12]} -- {' '.join(changed[:6])}."
        return Result.fail(
            "These tests were written before your work and may not be changed or deleted: "
            f"{', '.join(changed[:8])}.{restore if origin else ''} If one of them contradicts "
            'the spec, run: forge park "<which test, and why it is wrong>" '
            '--option "<change the test to ...>" --option "<keep the test: ...>"',
            2,
        )
    if gitops.commits_ahead(cwd, base) == 0:
        return Result.fail(
            f"{branch} has no commits beyond {base}, so there is nothing to hand off. "
            'If the bead needs no change or cannot be done, run: forge park "<why>" --open',
            2,
        )
    if state == "rebase" and not gitops.is_ancestor(cwd, base, "HEAD"):
        return Result.fail(
            f"{branch} does not contain the tip of {base} yet. Rebase onto {base}, then run "
            "forge handoff again.",
            2,
        )

    sha = gitops.head(cwd)
    saved = store.bead_state(bead_id)
    if state == "returned" and saved.get("head") == sha and not saved.get("disputed"):
        return Result.fail(
            f"{bead_id} was returned with findings to fix, and the branch has no new commit "
            "since that review. Fix the findings and commit, or dispute one you think is wrong "
            '(forge dispute <finding> "<why>"), then run forge handoff again.',
            2,
        )
    # A secret in the diff stops here, before it can reach a reviewer, a
    # remote or the base branch. The message never shows the value.
    hits = scan_for_secrets(project, cwd, base)
    if hits:
        from forge import secretscan

        store.event(
            "check",
            bead=bead_id,
            what="secrets",
            passed=False,
            found=len(hits),
            session=session or None,
        )
        return Result.fail(
            f"{bead_id} was not handed off.\n"
            + secretscan.describe(hits)
            + "\nRemove it from the branch (amend or rewrite the commit that added it), then "
            "run forge handoff again.",
            2,
            bead=bead_id,
            secrets=len(hits),
        )
    runner = gate_runner(project, bead)
    result, rerun = gate_with_rerun(project, gate_of(project, bead), cwd, sha=sha, runner=runner)
    store.event(
        "gate",
        bead=bead_id,
        where="handoff",
        passed=result.passed,
        seconds=round(result.seconds, 1),
        sha=sha,
        session=session or None,
        flaky=rerun.get("flaky") or None,
    )
    if not result.passed:
        return _gate_failed(project, bead, result, role=role, session=session)
    proof_note = ""
    if cfg.tests.first != "off" and state != "rebase":
        refused, proof_note = tests_first(project, bead, cwd, base, session=session, runner=runner)
        if refused is not None:
            return refused

    short = sha[:9]
    planned = transition(
        project,
        bead,
        action,
        role,
        reason=f"{branch} at {short}; gate passed.{proof_note}",
        extra=Update(metadata={META_BRANCH: branch}),
        session=session,
    )
    store.set_bead_state(
        bead_id, gate_failures=0, no_progress=0, crashes=0, head=sha, branch=branch
    )
    if gate_only:
        # No model review follows: the gate was the review.
        store.set_bead_state(bead_id, reviewed_head=sha, merge_wait_since=time.time())
    _save_summary(project, bead_id, planned.round, summary)
    return Result(
        True,
        f"{bead_id} handed off: {planned.source} -> {planned.target}. Gate passed on {short}. "
        "Your work on this bead is done; end the session.",
        data={"bead": bead_id, "state": planned.target, "round": planned.round, "sha": sha},
    )


def _gate_failed(
    project: Project, bead: Bead, result: GateResult, *, role: str, session: str
) -> Result:
    store = project.store
    failures = int(store.bead_state(bead.id).get("gate_failures", 0)) + 1
    store.set_bead_state(bead.id, gate_failures=failures, last_gate_tail=result.tail)
    data: dict[str, Any] = {"bead": bead.id, "gate": "failed", "failures": failures}
    if failures < GATE_FAILURES_BEFORE_PROMOTION:
        return Result.fail(
            f"The gate failed ({result.summary()}), so {bead.id} was not handed off.\n"
            f"--- end of the gate output ---\n{result.tail}\n---\n"
            "Fix it, commit, and run forge handoff again. If the failure is not caused by your "
            'changes (the base branch is broken), run: forge block "<what fails>"',
            2,
            **data,
        )
    old = tier_of(bead)
    new = promote(project, bead, "the gate failed twice at handoff")
    if new is not None:
        return Result.fail(
            f"The gate failed again ({result.summary()}). {bead.id} moves from tier {old} to "
            f"{new}; a stronger model will continue from your commits. Stop now: do not change "
            "anything else and end the session.",
            3,
            promoted=new,
            **data,
        )
    transition(
        project,
        bead,
        "park",
        role,
        reason="the gate failed twice at handoff on the hard tier; see the gate output in "
        f".forge/state/beads/{bead.id}/state.json",
        session=session,
    )
    store.set_bead_state(bead.id, gate_failures=0)
    return Result.fail(
        f"The gate failed again ({result.summary()}) and {bead.id} is already on the hard tier, "
        "so it is parked for the human. Stop now and end the session.",
        3,
        parked=True,
        **data,
    )


# ---- park, block, notes ------------------------------------------------------


def park(
    project: Project,
    bead_id: str,
    why: str,
    *,
    role: str,
    cwd: Path | None = None,
    session: str = "",
    options: Sequence[str] = (),
    pick: int = 0,
    because: str = "",
    need_answers: bool = False,
) -> Result:
    """Stop work on a bead and ask the human.

    ``options`` are the answers the person can pick between (``pick`` is the
    one the asker would choose, from 1). With ``need_answers`` a question
    without any is refused: an agent has to offer answers, or say that the
    question has none (the caller then passes ``need_answers=False``).
    """
    from forge import questions

    if not why.strip():
        return Result.fail('Say why: forge park "<the reason, and what you need to continue>"', 2)
    answers = list(options)
    if answers or pick:
        problem = questions.check(answers, pick)
        if problem:
            return Result.fail(f"{problem}\n{questions.HINT}", 2)
    elif need_answers:
        return Result.fail(f"The question has no answers to pick from.\n{questions.HINT}", 2)
    bead = project.tracker.show(bead_id)
    # A bead with no branch and no work goes back to "open", as in loop-engineering.
    has_work = bool(bead.metadata.get(META_BRANCH)) or (
        gitops.find_branch(project.cfg.primary, bead_id) is not None
        if gitops.is_repo(project.cfg.primary)
        else False
    )
    # Kept before the state changes: whoever hears of the change (Telegram,
    # the app) can list the answers straight away.
    if answers:
        questions.save(
            project, bead_id, question=why, by=role, options=answers, pick=pick, because=because
        )
    else:
        questions.clear(project, bead_id)
    try:
        planned = transition(
            project,
            bead,
            "park",
            role,
            reason=why,
            status="in_progress" if has_work else "open",
            session=session,
        )
    except InvalidTransition as exc:
        questions.clear(project, bead_id)
        return Result.fail(f"{bead_id}: {exc}", 2)
    return Result(
        True,
        f"{bead_id} is parked for {project.cfg.project.human}. End the session.",
        data={"bead": bead_id, "state": planned.target, "options": answers},
    )


def verify_base(project: Project, base: str, gate: str) -> GateResult:
    """Run the gate on the tip of ``base`` in the merge worktree (cached per commit)."""
    cfg = project.cfg
    sha = gitops.head(cfg.primary, base)
    cache_path = cfg.state_dir / "gate-cache.json"
    cache = read_json(cache_path, {}) or {}
    key = f"{sha}:{gate}"
    if key in cache:
        return GateResult(**cache[key])
    worktree = cfg.merge_worktree()
    gitops.ensure_worktree(cfg.primary, worktree, sha)
    gitops.git(worktree, "reset", "--quiet", "--hard")
    gitops.checkout_detached(worktree, sha)
    # With a rerun: a test that passes the second time is flaky, and a flaky
    # test must never get a broken-main bug filed.
    result, _ = gate_with_rerun(project, gate, worktree, sha=sha)
    if not result.timed_out:
        cache = {key: result.__dict__, **dict(list(cache.items())[:20])}
        write_json_atomic(cache_path, cache)
    return result


def gate_with_rerun(
    project: Project,
    command: str,
    cwd: Path,
    *,
    sha: str = "",
    runner: Callable[..., GateResult] = run_gate,
) -> tuple[GateResult, dict[str, Any]]:
    """Run a gate; a failure is run once more before it is believed, and tests
    that fail only the first time go on the project's flaky list."""
    from forge import flaky

    cfg = project.cfg
    known = flaky.FlakyList(cfg.forge_dir / "flaky.json")
    result, info = flaky.run_gate_with_rerun(
        command,
        cwd,
        timeout=parse_duration(cfg.project.gate_timeout),
        flaky=known,
        rerun=cfg.flaky.rerun,
        runner=runner,
        sha=sha,
    )
    if info.get("flaky"):
        project.store.event(
            "notice", text="flaky tests passed on a rerun: " + ", ".join(info["flaky"][:5])
        )
    return result, info


def scan_for_secrets(project: Project, cwd: Path, base: str, ref: str = "HEAD") -> list[Any]:
    """Possible secrets in the lines ``base...ref`` adds ([] when the scan is off)."""
    cfg = project.cfg
    if not cfg.secrets.scan:
        return []
    from forge import secretscan

    # Commit by commit, not only the net diff: a secret that one commit adds
    # and a later one removes is still in the history that gets merged or pushed.
    # A scan that cannot run is a refusal, not a pass.
    def failed(what: str) -> list[Any]:
        return [
            secretscan.Hit(
                "(scan)",
                0,
                "scan-error",
                f"the secret scan could not read {what}; fix that, or turn the scan off "
                "with [secrets] scan = false",
            )
        ]

    try:
        commits = gitops.out(cwd, "rev-list", "--reverse", f"{base}..{ref}").split()
    except gitops.GitError:
        return failed(f"the commits between {base} and {ref}")
    hits: list[Any] = []
    seen: set[tuple[str, int, str]] = set()
    # (from, to) pairs; a very long branch also gets its net diff, so that
    # nothing still present can hide in the commits before the window.
    pairs = [(f"{commit}^", commit) for commit in commits[-SECRET_SCAN_COMMITS:]]
    if len(commits) > SECRET_SCAN_COMMITS:
        pairs.append((base, ref))
    for parent, commit in pairs:
        if not gitops.ok(cwd, "rev-parse", "--verify", "--quiet", parent):
            continue  # a root commit has no parent to compare with
        try:
            found = secretscan.scan_diff(cwd, parent, commit, allow=cfg.secrets.allow)
        except gitops.GitError:
            return failed(f"commit {commit[:9]}")
        for hit in found:
            key = (hit.file, hit.line, hit.kind)
            if key not in seen:
                seen.add(key)
                hits.append(hit)
    return hits


def tests_first(
    project: Project,
    bead: Bead,
    cwd: Path,
    base: str,
    *,
    session: str = "",
    runner: Callable[..., GateResult] = run_gate,
) -> tuple[Result | None, str]:
    """The proof that the bead's tests came first: on the base commit, with
    only the new test files added, the tests must fail.

    Returns (a refusal or None, a sentence for the handoff note).
    """
    from forge import testsfirst

    cfg, store = project.cfg, project.store
    proof = testsfirst.prove(
        cwd,
        base,
        patterns=cfg.tests.patterns,
        command=cfg.tests.command,
        timeout=parse_duration(cfg.tests.timeout),
        scratch=cfg.state_dir / "tmp",
        setup=cfg.project.setup,
        runner=runner,
    )
    store.set_bead_state(
        bead.id, tests_first={"status": proof.status, "tests": proof.tests, "detail": proof.detail}
    )
    store.event(
        "check",
        bead=bead.id,
        what="tests-first",
        status=proof.status,
        passed=proof.status == "proved",
        tests=proof.tests or None,
        session=session or None,
    )
    text = testsfirst.describe(proof)
    if cfg.tests.first == "require" and proof.status in ("not-proved", "no-tests"):
        why = (
            "Write a test that fails without your change, commit it, and run forge handoff again."
            if proof.status == "not-proved"
            else "Add a test for what the bead asks, commit it, and run forge handoff again. "
            'If the bead really cannot be tested, run: forge park "<why>" --open'
        )
        return Result.fail(
            f"{bead.id} was not handed off. {text} {why}", 2, bead=bead.id, tests_first=proof.status
        ), ""
    if proof.status == "error" and cfg.tests.first == "require":
        return Result.fail(
            f"{bead.id} was not handed off. {text} Correct the check and retry.",
            2,
            bead=bead.id,
            tests_first=proof.status,
        ), ""
    if proof.status == "error":
        return None, f" {text}"  # the reason, where the person and the reviewer read it
    return None, f" Tests first: {proof.status}."


def file_broken_main(project: Project, base: str, result: GateResult, context: str) -> Bead:
    """The open bug for a base branch that fails the gate; filed if there is none."""
    bug = find_broken_main_bug(project)
    if bug is not None:
        return bug
    first = next((line for line in context.splitlines() if line.strip()), "")
    return project.tracker.create(
        f"{base} fails the gate: {first.split(': ', 1)[-1][:80]}",
        issue_type="bug",
        description=(
            f"`{result.command}` fails on {base} at {result.sha[:9]}.\n\n"
            f"{context.strip()}\n\n"
            f"End of the gate output:\n\n{result.tail}"
        ),
        acceptance=f"The gate passes on {base}.",
        labels=[LABEL_BROKEN_MAIN, "tier:standard"],
        assignee=project.cfg.agents.coder,
        priority=0,
    )


def find_broken_main_bug(project: Project) -> Bead | None:
    bugs = project.tracker.list(labels=[LABEL_BROKEN_MAIN])
    return bugs[0] if bugs else None


def block(
    project: Project,
    bead_id: str,
    what: str,
    *,
    role: str,
    in_session: bool = False,
    session: str = "",
) -> Result:
    """Report that the base branch fails the gate.

    Inside a session the claim is only recorded: the session cannot write in
    the merge worktree, so the dispatcher checks the base when the session
    ends. Outside a session the check runs now.
    """
    if not what.strip():
        return Result.fail('Say what fails: forge block "<the failing check on the base>"', 2)
    bead = project.tracker.show(bead_id)
    try:
        plan(bead, "block", role, project.cfg)
    except InvalidTransition as exc:
        return Result.fail(f"{bead_id}: {exc}", 2)
    if LABEL_BROKEN_MAIN in bead.labels:
        return Result.fail(
            f"{bead_id} is the bug for the broken base branch: fixing that failure is this "
            "bead's work, so it cannot be blocked behind it.",
            2,
        )
    if in_session:
        project.store.set_bead_state(bead_id, block_request=what)
        project.store.wake()
        return Result(
            True,
            f"Recorded. forge will run the gate on {base_of(project, bead)} when this session "
            "ends, and block the bead if the base really fails. Stop now and end the session.",
            data={"bead": bead_id, "requested": True},
        )
    return resolve_block(project, bead, what, role=role, session=session)


def resolve_block(
    project: Project, bead: Bead, what: str, *, role: str = "forge", session: str = ""
) -> Result:
    """Check the base; block the bead behind a broken-main bug if it fails."""
    base = base_of(project, bead)
    result = verify_base(project, base, gate_of(project, bead))
    project.store.set_bead_state(bead.id, block_request=None)
    project.store.event(
        "gate",
        bead=bead.id,
        where="base",
        passed=result.passed,
        sha=result.sha,
        seconds=round(result.seconds, 1),
    )
    if result.passed:
        return Result.fail(
            f"{base} passes the gate at {result.sha[:9]}, so {bead.id} is not blocked: the "
            "failure comes from the branch.",
            2,
            bead=bead.id,
            base_passes=True,
        )
    bug = file_broken_main(
        project, base, result, f"Reported while working on {bead.id}: {what.strip()}"
    )
    if bug.id != bead.id and all(d.id != bug.id for d in bead.dependencies):
        project.tracker.add_dep(bead.id, bug.id)
    transition(
        project, bead, "block", role, reason=f"Waiting for {bug.id}. {what}", session=session
    )
    return Result(
        True,
        f"{bead.id} is blocked behind {bug.id} ({base} fails the gate).",
        data={"bead": bead.id, "bug": bug.id, "state": "blocked"},
    )


def note(project: Project, bead_id: str, text: str, *, actor: str) -> Result:
    if not text.strip():
        return Result.fail("The note is empty.", 2)
    project.tracker.update(bead_id, Update(note=f"{actor}: {text.strip()}"))
    return Result(True, f"Note added to {bead_id}.", data={"bead": bead_id})


def discovered(
    project: Project,
    bead_id: str,
    title: str,
    *,
    issue_type: str = "task",
    description: str = "",
    actor: str,
) -> Result:
    """File work found while doing something else. It is not started: the new
    bead is unassigned until the human refines and assigns it."""
    if issue_type not in ("task", "bug", "feature", "chore"):
        return Result.fail("--type must be task, bug, feature or chore", 2)
    new = project.tracker.create(
        title,
        issue_type=issue_type,
        description=(
            description.strip() + f"\n\nDiscovered by {actor} while working on {bead_id}."
        ).strip(),
        labels=["forge:discovered"],
    )
    project.tracker.update(bead_id, Update(note=f"{actor} filed {new.id}: {title}"))
    project.store.event("notice", bead=bead_id, text=f"discovered work filed as {new.id}")
    return Result(True, f"Filed {new.id}. Carry on with {bead_id}.", data={"created": new.id})


# ---- the human's commands ----------------------------------------------------


def classify_decision(text: str) -> str:
    """ "accept" when the decision accepts the work as it is, else "fix"."""
    return "accept" if _ACCEPTS.match(text.strip()) else "fix"


# "accept as is", "accepted", "non-blocking", "merge as is", "ship it"; but not
# "acceptance criteria are wrong".
_ACCEPTS = re.compile(
    r"(accept(ed)?\b(?!\s+criteri)|non-?blocking\b|merge (it )?as[- ]is\b|ship it\b)",
    re.IGNORECASE,
)


def _asked(bead: Bead) -> str:
    """What the bead was stopped for: the last question in its notes, or ""."""
    for line in reversed(bead.notes.splitlines()):
        for marker in ("Parked by ", "Escalated to "):
            if marker in line:
                return line.split(marker, 1)[1].partition(": ")[2].strip()[:600]
    return ""


def decide(
    project: Project,
    bead_id: str,
    text: str,
    *,
    outcome: str | None = None,
    via: str = "",
    rule: str = "",
    budget_only: bool = False,
) -> Result:
    """Record the human's decision on an escalated or parked bead and route it.

    ``outcome``: "accept" sends the work to merge as it is, "fix" sends it to
    the coder with the decision in the brief, "review" restarts the review.
    When not given, it is read from the first words of the text.

    A decision on an escalated bead is a ruling on review findings, so it is
    added to the precedents the judge reads: ``rule`` if given, else the text.
    """
    if not text.strip():
        return Result.fail("The decision is empty.", 2)
    cfg = project.cfg
    bead = project.tracker.show(bead_id)
    outcome = outcome or classify_decision(text)
    action = {"accept": "decide-accept", "fix": "decide-fix", "review": "rereview"}.get(outcome)
    if action is None:
        return Result.fail("outcome must be accept, fix or review", 2)
    reason = f"({via}) {text.strip()}" if via else text.strip()
    if outcome in ("accept", "review") and not bead.metadata.get(META_BRANCH):
        return Result.fail(
            f"{bead_id} has no handed-off work to {outcome}. Use --fix to send it to the coder.", 2
        )
    try:
        if action == "rereview":
            # The note still starts with "Decision from <human>", as a decision does.
            extra = Update(note=f"Decision from {cfg.project.human}: {reason}")
            planned = transition(
                project, bead, action, "human", reason="after the decision", extra=extra
            )
            from forge import findings

            findings.supersede(project.store.bead_dir(bead_id), max(bead.round, 1))
        elif action == "decide-fix" and state_of(bead) == "verify":
            # Start from the current target. A PR for the previous version may still
            # be visible as MERGED, so give the correction a distinct branch too.
            branch = gitops.branch_name(bead_id, f"retry {time.time_ns()} {bead.title}")
            planned = transition(
                project,
                bead,
                action,
                "human",
                reason=reason,
                extra=Update(metadata={META_BRANCH: branch}),
            )
            project.store.set_bead_state(
                bead_id,
                branch=branch,
                pr=None,
                pr_url=None,
                pr_checked=0,
                pushed_head=None,
                head=None,
                reviewed_head=None,
                merged_sha=None,
            )
        else:
            planned = transition(project, bead, action, "human", reason=reason)
    except InvalidTransition as exc:
        return Result.fail(f"{bead_id}: {exc}", 2)
    store = project.store
    state = store.bead_state(bead_id)
    if not budget_only and outcome == "fix" and state.get("tester_files"):
        # The tests written first were the definition of done until the human
        # ruled; the ruling now is. The coder may bring those tests in line
        # with it (a reviewer still reads every change to a test).
        store.set_bead_state(bead_id, tester_files={}, tests_unlocked=sorted(state["tester_files"]))
    decisions = [
        *state.get("decisions", []),
        {
            "text": text.strip(),
            "outcome": outcome,
            "round": bead.round,
            "asked": str((state.get("question") or {}).get("text") or "") or _asked(bead),
        },
    ]
    store.set_bead_state(
        bead_id,
        decisions=decisions,
        rounds_base=state.get("rounds_base", 0) if budget_only else bead.round,
        gate_failures=0,
        no_progress=0,
        crashes=0,
        question=None,  # answered
    )
    if outcome == "accept":
        # The human accepted the handed-off commit as it is: that commit is
        # what may be merged.
        store.set_bead_state(
            bead_id, reviewed_head=state.get("head", ""), merge_wait_since=time.time()
        )
    precedent = ""
    if rule.strip() or state_of(bead) == "escalated":
        from forge import precedents

        precedent = precedents.append(cfg, rule.strip() or text, bead=bead_id)
    store.event(
        "decision",
        bead=bead_id,
        outcome=outcome,
        text=text.strip(),
        via=via or None,
        round=bead.round,
        was=state_of(bead),
        precedent=precedent or None,
    )
    return Result(
        True,
        f"{bead_id}: decision recorded ({outcome}); now {planned.target}, with {planned.assignee}.",
        data={
            "bead": bead_id,
            "outcome": outcome,
            "state": planned.target,
            "precedent": precedent,
        },
    )


def drop(project: Project, bead_id: str, why: str = "", *, via: str = "") -> Result:
    """The human gives a bead up: it is closed and nothing of it is merged.

    Its branch and commits stay where they are, so the work can be looked at
    or picked up again by hand.
    """
    reason = (f"({via}) " if via else "") + (why.strip() or "no reason given")
    try:
        bead = project.tracker.show(bead_id)
        if bead.metadata.get(work.CHECK):
            for other in project.tracker.list(
                statuses=("open", "in_progress", "blocked", "deferred")
            ):
                if bead_id in other.metadata.get(work.INPUTS, "").split():
                    return Result.fail(f"Drop dependent work ({other.id}) before {bead_id}.", 2)
        planned = transition(
            project, bead, "drop", "human", reason=reason, extra=Update(add_labels=(LABEL_DROPPED,))
        )
    except InvalidTransition as exc:
        return Result.fail(f"{bead_id}: {exc}", 2)
    project.store.set_bead_state(bead_id, question=None)
    project.store.event("dropped", bead=bead_id, text=why.strip() or None, via=via or None)
    return Result(
        True,
        f"{bead_id} is dropped: closed, nothing merged.",
        data={"bead": bead_id, "state": planned.target},
    )


def verify(project: Project, bead_id: str, text: str, *, failed: bool = False) -> Result:
    """A real observation and the dependency release are one tracker update."""
    text = text.strip()
    if not text or len(text) > 1000:
        return Result.fail("Describe what you observed in 1–1000 characters.", 2)
    outcome = "fail" if failed else "pass"
    try:
        planned = transition(
            project,
            bead_id,
            "check-failed" if failed else "verified",
            "human",
            reason=text,
            extra=Update(metadata={work.EVIDENCE: text, work.OUTCOME: outcome}),
        )
    except InvalidTransition as exc:
        return Result.fail(f"{bead_id}: {exc}", 2)
    message = (
        "Check failed. Dependent work waits. Revise the approach and check again."
        if failed
        else "Check passed. Dependent tasks can proceed when ready."
    )
    return Result(True, message, data={"bead": bead_id, "state": planned.target})


def done(project: Project, bead_id: str) -> Result:
    try:
        planned = transition(project, bead_id, "done", "human")
    except InvalidTransition as exc:
        return Result.fail(f"{bead_id}: {exc}", 2)
    return Result(True, f"{bead_id} is done.", data={"bead": bead_id, "state": planned.target})


# ---- status ------------------------------------------------------------------


def status(project: Project) -> Result:
    """Every open bead, grouped by who it is waiting on."""
    cfg = project.cfg
    try:
        beads = project.tracker.list()
        ready = project.tracker.ready_ids()
    except TrackerError as exc:
        return Result.fail(f"bd is unavailable: {exc}", 1)
    rows = []
    for bead in beads:
        state = state_of(bead)
        role = cfg.role_of(bead.assignee)
        if state == NEW and role != "coder":
            waiting = "refine" if not bead.is_epic else "plan"
        else:
            waiting = WAITING_ON.get(state, "?")
        if state == NEW and bead.status == "open" and bead.id not in ready:
            waiting = "blockers"
        rows.append(
            {
                "id": bead.id,
                "title": bead.title,
                "state": state,
                "round": bead.round,
                "tier": bead.tier or "",
                "assignee": bead.assignee,
                "status": bead.status,
                "priority": bead.priority,
                "type": bead.issue_type,
                "waiting_on": waiting,
            }
        )
    order = [
        "human",
        "coder",
        "reviewer",
        "judge",
        "planner",
        "forge",
        "plan",
        "refine",
        "blockers",
    ]
    lines: list[str] = []
    for who in order:
        group = [r for r in rows if r["waiting_on"] == who]
        if not group:
            continue
        title = {
            "human": f"Waiting for {cfg.project.human}",
            "coder": f"Coder ({cfg.agents.coder})",
            "reviewer": f"Reviewer ({cfg.agents.reviewer})",
            "judge": "Judge",
            "planner": "Planner",
            "forge": "Merge queue and checks",
            "plan": "Epics not planned yet",
            "refine": "Not assigned to an agent",
            "blockers": "Waiting for other beads",
        }[who]
        lines.append(f"{title}:")
        for r in group:
            tier = f" {r['tier']}" if r["tier"] else ""
            rnd = f" r{r['round']}" if r["round"] else ""
            lines.append(
                f"  {r['id']:<14} {r['state']:<11}{tier}{rnd}  P{r['priority']}  {r['title']}"
            )
    if not lines:
        lines.append("No open beads.")
    return Result(True, "\n".join(lines), data={"beads": rows})


def safe(func: Any, *args: Any, **kwargs: Any) -> Result:
    """Run a command function, turning tracker and git failures into a Result."""
    try:
        result: Result = func(*args, **kwargs)
        return result
    except StaleGuard as exc:
        return Result.fail(f"The bead changed while the command ran; nothing was written. {exc}", 1)
    except TrackerError as exc:
        return Result.fail(f"bd error: {exc}", 1)
    except gitops.GitError as exc:
        return Result.fail(str(exc), 1)
