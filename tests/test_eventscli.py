"""forge events: filters, the since cursor, following, and JSON output."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from cli_extra import observability as observability  # noqa: F401
from test_dispatcher import Harness, code, review_with  # noqa: F401
from test_dispatcher import h as h  # noqa: F401

from forge import cli, eventscli
from forge.api import Project
from forge.records import append_jsonl


def put(project: Project, *events: dict) -> None:
    for ev in events:
        append_jsonl(project.store.events_path, ev)


def mk(type_: str, bead: str = "", n: int = 0, **kw) -> dict:
    row = {"ts": f"2026-11-29T10:00:{n:02d}+0000", "type": type_, **kw}
    if bead:
        row["bead"] = bead
    return row


SAMPLE = [
    mk("session_started", "tst-1", 1, session="s1", slot="coder-1", label="cc/m", tier="standard"),
    mk("tool_call", "tst-1", 2, session="s1", tool="Bash", detail="uv run pytest"),
    mk("tool_call", "tst-2", 3, session="s2", tool="Bash", detail="git diff"),
    mk("notice", "", 4, text="hello"),
    mk("state_changed", "tst-1", 5, action="handoff", by="coder", source="coding", target="review"),
]


@pytest.fixture
def use(project: Project, monkeypatch: pytest.MonkeyPatch, observability: None) -> Project:
    monkeypatch.setattr("forge.cli._project", lambda args: project)
    return project


def seqs(events: list[dict]) -> list[int]:
    return [e["seq"] for e in events]


def wait_for(condition) -> None:
    for _ in range(300):
        if condition():
            return
        threading.Event().wait(0.01)


def test_all_events_come_with_a_sequence_number(project: Project) -> None:
    put(project, *SAMPLE)
    got = eventscli.read_events(project.store.events_path)
    assert seqs(got) == [1, 2, 3, 4, 5]
    assert got[1]["tool"] == "Bash"


def test_since_type_and_bead_filters(project: Project) -> None:
    put(project, *SAMPLE)
    path = project.store.events_path
    assert seqs(eventscli.read_events(path, since=3)) == [4, 5]
    assert seqs(eventscli.read_events(path, types={"tool_call"})) == [2, 3]
    assert seqs(eventscli.read_events(path, bead="tst-1")) == [1, 2, 5]
    both = eventscli.read_events(path, bead="tst-1", types={"tool_call"}, since=1)
    assert seqs(both) == [2]


def test_a_torn_line_and_a_missing_file_are_fine(project: Project) -> None:
    assert eventscli.read_events(project.store.events_path) == []
    put(project, SAMPLE[0])
    with project.store.events_path.open("a") as fh:
        fh.write('{"type": "tool_')
    assert len(eventscli.read_events(project.store.events_path)) == 1


def test_text_lines_name_the_time_type_bead_and_what_happened() -> None:
    line = eventscli.text_line(SAMPLE[1])
    assert line.startswith("2026-11-29 10:00:02") and "tool_call" in line
    assert "tst-1" in line and "tests" in line and "pytest" in line
    assert "handoff" in eventscli.text_line(SAMPLE[4])


def test_the_command_prints_text_and_json(use: Project, capsys: pytest.CaptureFixture[str]) -> None:
    put(use, *SAMPLE)
    assert cli.main(["events", "--type", "tool_call,notice", "--bead", "tst-2"]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and "git diff" in out
    assert cli.main(["events", "--type", "notice", "--type", "tool_call", "--json"]) == 0
    obj = json.loads(capsys.readouterr().out)
    assert obj["ok"] is True and seqs(obj["events"]) == [2, 3, 4]
    assert cli.main(["events", "--since", "4", "--json"]) == 0
    assert seqs(json.loads(capsys.readouterr().out)["events"]) == [5]


def test_an_empty_stream_is_valid_json(use: Project, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["events", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["events"] == []
    assert cli.main(["events"]) == 0


def test_following_without_since_prints_only_new_events(project: Project) -> None:
    put(project, *SAMPLE[:2])
    got: list[dict] = []
    stop = threading.Event()
    thread = threading.Thread(
        target=eventscli.follow,
        args=(project.store.events_path, got.append),
        kwargs={"since": None, "stop": stop, "interval": 0.01},
    )
    thread.start()
    threading.Event().wait(0.1)
    put(project, SAMPLE[2], SAMPLE[3])
    wait_for(lambda: len(got) == 2)
    stop.set()
    thread.join(2)
    assert seqs(got) == [3, 4]


def test_following_with_since_replays_from_that_point_and_copes_with_partial_lines(
    project: Project,
) -> None:
    path = project.store.events_path
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(SAMPLE[2]) + "\n"
    path.write_text(json.dumps(SAMPLE[0]) + "\n" + json.dumps(SAMPLE[1]) + "\n" + line[:20])
    got: list[dict] = []
    stop = threading.Event()
    thread = threading.Thread(
        target=eventscli.follow,
        args=(path, got.append),
        kwargs={"since": 1, "stop": stop, "interval": 0.01, "types": {"tool_call"}},
    )
    thread.start()
    wait_for(lambda: got)
    assert seqs(got) == [2]  # the torn line is held back
    with path.open("a") as fh:
        fh.write(line[20:])
    wait_for(lambda: len(got) == 2)
    stop.set()
    thread.join(2)
    assert seqs(got) == [2, 3]


def test_following_a_file_that_does_not_exist_yet(project: Project) -> None:
    got: list[dict] = []
    stop = threading.Event()
    thread = threading.Thread(
        target=eventscli.follow,
        args=(project.store.events_path, got.append),
        kwargs={"since": None, "stop": stop, "interval": 0.01},
    )
    thread.start()
    threading.Event().wait(0.05)
    put(project, SAMPLE[0])
    wait_for(lambda: got)
    stop.set()
    thread.join(2)
    assert seqs(got) == [1]


def test_follow_json_prints_one_object_per_line(
    use: Project, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    put(use, *SAMPLE)
    real = eventscli.follow

    def twice(*a, **kw):
        kw.update(max_polls=2, interval=0.0)
        return real(*a, **kw)

    monkeypatch.setattr(eventscli, "follow", twice)
    assert cli.main(["events", "--follow", "--since", "2", "--json"]) == 0
    lines = capsys.readouterr().out.splitlines()
    rows = [json.loads(x) for x in lines if x.startswith("{") and x.endswith("}")]
    assert seqs(rows[:3]) == [3, 4, 5]


def test_events_of_a_real_run(h: Harness) -> None:
    h.bead()
    h.engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run()
    path = h.project.store.events_path
    got = eventscli.read_events(path)
    assert {"session_started", "tool_call", "session_ended", "state_changed"} <= {
        e["type"] for e in got
    }
    assert seqs(got) == list(range(1, len(got) + 1))
    assert all(eventscli.text_line(e) for e in got)
    assert len(eventscli.read_events(path, types={"session_ended"})) == 2


def test_the_log_path_helper_is_not_needed_for_a_plain_path(tmp_path: Path) -> None:
    assert eventscli.read_events(tmp_path / "none.jsonl") == []
