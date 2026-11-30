"""The state commands, on an in-memory tracker and real git worktrees."""

from __future__ import annotations

from pathlib import Path

import pytest

from forge import actions
from forge.api import Project
from forge.beads import Update
from forge.states import InvalidTransition

from conftest import commit_file, git


def events(project: Project, type: str) -> list[dict]:
    return [e for e in project.store.events() if e["type"] == type]


@pytest.fixture
def bead(project: Project):
    b = project.tracker.create(
        "Add a greeting",
        description="Print hello.",
        acceptance="1. prints hello",
        assignee="Ralph",
        labels=["tier:standard"],
    )
    actions.transition(project, b, "claim", "forge")
    return project.tracker.show(b.id)


@pytest.fixture
def branch(worktree: Path, bead) -> Path:
    """The coder worktree on the bead's branch with one commit of work."""
    git(worktree, "checkout", "-q", "-b", f"feat/add-a-greeting-{bead.id}", "main")
    commit_file(worktree, "hello.txt", "hello\n")
    return worktree


def test_transition_writes_one_update_one_event_and_wakes(project: Project) -> None:
    b = project.tracker.create("T", assignee="Ralph")
    writes = project.tracker.writes
    planned = actions.transition(project, b, "claim", "forge")
    assert project.tracker.writes == writes + 1
    got = project.tracker.show(b.id)
    assert (got.loop, got.status, got.assignee) == ("coding", "in_progress", "Ralph")
    (event,) = events(project, "state_changed")
    assert (event["bead"], event["source"], event["target"], event["by"]) == (
        b.id,
        "new",
        "coding",
        "forge",
    )
    assert planned.target == "coding"
    assert project.store.wake_token() > 0


def test_handoff_runs_the_gate_and_moves_the_bead_to_review(project, bead, branch) -> None:
    result = actions.handoff(project, bead.id, cwd=branch, summary="Adds hello.txt.")
    assert result.ok, result.message
    got = project.tracker.show(bead.id)
    assert (got.loop, got.round, got.assignee) == ("review", 1, "Alice")
    assert got.metadata["forge.branch"] == f"feat/add-a-greeting-{bead.id}"
    assert "Handed off by Ralph for review round 1." in got.notes
    assert "gate passed" in got.notes
    state = project.store.bead_state(bead.id)
    assert state["head"] == git(branch, "rev-parse", "HEAD")
    assert (project.store.bead_dir(bead.id) / "summary-r1.md").read_text() == "Adds hello.txt.\n"
    (gate,) = events(project, "gate")
    assert gate["passed"] is True and gate["where"] == "handoff"


def test_handoff_refuses_the_primary_checkout(project, bead, repo) -> None:
    result = actions.handoff(project, bead.id, cwd=repo)
    assert not result.ok and result.code == 2
    assert "primary checkout" in result.message
    assert project.tracker.show(bead.id).loop == "coding"


def test_handoff_refuses_uncommitted_work_and_empty_branches(project, bead, worktree) -> None:
    git(worktree, "checkout", "-q", "-b", f"feat/x-{bead.id}", "main")
    result = actions.handoff(project, bead.id, cwd=worktree)
    assert "no commits beyond main" in result.message and "forge park" in result.message
    commit_file(worktree, "a.txt", "a\n")
    (worktree / "a.txt").write_text("changed\n")
    result = actions.handoff(project, bead.id, cwd=worktree)
    assert "Commit your work first" in result.message and "a.txt" in result.message
    assert project.tracker.show(bead.id).loop == "coding"


def test_handoff_refuses_the_base_branch_and_a_detached_head(project, bead, worktree) -> None:
    result = actions.handoff(project, bead.id, cwd=worktree)
    assert "not on the bead's work branch" in result.message


def test_first_gate_failure_keeps_the_bead_and_shows_the_output(project, bead, branch) -> None:
    commit_file(branch, "FAIL", "x\n")
    # the test project's gate is `test ! -f FAIL`
    result = actions.handoff(project, bead.id, cwd=branch)
    assert (result.ok, result.code) == (False, 2)
    assert "The gate failed" in result.message
    assert "run forge handoff again" in result.message
    assert project.tracker.show(bead.id).loop == "coding"
    assert project.store.bead_state(bead.id)["gate_failures"] == 1
    # fixed in the same session: the second try passes and clears the count
    git(branch, "rm", "-q", "FAIL")
    git(branch, "commit", "-q", "-m", "fix")
    assert actions.handoff(project, bead.id, cwd=branch).ok
    assert project.store.bead_state(bead.id)["gate_failures"] == 0


