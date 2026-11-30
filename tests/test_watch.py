"""forge watch: classifying tool calls, replaying logs, following, the TUI, the queue view."""

# ruff: noqa: E501
from __future__ import annotations

import io
import json
import threading
from pathlib import Path

import pytest
from cli_extra import observability as observability  # noqa: F401
from test_dispatcher import HANDOFF, Harness, code, review_with  # noqa: F401
from test_dispatcher import h as h  # noqa: F401

from forge import cli, queueview, watch
from forge.api import Project
from forge.records import append_jsonl, now_iso, write_json_atomic

FIXTURES = Path(__file__).parent / "fixtures"
WORK = "/work/demo-forge/coder-1"


# ---- classify_command ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("forge handoff --summary 'x'", ("state", "state", "forge handoff --summary 'x'")),
        ('forge park "need a decision"', ("state", "state", 'forge park "need a decision"')),
        (
            "forge findings submit review.json",
            ("state", "state", "forge findings submit review.json"),
        ),
        ("cd sub && uv run forge handoff", ("state", "state", "cd sub && uv run forge handoff")),
        ("uv run pytest -q", ("test", "tests", "uv run pytest -q")),
        (
            "cd x && uv run pytest tests/a.py | tail -5",
            ("test", "tests", "cd x && uv run pytest tests/a.py | tail -5"),
        ),
        ("uv run ruff check src", ("lint", "lint", "uv run ruff check src")),
        ("uv run ruff format src", ("format", "format", "uv run ruff format src")),
        ("uv run mypy", ("lint", "lint", "uv run mypy")),
        ("git commit -m 'wip'", ("git", "commit", "git commit -m 'wip'")),
        ("git diff main...HEAD", ("git", "git look", "git diff main...HEAD")),
        ("git status && git log -3", ("git", "git look", "git status && git log -3")),
        ("git -C /p merge --no-ff x", ("git", "merge", "git -C /p merge --no-ff x")),
        ("git checkout -b feature", ("git", "branch", "git checkout -b feature")),
        ("bd update tst-1 --claim", ("bead", "claim", "bd update tst-1 --claim")),
        ("bd show tst-1", ("bead", "bead info", "bd show tst-1")),
        ("sed -n '10,40p' src/a.py", ("read", "read", "src/a.py:10-40")),
        ("cat src/a.py tests/b.py", ("read", "read", "src/a.py, tests/b.py")),
        ("grep -rn pytest src/", ("search", "search", "src/")),
        ("ls -la", ("search", "explore", "ls -la")),
        ("make build", ("shell", "shell", "make build")),
        ("", ("shell", "shell", "")),
    ],
)
def test_a_command_gets_a_short_label(command: str, expected: tuple[str, str, str]) -> None:
    got = watch.classify_command(command)
    if expected[1] in ("search", "read") and expected[2] != "ls -la":
        assert got[:2] == expected[:2] and expected[2] in got[2]
    else:
        assert got == expected


def test_env_assignments_are_dropped_and_the_command_is_named() -> None:
    assert watch.classify_command("PRIMARY=/p FOO=1 sed -n '1,5p' a.py")[:2] == ("read", "read")
    assert watch.classify_command("CI=1 uv run pytest")[:2] == ("test", "tests")


def test_a_word_inside_a_grep_argument_is_not_a_test_run() -> None:
    assert watch.classify_command('grep "pytest" notes.md')[:2] == ("search", "search")
    assert watch.classify_command("echo forge handoff")[:2] == ("shell", "shell")


def test_a_chain_reports_its_most_specific_step() -> None:
    kind, label, _ = watch.classify_command("bd update tst-1 --claim && git checkout -b b")
    assert (kind, label) == ("bead", "claim")
    assert watch.classify_command("uv run pytest && forge handoff")[0] == "state"


def test_paths_in_a_command_are_shown_relative_to_the_worktree() -> None:
    got = watch.classify_command(f"cat {WORK}/src/a.py", WORK)
    assert got[0] == "read" and "src/a.py" in got[2] and WORK not in got[2]


def test_a_long_command_is_cut() -> None:
    assert len(watch.classify_command("make " + "x" * 500)[2]) <= watch.MESSAGE_WIDTH


