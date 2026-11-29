"""forge inbox: one bead of each kind, the order, the empty case and --send."""

from __future__ import annotations

import argparse
import contextlib
import json
from pathlib import Path

import pytest

from forge import cli, cli_more, findings, inbox
from forge.api import Project
from forge.beads import Bead, Update
from forge.findings import Finding, Review
from forge.inbox import collect, render


def make(project: Project, title: str, *labels: str, status: str = "open", note: str = "") -> Bead:
    bead = project.tracker.create(title, labels=list(labels), assignee="sam")
    if status != "open" or note:
        project.tracker.update(bead.id, Update(status=status, note=note or None))
    return project.tracker.show(bead.id)


def everything(project: Project) -> dict[str, Bead]:
    """One bead waiting in each way."""
    beads = {
        "blocked": make(project, "Blocked one", "loop:blocked"),
        "followup": project.tracker.create("Maybe later", labels=["forge:follow-up"]),
        "merged": make(project, "Merged one", "loop:accept", status="closed"),
        "merge": make(project, "Pull request one", "loop:merge"),
        "plan": make(project, "Plan one", "loop:plan-review"),
        "parked": make(
            project, "Parked one", "loop:parked", note="Parked by Ralph: needs a decision\nlater"
        ),
        "spec": make(
            project,
            "Spec one",
            "loop:escalated",
            note="Escalated to sam after review round 1: is zero allowed?",
        ),
        "broken": make(project, "Main is red", "broken-main"),
        "discovered": project.tracker.create("Found on the way", labels=["forge:discovered"]),
    }
    project.store.set_bead_state(beads["merge"].id, pr_url="https://example.test/pr/7")
    review = Review(
        bead=beads["merged"].id,
        round=1,
        findings=[
            Finding("F1", "a.py", 1, "P1", "Naming", "bad", ruling="not_blocking"),
            Finding("F2", "a.py", 2, "P2", "Docs", "thin", ruling="not_blocking"),
            Finding("F3", "a.py", 3, "P0", "Crash", "boom", ruling="blocks"),
            Finding("F4", "a.py", 4, "P2", "Done", "x", ruling="follow_up", follow_up="tst-9"),
        ],
    )
    findings.save(project.store.bead_dir(beads["merged"].id), review)
    return beads


def test_one_bead_of_each_kind_in_the_order_of_urgency(project: Project) -> None:
    beads = everything(project)
    items = collect(project)
    assert [i.kind for i in items] == [
        "broken-main", "spec-question", "parked", "plan", "merge", "merged",
        "follow-up", "follow-up", "blocked",
    ]  # fmt: skip
    by_kind = {i.kind: i for i in items}
    assert by_kind["broken-main"].bead == beads["broken"].id
    spec = by_kind["spec-question"]
    assert spec.why == "Escalated to sam after review round 1: is zero allowed?"
    assert spec.command == f'forge decide {beads["spec"].id} "<answer>"'
    assert by_kind["parked"].why == "Parked by Ralph: needs a decision"
    assert by_kind["plan"].command == f"forge plan show {beads['plan'].id}"
    merge = by_kind["merge"]
    assert "https://example.test/pr/7" in merge.why and merge.extra["pr_url"].endswith("/7")
    merged = by_kind["merged"]
    assert merged.bead == beads["merged"].id
    assert "2 non-blocking" in merged.why  # F3 blocked, F4 has a follow-up already
    assert f"forge findings list {merged.bead}" in merged.command
    assert f"forge done {merged.bead}" in merged.command
    assert {i.bead for i in items if i.kind == "follow-up"} == {
        beads["followup"].id,
        beads["discovered"].id,
    }
    assert by_kind["blocked"].bead == beads["blocked"].id


def test_the_parked_reason_is_the_last_parked_line(project: Project) -> None:
    make(project, "P", "loop:parked", note="Parked by Ralph: first\nParked by Alice: second")
    (item,) = collect(project)
    assert item.why.endswith("second") and item.kind == "parked"


