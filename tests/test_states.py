from __future__ import annotations

from pathlib import Path

import pytest

from forge import config as config_mod
from forge.beads import Bead
from forge.states import (
    NEW,
    RULES,
    STATES,
    WAITING_ON,
    InvalidTransition,
    actions_for,
    next_tier,
    plan,
    tier_update,
)

MIN = {"project": {"bead_prefix": "tst", "human": "sam"}, "ship": {"mode": "local"}}


@pytest.fixture
def local(tmp_path: Path) -> config_mod.Config:
    return config_mod.from_dict(MIN, tmp_path / "demo")


@pytest.fixture
def pr(tmp_path: Path) -> config_mod.Config:
    return config_mod.from_dict(
        {**MIN, "ship": {"mode": "pr", "github_account": "octo"}}, tmp_path / "demo"
    )


def bead(state: str | None = None, **kw) -> Bead:
    labels = tuple(kw.pop("labels", ()))
    if state:
        labels += (f"loop:{state}",)
    return Bead(id="tst-1", title="t", labels=labels, **kw)


def test_every_rule_uses_known_states_and_roles() -> None:
    known = {*STATES, NEW}
    for rule in RULES:
        assert set(rule.sources) <= known, rule
        assert rule.target in known or rule.target == "PASS", rule
        roles = {"coder", "reviewer", "judge", "planner", "tester", "human", "forge"}
        assert set(rule.roles) <= roles, rule
    assert set(WAITING_ON) == known


def test_every_state_but_done_can_be_left() -> None:
    for state in (*STATES, NEW):
        if state == "done":
            continue
        assert any(state in r.sources for r in RULES), f"{state} is a dead end"


def test_claim_sets_label_assignee_and_status_in_one_update(local) -> None:
    p = plan(bead(status="open", assignee="Ralph"), "claim", "forge", local)
    assert p.target == "coding"
    assert p.update.add_labels == ("loop:coding",)
    assert p.update.status == "in_progress"
    assert p.update.assignee is None  # already Ralph
    assert "Claimed for Ralph" in p.update.note


def test_handoff_goes_to_the_reviewer_and_starts_the_next_round(local) -> None:
    b = bead("coding", status="in_progress", assignee="Ralph")
    p = plan(b, "handoff", "coder", local, reason="feat/x at abc; gate passed.")
    assert (p.target, p.round, p.assignee) == ("review", 1, "Alice")
    assert p.update.remove_labels == ("loop:coding",)
    assert p.update.add_labels == ("loop:review", "round:1")
    assert p.note == "Handed off by Ralph for review round 1. feat/x at abc; gate passed."
    again = bead("returned", status="in_progress", assignee="Ralph", labels=("round:1",))
    p2 = plan(again, "handoff", "coder", local)
    assert p2.round == 2
    assert set(p2.update.remove_labels) == {"loop:returned", "round:1"}
    assert "round:2" in p2.update.add_labels


def test_a_rebase_handoff_keeps_the_round(local) -> None:
    b = bead("rebase", status="in_progress", assignee="Ralph", labels=("round:2",))
    p = plan(b, "handoff", "coder", local)
    assert (p.target, p.round) == ("rebased", 2)
    assert all(not x.startswith("round:") for x in p.update.add_labels)


def test_pass_depends_on_the_ship_mode(local, pr) -> None:
    b = bead("review", status="in_progress", assignee="Alice", labels=("round:1",))
    assert plan(b, "pass", "forge", local).target == "merge-wait"
    assert plan(b, "pass", "forge", local).assignee == "Alice"
    assert plan(b, "pass", "forge", pr).target == "merge"
    assert plan(b, "pass", "forge", pr).assignee == "sam"


def test_notes_keep_the_markers_people_and_old_tools_read(local) -> None:
    j = bead("judge", status="in_progress", assignee="Judge", labels=("round:1",))
    assert plan(j, "return", "forge", local, reason="2 findings block.").note.startswith(
        "Returned to Ralph after review round 1."
    )
    assert plan(j, "escalate", "forge", local, reason="which unit?").note.startswith(
        "Escalated to sam after review round 1: which unit?"
    )
    e = bead("escalated", status="in_progress", assignee="sam")
    assert plan(e, "decide-fix", "human", local, reason="use metres").note == (
        "Decision from sam: use metres"
    )


def test_an_agent_cannot_make_a_transition_that_is_not_its_own(local) -> None:
    b = bead("review", status="in_progress", assignee="Alice")
    with pytest.raises(InvalidTransition, match="cannot handoff a bead in state 'review'"):
        plan(b, "handoff", "coder", local)
    with pytest.raises(InvalidTransition, match="the reviewer cannot pass"):
        plan(b, "pass", "reviewer", local)
    with pytest.raises(InvalidTransition, match="the coder cannot decide-fix"):
        plan(bead("escalated"), "decide-fix", "coder", local)
    with pytest.raises(InvalidTransition, match="unknown action"):
        plan(b, "teleport", "forge", local)


def test_a_closed_bead_does_not_move(local) -> None:
    b = bead("accept", status="closed", assignee="sam")
    with pytest.raises(InvalidTransition, match="is closed"):
        plan(b, "need-rebase", "forge", local)
    assert plan(b, "done", "human", local).target == "done"
    reopened = plan(b, "decide-fix", "human", local, reason="it is wrong after all")
    assert reopened.update.status == "in_progress"


def test_park_keeps_or_sets_the_status_the_caller_asks_for(local) -> None:
    b = bead("coding", status="in_progress", assignee="Ralph")
    p = plan(b, "park", "coder", local, reason="spec unclear")
    assert (p.target, p.assignee) == ("parked", "sam")
    assert p.update.status is None
    assert p.note == "Parked by Ralph: spec unclear"
    assert plan(b, "park", "coder", local, reason="x", status="open").update.status == "open"


def test_block_reopens_the_bead_for_the_coder(local) -> None:
    b = bead("coding", status="in_progress", assignee="Ralph")
    p = plan(b, "block", "coder", local, reason="Waiting for tst-9.")
    assert (p.target, p.assignee, p.update.status) == ("blocked", "Ralph", "open")
    assert "main fails the gate" in p.note


def test_merged_closes_the_bead_and_gives_it_to_the_human(local) -> None:
    b = bead("merge-wait", status="in_progress", assignee="Alice", labels=("round:1",))
    p = plan(b, "merged", "forge", local)
    assert (p.target, p.assignee, p.update.status) == ("accept", "sam", "closed")


def test_actions_for_lists_what_a_role_may_do() -> None:
    assert actions_for("coding", "coder") == ["handoff", "handoff-gate-only", "park", "block"]
    assert actions_for("escalated", "human") == ["rereview", "decide-fix", "decide-accept", "drop"]
    assert actions_for("review", "coder") == []


def test_tiers_go_up_one_step_and_stop_at_hard() -> None:
    assert next_tier("trivial") == "standard"
    assert next_tier("standard") == "hard"
    assert next_tier("hard") is None
    u = tier_update(bead(labels=("tier:trivial", "x")), "standard", "why")
    assert u.remove_labels == ("tier:trivial",) and u.add_labels == ("tier:standard",)