@pytest.mark.parametrize(
    ("tool", "path", "expected"),
    [
        ("Read", f"{WORK}/src/app.py", ("read", "read code", "src/app.py")),
        ("Read", f"{WORK}/tests/test_app.py", ("read", "read tests", "tests/test_app.py")),
        ("Read", f"{WORK}/README.md", ("read", "read file", "README.md")),
        ("Edit", f"{WORK}/src/app.py", ("edit", "edit code", "src/app.py")),
        ("Write", f"{WORK}/tests/a.py", ("edit", "write tests", "tests/a.py")),
        ("Read", "/home/me/.claude/CLAUDE.md", ("read", "read file", "/home/me/.claude/CLAUDE.md")),
        ("Read", f"{WORK}-old/src/a.py", ("read", "read file", f"{WORK}-old/src/a.py")),
        ("view_file", f"{WORK}/src/a.py", ("read", "read code", "src/a.py")),
        ("Grep", "TODO", ("search", "grep", "TODO")),
        ("Skill", "simplify", ("skill", "skill", "/simplify")),
        ("WebFetch", "https://x.dev", ("tool", "webfetch", "https://x.dev")),
    ],
)
def test_file_and_other_tools_are_labelled(tool: str, path: str, expected: tuple) -> None:
    got = watch.classify_tool(tool, path, WORK)
    assert got[:2] == expected[:2]
    if "-old" not in path:
        assert got[2] == expected[2]


def test_a_shell_tool_goes_through_the_command_classifier() -> None:
    assert watch.classify_tool("Bash", "uv run pytest -q")[:2] == ("test", "tests")
    assert watch.classify_tool("shell", "git diff")[:2] == ("git", "git look")
    assert watch.classify_tool("run_command", "forge handoff")[0] == "state"


# ---- bead detection ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("bd update tst-a1b2 --claim", "tst-a1b2"),
        ("bd update tst-a1b2 --claim --status in_progress", "tst-a1b2"),
        ("bd update tst-3or.1.2 --claim", "tst-3or.1.2"),
        ('git commit -m "feat: x [tst-a1b2]"', "tst-a1b2"),
        ("git add -A && git commit -m 'x [tst-a1b2.1]'", "tst-a1b2.1"),
        ('bd note tst-a1b2 "Review round 1 started"', "tst-a1b2"),
        ('bd note tst-a1b2 "Review round 2 restarted"', "tst-a1b2"),
        ("bd note tst-a1b2 'Review round 3 resumed'", "tst-a1b2"),
        ("bd show tst-a1b2", None),
        ('bd note tst-a1b2 "just a note"', None),
        ("bd update other-a1b2 --claim", None),
        ("bd update tst-a1b2c3d4e --claim", None),
        ("echo 'git commit -m \"[tst-a1b2]\"'", None),
        ("echo 're-review read-only' && bd update tst-a1b2 --claim", "tst-a1b2"),
    ],
)
def test_only_an_unambiguous_command_names_the_bead(command: str, expected: str | None) -> None:
    assert watch.bead_in(command, "tst") == expected


def test_without_a_prefix_any_prefix_names_a_bead() -> None:
    assert watch.bead_in("bd update my-app-7fn --claim") == "my-app-7fn"


def test_the_agent_comes_from_an_old_log_directory() -> None:
    assert watch.agent_of_dir(Path("/tmp/alice-sessions")) == "Alice"
    assert watch.agent_of_dir(Path("/tmp/loop-sessions")) == "Ralph"
    assert watch.agent_of_dir(Path("/tmp/x")) == "Ralph"


# ---- following a file ----------------------------------------------------------------


def test_a_tail_holds_back_a_partial_last_line(tmp_path: Path) -> None:
    path = tmp_path / "a.jsonl"
    tail = watch.FileTail(path)
    assert tail.poll() == []  # not there yet
    with path.open("w") as fh:
        fh.write('{"a": 1}\n{"b"')
        fh.flush()
        assert tail.poll() == ['{"a": 1}']
        fh.write(": 2}\n")
        fh.flush()
        assert tail.poll() == ['{"b": 2}']
    assert tail.poll() == []


def test_a_tail_started_at_the_end_skips_the_past_but_reads_a_file_that_appears_later(
    tmp_path: Path,
) -> None:
    path = tmp_path / "late.jsonl"
    tail = watch.FileTail(path, from_start=False)
    assert tail.poll() == []
    path.write_text('{"x": 1}\n')
    assert tail.poll() == ['{"x": 1}']
    old = tmp_path / "old.jsonl"
    old.write_text('{"x": 1}\n')
    tail = watch.FileTail(old, from_start=False)
    assert tail.poll() == []
    with old.open("a") as fh:
        fh.write('{"x": 2}\n')
    assert tail.poll() == ['{"x": 2}']


