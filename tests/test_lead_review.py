"""Defects an independent review found in the lead, each shown by a test here
before it was fixed (2026-11-30)."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest
from test_dispatcher import Harness, code, harness_with, review_with

from forge import actions, brief, lead, ratelimit
from forge.beads import TrackerBusy
from forge.cli import main as forge_main

ON = ("[lead]\nenabled = false\n", "")
ASK = ["forge", "park", "Which planet?", "--option", "Greet Mars", "--option", "Greet Venus"]
# A command run "by the person at another terminal" while a session is running.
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
DOWN = {
    "is_error": True,
    "terminal_reason": "api_error",
    "text": "API Error: Can't reach the API server (ENOTFOUND)",
}
T0 = 1_795_836_000.0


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


# ---- 1. `forge lead off` while a lead session is reading -------------------------------


def test_lead_off_while_the_lead_reads_leaves_the_stop_to_the_person(hl: Harness) -> None:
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
        {"match": {"role": "coder", "n": 2}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    hl.run()
    switched = [r for r in runs(hl) if r["cmd"][-2:] == ["lead", "off"]]
    assert switched and switched[0]["code"] == 0, switched
    assert not lead.is_on(hl.project.cfg)
    # The lead is off: the question waits for the person, as before.
    assert hl.show(bead.id).loop == "parked", hl.log()
    assert [r["decision"] for r in lead.decisions(hl.project)] == []


# ---- 2. the stop changed while the lead was reading ------------------------------------


def test_a_decision_is_not_applied_to_a_stop_the_lead_was_not_shown(hl: Harness) -> None:
    bead = hl.bead()
    hl.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": [{"run": ASK}]},
        {
            "match": {"role": "lead"},
            "steps": [
                # the person answers, then stops the bead by hand to say more
                {"run": [*HUMAN, "forge", "decide", bead.id, "Greet Venus.", "--fix"]},
                {"run": [*HUMAN, "forge", "park", "Wait, I want to look first", "--bead", bead.id]},
                *decide(decision="answer", text="Greet Mars."),
            ],
        },
        {"match": {"role": "coder", "n": 2}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    hl.run()
    did = [(r["cmd"][8:10], r["code"], r["err"][-200:]) for r in runs(hl) if r["cmd"][0] == "env"]
    assert all(code == 0 for _, code, _ in did), did
    got = hl.show(bead.id)
    # A bead the person stops by hand is theirs.
    assert got.loop == "parked", hl.log()
    assert "Greet Mars." not in got.notes


# ---- 3. lead_misses is never reset after two misses ------------------------------------


def test_a_later_stop_also_gets_its_second_try(hl: Harness) -> None:
    bead = hl.bead()
    hl.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": [{"run": ASK}]},
        {"match": {"role": "lead", "n": 1}, "steps": [{"say": "I am not sure."}]},
        {"match": {"role": "lead", "n": 2}, "steps": [{"say": "I am not sure."}]},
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
    assert roles(hl) == ["coder", "lead", "lead"]
    assert actions.decide(hl.project, bead.id, "Greet Venus.", outcome="fix").ok
    hl.run()
    # one miss on the new stop: "tried once more", as the docstring of after_lead says
    assert roles(hl)[3:6] == ["coder", "lead", "lead"], (roles(hl), hl.log())
    assert hl.show(bead.id).loop == "merge-wait"


# ---- 4. one outage, two sessions: counted as two outages in a row ----------------------


def test_one_outage_that_cuts_two_sessions_is_one_step_of_the_waits(fast_project, engines) -> None:
    h = Harness(fast_project, engines)
    h.bead("One")
    h.bead("Two")
    h.engines.plan(
        {
            "match": {"role": "coder"},
            "steps": [{"sleep": 0.3}, {"result": {**DOWN, "cost": 0.2, "turns": 3}}],
        }
    )
    d = h.dispatcher(clock=lambda: T0)
    d.run(once=True)
    assert len(h.sessions()) == 2 and {s["outcome"] for s in h.sessions()} == {"outage"}
    until = d.limits.active("claude", T0)["until"]
    assert (d._outages["claude"], until - T0) == (1, ratelimit.OUTAGE_WAITS[0] + 30)


# ---- 5. `forge run --dry-run` (preview) changes state ----------------------------------


def test_a_dry_run_decides_nothing_and_writes_nothing(hl: Harness) -> None:
    bead = hl.bead()
    actions.transition(hl.project, bead.id, "claim", "forge")
    hl.project.store.set_bead_state(bead.id, lead={"count": hl.project.cfg.lead.max_per_bead})
    actions.park(hl.project, bead.id, "Again?", role="coder", options=["Yes", "No"])
    before = dict(hl.project.store.bead_state(bead.id).get("lead") or {})
    hl.dispatcher().preview()
    assert lead.decisions(hl.project) == []
    assert hl.project.store.bead_state(bead.id).get("lead") == before


# ---- 6. malformed model output ---------------------------------------------------------


def test_a_choice_that_is_not_a_number_is_not_guessed_at(hl: Harness) -> None:
    bead = hl.bead()
    actions.transition(hl.project, bead.id, "claim", "forge")
    actions.park(hl.project, bead.id, "Which?", role="coder", options=["A", "B"])
    stop = lead.stop_of(hl.project, hl.show(bead.id))
    assert stop is not None
    said = lead.apply(hl.project, hl.show(bead.id), stop, {"decision": "pick", "choice": True})
    assert said.startswith("passed to sam"), said


def test_lead_check_survives_a_malformed_problem(hl: Harness) -> None:
    hl.bead("Draw the panel", assignee="")
    hl.engines.plan(
        {
            "match": {"role": "lead"},
            "steps": [
                {
                    "result": {
                        "structured": {"problems": [{"bead": ["x"], "problem": "p", "fix": "f"}]}
                    }
                }
            ],
        }
    )
    problems, read, _ = lead.check_specs(hl.project)
    assert problems == [] and read == 1


# ---- 7. a bead that failed the spec check is started by the lead's answer --------------


def test_a_bead_that_fails_the_spec_check_is_not_started_by_the_lead(repo: Path, engines) -> None:
    toml = repo / "forge.toml"
    assert '[spec]\ncheck = "off"' in toml.read_text()
    toml.write_text(toml.read_text().replace('[spec]\ncheck = "off"', '[spec]\ncheck = "require"'))
    h = harness_with(repo, engines, "", replace=ON)
    bead = h.bead(acceptance="")  # no numbered criteria
    h.engines.plan(
        {"match": {"role": "lead"}, "steps": decide(decision="answer", text="Just start it.")},
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run()  # the spec check parks it ("Fix it, then run: forge assign")
    assert h.show(bead.id).loop == "parked" and roles(h) == []
    h.run()  # the next pass of the same run
    from forge import speccheck

    got = h.show(bead.id)
    assert not speccheck.check(got, require_tier=False).ok  # the spec is still incomplete
    assert "coder" not in roles(h), (roles(h), got.loop, h.log())


# ---- 8. the idle notice is lost when bd is busy at that moment -------------------------


def test_the_idle_notice_is_sent_even_if_bd_was_busy_once(
    fast_project, engines, monkeypatch
) -> None:
    from forge import inbox

    h = Harness(fast_project, engines)
    h.bead()
    h.engines.plan(
        {"match": {"role": "coder"}, "steps": [{"run": ["forge", "park", "Which?", "--open"]}]}
    )
    d = h.run()
    real = inbox.collect
    calls = {"n": 0}

    def flaky(project):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TrackerBusy("database is locked")
        return real(project)

    monkeypatch.setattr(inbox, "collect", flaky)
    for _ in range(6):
        with contextlib.suppress(TrackerBusy):  # the run loop logs it and goes on
            d.tick()
    assert [t for t, _ in h.notes if t.startswith("forge has")], h.notes


# ---- 9. a parked epic answered by the lead is coded as one bead, without a plan --------


def test_a_parked_epic_is_not_sent_to_a_coder_by_the_lead(hl: Harness) -> None:
    epic = hl.project.tracker.create(
        "Build the whole thing", issue_type="epic", description="Big.", acceptance="1. works"
    )
    actions.transition(hl.project, epic.id, "plan-request", "human")
    actions.transition(
        hl.project, epic.id, "park", "forge", reason="Planner gave no usable plan: timed out"
    )
    hl.engines.plan(
        {"match": {"role": "lead"}, "steps": decide(decision="answer", text="Plan it again.")},
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "tester"}, "steps": [{"say": "no tests"}]},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    hl.run()
    assert "coder" not in roles(hl) and "tester" not in roles(hl), (roles(hl), hl.log())


def test_a_question_of_two_lines_reaches_the_lead_whole_with_its_answers(hl: Harness) -> None:
    bead = hl.bead()
    actions.transition(hl.project, bead.id, "claim", "forge")
    question = "The bead says 57600 bytes.\nThe reference says 160 x 128 x 2 = 40960. Which is it?"
    out = actions.park(
        hl.project, bead.id, question, role="coder", options=["57600", "40960"], pick=2
    )
    assert out.ok
    stop = lead.stop_of(hl.project, hl.show(bead.id))
    assert stop is not None
    text = brief.build(hl.project, hl.show(bead.id), brief.Context(role="lead", tier="standard"))
    assert "40960. Which is it?" in text, text[:1500]
    assert [o["label"] for o in stop.options] == ["57600", "40960"]


def test_decisions_follow_keeps_to_the_bead_that_was_asked_for(
    hl: Harness, monkeypatch, capsys
) -> None:
    for title in ("One", "Two"):
        bead = hl.bead(title)
        actions.transition(hl.project, bead.id, "claim", "forge")
        actions.park(hl.project, bead.id, "Which?", role="coder", options=["A", "B"])
        stop = lead.stop_of(hl.project, hl.show(bead.id))
        lead.apply(
            hl.project, hl.show(bead.id), stop, {"decision": "pick", "choice": 1, "reason": "r"}
        )
    first, second = [r["bead"] for r in lead.decisions(hl.project)]

    def stop_now(_seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(lead.time, "sleep", stop_now)
    monkeypatch.chdir(hl.project.cfg.primary)
    forge_main(["decisions", "--follow", "--bead", second])
    shown = capsys.readouterr().out
    assert second in shown and first not in shown, shown


def test_a_possible_secret_is_passed_to_the_person(repo: Path, engines) -> None:
    h = harness_with(repo, engines, "", replace=ON)
    bead = h.bead()
    actions.transition(h.project, bead.id, "claim", "forge")
    actions.transition(
        h.project,
        bead.id,
        "park",
        "forge",
        reason="a possible secret is in the change; nothing was pushed. app.py:3: an API key",
    )
    assert lead.wanted(h.project, h.show(bead.id)) is None  # no lead session is started for it
    stop = lead.stop_of(h.project, h.show(bead.id))
    assert (
        stop is not None
        and [o["label"] for o in stop.options][0] == "Send it back to remove the secret"
    )
    said = lead.apply(
        h.project,
        h.show(bead.id),
        stop,
        {"decision": "answer", "text": "It is a test fixture; carry on.", "reason": "looks fake"},
    )
    assert said.startswith("passed to sam"), (said, h.show(bead.id).loop)
