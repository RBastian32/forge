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
    assert lead.decisions(hl.project) == []  # asking is not deciding: nothing is written yet
    hl.run()
    hl.run()
    assert roles(hl) == []  # no lead session
    (row,) = lead.decisions(hl.project)  # passed on once, by the run
    assert row["decision"] == "escalate" and "keeps stopping" in row["reason"]
    (note,) = [(t, sound) for t, sound in hl.notes if "waits for you" in t]
    assert note[1] is True and bead.id in note[0]


def test_a_stop_rings_for_the_person_only_when_it_is_theirs(hl: Harness) -> None:
    # With the lead on, a bead that stops goes to the lead first. A sound for
    # every stop would call the person to things that are answered a minute later.
    bead = hl.bead()
    hl.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": [{"say": "Thinking."}]},
        {"match": {"role": "coder", "n": 2}, "steps": [{"say": "Still thinking."}]},
        {"match": {"role": "coder", "n": 3}, "steps": [{"say": "Hm."}]},
        {"match": {"role": "coder", "n": 4}, "steps": [{"say": "Hm."}]},
        {"match": {"role": "lead"}, "steps": decide(decision="pick", choice=1)},
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    hl.run()
    assert "lead" in roles(hl), hl.log()
    parked = [(t, sound) for t, sound in hl.notes if "parked" in t]
    assert parked and not any(sound for _, sound in parked), parked
    assert hl.show(bead.id).loop == "merge-wait", hl.log()


def test_with_the_lead_off_a_stop_rings_at_once(repo: Path, engines: FakeEngines) -> None:
    h = harness_with(repo, engines, "")
    h.bead()
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"say": "Thinking."}]})
    h.run()
    parked = [(t, sound) for t, sound in h.notes if "parked" in t]
    assert parked and all(sound for _, sound in parked), parked


def test_a_follow_up_the_person_asked_for_is_theirs(hl: Harness) -> None:
    # `forge followup` files the same kind of bead as a reviewer does; the lead
    # must neither start it nor close it.
    made = hl.project.tracker.create("Tidy the names", description="x", labels=[LABEL_FOLLOW_UP])
    assert lead.wanted(hl.project, hl.show(made.id)) is not None
    lead.leave_to_human(hl.project, made.id)  # what `forge followup` does for its bead
    assert lead.wanted(hl.project, hl.show(made.id)) is None
    hl.run()
    assert roles(hl) == [] and hl.show(made.id).status == "open"
    assert lead.decisions(hl.project) == []


def test_telegram_waits_for_the_lead_before_asking_the_person(
    repo: Path, engines: FakeEngines
) -> None:
    from forge.telegram.notify import Notifier

    def run(h: Harness) -> list[str]:
        asked: list[str] = []
        notifier = Notifier(h.project.cfg, env={})
        notifier._decision = lambda name, bead, *a, **kw: asked.append(bead) or True  # type: ignore[method-assign]
        h.engines.plan(
            {"match": {"role": "coder", "n": 1}, "steps": [{"run": ASK}]},
            {"match": {"role": "lead"}, "steps": decide(decision="pick", choice=1)},
            {"match": {"role": "coder", "n": 2}, "steps": code()},
            {"match": {"role": "reviewer"}, "steps": review_with()},
        )
        assert h.dispatcher(report=notifier.report).run(once=True) == 0
        return asked

    on = harness_with(repo, engines, "", replace=ON)
    bead = on.bead()
    assert run(on) == [] and on.show(bead.id).loop == "merge-wait"  # the lead answered it
    lead.switch(on.project, False)  # the lead off: Telegram asks, as before the lead existed
    second = on.bead("Add a farewell")
    on.engines.plan({"match": {"role": "coder", "bead": second.id}, "steps": [{"run": ASK}]})
    asked: list[str] = []
    notifier = Notifier(on.project.cfg, env={})
    notifier._decision = lambda name, bead, *a, **kw: asked.append(bead) or True  # type: ignore[method-assign]
    assert on.dispatcher(report=notifier.report).run(once=True) == 0
    assert asked == [second.id]


def test_the_same_words_twice_are_two_stops(hl: Harness) -> None:
    # A decision is applied only to the stop the lead was shown. Asked again
    # with the same words, it is a new stop with a new name.
    bead = hl.bead()
    actions.transition(hl.project, bead.id, "claim", "forge")
    actions.park(hl.project, bead.id, "Which?", role="coder", options=["A", "B"])
    first = lead.stop_of(hl.project, hl.show(bead.id))
    assert actions.decide(hl.project, bead.id, "A", outcome="fix").ok
    actions.park(hl.project, bead.id, "Which?", role="coder", options=["A", "B"])
    second = lead.stop_of(hl.project, hl.show(bead.id))
    assert first is not None and second is not None
    assert first.why == second.why and first.key() != second.key()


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