def test_a_tail_reads_again_from_the_start_when_the_file_is_replaced(tmp_path: Path) -> None:
    path = tmp_path / "a.jsonl"
    path.write_text('{"a": 1}\n{"a": 2}\n')
    tail = watch.FileTail(path)
    assert len(tail.poll()) == 2
    path.write_text('{"b": 1}\n')
    assert tail.poll() == ['{"b": 1}']


# ---- logs of every kind ----------------------------------------------------------------

FORGE_HEADER = {
    "type": "forge.session",
    "session": "s-1",
    "engine": "",
    "model": "",
    "effort": "",
    "label": "",
    "role": "coder",
    "agent": "Ralph",
    "bead": "tst-777",
    "title": "Add a greeting",
    "tier": "standard",
    "round": 0,
    "slot": "coder-1",
    "cwd": WORK,
    "kind": "code",
    "started": "2026-11-29T10:00:00+0000",
}
ENGINE_FIXTURES = [
    ("claude", "claude-ok.jsonl", "cc/claude-sonnet-5-5"),
    ("codex", "codex-ok.jsonl", "codex/gpt-x"),
    ("agy", "agy-ok.jsonl", "agy/gemini"),
]


def make_log(tmp_path: Path, engine: str, fixture: str, style: str, label: str = "") -> Path:
    """A log from a fixture with a forge header, an old loop.session header, or none."""
    body = (FIXTURES / fixture).read_text()
    if style == "forge":
        head = {**FORGE_HEADER, "engine": engine, "model": "m-1", "label": label}
    elif style == "old":
        head = {
            "type": "loop.session",
            "engine": engine,
            "model": "m-1",
            "started": "2026-11-29T10:00:00+00:00",
        }
    else:
        head = None
    path = tmp_path / "alice-sessions" / f"{style}-{engine}.jsonl"
    path.parent.mkdir(exist_ok=True)
    path.write_text((json.dumps(head) + "\n" if head else "") + body)
    return path


@pytest.mark.parametrize("style", ["forge", "old", "none"])
@pytest.mark.parametrize(("engine", "fixture", "label"), ENGINE_FIXTURES)
def test_every_kind_of_log_replays_and_summarizes(
    project: Project, tmp_path: Path, engine: str, fixture: str, label: str, style: str
) -> None:
    log = make_log(tmp_path, engine, fixture, style, label)
    rep = watch.replay_file(log, "tst")
    assert rep.engine == engine
    assert rep.has_header == (style != "none")
    kinds = {line.kind for line in rep.lines}
    assert "say" in kinds and kinds & {"test", "git", "state", "read", "search", "shell", "edit"}
    assert all(line.render() for line in rep.lines)
    summary = watch.summarize(log, project.cfg)
    assert summary["engine"] == engine and summary["finished"] is True
    assert summary["turns"] >= 1 and summary["tools"] >= 1
    assert summary["note"].startswith("Session cost: ")
    json.dumps(summary)
    if style == "forge":
        assert summary["bead"] == "tst-777" and summary["agent"] == "Ralph"
        assert rep.lines[0].kind == "session" and "Add a greeting" in rep.lines[0].text
    if style == "old":
        assert summary["agent"] == "Alice"  # from the alice-sessions folder


def test_the_claude_fixture_gives_exact_numbers(project: Project, tmp_path: Path) -> None:
    log = make_log(tmp_path, "claude", "claude-ok.jsonl", "forge", "cc/claude-sonnet-5-5")
    s = watch.summarize(log, project.cfg, now=0)
    assert (s["cost"], s["cost_kind"], s["turns"], s["tools"]) == (0.4321, "reported", 4, 3)
    assert s["note"] == "Session cost: Ralph, cc/claude-sonnet-5-5, $0.43 est., " + (
        s["note"].split(", ")[3] + ", 4 turns"
    )
    assert set(s) >= {
        "bead", "agent", "engine", "model", "label", "cost", "cost_kind", "elapsed", "turns",
        "tools", "output", "thinking", "context", "cached", "finished", "note",
    }  # fmt: skip


