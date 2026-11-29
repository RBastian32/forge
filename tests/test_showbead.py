"""forge show: the timeline of a bead taken through code, review, judge, fix and pass."""

from __future__ import annotations

import argparse
import contextlib
import json
from pathlib import Path

import pytest
from test_dispatcher import HANDOFF, Harness, code, finding, full_plan, review_with, rule
from test_dispatcher import h as h  # noqa: F401

from forge import cli, cli_more, showbead
from forge.api import Project


def returned_then_fixed(h: Harness, bead_id: str) -> None:
    h.engines.plan(
        {
            "match": {"role": "coder", "n": 1},
            "steps": [*code(), {"result": {"cost": 0.5, "turns": 7}}],
        },
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(finding())},
        {"match": {"role": "judge", "n": 1}, "steps": rule(("r1-1", "blocks"))},
        {
            "match": {"role": "coder", "n": 2},
            "steps": [
                {"commit": {"path": "hello.txt", "text": "hello, world\n", "message": "fix"}},
                {"run": HANDOFF},
                {"result": {"cost": 0.25, "turns": 3}},
            ],
        },
        {"match": {"role": "reviewer", "n": 2}, "steps": review_with()},
    )
    h.run()


def test_a_bead_taken_through_review_judge_fix_and_pass(h: Harness) -> None:
    bead = h.bead()
    returned_then_fixed(h, bead.id)
    result = showbead.timeline(h.project, bead.id)
    assert result.ok
    data = result.data
    assert (data["state"], data["round"], data["tier"]) == ("merge-wait", 2, "hard")
    assert data["title"] == "Add a greeting" and data["assignee"] == "Alice"
    assert data["base"] == "main" and data["branch"].startswith("feat/add-a-greeting")
    assert data["sessions"] == 5

    timeline = data["timeline"]
    kinds = [t["kind"] for t in timeline]
    sessions = [t["text"].split(" session")[0] for t in timeline if t["kind"] == "session"]
    assert sessions == ["coder", "reviewer", "judge", "coder", "reviewer"]

    def index(kind: str, needle: str) -> int:
        return next(i for i, t in enumerate(timeline) if t["kind"] == kind and needle in t["text"])

    assert index("state_changed", "new -> coding") < index("session", "coder session")
    assert index("state_changed", "coding -> review") < index("state_changed", "-> judge")
    assert index("finding", "r1-1") < index(
        "session", "reviewer session"
    )  # before the reviewer's end
    assert index("state_changed", "judge -> returned") < index(
        "state_changed", "returned -> review"
    )
    assert index("promotion", "hard") < index("state_changed", "returned -> review")
    assert index("state_changed", "returned -> review") < index("state_changed", "-> merge-wait")
    assert "gate" in kinds and "commit" in kinds
    assert [t["kind"] for t in timeline if t["kind"] == "commit"] == ["commit", "commit"]

    finding_line = next(t for t in timeline if t["kind"] == "finding")
    assert "[P0]" in finding_line["text"] and "proposed as blocking" in finding_line["text"]
    assert "ruling: blocks (because blocks)" in finding_line["text"]
    assert finding_line["proposed"] is True and finding_line["ruling"] == "blocks"

    known = sum(r["cost_usd"] for r in h.sessions() if r["cost_usd"] is not None)
    assert known >= 0.75 and data["cost_usd"] == pytest.approx(known)
    assert f"Cost ${known:.2f} est. over 5 session(s)" in result.message
    assert "0.50 est." in result.message and "7 turns" in result.message
    assert all("log" in t for t in timeline if t["kind"] == "session")


def test_the_data_holds_events_sessions_reviews_and_commits(h: Harness) -> None:
    bead = h.bead()
    returned_then_fixed(h, bead.id)
    data = showbead.timeline(h.project, bead.id).data
    assert {e["bead"] for e in data["events"]} == {bead.id}
    assert {"state_changed", "promotion", "gate"} <= {e["type"] for e in data["events"]}
    assert [s["role"] for s in data["sessions_data"]][:3] == ["coder", "reviewer", "judge"]
    assert [r["round"] for r in data["reviews"]] == [1, 2]
    assert data["reviews"][0]["findings"][0]["ruling"] == "blocks"
    assert len(data["commits"]) == 2
    assert all(len(c["sha"]) == 40 and c["subject"] for c in data["commits"])
    json.dumps(data)  # all of it is plain JSON


def test_a_merged_bead_shows_its_merge_commit_when_the_branch_is_gone(h: Harness) -> None:
    bead = h.bead()
    full_plan(h)
    h.run(merge=True)
    result = showbead.timeline(h.project, bead.id)
    assert result.data["state"] == "accept" and result.data["status"] == "closed"
    (commit,) = result.data["commits"]
    assert commit["subject"].startswith(f"Merge feat/add-a-greeting-{bead.id}")
    kinds = [t["kind"] for t in result.data["timeline"]]
    assert "merge" in kinds and "commit" in kinds


def test_a_bead_forge_never_touched_still_shows_its_header(project: Project) -> None:
    bead = project.tracker.create("Plain bead", labels=["tier:hard"])
    result = showbead.timeline(project, bead.id)
    assert result.ok
    assert result.data["timeline"] == [] and result.data["sessions"] == 0
    assert (result.data["state"], result.data["tier"]) == ("new", "hard")
    assert "Plain bead" in result.message and "has not touched this bead" in result.message
    assert "Cost $0.00 est. over 0 session(s)" in result.message


def test_an_unknown_bead_fails(project: Project) -> None:
    result = showbead.timeline(project, "tst-999")
    assert not result.ok and result.code == 2 and "tst-999" in result.message


def test_other_beads_events_are_left_out(h: Harness) -> None:
    first, second = h.bead("First"), h.bead("Second")
    full_plan(h)
    h.run()
    data = showbead.timeline(h.project, first.id).data
    assert {e["bead"] for e in data["events"]} == {first.id}
    assert second.id not in json.dumps(data["timeline"])


@pytest.fixture
def show_command(monkeypatch: pytest.MonkeyPatch) -> None:
    original = cli_more.register

    def register(add):  # type: ignore[no-untyped-def]
        original(add)
        with contextlib.suppress(argparse.ArgumentError):
            showbead.register(add)

    monkeypatch.setattr(cli_more, "register", register)


def test_forge_show_prints_the_timeline(
    show_command: None,
    fake_bd: Path,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from forge import config as config_mod

    monkeypatch.chdir(repo)
    project = Project.for_config(config_mod.load(repo / "forge.toml"))
    bead = project.tracker.create("Via the fake bd")
    assert cli.main(["show", bead.id]) == 0
    assert "Via the fake bd" in capsys.readouterr().out
    assert cli.main(["show", "tst-nope"]) != 0
