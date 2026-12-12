"""The review flow: findings in, judge when something would block, outcome out.

The dispatcher calls these after a reviewer or judge session; the ``forge
findings`` and ``forge rulings`` commands call the same functions when an
engine cannot return structured output and submits a file instead.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from forge import actions, findings, gitops, precedents, speccheck
from forge.api import Project, Result
from forge.beads import LABEL_FOLLOW_UP, Bead, Update
from forge.findings import Finding, FindingsError, Review
from forge.records import read_json, write_json_atomic


def current_round(bead: Bead) -> int:
    return max(bead.round, 1)


def submit_findings(
    project: Project, bead_id: str, data: Any, *, reviewer: str = "", session: str = ""
) -> Result:
    """Validate and store a reviewer's findings for the bead's current round,
    and apply the blocking policy. Does not move the bead."""
    bead = project.tracker.show(bead_id)
    if bead.loop not in ("review", "judge"):
        return Result.fail(f"{bead_id} is in state '{bead.loop}', not in review.", 2)
    round_no = current_round(bead)
    try:
        review = findings.parse(data, bead=bead_id, round_no=round_no)
    except FindingsError as exc:
        return Result.fail(f"The findings are not usable: {exc}", 2)
    store = project.store
    bead_dir = store.bead_dir(bead_id)
    state = store.bead_state(bead_id)
    review.head = str(state.get("head", ""))
    review.base = actions.base_of(project, bead)
    review.reviewer = reviewer
    previous = findings.latest(bead_dir, before=round_no)
    changed = None
    if previous is not None and previous.head and review.head:
        try:
            changed = gitops.changed_lines(project.cfg.primary, previous.head, review.head)
        except gitops.GitError:
            changed = None
    findings.apply_policy(review, previous, changed)
    for f in review.findings:
        if f.proposed and speccheck.cites_look(f.spec, bead.acceptance):
            # The criterion is the person's to judge after the merge.
            f.proposed, f.severity = False, "P1"
            f.demoted = "the criterion is marked LOOK: it is the person's to judge, not a test's"
    findings.save(bead_dir, review)
    for f in review.findings:
        store.event(
            "finding",
            bead=bead_id,
            session=session or None,
            round=round_no,
            id=f.id,
            severity=f.severity,
            reported=f.reported_severity,
            proposed=f.proposed,
            where=f.where(),
            title=f.title,
            demoted=f.demoted or None,
        )
    store.wake()
    proposed = len(review.proposed())
    return Result(
        True,
        f"{len(review.findings)} findings recorded for {bead_id} round {round_no} "
        f"({proposed} proposed as blocking). End the session.",
        data={
            "bead": bead_id,
            "round": round_no,
            "findings": len(review.findings),
            "proposed": proposed,
        },
    )


def conclude_review(project: Project, bead: Bead, *, session: str = "") -> str:
    """Move a reviewed bead on: to the judge if anything would block, else pass.

    Returns ``pass``, ``judge`` or ``missing`` (no findings were stored).
    """
    review = findings.load(project.store.bead_dir(bead.id), current_round(bead))
    if review is None:
        return "missing"
    proposed = review.proposed()
    counts = f"{len(review.findings)} findings, {len(proposed)} proposed as blocking"
    if proposed and not review.for_judge():
        # Every proposed finding was settled by its test: there is nothing for
        # a judge to rule on.
        review.judged = True
        findings.save(project.store.bead_dir(bead.id), review)
        actions.transition(
            project,
            bead,
            "to-judge",
            "forge",
            reason=counts + ", settled by tests.",
            session=session,
        )
        return conclude_judge(project, project.tracker.show(bead.id), session=session)
    if proposed:
        actions.transition(project, bead, "to-judge", "forge", reason=counts + ".", session=session)
        return "judge"
    listed = len(review.findings)
    reason = "No findings." if not listed else f"{listed} non-blocking findings."
    _pass(project, bead, review, reason, session=session)
    return "pass"


def _pass(project: Project, bead: Bead, review: Review, reason: str, *, session: str) -> None:
    head = str(project.store.bead_state(bead.id).get("head", ""))
    actions.transition(project, bead, "pass", "forge", reason=reason, session=session)
    patch = ""
    if head:
        try:
            patch = gitops.patch_id(project.cfg.primary, actions.base_of(project, bead), head)
        except gitops.GitError:
            patch = ""
    project.store.set_bead_state(
        bead.id, reviewed_head=head, reviewed_patch=patch, merge_wait_since=time.time()
    )


def settle_by_tests(
    project: Project, bead: Bead, worktree: Path, *, session: str = ""
) -> str | None:
    """From the second round: when every confirmed finding of the last round
    came with a test that failed, run forge's copies of those tests on the new
    commit. All pass: the round passes. Any still fails: back to the coder.

    Returns None when a reviewer has to look (no such tests, a dispute, the
    setting is off), else what ``conclude_judge`` would return.
    """
    from forge import repro

    cfg, store = project.cfg, project.store
    round_no = current_round(bead)
    if round_no < 2 or cfg.review.round2 != "repro" or not repro.enabled(cfg):
        return None
    bead_dir = store.bead_dir(bead.id)
    if findings.load(bead_dir, round_no) is not None:
        return None
    blockers = repro.provable(findings.latest(bead_dir, before=round_no), bead_dir)
    disputed = {d.get("finding") for d in disputes(project, bead.id)}
    if not blockers or disputed & {f.id for f in blockers}:
        return None
    head = str(store.bead_state(bead.id).get("head", ""))
    try:
        states = repro.rerun(cfg, worktree, blockers, bead_dir)
    finally:
        gitops.git(worktree, "checkout", "--quiet", "--force", "--detach", head or "HEAD")
        gitops.git(worktree, "clean", "-fdq")
    unusable = sorted(i for i, state in states.items() if state in ("broken", "missing"))
    if unusable:
        # A test that fails says the finding is not fixed. A test that cannot be
        # RUN on the new commit says nothing: on a real run a reviewer's test
        # built only while the defect was there, so no fix could ever make it
        # pass and the bead went round in circles. A reviewer has to look.
        store.set_bead_state(bead.id, proofs_unusable=unusable)
        store.event("repro_round", bead=bead.id, round=round_no, unusable=len(unusable))
        return None
    store.set_bead_state(bead.id, proofs_unusable=None)
    failing = [f for f in blockers if states.get(f.id) != "passes"]
    review = Review(
        bead=bead.id,
        round=round_no,
        head=head,
        base=actions.base_of(project, bead),
        reviewer="forge (the tests of the last round)",
        summary=f"{len(blockers) - len(failing)} of {len(blockers)} proving tests now pass.",
        submitted_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        judged=True,
    )
    for number, old in enumerate(failing, 1):
        again = Finding(
            id=f"r{round_no}-{number}",
            file=old.file,
            line=old.line,
            severity="P0",
            reported_severity="P0",
            title=old.title,
            problem=f"Not fixed: the test that proved {old.id} still fails. {old.problem}",
            evidence=old.evidence,
            spec=old.spec,
            kind="unfixed",
            refers_to=old.id,
            round=round_no,
            proposed=True,
            repro_file=old.repro_file,
            repro="fails",
            auto=True,
            ruling="blocks",
            ruling_reason="The test that proved it still fails.",
        )
        copy = repro.kept(bead_dir, again)
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_text(repro.kept(bead_dir, old).read_text())
        review.findings.append(again)
    findings.save(bead_dir, review)
    store.event(
        "repro_round", bead=bead.id, round=round_no, tests=len(blockers), failing=len(failing)
    )
    if not failing:
        _pass(
            project,
            bead,
            review,
            f"The {len(blockers)} test(s) that proved the findings of round {round_no - 1} "
            "now pass (no reviewer session).",
            session=session,
        )
        return "pass"
    actions.transition(
        project,
        bead,
        "to-judge",
        "forge",
        reason=f"{len(failing)} proving test(s) still fail.",
        session=session,
    )
    return conclude_judge(project, project.tracker.show(bead.id), session=session)


# ---- the judge -------------------------------------------------------------------


def disputes(project: Project, bead_id: str) -> list[dict[str, Any]]:
    data = read_json(project.store.bead_dir(bead_id) / "disputes.json", [])
    return data if isinstance(data, list) else []


def dispute(project: Project, bead_id: str, finding_id: str, why: str, *, actor: str) -> Result:
    """The coder says a confirmed finding is wrong. The judge reads this when
    the finding comes up again; no code change is needed to hand off."""
    if not why.strip():
        return Result.fail('Say why: forge dispute <finding-id> "<why, with the evidence>"', 2)
    known = {f.id for r in findings.load_all(project.store.bead_dir(bead_id)) for f in r.findings}
    if finding_id not in known:
        listed = ", ".join(sorted(known)) or "none"
        return Result.fail(f"{finding_id} is not a finding of {bead_id} (known: {listed}).", 2)
    rows = disputes(project, bead_id)
    rows.append({"finding": finding_id, "why": why.strip(), "by": actor})
    write_json_atomic(project.store.bead_dir(bead_id) / "disputes.json", rows)
    project.store.set_bead_state(bead_id, disputed=True)
    project.tracker.update(bead_id, Update(note=f"{actor} disputes {finding_id}: {why.strip()}"))
    return Result(True, f"Dispute recorded for {finding_id}.", data={"finding": finding_id})


def judge_input(project: Project, bead: Bead, review: Review) -> str:
    """Everything the judge rules from: findings, disputes, hunks, precedents."""
    cfg = project.cfg
    asked = review.for_judge()
    parts = ["## Findings to rule on", findings.render(asked)]
    relevant = {f.id for f in asked} | {f.refers_to for f in asked}
    said = [d for d in disputes(project, bead.id) if d.get("finding") in relevant]
    if said:
        parts.append("## The coder's disputes")
        parts += [f"- {d['finding']}: {d['why']}" for d in said]
    decisions = project.store.bead_state(bead.id).get("decisions") or []
    if decisions:
        parts.append(f"## Earlier decisions by {cfg.project.human} on this bead")
        parts += [f"- {d.get('text', '')}" for d in decisions[-3:]]
    hunks: list[str] = []
    seen: set[tuple[str, int]] = set()
    if review.head:
        for f in asked:
            key = (f.file, f.line // 40)
            if key in seen:
                continue
            seen.add(key)
            try:
                hunk = gitops.hunks_near(cfg.primary, review.base, review.head, f.file, f.line)
            except gitops.GitError:
                hunk = ""
            if hunk:
                hunks.append(f"### {f.where()} ({f.id})\n```diff\n{hunk[:6000]}\n```")
    if hunks:
        parts.append("## The diff hunks the findings point at")
        parts += hunks
    rules = precedents.load(cfg)
    parts.append("## Precedents")
    parts.append(rules or "(none yet)")
    from forge import rulings

    similar = rulings.render(cfg, [f"{f.problem} {f.file}" for f in asked])
    if similar:
        parts.append(similar)
    return "\n\n".join(parts)


def submit_rulings(project: Project, bead_id: str, data: Any, *, session: str = "") -> Result:
    bead = project.tracker.show(bead_id)
    if bead.loop != "judge":
        return Result.fail(f"{bead_id} is in state '{bead.loop}', not with the judge.", 2)
    bead_dir = project.store.bead_dir(bead_id)
    review = findings.load(bead_dir, current_round(bead))
    if review is None:
        return Result.fail(f"{bead_id} has no findings for round {current_round(bead)}.", 2)
    try:
        findings.apply_rulings(review, data)
    except FindingsError as exc:
        return Result.fail(f"The rulings are not usable: {exc}", 2)
    findings.save(bead_dir, review)
    for f in review.for_judge():
        project.store.event(
            "ruling",
            bead=bead_id,
            session=session or None,
            round=review.round,
            id=f.id,
            ruling=f.ruling,
            reason=f.ruling_reason,
            title=f.title,
        )
    project.store.wake()
    counts = {r: sum(1 for f in review.for_judge() if f.ruling == r) for r in findings.RULINGS}
    return Result(
        True,
        f"Rulings recorded for {bead_id}: " + ", ".join(f"{n} {r}" for r, n in counts.items() if n),
        data={"bead": bead_id, **counts},
    )


MAX_PROOF_LINES = 80
FOLLOW_UP_SCOPE = (
    "In scope: only the case described here. Other inputs and behaviour do not need to change."
)
_FOLLOW_UP_FROM = re.compile(r"Follow-up from (\S+) \(.*\), review round \d+, finding (\S+) at")


def _proof(project: Project, bead_id: str, finding: Finding) -> tuple[str, str]:
    """(file name, text) of the test forge kept for a finding, or ("", "")."""
    from forge import repro

    if not finding.repro_file:
        return "", ""
    copy = repro.kept(project.store.bead_dir(bead_id), finding)
    try:
        text = copy.read_text()
    except OSError:
        return "", ""
    if len(text.splitlines()) > MAX_PROOF_LINES:
        return "", ""
    return finding.repro_file, text.rstrip()


PROOF_LEAD = "A test that shows it"


def _proof_block(proof_file: str, proof: str) -> str:
    return (
        f"{PROOF_LEAD} (kept from the review; add it as `{proof_file}`):\n\n```python\n{proof}\n```"
    )


def follow_up_spec(title: str, proof_file: str) -> str:
    """Acceptance criteria for a follow-up, so that it can be assigned as filed."""
    covered = (
        f"2. The test given in the description is in the test suite as `{proof_file}` and passes."
        if proof_file
        else "2. A new test covers the case and fails without the fix."
    )
    return "\n".join(
        [
            f"1. The problem in the title no longer occurs: {title.rstrip('.')}.",
            covered,
            "3. The project's gate passes.",
        ]
    )


def _follow_up_tier(parent: Bead | None) -> str:
    # A follow-up is one defect: never harder than standard, trivial under a trivial bead.
    return "trivial" if parent is not None and parent.tier == "trivial" else "standard"


def file_follow_up(project: Project, bead: Bead, finding: Finding) -> str:
    """One finding as a new, unassigned bead. Returns its id.

    The bead is filed complete: numbered criteria, the scope, a tier and, when
    a test proved the finding, that test. forge's own spec check passes on it,
    so the human can hand it to a coder with one click.
    """
    body = [finding.problem]
    if finding.evidence:
        body.append(f"Evidence: {finding.evidence}")
    if finding.spec:
        body.append(f"Spec: {finding.spec}")
    proof_file, proof = _proof(project, bead.id, finding)
    if proof:
        body.append(_proof_block(proof_file, proof))
    body.append(FOLLOW_UP_SCOPE)
    body.append(
        f"Follow-up from {bead.id} ({bead.title}), review round {finding.round}, "
        f"finding {finding.id} at {finding.where()}."
    )
    new = project.tracker.create(
        finding.title,
        issue_type="task",
        description="\n\n".join(body),
        acceptance=follow_up_spec(finding.title, proof_file),
        labels=[LABEL_FOLLOW_UP, f"tier:{_follow_up_tier(bead)}"],
        priority=min(bead.priority + 1, 4),
    )
    return new.id


def source_of(project: Project, bead: Bead) -> tuple[str, Finding | None]:
    """(parent bead id, finding) a follow-up bead was filed from, as far as known."""
    found = _FOLLOW_UP_FROM.search(bead.description)
    if not found:
        return "", None
    parent, finding_id = found.group(1), found.group(2)
    for review in findings.load_all(project.store.bead_dir(parent)):
        finding = review.get(finding_id)
        if finding is not None:
            return parent, finding
    return parent, None


def complete_follow_up(project: Project, bead: Bead) -> Bead:
    """Give a follow-up filed without criteria, scope or tier what it lacks.

    Beads filed before forge wrote complete follow-ups, and work an agent
    reported with ``forge discovered``, could not be assigned as they were.
    """
    from forge import speccheck

    if speccheck.check(bead).ok:
        return bead
    parent, finding = source_of(project, bead)
    proof_file, proof = _proof(project, parent, finding) if finding is not None else ("", "")
    description = bead.description.strip() or bead.title
    if proof and PROOF_LEAD not in description:
        description += "\n\n" + _proof_block(proof_file, proof)
    report = speccheck.check(bead)
    if any("supported" in p for p in report.problems) and FOLLOW_UP_SCOPE not in description:
        description += f"\n\n{FOLLOW_UP_SCOPE}"
    change = Update(
        description=description if description != bead.description else None,
        acceptance=(
            None
            if speccheck.has_criteria(bead)
            else follow_up_spec(bead.title, proof_file if proof else "")
        ),
        add_labels=() if bead.tier in speccheck.TIERS else ("tier:standard",),
        note="forge completed this follow-up so that it can be assigned.",
    )
    return project.tracker.update(bead.id, change)


def decide_follow_up(
    project: Project, bead_id: str, *, fix: bool, why: str = "", via: str = "app"
) -> Result:
    """The human's call on a suggested follow-up: have it fixed, or close it.

    Either way the call is kept as a ruling, so the judge sees how the human
    ruled on findings like this one.
    """
    from forge import rulings, speccheck

    cfg = project.cfg
    bead = project.tracker.show(bead_id)
    parent, finding = source_of(project, bead)
    if fix:
        bead = complete_follow_up(project, bead)
        outcome = speccheck.assign(project, bead_id)
        if not outcome.ok:
            return outcome
        project.store.wake()
        message = f"{cfg.agents.coder} will fix {bead_id} when a coder is free."
    else:
        outcome = actions.drop(project, bead_id, why or "not worth fixing", via=via)
        if not outcome.ok:
            return outcome
        message = f"{bead_id} is closed. Nothing will be changed."
    text = f"{finding.title}. {finding.problem}" if finding is not None else bead.title
    rulings.add(
        cfg,
        bead=parent or bead_id,
        finding=finding.id if finding is not None else bead_id,
        text=text,
        ruling=rulings.FIX if fix else rulings.ACCEPT,
        words=why.strip(),
        file=finding.file if finding is not None else "",
        source="follow-up",
    )
    return Result(True, message, data={"bead": bead_id, "fix": fix})


def follow_up(project: Project, bead_id: str, finding_id: str) -> Result:
    """The one-step way to turn a non-blocking finding into a bead."""
    bead = project.tracker.show(bead_id)
    bead_dir = project.store.bead_dir(bead_id)
    for review in findings.load_all(bead_dir):
        finding = review.get(finding_id)
        if finding is None:
            continue
        if finding.follow_up:
            return Result.fail(f"{finding_id} already has a follow-up bead: {finding.follow_up}", 2)
        finding.follow_up = file_follow_up(project, bead, finding)
        findings.save(bead_dir, review)
        project.tracker.update(
            bead_id, Update(note=f"Follow-up {finding.follow_up} filed for {finding_id}.")
        )
        return Result(
            True,
            f"Filed {finding.follow_up} for {finding_id}: {finding.title}",
            data={"created": finding.follow_up, "finding": finding_id},
        )
    return Result.fail(f"{finding_id} is not a finding of {bead_id}.", 2)


def conclude_judge(project: Project, bead: Bead, *, session: str = "") -> str:
    """Act on the judge's rulings.

    Returns ``pass``, ``returned``, ``escalated``, ``parked`` or ``missing``
    (the judge left no usable rulings).
    """
    cfg, store = project.cfg, project.store
    bead_dir = store.bead_dir(bead.id)
    review = findings.load(bead_dir, current_round(bead))
    if review is None or not review.judged:
        return "missing"
    if cfg.review.auto_follow_up:
        for f in review.findings:
            if f.ruling == "follow_up" and not f.follow_up:
                f.follow_up = file_follow_up(project, bead, f)
                # Saved after each one: if the next step fails and this runs
                # again, the bead that exists is not filed a second time.
                findings.save(bead_dir, review)
    blocks = review.blocking()
    # Each confirmed finding becomes a short rule the coder reads from now on.
    from forge import lessons

    learned = lessons.record_review(cfg, bead.id, review)
    if learned:
        store.event("notice", bead=bead.id, text=f"{len(learned)} lesson(s) recorded")
    questions = [f for f in review.findings if f.ruling == "spec_question"]
    if questions:
        question = review.question or "; ".join(f"{f.title} ({f.ruling_reason})" for f in questions)
        actions.transition(project, bead, "escalate", "forge", reason=question, session=session)
        return "escalated"
    if not blocks:
        others = len(review.findings)
        _pass(
            project,
            bead,
            review,
            f"The judge ruled no finding blocking ({others} non-blocking).",
            session=session,
        )
        return "pass"
    titles = "; ".join(f.one_line() for f in blocks)
    rounds_used = bead.round - int(store.bead_state(bead.id).get("rounds_base", 0))
    if rounds_used >= cfg.review.max_rounds:
        actions.transition(
            project,
            bead,
            "park",
            "forge",
            reason=f"still {len(blocks)} blocking findings after {rounds_used} review rounds: "
            f"{titles}",
            session=session,
        )
        return "parked"
    actions.transition(
        project,
        bead,
        "return",
        "forge",
        reason=f"{len(blocks)} blocking findings: {titles}",
        session=session,
    )
    store.set_bead_state(bead.id, disputed=False)
    fresh = project.tracker.show(bead.id)
    cheap = actions.on_cheap_rung(project, bead.id)  # its one try is used up
    if actions.tier_of(fresh) == "trivial" or cheap or rounds_used >= cfg.review.promote_after:
        actions.promote(project, fresh, f"review round {review.round} failed")
    return "returned"


def findings_list(project: Project, bead_id: str) -> Result:
    """The non-blocking findings of a bead: what the human sees at merge."""
    items = findings.non_blocking_list(project.store.bead_dir(bead_id))
    if not items:
        return Result(True, f"{bead_id}: no open non-blocking findings.", data={"findings": []})
    text = (
        f"{bead_id}: {len(items)} non-blocking findings. "
        f"Turn one into a bead with: forge followup {bead_id} <id>\n" + findings.render(items)
    )
    return Result(True, text, data={"findings": [f.__dict__ for f in items]})