def test_a_codex_log_has_no_dollar_figure(project: Project, tmp_path: Path) -> None:
    s = watch.summarize(make_log(tmp_path, "codex", "codex-ok.jsonl", "old"), project.cfg)
    assert s["cost"] is None and s["cost_kind"] == "unknown"
    assert "cost unknown" in s["note"] and s["thinking"] == 1138


def test_an_unfinished_log_has_no_note(project: Project, tmp_path: Path) -> None:
    lines = (FIXTURES / "claude-ok.jsonl").read_text().splitlines()[:-1]
    log = tmp_path / "cut.jsonl"
    log.write_text("\n".join(lines) + "\n")
    s = watch.summarize(log, project.cfg)
    assert s["finished"] is False and s["note"] is None


def bash(command: str) -> dict:
    block = {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": command}}
    return {"type": "assistant", "message": {"role": "assistant", "content": [block]}}


def test_an_old_log_names_its_bead_from_the_commands(project: Project, tmp_path: Path) -> None:
    rows = [
        {
            "type": "loop.session",
            "engine": "claude",
            "model": "m",
            "started": "2026-11-29T10:00:00+00:00",
        },
        bash("bd note tst-zzz 'quoted'"),
        bash("bd update tst-a1b2 --claim && git checkout -b b"),
        bash("git commit -m 'x [tst-ffff]'"),
    ]
    log = tmp_path / "old.jsonl"
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    rep = watch.replay_file(log, "tst")
    assert rep.bead == "tst-a1b2" and rep.detected
    assert {line.bead for line in rep.lines} == {"tst-a1b2"}
    assert watch.summarize(log, project.cfg)["bead"] == "tst-a1b2"


def test_a_review_note_names_the_bead_of_a_reviewer_log(tmp_path: Path) -> None:
    log = tmp_path / "r.jsonl"
    log.write_text(json.dumps(bash('bd note tst-9ab "Review round 2 resumed"')) + "\n")
    assert watch.replay_file(log, "tst").bead == "tst-9ab"


def test_a_header_bead_beats_the_commands(tmp_path: Path) -> None:
    log = tmp_path / "x.jsonl"
    log.write_text(
        json.dumps({**FORGE_HEADER, "engine": "claude"})
        + "\n"
        + json.dumps(bash("bd update tst-a1b2 --claim"))
        + "\n"
    )
    assert watch.replay_file(log, "tst").bead == "tst-777"


def test_a_log_with_garbage_lines_and_a_torn_end_replays(project: Project, tmp_path: Path) -> None:
    log = tmp_path / "g.jsonl"
    log.write_text("not json\n[1, 2]\n" + json.dumps(bash("uv run pytest")) + '\n{"type": "assi')
    rep = watch.replay_file(log, "tst")
    assert [line.label for line in rep.lines] == ["tests"]
    assert watch.summarize(log, project.cfg)["finished"] is False


# ---- the command: --file, --summary, --json ---------------------------------------------


@pytest.fixture
def use(project: Project, monkeypatch: pytest.MonkeyPatch, observability: None):
    monkeypatch.setattr("forge.cli._project", lambda args: project)
    return project


def json_objects(text: str) -> list[dict]:
    """Every JSON object in the text, one per line or pretty-printed over several."""
    decoder, pos, out = json.JSONDecoder(), 0, []
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        obj, pos = decoder.raw_decode(text, pos)
        out.append(obj)
    return out


def run_cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code_ = cli.main(list(argv))
    out = capsys.readouterr()
    return code_, out.out, out.err


def test_watch_file_prints_one_line_per_call_and_a_footer(
    use: Project, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = make_log(tmp_path, "claude", "claude-ok.jsonl", "forge", "cc/claude-sonnet-5-5")
    code_, out, _ = run_cli(capsys, "watch", "--file", str(log))
    assert code_ == 0
    lines = out.splitlines()
    assert any(">> STATE" in line and "forge handoff" in line for line in lines)
    assert any("tests" in line and "pytest" in line for line in lines)
    assert all("coder-1 tst-777" in line for line in lines if "tests" in line)
    assert "$0.43 est." in out and "4 turns" in out


def test_watch_file_json_prints_json_lines_and_a_closing_object(
    use: Project, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = make_log(tmp_path, "codex", "codex-ok.jsonl", "none")
    code_, out, _ = run_cli(capsys, "watch", "--file", str(log), "--json")
    assert code_ == 0
    rows = json_objects(out)
    assert rows
    lines = [r for r in rows if "kind" in r]
    assert lines and all({"time", "slot", "bead", "label", "text"} <= set(r) for r in lines)
    assert rows[-1]["ok"] is True and rows[-1]["summary"]["engine"] == "codex"


def test_watch_summary_prints_one_json_object(
    use: Project, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = make_log(tmp_path, "agy", "agy-ok.jsonl", "old")
    code_, out, _ = run_cli(capsys, "watch", "--summary", str(log))
    assert code_ == 0 and json.loads(out)["engine"] == "agy"
    code_, out, _ = run_cli(capsys, "watch", "--summary", str(log), "--json")
    obj = json.loads(out)
    assert obj["ok"] is True and obj["engine"] == "agy" and "note" in obj


def test_a_missing_log_is_an_error(use: Project, tmp_path: Path, capsys) -> None:
    code_, _, err = run_cli(capsys, "watch", "--file", str(tmp_path / "nope.jsonl"))
    assert code_ == 2 and "No such log" in err


# ---- following the event stream ---------------------------------------------------------


def started(session: str, slot: str, bead: str, ts: str = "2026-11-29T10:00:00+0000") -> dict:
    return {
        "ts": ts, "type": "session_started", "session": session, "slot": slot, "bead": bead,
        "role": "coder", "kind": "code", "tier": "standard", "label": "cc/claude-sonnet-5-5",
        "effort": "high", "log": "",
    }  # fmt: skip


def tool(session: str, bead: str, name: str, detail: str, ts: str = "2026-11-29T10:00:05+0000"):
    return {
        "ts": ts,
        "type": "tool_call",
        "session": session,
        "bead": bead,
        "tool": name,
        "detail": detail,
    }


def write_events(project: Project, *events: dict) -> None:
    for ev in events:
        append_jsonl(project.store.events_path, ev)


def test_every_event_type_prints_one_line(project: Project) -> None:
    ts = "2026-11-29T10:00:00+0000"
    events = [
        started("s1", "coder-1", "tst-1"),
        tool("s1", "tst-1", "Bash", "uv run pytest -q"),
        tool("s1", "tst-1", "Bash", "forge handoff --summary x"),
        {"ts": ts, "type": "message", "session": "s1", "bead": "tst-1", "text": "w " * 200},
        {"ts": ts, "type": "state_changed", "bead": "tst-1", "action": "handoff", "by": "coder",
         "source": "coding", "target": "review", "round": 1},
        {"ts": ts, "type": "finding", "bead": "tst-1", "round": 1, "id": "f1", "severity": "P0",
         "proposed": True, "title": "Wrong planet", "where": "hello.txt:1"},
        {"ts": ts, "type": "ruling", "bead": "tst-1", "round": 1, "id": "f1", "ruling": "blocks",
         "title": "Wrong planet"},
        {"ts": ts, "type": "promotion", "bead": "tst-1", "source": "standard", "target": "hard"},
        {"ts": ts, "type": "rate_limit", "provider": "anthropic", "until": 1795839600.0,
         "counted_as_session": False},
        {"ts": ts, "type": "merge", "bead": "tst-1", "branch": "b", "base": "main", "sha": "abcdef0123456"},
        {"ts": ts, "type": "gate", "bead": "tst-1", "where": "handoff", "passed": False, "seconds": 3.2},
        {"ts": ts, "type": "notice", "text": "all quiet"},
        {"ts": ts, "type": "decision", "bead": "tst-1", "outcome": "accept", "text": "fine"},
        {"ts": ts, "type": "session_ended", "session": "s1", "bead": "tst-1", "agent": "Ralph",
         "label": "cc/claude-sonnet-5-5", "cost_usd": 0.5, "cost_kind": "reported",
         "wall_seconds": 61, "turns": 7, "outcome": "ok"},
        {"ts": ts, "type": "something_new", "x": 1},
    ]  # fmt: skip
    write_events(project, *events)
    w = watch.Writer()
    f = watch.Follower(project, w, from_start=True)
    assert f.poll() == len(events)
    text = "\n".join(w.lines)
    assert "10:00:00 coder-1 tst-1" in text
    assert ">> STATE" in text and "forge handoff" in text
    assert "handoff" in text and "coding -> review round 1" in text
    assert "standard -> hard" in text and "not a session" in text
    assert "handoff FAILED" in text and "$0.50 est." in text and "7 turns" in text
    say = next(r for r in w.records if r.kind == "say")
    assert len(say.text) <= watch.MESSAGE_WIDTH
    assert "something_new" in text


def test_a_tool_call_shows_paths_relative_to_the_sessions_worktree(project: Project) -> None:
    write_json_atomic(
        project.store.run_path,
        {"sessions": [{"slot": "coder-1", "session": "s1", "bead": "tst-1", "worktree": WORK,
                       "started": now_iso(), "log": ""}]},
    )  # fmt: skip
    write_events(project, tool("s1", "tst-1", "Read", f"{WORK}/src/a.py"))
    w = watch.Writer()
    watch.Follower(project, w, from_start=True).poll()
    assert w.records[0].text == "src/a.py" and w.records[0].slot == "coder-1"


def test_default_follow_starts_from_now_and_from_start_prints_the_past(project: Project) -> None:
    write_events(project, started("s1", "coder-1", "tst-1"), tool("s1", "tst-1", "Bash", "ls"))
    now_w, past_w = watch.Writer(), watch.Writer()
    now_f = watch.Follower(project, now_w)
    past_f = watch.Follower(project, past_w, from_start=True)
    now_f.poll()
    past_f.poll()
    assert not now_w.lines and len(past_w.lines) == 2
    write_events(project, tool("s1", "tst-1", "Bash", "uv run pytest"))
    now_f.poll()
    assert len(now_w.lines) == 1 and "tests" in now_w.lines[0]


def test_bead_and_slot_filters(project: Project) -> None:
    write_events(
        project,
        started("s1", "coder-1", "tst-1"),
        started("s2", "coder-2", "tst-2"),
        tool("s1", "tst-1", "Bash", "uv run pytest"),
        tool("s2", "tst-2", "Bash", "git diff"),
        {"ts": "2026-11-29T10:00:09+0000", "type": "notice", "text": "unrelated"},
    )
    for kw, want in (({"bead": "tst-2"}, "tst-2"), ({"slot": "coder-1"}, "coder-1")):
        w = watch.Writer()
        watch.Follower(project, w, from_start=True, **kw).poll()
        assert w.records and all(want in r.tag for r in w.records), kw
        assert not any("unrelated" in r.text for r in w.records)


def test_following_copes_with_a_partial_last_line_and_a_file_that_is_not_there_yet(
    project: Project,
) -> None:
    w = watch.Writer()
    f = watch.Follower(project, w, from_start=True)
    assert f.poll() == 0
    line = json.dumps(tool("s1", "tst-1", "Bash", "ls")) + "\n"
    path = project.store.events_path
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as fh:
        fh.write(line[:30])
        fh.flush()
        assert f.poll() == 0
        fh.write(line[30:])
        fh.flush()
        assert f.poll() == 1


def test_the_follow_loop_stops_on_the_event_and_after_max_polls(project: Project) -> None:
    w = watch.Writer()
    f = watch.Follower(project, w, from_start=True)
    stop = threading.Event()
    t = threading.Thread(target=f.run, args=(stop, 0.01))
    t.start()
    write_events(project, tool("s1", "tst-1", "Bash", "ls"))
    for _ in range(200):
        if w.lines:
            break
        threading.Event().wait(0.01)
    stop.set()
    t.join(2)
    assert not t.is_alive() and len(w.lines) == 1
    f.run(threading.Event(), 0.0, max_polls=3)  # returns by itself


def test_a_totals_line_per_running_session_comes_every_interval(project: Project) -> None:
    log = project.cfg.logs_dir / "s1.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(
        json.dumps({**FORGE_HEADER, "engine": "claude"})
        + "\n"
        + (FIXTURES / "claude-ok.jsonl").read_text()
    )
    write_json_atomic(
        project.store.run_path,
        {"sessions": [{"slot": "coder-1", "session": "s1", "bead": "tst-777", "title": "T",
                       "worktree": WORK, "label": "cc/m", "started": now_iso(), "log": str(log)}]},
    )  # fmt: skip
    now = [1000.0]
    w = watch.Writer()
    f = watch.Follower(project, w, status_every=120, clock=lambda: now[0])
    f.poll()
    assert not w.lines
    now[0] += 121
    f.poll()
    (line,) = w.records
    assert line.kind == "totals" and "4 turns" in line.text and "3 tools" in line.text
    assert "est." in line.text
    now[0] += 30
    f.poll()
    assert len(w.records) == 1
    assert "pytest" in f.header_lines()[0] or "forge handoff" in f.header_lines()[0]


def test_with_nothing_running_the_header_says_so(project: Project) -> None:
    assert watch.Follower(project, watch.Writer()).header_lines() == ["no sessions running"]


# ---- a real run through the dispatcher -------------------------------------------------


def test_watching_a_real_run_shows_the_whole_story(
    h: Harness, monkeypatch, capsys, observability
) -> None:
    bead = h.bead()
    h.engines.plan(
        {"match": {"role": "coder"}, "steps": [*code(), {"result": {"cost": 0.43, "turns": 12}}]},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run()
    monkeypatch.setattr("forge.cli._project", lambda args: h.project)
    w = watch.Writer()
    watch.Follower(h.project, w, from_start=True).poll()
    text = "\n".join(w.lines)
    assert "start" in text and ">> STATE" in text and "forge handoff" in text
    assert "$0.43 est." in text and bead.id in text
    log = h.sessions()[0]["log"]
    code_, out, _ = run_cli(capsys, "watch", "--file", log)
    assert code_ == 0 and ">> STATE" in out and "$0.43 est." in out
    code_, out, _ = run_cli(capsys, "watch", "--summary", log)
    summary = json.loads(out)
    assert summary["bead"] == bead.id and summary["turns"] == 12
    assert summary["elapsed"] == h.sessions()[0]["wall_seconds"]
    code_, out, _ = run_cli(capsys, "watch", "--no-follow", "--from-start", "--json")
    assert code_ == 0
    rows = json_objects(out)
    assert any(r.get("kind") == "state" for r in rows)


# ---- the full-screen view -------------------------------------------------------------


@pytest.mark.parametrize("width", [20, 80, 200])
def test_the_tui_draws_at_any_width(project: Project, width: int) -> None:
    out = io.StringIO()
    tui = watch.Tui(out, size=lambda: (width, 12))
    follower = watch.Follower(project, tui, from_start=True)
    write_events(project, started("s1", "coder-1", "tst-1"))
    for i in range(30):
        write_events(
            project, tool("s1", "tst-1", "Bash", f"uv run pytest tests/test_{i}.py " + "x" * 300)
        )
    follower.poll()
    tui.start()
    tui.draw(["coder-1 tst-1 " + "a very long title " * 20, "second header"])
    tui.stop()
    frame = watch.render_frame(tui.headers, list(tui.lines), width, 12)
    assert 0 < len(frame) <= 12
    assert all(len(line) <= max(1, width - 1) for line in frame)
    assert frame[0].startswith("coder-1") and "-" * min(width - 1, 5) in frame[2]
    assert "\x1b[H" in out.getvalue()


@pytest.mark.parametrize("size", [(1, 1), (0, 0), (3, 2), (10, 1), (80, 3)])
def test_the_frame_survives_absurd_sizes(size: tuple[int, int]) -> None:
    frame = watch.render_frame(["h1", "h2", "h3"], ["x" * 500] * 50, *size)
    assert len(frame) <= max(1, size[1])
    assert all(len(line) <= max(1, size[0] - 1) for line in frame)


def test_a_resize_between_draws_is_picked_up_and_control_characters_are_harmless() -> None:
    sizes = iter([(80, 10), (30, 5), (120, 20)])
    out = io.StringIO()
    tui = watch.Tui(out, size=lambda: next(sizes))
    tui.emit(watch.Line("notice", "notice", "evil \x1b[2J text"))
    for _ in range(3):
        tui.draw(["head"])
    assert "evil" in out.getvalue() and "\x1b[2J text" not in out.getvalue()


def test_tui_flag_falls_back_to_lines_when_stdout_is_not_a_terminal(
    use: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    write_events(use, tool("s1", "tst-1", "Bash", "uv run pytest"))
    code_, out, _ = run_cli(capsys, "watch", "--tui", "--no-follow", "--from-start")
    assert code_ == 0 and "\x1b[" not in out and "tests" in out


# ---- the queue view ---------------------------------------------------------------------


def test_the_queue_shows_blockers_running_sessions_and_limits(project: Project) -> None:
    first = project.tracker.create("First", assignee="Ralph", labels=["tier:standard"])
    later = project.tracker.create("Later", assignee="Ralph", blocked_by=[first.id])
    soon = "2099-01-01T10:00:00+0000"
    write_json_atomic(
        project.store.run_path,
        {
            "running": True,
            "sessions": [{"slot": "coder-1", "session": "s1", "bead": first.id, "kind": "code",
                          "label": "cc/m", "title": "First", "started": now_iso()}],
            "limits": {"anthropic": {"until": soon, "message": "full"},
                       "openai": {"until": "2001-01-01T00:00:00+0000"}},
        },
    )  # fmt: skip
    result = queueview.queue_result(project)
    assert result.ok
    assert f"blocked by: {first.id}" in result.message
    assert "Running now:" in result.message and "coder-1" in result.message
    assert "anthropic: until" in result.message and "openai" not in result.message
    assert result.data["blockers"] == {later.id: [first.id]}
    assert set(result.data["limits"]) == {"anthropic"}
    json.dumps(result.to_json())


def test_the_queue_with_nothing_going_on(project: Project) -> None:
    result = queueview.queue_result(project)
    assert "No open beads." in result.message and "forge run is off" in result.message


def test_status_watch_redraws_only_when_the_queue_changes(project: Project) -> None:
    w = watch.Writer()
    stop = threading.Event()
    t = threading.Thread(target=queueview.status_watch, args=(project, 0.01, stop, w))
    t.start()
    for _ in range(100):
        if w.screens:
            break
        threading.Event().wait(0.01)
    threading.Event().wait(0.1)
    assert len(w.screens) == 1
    project.tracker.create("New thing", assignee="Ralph")
    for _ in range(200):
        if len(w.screens) == 2:
            break
        threading.Event().wait(0.01)
    stop.set()
    t.join(2)
    assert (
        len(w.screens) == 2 and "New thing" in w.screens[1] and w.screens[0].startswith("updated ")
    )
    watch.status_watch(project, 0.0, threading.Event(), w, max_draws=1)  # the public name works


def test_forge_queue_prints_and_supports_json(
    use: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    use.tracker.create("Thing", assignee="Ralph")
    code_, out, _ = run_cli(capsys, "queue")
    assert code_ == 0 and "Thing" in out
    code_, out, _ = run_cli(capsys, "queue", "--json")
    assert json.loads(out)["ok"] is True


def test_a_single_log_can_be_read_outside_any_project(tmp_path, monkeypatch, capsys) -> None:
    from pathlib import Path

    from forge import cli

    fixture = Path(__file__).parent / "fixtures" / "claude-ok.jsonl"
    elsewhere = tmp_path / "no-project-here"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert cli.main(["watch", "--summary", str(fixture)]) == 0
    assert '"turns": 4' in capsys.readouterr().out
    assert cli.main(["watch", "--file", str(fixture)]) == 0
    assert cli.main(["watch"]) == 2  # following needs a project


def test_replay_prints_the_newest_finished_log(tmp_path, monkeypatch, capsys) -> None:
    import os
    import shutil
    from pathlib import Path

    from forge import cli

    from conftest import make_repo

    repo = make_repo(tmp_path / "demo")
    logs = repo / ".forge" / "logs"
    logs.mkdir(parents=True)
    fixtures = Path(__file__).parent / "fixtures"
    assert cli.main(["watch", "--replay", "--project", str(repo)]) == 1  # nothing yet
    capsys.readouterr()
    shutil.copy(fixtures / "claude-ok.jsonl", logs / "older.jsonl")
    shutil.copy(fixtures / "codex-ok.jsonl", logs / "newer.jsonl")
    shutil.copy(fixtures / "claude-ok.jsonl", logs / "running.jsonl")
    for n, name in enumerate(("older", "newer", "running")):
        os.utime(logs / f"{name}.jsonl", (1000 + n, 1000 + n))
    (logs / "current-coder-1.jsonl").symlink_to(logs / "running.jsonl")
    state = repo / ".forge" / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "run.json").write_text(
        json.dumps({"running": True, "sessions": [{"log": str(logs / "running.jsonl")}]})
    )
    from forge import config as config_mod
    from forge import watch
    from forge.api import Project

    project = Project.for_config(config_mod.load(repo / "forge.toml"))
    assert watch.newest_finished_log(project) == logs / "newer.jsonl"
    assert cli.main(["watch", "--replay", "--project", str(repo)]) == 0
    assert "codex" in capsys.readouterr().out  # the Codex session, not the running one