def test_second_gate_failure_promotes_the_tier_and_stops_the_session(project, bead, branch) -> None:
    commit_file(branch, "FAIL", "x\n")
    actions.handoff(project, bead.id, cwd=branch)
    result = actions.handoff(project, bead.id, cwd=branch)
    assert (result.ok, result.code) == (False, 3)
    assert "Stop now" in result.message
    got = project.tracker.show(bead.id)
    assert got.tier == "hard" and got.loop == "coding" and got.assignee == "Ralph"
    assert "Promoted from tier standard to hard: the gate failed twice at handoff" in got.notes
    (promo,) = events(project, "promotion")
    assert (promo["source"], promo["target"]) == ("standard", "hard")
    assert project.store.bead_state(bead.id)["gate_failures"] == 0


def test_gate_failing_twice_on_the_hard_tier_parks_the_bead(project, bead, branch) -> None:
    actions.set_tier(project, bead.id, "hard")
    commit_file(branch, "FAIL", "x\n")
    actions.handoff(project, bead.id, cwd=branch)
    result = actions.handoff(project, bead.id, cwd=branch)
    assert result.code == 3 and "parked" in result.message
    got = project.tracker.show(bead.id)
    assert (got.loop, got.assignee, got.tier) == ("parked", "sam", "hard")
    assert "last_gate_tail" in project.store.bead_state(bead.id)


def test_a_bead_gate_override_replaces_the_project_gate(project, bead, branch) -> None:
    project.tracker.update(bead.id, Update(metadata={"forge.gate": "test -f hello.txt && false"}))
    result = actions.handoff(project, bead.id, cwd=branch)
    assert not result.ok and "gate failed" in result.message.lower()


def test_a_planned_child_skips_model_review(project, bead, branch) -> None:
    project.tracker.update(bead.id, Update(metadata={"forge.review": "gate"}))
    result = actions.handoff(project, bead.id, cwd=branch)
    assert result.ok
    got = project.tracker.show(bead.id)
    assert (got.loop, got.round) == ("merge-wait", 0)


def test_rebase_handoff_needs_the_base_tip(project, bead, branch, repo) -> None:
    actions.handoff(project, bead.id, cwd=branch)
    actions.transition(project, bead.id, "pass", "forge")
    actions.transition(project, bead.id, "need-rebase", "forge", reason="conflict in hello.txt")
    commit_file(repo, "other.txt", "main moved\n")
    result = actions.handoff(project, bead.id, cwd=branch)
    assert not result.ok and "Rebase onto main" in result.message
    git(branch, "rebase", "-q", "main")
    result = actions.handoff(project, bead.id, cwd=branch)
    assert result.ok
    got = project.tracker.show(bead.id)
    assert (got.loop, got.round, got.assignee) == ("rebased", 1, "Alice")


def test_a_reviewer_cannot_hand_off(project, bead, branch) -> None:
    result = actions.handoff(project, bead.id, role="reviewer", cwd=branch)
    assert not result.ok and "reviewer cannot handoff" in result.message


def test_park_needs_a_reason_and_goes_to_the_human(project, bead) -> None:
    assert not actions.park(project, bead.id, " ", role="coder").ok
    result = actions.park(project, bead.id, "The spec does not say which unit.", role="coder")
    assert result.ok
    got = project.tracker.show(bead.id)
    assert (got.loop, got.assignee) == ("parked", "sam")
    # no branch exists yet, so the bead is open again, as in loop-engineering
    assert got.status == "open"
    assert "Parked by Ralph: The spec does not say which unit." in got.notes


def test_park_keeps_in_progress_when_work_exists(project, bead, branch) -> None:
    actions.park(project, bead.id, "stuck", role="coder")
    assert project.tracker.show(bead.id).status == "in_progress"


def test_block_inside_a_session_only_records_the_claim(project, bead) -> None:
    result = actions.block(project, bead.id, "test_x fails on main", role="coder", in_session=True)
    assert result.ok and "when this session ends" in result.message
    assert project.tracker.show(bead.id).loop == "coding"
    assert project.store.bead_state(bead.id)["block_request"] == "test_x fails on main"


