"""What a run needs so that it can be left alone: it waits out an outage, and
it says so when nothing is left that it can do."""

from __future__ import annotations

import pytest
from test_dispatcher import Harness, code, review_with

from forge import desktop, ratelimit
from forge.api import Project
from forge.events import Totals

from conftest import FakeEngines

DOWN = {
    "is_error": True,
    "terminal_reason": "api_error",
    "text": "API Error: Can't reach the API server (ENOTFOUND)",
}
T0 = 1_795_836_000.0


@pytest.fixture
def h(fast_project: Project, engines: FakeEngines) -> Harness:
    return Harness(fast_project, engines)


def test_what_counts_as_an_outage() -> None:
    def ended(**kw: object) -> Totals:
        return Totals(finished=True, is_error=True, terminal="api_error", **kw)  # type: ignore[arg-type]

    assert ratelimit.outage(ended())  # the server was not reached at all
    assert ratelimit.outage(ended(api_status=529, cost_usd=0.2, tools=3))  # after real work
    assert not ratelimit.outage(ended(api_status=401))  # a bad sign-in: waiting does not cure it
    assert not ratelimit.outage(ended(api_status=400))
    assert not ratelimit.outage(Totals(finished=True, is_error=True))  # an ordinary failure
    assert not ratelimit.outage(Totals(finished=True, terminal="completed"))


def test_an_outage_is_waited_out_and_is_not_a_failed_attempt(h: Harness) -> None:
    # On a real run the network dropped for ten minutes: three sessions failed
    # in a row, the bead was parked, and the run stood still.
    bead = h.bead()
    h.engines.plan(
        {
            "match": {"role": "coder", "n": 1},
            "steps": [
                {"commit": {"path": "a.txt", "text": "a\n"}},
                {"result": {**DOWN, "cost": 0.2, "turns": 4}},
            ],
        },
        {
            "match": {"role": "coder", "n": 2},
            "steps": [{"result": {**DOWN, "cost": 0, "turns": 1}}],
        },
        {"match": {"role": "coder", "n": 3}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.dispatcher(clock=lambda: T0).run(once=True)
    (row,) = h.sessions()
    assert row["outcome"] == "outage" and row["cost_usd"] == 0.2  # it did work: recorded
    state = h.project.store.bead_state(bead.id)
    assert state.get("crashes", 0) == 0 and state.get("no_progress", 0) == 0
    assert "cut short by an API outage" in state["session_note"]
    assert h.show(bead.id).loop == "coding"
    assert any("claude cannot be reached" in text and "tries again" in text for text, _ in h.notes)
    assert any("outage   claude did not answer; trying again at" in line for line in h.lines)
    # still down five minutes later: a longer wait, and still no failure counted
    h.dispatcher(clock=lambda: T0 + 400).run(once=True)
    assert len(h.sessions()) == 1  # a session that did nothing is not recorded as one
    assert h.project.store.bead_state(bead.id).get("crashes", 0) == 0
    # the network is back: the work goes on by itself
    h.dispatcher(clock=lambda: T0 + 3000).run(once=True)
    assert h.show(bead.id).loop == "merge-wait", h.log()


def test_an_outage_that_does_not_end_becomes_a_failure_in_the_end(h: Harness) -> None:
    bead = h.bead()
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"result": {**DOWN, "cost": 0.1}}]})
    d = h.dispatcher(clock=lambda: T0)
    d._outages["claude"] = len(ratelimit.OUTAGE_WAITS)  # it has waited as long as it will
    d.run(once=True, max_sessions=1)
    (row,) = h.sessions()
    assert row["outcome"] == "crash"
    state = h.project.store.bead_state(bead.id)
    assert state.get("crashes", 0) + state.get("no_progress", 0) == 1  # it counts again


def test_the_person_is_told_once_when_everything_waits_for_them(h: Harness) -> None:
    bead = h.bead()
    h.engines.plan(
        {"match": {"role": "coder"}, "steps": [{"run": ["forge", "park", "Which?", "--open"]}]}
    )
    d = h.run()
    said = [text for text, _ in h.notes if text.startswith("forge has")]
    assert said == []  # not on the first idle pass: it must still hold a moment later
    d.tick()
    (text,) = [(t, sound) for t, sound in h.notes if t.startswith("forge has")]
    assert text == (
        f"forge has stopped in demo: 1 thing(s) wait for you ({bead.id}). "
        "Nothing else can go on until then. See them with: forge inbox",
        True,
    )
    d.tick()
    d.tick()
    assert len([t for t, _ in h.notes if t.startswith("forge has")]) == 1  # once


def test_the_person_is_told_when_all_the_work_is_merged(h: Harness) -> None:
    h.bead()
    h.engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    d = h.run(merge=True)
    d.tick()
    assert ("forge has finished in demo: everything that was assigned is merged.", True) in h.notes


def test_a_run_that_only_waits_for_a_limit_is_not_finished(h: Harness) -> None:
    h.bead()
    h.engines.plan(
        {"match": {"role": "coder"}, "steps": [{"result": {**DOWN, "cost": 0.2, "turns": 3}}]}
    )
    d = h.dispatcher(clock=lambda: T0)
    d.run(once=True)
    d.tick()
    d.tick()
    assert not [t for t, _ in h.notes if t.startswith("forge has")]


def test_a_notice_on_the_macs_screen_carries_the_text_as_an_argument(monkeypatch) -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **kw: object) -> None:
        calls.append(argv)

    text = 'tst-1 waits for you: "which\nplanet?" `rm -rf`'
    assert desktop.show("forge: demo", text, run=run, platform="darwin") is False  # off in tests
    monkeypatch.setenv("FORGE_DESKTOP_NOTICES", "1")
    assert desktop.show("forge: demo", text, run=run, platform="linux") is False
    assert desktop.show("forge: demo", text, run=run, platform="darwin") is True
    (argv,) = calls
    assert argv[0] == "osascript" and argv[-3:] == [
        "--",
        'tst-1 waits for you: "which planet?" `rm -rf`',
        "forge: demo",
    ]
    assert not any("rm -rf" in part for part in argv[:-3])  # never part of the script

    def broken(argv: list[str], **kw: object) -> None:
        raise OSError("no osascript")

    assert desktop.show("t", "x", run=broken, platform="darwin") is False  # never raises