def test_a_blocked_bead_names_its_blockers(project: Project) -> None:
    blocker = project.tracker.create("Blocker")
    bead = project.tracker.create("Waiting", labels=["loop:blocked"], blocked_by=[blocker.id])
    (item,) = [i for i in collect(project) if i.kind == "blocked"]
    assert (
        item.bead == bead.id and blocker.id in item.why and item.extra["blockers"] == [blocker.id]
    )


def test_since_is_the_last_state_change_of_the_bead(project: Project) -> None:
    bead = make(project, "Spec", "loop:escalated")
    project.store.event("state_changed", bead=bead.id, action="escalate")
    last = project.store.event("state_changed", bead=bead.id, action="escalate")
    project.store.event("state_changed", bead="other", action="x")
    (item,) = collect(project)
    assert item.since == last["ts"] != ""


def test_a_bead_is_listed_once_and_working_beads_are_not_listed(project: Project) -> None:
    make(project, "Coding", "loop:coding")
    make(project, "Reviewing", "loop:review")
    project.tracker.create("Plain")
    both = project.tracker.create("Both", labels=["broken-main", "loop:parked"])
    items = collect(project)
    assert [(i.kind, i.bead) for i in items] == [("broken-main", both.id)]


def test_a_followup_that_an_agent_already_has_is_not_a_suggestion(project: Project) -> None:
    project.tracker.create("Taken", labels=["forge:follow-up"], assignee="Ralph")
    assert collect(project) == []


def test_render_groups_numbers_and_gives_each_its_command(project: Project) -> None:
    everything(project)
    text = render(collect(project))
    assert text.index("The base branch is broken") < text.index("Spec questions to answer")
    numbers = [line.split(".")[0] for line in text.splitlines() if line[:1].isdigit()]
    assert numbers == [str(n) for n in range(1, 10)]
    assert text.count("   -> forge") == 9


def test_an_empty_inbox(project: Project) -> None:
    result = inbox.inbox(project)
    assert result.ok and result.message == "Nothing is waiting for you."
    assert result.data["items"] == [] and result.data["count"] == 0


def test_the_result_data_has_every_item(project: Project) -> None:
    everything(project)
    result = inbox.inbox(project)
    assert result.data["count"] == 9
    first = result.data["items"][0]
    assert set(first) == {"kind", "bead", "title", "why", "command", "since", "extra"}


def test_send_without_telegram_says_it_is_not_set_up(project: Project) -> None:
    make(project, "Spec", "loop:escalated")
    result = inbox.inbox(project, send=True)
    assert result.ok and "Telegram is not set up" in result.message
    assert result.data["sent"] is False
    assert not (project.store.dir.parent / "telegram").exists()


def test_send_sends_the_rendered_text_when_telegram_is_enabled(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    from forge.telegram import notify

    sent: list[str] = []
    monkeypatch.setattr(notify.Notifier, "enabled", property(lambda self: True))
    monkeypatch.setattr(notify.Notifier, "send", lambda self, text, **kw: sent.append(text) or True)
    make(project, "Spec", "loop:escalated")
    result = inbox.inbox(project, send=True)
    assert sent == [render(collect(project))] and "Sent to Telegram" in result.message
    assert result.data["sent"] is True


# ---- the command ---------------------------------------------------------------------


@pytest.fixture
def inbox_command(monkeypatch: pytest.MonkeyPatch) -> None:
    original = cli_more.register

    def register(add):  # type: ignore[no-untyped-def]
        original(add)
        with contextlib.suppress(argparse.ArgumentError):
            inbox.register(add)

    monkeypatch.setattr(cli_more, "register", register)


def test_forge_inbox_prints_the_items_as_json(
    inbox_command: None,
    fake_bd: Path,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(repo)
    assert cli.main(["inbox", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and "items" in out


def test_send_is_for_humans_only(
    inbox_command: None, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    monkeypatch.setenv("FORGE_SESSION", "s1")
    monkeypatch.setenv("FORGE_ROLE", "coder")
    assert cli.main(["inbox", "--send"]) != 0
