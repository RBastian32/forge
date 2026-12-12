from dataclasses import replace

from forge import actions, questions


def test_budget_resume_preserves_tests(project):
    project.cfg = replace(project.cfg, spend=replace(project.cfg.spend, per_bead_usd=4))
    b = project.tracker.create("feature", assignee="Ralph", labels=["round:2"])
    actions.transition(project, b.id, "claim", "forge")
    project.store.set_bead_state(b.id, tester_files={"test_a.py": "abc"}, rounds_base=0)
    actions.transition(project, b.id, "park", "forge", reason="budget: used $4.00")
    result = questions.answer(project, b.id, 1, via="lead")
    assert result.ok, result.message
    state = project.store.bead_state(b.id)
    assert state["budget_extra"] == 4
    assert state["tester_files"] == {"test_a.py": "abc"} and state["rounds_base"] == 0
