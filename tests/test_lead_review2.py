"""Defects the second review round found in the fixes for the first, each
shown by a test here before it was fixed (2026-11-30)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from test_dispatcher import Harness, code, harness_with, review_with

from forge import actions, lead
from forge.api import Result
from forge.beads import LABEL_FOLLOW_UP, Update
from forge.cli import main as forge_main
from forge.telegram.notify import Notifier

ON = ("[lead]\nenabled = false\n", "")
ASK = ["forge", "park", "Which planet?", "--option", "Greet Mars", "--option", "Greet Venus"]
HUMAN = [
    "env",
    "-u",
    "FORGE_SESSION",
    "-u",
    "FORGE_ROLE",
    "-u",
    "FORGE_BEAD",
    "-u",
    "FORGE_WORKTREE",
]
T0 = 1_795_836_000.0
SECRET = "a possible secret is in the change; nothing was pushed. app.py:3: an API key"


def decide(**data: object) -> list[dict]:
    return [{"result": {"structured": {"reason": "the reference says so", **data}}}]


@pytest.fixture
def hl(repo: Path, engines) -> Harness:
    return harness_with(repo, engines, "", replace=ON)


def roles(h: Harness) -> list[str]:
    return [s["role"] for s in h.sessions()]


def runs(h: Harness) -> list[dict]:
    path = h.engines.root / "runs.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def telegram(h: Harness) -> tuple[Notifier, list[str]]:
    """A real Notifier whose decision question is recorded, not sent. It is
    asked at the moment the dispatcher reports the event, as the outbox does."""
    asked: list[str] = []
    notifier = Notifier(h.project.cfg, env={})
    notifier._decision = lambda name, bead, *a, **kw: asked.append(bead) or True  # type: ignore[method-assign]
    return notifier, asked


def rung(h: Harness, bead_id: str) -> list[str]:
    return [text for text, sound in h.notes if sound and bead_id in text]


def test_a_stop_that_comes_back_after_it_was_passed_on_still_calls_the_person(hl: Harness) -> None:
    bead = hl.bead()
    hl.engines.plan(
        {"match": {"role": "coder"}, "steps": [{"say": "boom"}, {"exit": 2}]},
        {"match": {"role": "lead"}, "steps": decide(decision="escalate")},
    )
    notifier, asked = telegram(hl)
    assert hl.dispatcher(report=notifier.report).run(once=True) == 0
    assert roles(hl) == ["coder", "coder", "coder", "lead"], hl.log()
    assert hl.show(bead.id).loop == "parked"
    # the first time: passed on, one ring, one question on Telegram
    assert len(rung(hl, bead.id)) == 1 and asked == [bead.id], (hl.notes, asked)

    # the person says "try again"; the sessions fail in the same way
    assert actions.decide(hl.project, bead.id, "Try again.", outcome="fix").ok
    assert hl.dispatcher(report=notifier.report).run(once=True) == 0
    got = hl.show(bead.id)
    assert got.loop == "parked" and roles(hl).count("coder") == 6, hl.log()
    assert got.notes.count("Parked by forge: 3 sessions in a row failed") == 2

    # The bead stopped a second time. Somebody has to hear of it: the lead, or
    # the person (a ring, or the question on Telegram).
    told = (roles(hl).count("lead") - 1) + (len(rung(hl, bead.id)) - 1) + (len(asked) - 1)
    assert told >= 1, (roles(hl), hl.notes, asked)


def test_a_stop_that_waited_for_the_lead_is_announced_when_the_lead_is_turned_off(
    hl: Harness,
) -> None:
    bead = hl.bead()
    hl.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": [{"run": ASK}]},
        {
            "match": {"role": "lead"},
            "steps": [
                {"run": [*HUMAN, "forge", "lead", "off"]},
                *decide(decision="pick", choice=1),
            ],
        },
    )
    # other work goes on meanwhile, so the run is not idle
    other = hl.bead("Add a farewell")
    hl.engines.plan(
        {"match": {"role": "coder", "bead": bead.id, "n": 1}, "steps": [{"run": ASK}]},
        {
            "match": {"role": "lead"},
            "steps": [
                {"run": [*HUMAN, "forge", "lead", "off"]},
                *decide(decision="pick", choice=1),
            ],
        },
        {"match": {"role": "coder", "bead": other.id}, "steps": [{"sleep": 2}, *code("bye.txt")]},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    notifier, asked = telegram(hl)
    d = hl.dispatcher(report=notifier.report)
    assert d.run(once=True) == 0
    assert not lead.is_on(hl.project.cfg) and hl.show(bead.id).loop == "parked"
    assert hl.show(other.id).loop == "merge-wait", hl.log()
    assert lead.decisions(hl.project) == []
    # The lead is off and the question waits for the person. It was never rung
    # and Telegram never asked (both were held back for the lead).
    assert rung(hl, bead.id) or asked, (hl.notes, asked)


def test_a_miss_on_a_stop_the_person_answered_is_not_counted_against_the_next_stop(
    hl: Harness,
) -> None:
    bead = hl.bead()
    hl.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": [{"run": ASK}]},
        {"match": {"role": "lead", "n": 1}, "steps": [{"say": "I am not sure."}]},
        {
            # while the lead tries once more, the person answers the question
            "match": {"role": "lead", "n": 2},
            "steps": [
                {"run": [*HUMAN, "forge", "decide", bead.id, "Greet Venus.", "--fix"]},
                {"say": "Still not sure."},
            ],
        },
        {
            "match": {"role": "coder", "n": 2},
            "steps": [
                {"run": ["forge", "park", "Which moon?", "--option", "Io", "--option", "Europa"]}
            ],
        },
        {"match": {"role": "lead", "n": 3}, "steps": [{"say": "Hm."}]},
        {"match": {"role": "lead", "n": 4}, "steps": decide(decision="pick", choice=1)},
        {"match": {"role": "coder", "n": 3}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    hl.run()
    did = [(r["code"], r["err"][-200:]) for r in runs(hl) if r["cmd"][0] == "env"]
    assert did and all(c == 0 for c, _ in did), did
    # "Which moon?" is a new stop: one unusable answer on it is tried once more.
    assert roles(hl)[:6] == ["coder", "lead", "lead", "coder", "lead", "lead"], (
        roles(hl),
        lead.decisions(hl.project),
        hl.log(),
    )
    assert hl.show(bead.id).loop == "merge-wait"


def test_a_stop_is_not_kept_from_the_person_while_the_lead_cannot_run(hl: Harness) -> None:
    bead = hl.bead()
    hl.engines.plan(
        {
            "match": {"role": "coder"},
            "steps": [
                {"run": ASK},
                {
                    "result": {
                        "is_error": True,
                        "api_error_status": 429,
                        "cost": 0.9,
                        "turns": 14,
                        "text": "You've hit your 5-hour limit · resets 10:20pm (America/Chicago)",
                    }
                },
            ],
        },
        {"match": {"role": "lead"}, "steps": decide(decision="pick", choice=1)},
    )
    notifier, asked = telegram(hl)
    now = {"t": T0}
    d = hl.dispatcher(report=notifier.report, clock=lambda: now["t"])
    assert d.run(once=True) == 0
    assert hl.show(bead.id).loop == "parked" and roles(hl) == ["coder"], hl.log()
    assert d.limits.active("claude", now["t"]) is not None  # the lead's provider waits
    # Half an hour later the limit still holds; the run stands still.
    for _ in range(4):
        now["t"] += 450
        d.tick()
    assert roles(hl) == ["coder"]
    said = [text for text, _ in hl.notes]
    # Nobody answers the question for the next hour, and nobody is called:
    # no ring, no question on Telegram, and no "forge has stopped" notice.
    assert rung(hl, bead.id) or asked or any(t.startswith("forge has") for t in said), (
        hl.notes,
        asked,
        hl.log(),
    )


def test_a_follow_up_left_to_the_person_stays_theirs_when_they_reword_it(hl: Harness) -> None:
    made = hl.project.tracker.create("Tidy the names", description="x", labels=[LABEL_FOLLOW_UP])
    lead.leave_to_human(hl.project, made.id)  # what `forge followup` does for its bead
    assert lead.wanted(hl.project, hl.show(made.id)) is None
    # "refine it and assign it, or drop it" (forge inbox): the person refines it
    hl.project.tracker.update(made.id, Update(title="Tidy the names in the parser"))
    hl.engines.plan(
        {"match": {"role": "lead"}, "steps": decide(decision="close", text="not worth it")},
    )
    hl.run()
    assert roles(hl) == [], roles(hl)
    assert hl.show(made.id).status == "open"


def test_a_question_that_quotes_a_parked_note_reaches_the_lead_as_the_agents_question(
    hl: Harness,
) -> None:
    bead = hl.bead()
    actions.transition(hl.project, bead.id, "claim", "forge")
    question = (
        "The notes of the bead I depend on say:\n"
        "Parked by forge: budget: tst-9 has used $5.00 est. of its $5.00 budget\n"
        "Do I build on its branch or wait?"
    )
    assert actions.park(
        hl.project, bead.id, question, role="coder", options=["Build on it", "Wait"]
    ).ok
    stop = lead.stop_of(hl.project, hl.show(bead.id))
    assert stop is not None
    assert (stop.kind, [o["label"] for o in stop.options]) == ("question", ["Build on it", "Wait"])


def test_a_pick_on_a_two_line_question_uses_the_same_answers(hl: Harness) -> None:
    from forge import inbox, questions

    bead = hl.bead()
    actions.transition(hl.project, bead.id, "claim", "forge")
    question = "The bead says 57600 bytes.  \n\nThe reference says 40960. Which is it?  "
    assert actions.park(
        hl.project, bead.id, question, role="coder", options=["57600", "40960"], pick=2
    ).ok
    stop = lead.stop_of(hl.project, hl.show(bead.id))
    assert stop is not None and [o["label"] for o in stop.options] == ["57600", "40960"]
    (item,) = [i for i in inbox.collect(hl.project) if i.bead == bead.id]
    assert item.why == stop.why and "40960. Which is it?" in item.why
    found = questions.waiting(hl.project, bead.id)
    assert found is not None
    assert questions.for_bead(hl.project, found[0], found[1], found[2])["options"] == stop.options
    said = lead.apply(hl.project, hl.show(bead.id), stop, {"decision": "pick", "choice": 2})
    assert said == "pick: 40960", said
    assert "(Lead, for sam) 40960" in hl.show(bead.id).notes


def test_a_possible_secret_that_is_found_again_is_passed_on_again(hl: Harness) -> None:
    bead = hl.bead()
    actions.transition(hl.project, bead.id, "claim", "forge")
    actions.transition(hl.project, bead.id, "park", "forge", reason=SECRET)
    hl.run()
    assert len([t for t, s in hl.notes if s and "waits for you" in t]) == 1
    # the person sends it back; the coder hands off with the secret still in it
    assert actions.decide(hl.project, bead.id, "Remove the secret.", outcome="fix").ok
    actions.transition(hl.project, bead.id, "park", "forge", reason=SECRET)
    hl.run()
    assert hl.show(bead.id).loop == "parked" and roles(hl) == []
    assert len([t for t, s in hl.notes if s and "waits for you" in t]) == 2, hl.notes
    assert len(lead.decisions(hl.project)) == 2


def test_the_lead_does_not_close_a_reworded_follow_up_of_the_person(hl: Harness) -> None:
    made = hl.project.tracker.create("Tidy the names", description="x", labels=[LABEL_FOLLOW_UP])
    lead.leave_to_human(hl.project, made.id)
    hl.project.tracker.update(made.id, Update(title="Tidy the names in the parser"))
    hl.engines.plan(
        {"match": {"role": "lead"}, "steps": decide(decision="close", text="not worth it")},
    )
    hl.run()
    assert hl.show(made.id).status == "open", (roles(hl), lead.decisions(hl.project))


def test_telegram_asks_when_the_lead_was_turned_off_in_forge_toml_during_the_run(
    hl: Harness,
) -> None:
    bead = hl.bead()
    hl.engines.plan({"match": {"role": "coder"}, "steps": [{"run": ASK}]})
    # as `forge run` wires it: one Notifier for the whole run
    notifier, asked = telegram(hl)
    d = hl.dispatcher(report=notifier.report)
    # the person edits forge.toml while forge runs: the lead is off from now on
    toml = hl.project.cfg.primary / "forge.toml"
    toml.write_text(toml.read_text() + "\n[lead]\nenabled = false\n")
    stamp = toml.stat().st_mtime + 5
    os.utime(toml, (stamp, stamp))
    assert d.run(once=True) == 0
    assert "forge.toml changed" in hl.log()
    assert not lead.is_on(d.cfg) and roles(hl) == ["coder"]  # the run has no lead any more
    assert hl.show(bead.id).loop == "parked"
    # With the lead off, Telegram asks the person as before the lead existed.
    assert asked == [bead.id], (asked, hl.log())


def test_forge_followup_leaves_its_bead_to_the_person(hl: Harness, monkeypatch) -> None:
    from forge import review

    made = hl.project.tracker.create("Tidy the names", description="x", labels=[LABEL_FOLLOW_UP])
    monkeypatch.setattr(
        review,
        "follow_up",
        lambda project, bead, finding: Result(True, "", data={"created": made.id}),
    )
    monkeypatch.chdir(hl.project.cfg.primary)
    assert forge_main(["followup", "tst-000", "r1-1"]) == 0
    assert lead.wanted(hl.project, hl.show(made.id)) is None