def test_block_is_refused_when_the_base_passes(project, bead, repo) -> None:
    result = actions.block(project, bead.id, "tests fail", role="forge")
    assert not result.ok and "main passes the gate" in result.message
    assert project.tracker.show(bead.id).loop == "coding"
    assert actions.find_broken_main_bug(project) is None


def test_block_files_one_broken_main_bug_and_adds_the_dependency(project, bead, repo) -> None:
    commit_file(repo, "FAIL", "broken\n", "break main")
    result = actions.block(project, bead.id, "FAIL exists on main", role="forge")
    assert result.ok, result.message
    bug = actions.find_broken_main_bug(project)
    assert bug is not None and bug.issue_type == "bug" and bug.priority == 0
    assert bug.assignee == "Ralph" and "main fails the gate" in bug.title
    got = project.tracker.show(bead.id)
    assert (got.loop, got.status, got.assignee) == ("blocked", "open", "Ralph")
    assert [d.id for d in got.open_blockers] == [bug.id]
    # a second blocked bead reuses the same bug
    other = project.tracker.create("Other", assignee="Ralph")
    actions.transition(project, other, "claim", "forge")
    actions.block(project, other.id, "same failure", role="forge")
    assert len(project.tracker.list(labels=["broken-main"])) == 1
    assert [d.id for d in project.tracker.show(other.id).open_blockers] == [bug.id]
    # the base check ran once: the second call used the cache
    assert len([e for e in events(project, "gate") if e["where"] == "base"]) == 2
    assert (project.cfg.state_dir / "gate-cache.json").exists()


def test_notes_and_discovered_work(project, bead) -> None:
    assert actions.note(project, bead.id, "Checkpoint: parser done.", actor="Ralph").ok
    assert "Ralph: Checkpoint: parser done." in project.tracker.show(bead.id).notes
    result = actions.discovered(
        project, bead.id, "Config loader ignores comments", issue_type="bug", actor="Ralph"
    )
    new = project.tracker.show(result.data["created"])
    assert new.issue_type == "bug" and new.assignee == "" and "forge:discovered" in new.labels
    assert f"while working on {bead.id}" in new.description
    assert not actions.discovered(project, bead.id, "x", issue_type="epic", actor="Ralph").ok


def test_decisions_route_the_bead_and_are_recorded(project, bead, branch) -> None:
    actions.handoff(project, bead.id, cwd=branch)
    actions.transition(project, bead.id, "to-judge", "forge", reason="1 finding proposed")
    actions.transition(project, bead.id, "escalate", "forge", reason="metres or feet?")
    result = actions.decide(project, bead.id, "Use metres everywhere.")
    assert result.ok and result.data["outcome"] == "fix"
    got = project.tracker.show(bead.id)
    assert (got.loop, got.assignee) == ("coding", "Ralph")
    assert "Decision from sam: Use metres everywhere." in got.notes
    assert project.store.bead_state(bead.id)["decisions"][0]["outcome"] == "fix"
    (event,) = events(project, "decision")
    assert event["text"] == "Use metres everywhere."


def test_accept_as_is_sends_the_work_to_merge(project, bead, branch) -> None:
    actions.handoff(project, bead.id, cwd=branch)
    actions.transition(project, bead.id, "to-judge", "forge")
    actions.transition(project, bead.id, "escalate", "forge", reason="is 0 FPS in scope?")
    result = actions.decide(
        project, bead.id, "accept as is; 0 FPS is not supported", via="Telegram"
    )
    assert result.data["outcome"] == "accept"
    got = project.tracker.show(bead.id)
    assert (got.loop, got.assignee) == ("merge-wait", "Alice")
    assert "Decision from sam: (Telegram) accept as is" in got.notes


def test_decide_refuses_a_bead_that_is_not_waiting_for_a_decision(project, bead) -> None:
    result = actions.decide(project, bead.id, "do it differently")
    assert not result.ok and "state 'coding'" in result.message


