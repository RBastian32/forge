"""The session runner against fake engines: log, totals, watchdog, group kill."""

from __future__ import annotations

import json
import os
import signal
import threading
import time
from pathlib import Path

from forge import engines, sandbox
from forge.config import Config, Route
from forge.engines.base import SessionSpec
from forge.env import secrets_in
from forge.runner import SessionResult, group_alive, replay, run_session


def start(
    cfg: Config, worktree: Path, tmp_path: Path, engine_name: str = "claude", **kw
) -> SessionResult:
    engine = engines.get(engine_name)
    spec = SessionSpec(
        session_id="s-1",
        role="coder",
        bead="tst-001",
        prompt="work",
        cwd=worktree,
        cfg=cfg,
        route=Route(engine=engine_name),  # type: ignore[arg-type]
        work_dir=tmp_path / "work",
        schema=kw.pop("schema", None),
    )
    launch = engine.launch(spec)
    env = sandbox.session_env(
        cfg, role="coder", bead="tst-001", session_id="s-1", worktree=worktree
    )
    return run_session(
        engine,
        launch,
        session_id="s-1",
        cwd=worktree,
        env=env,
        log_path=tmp_path / "logs" / "s-1.jsonl",
        header={"engine": engine_name, "role": "coder", "bead": "tst-001"},
        **kw,
    )


def test_a_session_is_logged_with_a_header_and_folded_into_totals(
    cfg: Config, worktree: Path, tmp_path: Path, engines
) -> None:
    engines.plan({"steps": [{"replay": "claude-ok.jsonl"}]})
    result = start(cfg, worktree, tmp_path)
    assert result.exit_code == 0 and not result.crashed and not result.timed_out
    assert result.totals.turns == 4 and result.totals.cost_usd == 0.4321
    lines = result.log_path.read_text().splitlines()
    header = json.loads(lines[0])
    assert header["type"] == "forge.session" and header["bead"] == "tst-001"
    assert header["engine"] == "claude" and header["session"] == "s-1" and header["started"]
    assert len(lines) == 1 + 11  # the header, then the stream exactly as it arrived
    again_header, again = replay(engines_get("claude"), result.log_path)
    assert again_header == header and again.turns == 4 and again.cost_usd == 0.4321


def engines_get(name: str):
    return engines.get(name)