def test_the_lead_is_switched_on_and_off_while_a_run_goes_on(hl: Harness) -> None:
    # The person at their desk makes the calls; the person who is away leaves
    # them to the lead. The switch needs no restart and no edit of forge.toml.
    bead = hl.bead()
    assert lead.is_on(hl.project.cfg)
    lead.switch(hl.project, False)
    hl.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": [{"run": ASK}]},
        {"match": {"role": "lead"}, "steps": decide(decision="pick", choice=1)},
        {"match": {"role": "coder", "n": 2}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    hl.run()
    assert roles(hl) == ["coder"] and hl.show(bead.id).loop == "parked"  # it waits for sam
    lead.switch(hl.project, True)
    hl.run()
    assert roles(hl) == ["coder", "lead", "coder", "reviewer"]
    assert hl.show(bead.id).loop == "merge-wait", hl.log()
    assert [e["on"] for e in hl.events("lead_mode")] == [False, True]


def test_forge_lead_is_the_persons_command(bd_project, repo: Path) -> None:
    from test_cli import forge

    said = forge("lead", cwd=repo)
    assert said.returncode == 0 and "The lead is off" in said.stdout  # the test settings
    assert forge("lead", "on", cwd=repo).returncode == 0
    assert "The lead is on: Lead (cc/claude-opus-5-5)" in forge("lead", cwd=repo).stdout
    assert lead.is_on(bd_project.cfg)
    # an agent in a session may not hand itself the decisions, or take them away
    env = {"FORGE_ROLE": "coder", "FORGE_SESSION": "s1", "FORGE_BEAD": "tst-1"}
    refused = forge("lead", "off", cwd=repo, env=env)
    assert refused.returncode != 0 and "human's command" in (refused.stdout + refused.stderr)
    assert lead.is_on(bd_project.cfg)
    assert "decided nothing yet" in forge("decisions", cwd=repo).stdout


def test_the_lead_decides_on_a_bead_that_is_over_its_budget(
    repo: Path, engines: FakeEngines
) -> None:
    # The budget guard gives an over-budget bead no session. The lead's own
    # short session must not be caught by it, or nobody ever answers.
    h = harness_with(repo, engines, "\n[spend]\nper_bead_usd = 1.0\n", replace=ON)
    bead = h.bead()
    h.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": [{"result": {"cost": 1.1}}]},
        {"match": {"role": "lead"}, "steps": decide(decision="pick", choice=1)},
        {"match": {"role": "coder", "n": 2}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run()
    assert roles(h)[:3] == ["coder", "lead", "coder"], h.log()
    (row,) = [r for r in lead.decisions(h.project) if r["decision"] == "pick"][:1]
    assert row["text"].startswith("Allow $1 more") and row["kind"] == "stopped"
    assert h.project.store.bead_state(bead.id)["lead"]["raised"] is True


def test_the_waiting_specs_are_read_against_the_plan_in_one_session(hl: Harness) -> None:
    first = hl.bead("Draw the panel", assignee="")
    second = hl.bead("Size the buffer", assignee="")
    hl.engines.plan(
        {
            "match": {"role": "lead"},
            "steps": [
                {
                    "result": {
                        "structured": {
                            "problems": [
                                {
                                    "bead": second.id,
                                    "problem": "160 x 128 x 2 is 40960 bytes, not 57600",
                                    "fix": "40960 bytes",
                                },
                                {"bead": "tst-999", "problem": "not a bead", "fix": "-"},
                            ]
                        }
                    }
                }
            ],
        }
    )
    problems, read, _cost = lead.check_specs(hl.project)
    assert read == 2 and [p["bead"] for p in problems] == [second.id]
    (call,) = hl.engines.calls()
    prompt = call["argv"][1]
    assert f"# Bead {first.id}" in prompt and f"# Bead {second.id}" in prompt
    assert "`README.md`, `docs`" in prompt
    text = lead.render_check(problems, read, 0.4)
    assert "Read 2 bead(s) ($0.40 est.): 1 thing(s) to put right first." in text
    assert f"{second.id}: 160 x 128 x 2 is 40960 bytes, not 57600" in text
    assert lead.render_check([], 2, None) == (
        "Read 2 bead(s): nothing that would make an agent stop."
    )
    assert "nothing to read" in lead.render_check([], 0, None)


def test_a_bead_the_person_stops_by_hand_is_theirs_to_answer(repo: Path, engines) -> None:
    # Overruling the lead: the person stops the bead and says what to do
    # instead. The lead must not answer that stop before they can.
    from test_cli import forge

    h = harness_with(repo, engines, "", replace=ON)
    bead = h.bead()
    actions.transition(h.project, bead.id, "claim", "forge")
    said = forge("park", "I disagree with the lead's answer", "--bead", bead.id, cwd=repo)
    assert said.returncode == 0, said.stdout + said.stderr
    assert h.show(bead.id).loop == "parked"
    assert lead.stop_of(h.project, h.show(bead.id)) is not None
    assert lead.wanted(h.project, h.show(bead.id)) is None
    h.run()
    assert roles(h) == [] and lead.decisions(h.project) == []  # no lead session, nothing logged
    assert forge("decide", bead.id, "Greet Venus instead.", "--fix", cwd=repo).returncode == 0
    assert h.show(bead.id).loop == "coding"
    # a later stop on the same bead, by an agent, is the lead's again
    actions.park(h.project, bead.id, "Which moon?", role="coder", options=["Io", "Europa"])
    assert lead.wanted(h.project, h.show(bead.id)) is not None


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