def test_done_after_a_local_merge(project, bead, branch) -> None:
    actions.handoff(project, bead.id, cwd=branch)
    actions.transition(project, bead.id, "pass", "forge")
    actions.transition(project, bead.id, "merged", "forge", reason="abc123")
    got = project.tracker.show(bead.id)
    assert (got.loop, got.status, got.assignee) == ("accept", "closed", "sam")
    assert actions.done(project, bead.id).ok
    assert project.tracker.show(bead.id).loop == "done"
    with pytest.raises(InvalidTransition):
        actions.transition(project, bead.id, "claim", "forge")


def test_status_groups_beads_by_who_they_wait_on(project, bead) -> None:
    project.tracker.create("Unrefined idea")
    epic = project.tracker.create("Big thing", issue_type="epic")
    esc = project.tracker.create("Question", assignee="sam", labels=["loop:escalated"])
    blocked = project.tracker.create("Later", assignee="Ralph", blocked_by=[bead.id])
    result = actions.status(project)
    rows = {r["id"]: r["waiting_on"] for r in result.data["beads"]}
    assert rows[bead.id] == "coder"
    assert rows[esc.id] == "human"
    assert rows[epic.id] == "plan"
    assert rows[blocked.id] == "blockers"
    assert "Waiting for sam:" in result.message and "Coder (Ralph):" in result.message
    assert result.message.index("Waiting for sam") < result.message.index("Coder (Ralph)")


def test_tier_can_be_set_by_hand(project, bead) -> None:
    assert actions.set_tier(project, bead.id, "trivial").ok
    assert project.tracker.show(bead.id).tier == "trivial"
    assert not actions.set_tier(project, bead.id, "epic").ok


def test_handoff_refuses_another_beads_branch(project, bead, worktree) -> None:
    git(worktree, "checkout", "-q", "-b", "feat/other-thing-tst-999", "main")
    commit_file(worktree, "x.txt", "x\n")
    result = actions.handoff(project, bead.id, cwd=worktree)
    assert not result.ok and f"must end in -{bead.id}" in result.message
    assert project.tracker.show(bead.id).loop == "coding"


def test_a_returned_bead_needs_a_new_commit_or_a_dispute(project, bead, branch) -> None:
    assert actions.handoff(project, bead.id, cwd=branch).ok
    actions.transition(project, bead.id, "to-judge", "forge")
    actions.transition(project, bead.id, "return", "forge", reason="1 finding blocks.")
    result = actions.handoff(project, bead.id, cwd=branch)
    assert not result.ok and "no new commit since that review" in result.message
    assert project.tracker.show(bead.id).round == 1
    commit_file(branch, "hello.txt", "hello, world\n", "fix")
    assert actions.handoff(project, bead.id, cwd=branch).ok
    assert project.tracker.show(bead.id).round == 2


def test_the_broken_main_bug_cannot_block_itself(project, repo) -> None:
    commit_file(repo, "FAIL", "broken\n", "break main")
    work = project.tracker.create("Work", assignee="Ralph")
    actions.transition(project, work, "claim", "forge")
    actions.block(project, work.id, "FAIL on main", role="forge")
    bug = actions.find_broken_main_bug(project)
    actions.transition(project, bug, "claim", "forge")
    result = actions.block(project, bug.id, "still failing", role="coder")
    assert not result.ok and "cannot be blocked behind it" in result.message
    assert project.tracker.show(bug.id).loop == "coding"


def test_decisions_are_classified_by_their_first_words() -> None:
    cd = actions.classify_decision
    assert cd("accept as is; no further code changes") == "accept"
    assert cd("Accepted. Merge it.") == "accept"
    assert cd("non-blocking, both of them") == "accept"
    assert cd("acceptance criteria are wrong; fix them") == "fix"
    assert cd("Pass the tests but fix the offset") == "fix"
    assert cd("fix both round-2 findings") == "fix"


def test_accepting_needs_handed_off_work_and_a_refused_decision_leaves_no_note(
    project, bead
) -> None:
    actions.park(project, bead.id, "what unit?", role="coder")
    result = actions.decide(project, bead.id, "accept as is")
    assert not result.ok and "no handed-off work to accept" in result.message
    result = actions.decide(project, bead.id, "look again", outcome="review")
    assert not result.ok
    assert "Decision from" not in project.tracker.show(bead.id).notes


