from dataclasses import replace

import pytest

from forge import actions, questions
from forge.beads import META_BRANCH, Update


def stopped(project, review=False):
    project.cfg = replace(project.cfg, spend=replace(project.cfg.spend, per_bead_usd=2.5))
    b = project.tracker.create("work", assignee="Ralph", labels=["round:3"])
    actions.transition(project, b.id, "claim", "forge")
    project.store.set_bead_state(
        b.id, tester_files={"protected": "1"}, rounds_base=1, budget_extra=2.5
    )
    if review:
        actions.transition(
            project, b.id, "handoff", "coder", extra=Update(metadata={META_BRANCH: "feature"})
        )
    actions.transition(project, b.id, "park", "forge", reason="budget: used $5")
    return b.id


@pytest.mark.parametrize("review", [True, False])
@pytest.mark.parametrize("via", ["lead", ""])
def test_budget_only(project, review, via):
    bid = stopped(project, review)
    r = questions.answer(project, bid, 1, via=via)
    assert r.ok and project.tracker.show(bid).loop == ("review" if review else "coding")
    state = project.store.bead_state(bid)
    assert state["budget_extra"] == 5 and state["rounds_base"] == 1
    assert state["tester_files"] == {"protected": "1"} and not state.get("tests_unlocked")
    assert len(state["decisions"]) == 1


def test_ordinary_decision_still_unlocks(project):
    bid = stopped(project)
    assert actions.decide(project, bid, "Change the budget: use a new spec", outcome="fix").ok
    state = project.store.bead_state(bid)
    assert state["rounds_base"] == 3 and not state["tester_files"]
    assert state["tests_unlocked"] == ["protected"]
