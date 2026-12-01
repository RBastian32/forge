"""The lead answers what would otherwise wait for the human."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_dispatcher import HANDOFF, Harness, code, harness_with, review_with

from forge import actions, inbox, lead, review, rulings
from forge.beads import LABEL_DROPPED, LABEL_FOLLOW_UP
from forge.cli import main as forge_main

from conftest import FakeEngines

ON = ("[lead]\nenabled = false\n", "")
ASK = ["forge", "park", "Which planet?", "--option", "Greet Mars", "--option", "Greet Venus"]


def decide(**data: object) -> list[dict]:
    return [{"result": {"structured": {"reason": "the reference says so", **data}}}]


@pytest.fixture
def hl(repo: Path, engines: FakeEngines) -> Harness:
    return harness_with(repo, engines, "", replace=ON)


def roles(h: Harness) -> list[str]:
    return [s["role"] for s in h.sessions()]


def test_an_agents_question_is_answered_and_the_work_goes_on(hl: Harness) -> None:
    bead = hl.bead()
    hl.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": [{"run": [*ASK, "--pick", "2"]}]},
        {"match": {"role": "lead"}, "steps": decide(decision="pick", choice=1)},
        {"match": {"role": "coder", "n": 2}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    hl.run()
    got = hl.show(bead.id)
    assert roles(hl) == ["coder", "lead", "coder", "reviewer"]
    assert got.loop == "merge-wait", hl.log()
    assert "(Lead, for sam) Greet Mars" in got.notes  # the lead's pick, not the asker's
    # the lead was shown the question, the answers and the asker's own pick
    asked = next(c for c in hl.engines.calls() if c["role"] == "lead")
    brief = asked["argv"][1]
    assert "> Parked by Ralph: Which planet?" in brief
    assert "1. Greet Mars" in brief and "2. Greet Venus  (suggested)" in brief
    assert "# Your role: lead" in brief and "You are Lead" in brief
    assert asked["argv"][asked["argv"].index("--tools") + 1] == "Read,Glob,Grep"
    # the coder then got the answer with the question it answered
    second = [c for c in hl.engines.calls() if c["role"] == "coder"][1]["argv"][1]
    assert "> Asked: Which planet?" in second and "> Answer: Greet Mars" in second
    # and the person can read what was decided for them
    (row,) = lead.decisions(hl.project)
    assert (row["bead"], row["decision"], row["text"]) == (bead.id, "pick", "Greet Mars")
    assert row["reason"] == "the reference says so"
    assert hl.events("lead")[0]["decision"] == "pick"
    assert not any("waits for you" in text for text, _ in hl.notes)


def test_the_lead_can_answer_in_its_own_words(hl: Harness) -> None:
    bead = hl.bead()
    hl.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": [{"run": ASK}]},
        {"match": {"role": "lead"}, "steps": decide(decision="answer", text="Greet the world.")},
        {"match": {"role": "coder", "n": 2}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    hl.run()
    assert hl.show(bead.id).loop == "merge-wait", hl.log()
    assert "(Lead, for sam) Greet the world." in hl.show(bead.id).notes


def test_what_is_the_persons_to_decide_is_passed_on_once(hl: Harness) -> None:
    bead = hl.bead()
    hl.engines.plan(
        {"match": {"role": "coder"}, "steps": [{"run": ASK}]},
        {
            "match": {"role": "lead"},
            "steps": [
                {
                    "result": {
                        "structured": {
                            "decision": "escalate",
                            "reason": "which planet is a choice about the product",
                        }
                    }
                }
            ],
        },
    )
    hl.run()
    hl.run()  # a second pass does not ask the lead again
    assert roles(hl) == ["coder", "lead"]
    assert hl.show(bead.id).loop == "parked"
    (item,) = inbox.collect(hl.project)
    assert item.kind == "parked"
    assert any("waits for you" in text and sound for text, sound in hl.notes)
    (row,) = lead.decisions(hl.project)
    assert row["decision"] == "escalate" and "product" in row["reason"]
    # the person answers as before, and the work goes on
    assert actions.decide(hl.project, bead.id, "Greet Venus.", outcome="fix").ok
    assert hl.show(bead.id).loop == "coding"


def test_a_bead_forge_stopped_is_restarted_but_never_dropped_by_the_lead(hl: Harness) -> None:
    bead = hl.bead()
    hl.project.tracker.update(bead.id, actions.tier_update(hl.show(bead.id), "hard", "t"))
    actions.transition(hl.project, bead.id, "claim", "forge")
    actions.transition(hl.project, bead.id, "park", "forge", reason="3 sessions in a row failed")
    stop = lead.stop_of(hl.project, hl.show(bead.id))
    assert stop is not None and stop.kind == "stopped"
    assert [o["label"] for o in stop.options] == ["Try again", "Drop this bead"]
    # dropping planned work is the person's call
    said = lead.apply(hl.project, hl.show(bead.id), stop, {"decision": "pick", "choice": 2})
    assert said.startswith("passed to sam") and hl.show(bead.id).loop == "parked"
    assert LABEL_DROPPED not in hl.show(bead.id).labels
    # "try again" is the lead's to give (a new stop: the bead was parked again)
    actions.decide(hl.project, bead.id, "go", outcome="fix")
    actions.transition(
        hl.project, bead.id, "park", "forge", reason="3 sessions in a row failed (b)"
    )
    stop = lead.wanted(hl.project, hl.show(bead.id))
    assert stop is not None
    said = lead.apply(hl.project, hl.show(bead.id), stop, {"decision": "pick", "choice": 1})
    assert said == "pick: Try again" and hl.show(bead.id).loop == "coding"


def test_more_money_is_allowed_once_and_then_it_is_the_persons_call(hl: Harness) -> None:
    bead = hl.bead()
    actions.transition(hl.project, bead.id, "claim", "forge")
    for attempt in (1, 2):
        actions.transition(
            hl.project, bead.id, "park", "forge", reason=f"budget: used ${attempt}.00"
        )
        stop = lead.wanted(hl.project, hl.show(bead.id))
        assert stop is not None and stop.options[0]["outcome"] == "budget"
        said = lead.apply(hl.project, hl.show(bead.id), stop, {"decision": "pick", "choice": 1})
        if attempt == 1:
            assert said.startswith("picked: Allow") and hl.show(bead.id).loop == "coding"
        else:
            assert said.startswith("passed to sam") and hl.show(bead.id).loop == "parked"


def test_a_follow_up_is_fixed_or_closed_without_the_person(hl: Harness) -> None:
    project = hl.project
    worth = project.tracker.create(
        "Crash on empty input", description="It crashes.", labels=[LABEL_FOLLOW_UP]
    )
    stale = project.tracker.create("Already fixed", description="Old.", labels=["forge:discovered"])
    hl.engines.plan(
        {"match": {"role": "lead", "bead": worth.id}, "steps": decide(decision="fix")},
        {
            "match": {"role": "lead", "bead": stale.id},
            "steps": decide(decision="close", text="fixed by an earlier bead"),
        },
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    hl.run()
    assert hl.show(worth.id).loop == "merge-wait", hl.log()  # fixed, reviewed, passed
    closed = hl.show(stale.id)
    assert closed.status == "closed" and LABEL_DROPPED in closed.labels
    assert {r.ruling for r in rulings.load(project.cfg)} == {"fix", "accept"}
    kinds = {r["bead"]: r["decision"] for r in lead.decisions(project)}
    assert kinds == {worth.id: "fix", stale.id: "close"}
    assert not [i for i in inbox.collect(project) if i.kind == "follow-up"]


def test_a_bead_that_keeps_stopping_goes_to_the_person(hl: Harness) -> None:
    bead = hl.bead()
    actions.transition(hl.project, bead.id, "claim", "forge")
    hl.project.store.set_bead_state(bead.id, lead={"count": hl.project.cfg.lead.max_per_bead})
    actions.park(hl.project, bead.id, "Again?", role="coder", options=["Yes", "No"])
    assert lead.wanted(hl.project, hl.show(bead.id)) is None
    (row,) = lead.decisions(hl.project)
    assert row["decision"] == "escalate" and "keeps stopping" in row["reason"]
    assert (
        lead.wanted(hl.project, hl.show(bead.id)) is None and len(lead.decisions(hl.project)) == 1
    )


def test_a_lead_that_gives_no_decision_twice_leaves_it_to_the_person(hl: Harness) -> None:
    bead = hl.bead()
    hl.engines.plan(
        {"match": {"role": "coder"}, "steps": [{"run": ASK}]},
        {"match": {"role": "lead"}, "steps": [{"say": "I am not sure."}]},
    )
    hl.run()
    assert roles(hl) == ["coder", "lead", "lead"]
    assert hl.show(bead.id).loop == "parked"
    assert lead.decisions(hl.project)[-1]["reason"] == "the lead gave no usable decision twice"


def test_a_decision_that_does_not_fit_is_never_guessed_at(hl: Harness) -> None:
    bead = hl.bead()
    actions.transition(hl.project, bead.id, "claim", "forge")
    actions.park(hl.project, bead.id, "Which?", role="coder", options=["A", "B"])
    stop = lead.stop_of(hl.project, hl.show(bead.id))
    assert stop is not None
    for data in ({"decision": "pick", "choice": 5}, {"decision": "answer", "text": " "},
                 {"decision": "fix"}, {"decision": "sideways"}):  # fmt: skip
        said = lead.apply(hl.project, hl.show(bead.id), stop, data)
        assert said.startswith("passed to sam"), data
        assert hl.show(bead.id).loop == "parked"
        hl.project.store.set_bead_state(bead.id, lead=None)


def test_with_the_lead_off_everything_waits_for_the_person(
    repo: Path, engines: FakeEngines
) -> None:
    h = harness_with(repo, engines, "")  # the shared settings turn the lead off
    bead = h.bead()
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"run": [*ASK, "--pick", "1"]}]})
    h.run()
    assert roles(h) == ["coder"] and h.show(bead.id).loop == "parked"


def test_forge_decisions_lists_what_was_decided(hl: Harness, capsys: pytest.CaptureFixture) -> None:
    bead = hl.bead()
    actions.transition(hl.project, bead.id, "claim", "forge")
    actions.park(hl.project, bead.id, "Which planet?", role="coder", options=["Mars", "Venus"])
    stop = lead.stop_of(hl.project, hl.show(bead.id))
    assert stop is not None
    lead.apply(hl.project, hl.show(bead.id), stop, {"decision": "pick", "choice": 2, "reason": "r"})
    text = lead.render(lead.decisions(hl.project), "sam")
    assert "asked:   Parked by Ralph: Which planet?" in text
    assert "decided: pick: Venus" in text and "why:     r" in text
    assert lead.render([], "sam") == "The lead has decided nothing yet."
    assert review and HANDOFF and forge_main  # imported helpers are used elsewhere in this file