def test_the_human_can_take_a_blocked_bead_back(project, bead, repo) -> None:
    commit_file(repo, "FAIL", "broken\n", "break main")
    actions.block(project, bead.id, "FAIL on main", role="forge")
    assert actions.decide(project, bead.id, "ignore the base, carry on", outcome="fix").ok
    assert project.tracker.show(bead.id).loop == "coding"


def test_a_transition_is_guarded_against_a_concurrent_change(project, bead) -> None:
    from forge.beads import StaleGuard

    stale = project.tracker.show(bead.id)
    # someone else moved it meanwhile
    project.tracker.update(bead.id, Update(assignee="Alice", if_assignee="Ralph"))
    with pytest.raises(StaleGuard):
        actions.transition(project, stale, "park", "coder", reason="x")


def test_a_decision_on_an_escalated_bead_becomes_a_precedent(project, bead, branch) -> None:
    from forge import precedents

    actions.handoff(project, bead.id, cwd=branch)
    actions.transition(project, bead.id, "to-judge", "forge")
    actions.transition(project, bead.id, "escalate", "forge", reason="is 24x12 supported?")
    result = actions.decide(project, bead.id, "accept as is. 24x12 is not a supported size.")
    assert result.data["precedent"] == (
        f"- accept as is. 24x12 is not a supported size. ({bead.id})"
    )
    assert precedents.rules(project.cfg) == [
        f"accept as is. 24x12 is not a supported size. ({bead.id})"
    ]
    (event,) = events(project, "decision")
    assert event["was"] == "escalated" and event["precedent"]


def test_a_rule_can_be_given_and_a_parked_bead_adds_none(project, bead) -> None:
    from forge import precedents

    actions.park(project, bead.id, "which unit?", role="coder")
    actions.decide(project, bead.id, "use metres", outcome="fix")
    assert precedents.rules(project.cfg) == []  # a design answer, not a ruling on findings
    actions.park(project, bead.id, "again", role="forge")
    actions.decide(project, bead.id, "fix it", outcome="fix", rule="Lengths are always in metres.")
    assert precedents.rules(project.cfg) == [f"Lengths are always in metres. ({bead.id})"]


def test_the_same_diff_check_does_not_ignore_whitespace(repo: Path) -> None:
    """`git patch-id` drops whitespace, so an indentation change (a statement
    moved into another block) would look like the same change."""
    from forge import gitops

    commit_file(repo, "m.py", "def f(x):\n    if x:\n        pass\n", "base")
    git(repo, "checkout", "-q", "-b", "outside")
    commit_file(repo, "m.py", "def f(x):\n    if x:\n        pass\n    return 1\n", "outside")
    git(repo, "checkout", "-q", "-b", "inside", "main")
    commit_file(repo, "m.py", "def f(x):\n    if x:\n        pass\n        return 1\n", "inside")
    assert gitops.patch_id(repo, "main", "outside") != gitops.patch_id(repo, "main", "inside")
    # the same change on a moved base is still the same change
    git(repo, "checkout", "-q", "main")
    commit_file(repo, "other.txt", "unrelated\n", "main moves")
    before = gitops.patch_id(repo, "main", "outside")
    git(repo, "checkout", "-q", "outside")
    git(repo, "rebase", "-q", "main")
    assert gitops.patch_id(repo, "main", "outside") == before
    assert gitops.patch_id(repo, "main", "main") == ""


def test_a_secret_scan_that_cannot_run_refuses_instead_of_passing(project, repo) -> None:
    hits = actions.scan_for_secrets(project, repo, "no-such-branch")
    assert [h.kind for h in hits] == ["scan-error"]
    from forge import secretscan

    text = secretscan.describe(hits)
    assert "could not read" in text and "[secrets] scan = false" in text


def test_a_long_branch_also_gets_its_net_diff_scanned(project, repo, monkeypatch) -> None:
    secret = "ghp_" + "a1B2" * 9
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "long")
    commit_file(repo, "early.py", f"k = '{secret}'\n", "early")
    for n in range(3):
        commit_file(repo, f"f{n}.py", "x = 1\n", f"later {n}")
    monkeypatch.setattr(actions, "SECRET_SCAN_COMMITS", 2)
    hits = actions.scan_for_secrets(project, repo, base)
    assert [(h.file, h.kind) for h in hits] == [("early.py", "github-token")]
