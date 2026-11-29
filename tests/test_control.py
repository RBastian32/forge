"""pause, resume, drain and quiet hours."""

from __future__ import annotations

import argparse
import contextlib
import json
from datetime import datetime
from pathlib import Path

import pytest

from forge import cli, cli_more, control
from forge.api import Project
from forge.control import Control, in_quiet_hours, parse_hours


def local(h: int, m: int = 0, day: int = 10, month: int = 11) -> float:
    return datetime(2026, month, day, h, m).timestamp()


def notices(project: Project) -> list[str]:
    return [e["text"] for e in project.store.events() if e["type"] == "notice"]


def test_no_file_means_running_normally(project: Project) -> None:
    assert control.read(project.store) == Control()


def test_pause_writes_the_file_an_event_and_wakes_the_dispatcher(project: Project) -> None:
    before = project.store.wake_token()
    result = control.pause(project, "lunch")
    assert result.ok and "no new session" in result.message.lower()
    data = json.loads((project.store.dir / "control.json").read_text())
    assert data["paused"] is True and data["drain"] is False and data["reason"] == "lunch"
    assert data["since"]
    state = control.read(project.store)
    assert state.paused and state.stops_new_sessions and not state.drain
    assert any("paused" in t and "lunch" in t for t in notices(project))
    assert project.store.wake_token() >= before and project.store.wake_path.exists()


def test_drain_sets_only_the_drain_flag(project: Project) -> None:
    control.pause(project)
    result = control.drain(project)
    state = control.read(project.store)
    assert result.ok and state.drain and not state.paused and state.stops_new_sessions
    assert any("draining" in t for t in notices(project))


def test_resume_clears_both_flags(project: Project) -> None:
    control.drain(project)
    result = control.resume(project)
    assert result.ok and result.data["was_drain"] is True
    assert control.read(project.store) == Control()
    assert not control.read(project.store).stops_new_sessions
    assert any("resumed" in t for t in notices(project))
    assert "Nothing was paused" in control.resume(project).message


@pytest.mark.parametrize("text", ["not json", "[1, 2]", '{"paused": "yes"}', ""])
def test_a_damaged_file_reads_as_the_defaults(project: Project, text: str) -> None:
    (project.store.dir).mkdir(parents=True, exist_ok=True)
    (project.store.dir / "control.json").write_text(text)
    assert control.read(project.store) == Control()


def test_a_second_pause_replaces_the_reason(project: Project) -> None:
    control.pause(project, "a")
    control.pause(project, "b")
    assert control.read(project.store).reason == "b"


# ---- quiet hours ---------------------------------------------------------------------


def test_parse_hours() -> None:
    assert parse_hours("") is None and parse_hours("  ") is None
    assert parse_hours("23:00-07:00") == (23 * 60, 7 * 60)
    assert parse_hours("9:30 - 17:05") == (9 * 60 + 30, 17 * 60 + 5)
    for bad in ("late", "25:00-07:00", "23:00", "23:61-07:00"):
        with pytest.raises(ValueError):
            parse_hours(bad)


def test_a_range_that_wraps_midnight() -> None:
    hours = "23:00-07:00"
    assert in_quiet_hours(hours, local(23, 0))
    assert in_quiet_hours(hours, local(23, 59))
    assert in_quiet_hours(hours, local(0, 0))
    assert in_quiet_hours(hours, local(6, 59))
    assert not in_quiet_hours(hours, local(7, 0))
    assert not in_quiet_hours(hours, local(12, 0))
    assert not in_quiet_hours(hours, local(22, 59))


def test_a_range_that_does_not_wrap() -> None:
    hours = "09:00-17:30"
    assert in_quiet_hours(hours, local(9, 0))
    assert in_quiet_hours(hours, local(17, 29))
    assert not in_quiet_hours(hours, local(17, 30))
    assert not in_quiet_hours(hours, local(8, 59))
    assert not in_quiet_hours(hours, local(23, 0))


def test_quiet_hours_off_or_empty() -> None:
    assert not in_quiet_hours("", local(3))
    assert not in_quiet_hours("08:00-08:00", local(8))  # start == end means never
    assert not in_quiet_hours("nonsense", local(3))


def test_quiet_hours_follow_the_wall_clock_on_days_the_clocks_change() -> None:
    # The same wall-clock time is inside the range on every day of the year.
    for month, day in ((3, 8), (3, 29), (10, 25), (11, 1)):
        assert in_quiet_hours("23:00-07:00", local(2, 30, day, month))
        assert not in_quiet_hours("23:00-07:00", local(12, 0, day, month))


# ---- the commands --------------------------------------------------------------------


@pytest.fixture
def control_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    original = cli_more.register

    def register(add):  # type: ignore[no-untyped-def]
        original(add)
        with contextlib.suppress(argparse.ArgumentError):  # the main session may have done it
            control.register(add)

    monkeypatch.setattr(cli_more, "register", register)


def test_the_commands_pause_drain_and_resume(
    control_commands: None,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(repo)
    assert cli.main(["pause", "going", "out"]) == 0
    state_file = repo / ".forge" / "state" / "control.json"
    assert json.loads(state_file.read_text())["reason"] == "going out"
    assert cli.main(["drain", "--json"]) == 0
    assert json.loads(state_file.read_text())["drain"] is True
    assert cli.main(["resume"]) == 0
    assert json.loads(state_file.read_text())["paused"] is False
    assert "Resumed" in capsys.readouterr().out


def test_a_forge_session_may_not_pause(
    control_commands: None,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(repo)
    monkeypatch.setenv("FORGE_SESSION", "s1")
    monkeypatch.setenv("FORGE_ROLE", "coder")
    assert cli.main(["pause"]) != 0
    assert not (repo / ".forge" / "state" / "control.json").exists()