def test_the_session_environment_has_forge_variables_and_no_secrets(
    cfg: Config, worktree: Path, tmp_path: Path, engines, monkeypatch
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:secret")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.setenv("GH_TOKEN", "ghp_secret")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("VIRTUAL_ENV", "/somewhere/.venv")
    start(cfg, worktree, tmp_path)
    (call,) = engines.calls()
    env = call["env"]
    assert secrets_in(env) == []
    assert "VIRTUAL_ENV" not in env
    assert env["FORGE_ROLE"] == "coder" and env["FORGE_BEAD"] == "tst-001"
    assert env["FORGE_SESSION"] == "s-1" and env["FORGE_PROJECT"] == str(cfg.primary)
    assert env["BEADS_ACTOR"] == "Ralph"
    assert call["cwd"] == str(worktree.resolve())


def test_gh_token_reaches_a_session_only_when_the_project_asks(
    repo: Path, worktree: Path, monkeypatch
) -> None:
    from forge import config as config_mod

    monkeypatch.setenv("GH_TOKEN", "ghp_secret")
    cfg = config_mod.load(repo / "forge.toml")
    env = sandbox.session_env(cfg, role="coder", bead="b", session_id="s", worktree=worktree)
    assert "GH_TOKEN" not in env
    text = (
        (repo / "forge.toml")
        .read_text()
        .replace('mode = "local"', 'mode = "pr"\ngithub_account = "octo"\npass_gh_token = true')
    )
    (repo / "forge.toml").write_text(text)
    cfg = config_mod.load(repo / "forge.toml")
    env = sandbox.session_env(cfg, role="coder", bead="b", session_id="s", worktree=worktree)
    assert env["GH_TOKEN"] == "ghp_secret"


def test_the_watchdog_stops_a_session_by_wall_clock(
    cfg: Config, worktree: Path, tmp_path: Path, engines
) -> None:
    engines.plan({"steps": [{"say": "starting"}, {"sleep": 60}]})
    began = time.time()
    result = start(cfg, worktree, tmp_path, timeout=4, kill_grace=2)
    assert result.timed_out and result.exit_code == 124 and not result.crashed
    assert time.time() - began < 30
    assert result.totals.last_text == "starting"


def test_a_sleeping_mac_still_times_out(
    cfg: Config, worktree: Path, tmp_path: Path, engines
) -> None:
    """The limit is two hours, the process has run for a second, but the wall
    clock says three hours passed (the Mac slept): the session is stopped."""
    engines.plan({"steps": [{"sleep": 60}]})
    real_start = time.time()
    calls = {"n": 0}

    def clock() -> float:
        calls["n"] += 1
        return real_start if calls["n"] == 1 else real_start + 3 * 3600

    result = start(cfg, worktree, tmp_path, timeout=7200, kill_grace=2, clock=clock)
    assert result.timed_out and time.time() - real_start < 15


def test_a_session_that_ignores_int_is_killed_after_the_grace_period(
    cfg: Config, worktree: Path, tmp_path: Path, engines
) -> None:
    engines.plan({"steps": [{"ignore_int": True}, {"say": "stubborn"}, {"sleep": 60}]})
    began = time.time()
    result = start(cfg, worktree, tmp_path, timeout=4, kill_grace=1)
    assert result.timed_out and time.time() - began < 30


def test_only_the_sessions_own_process_group_is_signalled(
    cfg: Config, worktree: Path, tmp_path: Path, engines
) -> None:
    """A child the session left behind dies with it; an unrelated process lives."""
    import subprocess

    bystander = subprocess.Popen(["sleep", "30"], start_new_session=True)
    engines.plan({"steps": [{"spawn": "sleep 300"}, {"say": "left a child behind"}]})
    pgids: list[int] = []
    result = start(cfg, worktree, tmp_path, on_start=pgids.append)
    try:
        assert result.exit_code == 0
        child = int((engines.root / "spawned.pid").read_text())
        deadline = time.time() + 5
        while time.time() < deadline and _alive(child):
            time.sleep(0.1)
        assert not _alive(child), "the session's leftover child is still running"
        assert not group_alive(pgids[0])
        assert bystander.poll() is None, "a process outside the session's group was killed"
    finally:
        bystander.kill()


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_stopping_forge_interrupts_the_session(
    cfg: Config, worktree: Path, tmp_path: Path, engines
) -> None:
    engines.plan({"steps": [{"say": "working"}, {"sleep": 60}]})
    stop = threading.Event()
    threading.Timer(1.0, stop.set).start()
    result = start(cfg, worktree, tmp_path, stop=stop, kill_grace=2)
    assert result.interrupted and result.exit_code == 130 and not result.crashed


def test_a_crash_and_a_missing_binary_are_reported(
    cfg: Config, worktree: Path, tmp_path: Path, engines
) -> None:
    engines.plan({"steps": [{"say": "oops"}, {"exit": 3}]})
    result = start(cfg, worktree, tmp_path)
    assert result.exit_code == 3 and result.crashed and not result.totals.finished
    import dataclasses

    from forge.config import Engines, EngineSettings

    gone = dataclasses.replace(cfg, engines=Engines(codex=EngineSettings(bin="/nonexistent/codex")))
    missing = start(gone, worktree, tmp_path, engine_name="codex")
    assert missing.exit_code == 127 and missing.crashed
    assert "could not start" in missing.totals.errors[0]


def test_events_are_delivered_as_they_arrive(
    cfg: Config, worktree: Path, tmp_path: Path, engines
) -> None:
    engines.plan({"steps": [{"say": "one"}, {"tool": "Bash", "command": "ls"}, {"say": "two"}]})
    seen: list[tuple[str, str]] = []
    start(cfg, worktree, tmp_path, on_event=lambda e: seen.append((e.kind, e.detail)))
    assert ("text", "one") in seen and ("tool", "ls") in seen and ("text", "two") in seen
    assert seen.index(("text", "one")) < seen.index(("tool", "ls")) < seen.index(("text", "two"))


def test_structured_output_on_each_engine(
    cfg: Config, worktree: Path, tmp_path: Path, engines
) -> None:
    engines.plan({"steps": [{"result": {"structured": {"findings": [], "summary": "ok"}}}]})
    for name in ("claude", "codex", "agy"):
        result = start(cfg, worktree, tmp_path, engine_name=name, schema={"type": "object"})
        assert result.structured == {"findings": [], "summary": "ok"}, name
        assert result.totals.finished and not result.crashed, name


def test_garbage_in_the_stream_does_not_stop_the_session(
    cfg: Config, worktree: Path, tmp_path: Path, fake_bin: Path
) -> None:
    from conftest import write_script

    write_script(
        fake_bin / "claude",
        "print('not json at all')\nprint('{broken')\nprint('[1, 2]')\n"
        'print(\'{"type": "result", "is_error": false, "num_turns": 2, "result": "ok"}\')\n',
    )
    result = start(cfg, worktree, tmp_path)
    assert result.totals.finished and result.totals.turns == 2 and not result.crashed
    assert signal.SIGINT  # imported for the group tests above


def test_a_session_that_stops_on_int_does_not_cost_the_whole_grace_period(
    cfg: Config, worktree: Path, tmp_path: Path, engines
) -> None:
    engines.plan({"steps": [{"say": "working"}, {"sleep": 60}]})
    began = time.time()
    result = start(cfg, worktree, tmp_path, timeout=3, kill_grace=40)
    assert result.timed_out
    assert time.time() - began < 20  # not 3 s + 40 s


def test_keep_awake_runs_the_session_under_caffeinate(
    cfg: Config, worktree: Path, tmp_path: Path, engines, fake_bin: Path
) -> None:
    from conftest import write_script

    seen = tmp_path / "caffeinate-args"
    write_script(
        fake_bin / "caffeinate",
        f"import os\nopen({str(seen)!r}, 'w').write(' '.join(sys.argv[1:3]))\n"
        "os.execvp(sys.argv[2], sys.argv[2:])\n",
    )
    engines.plan({"steps": [{"say": "awake"}]})
    result = start(cfg, worktree, tmp_path, keep_awake=True)
    assert result.exit_code == 0 and result.totals.last_text == "awake"
    assert seen.read_text() == "-i claude"  # caffeinate -i <the engine command>
    seen.unlink()
    start(cfg, worktree, tmp_path, keep_awake=False)
    assert not seen.exists()
