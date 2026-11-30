"""Engine adapters: command lines, and the three stream formats as common events."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from forge import engines
from forge.config import Config, Route
from forge.engines.base import SessionSpec, extract_json
from forge.events import Totals

FIXTURES = Path(__file__).parent / "fixtures"


def totals_of(engine_name: str, fixture: str) -> Totals:
    engine = engines.get(engine_name)
    totals = Totals()
    for line in (FIXTURES / fixture).read_text().splitlines():
        for event in engine.parse(json.loads(line)):
            totals.add(event)
    return totals


def spec(cfg: Config, worktree: Path, tmp_path: Path, route: Route, **kw) -> SessionSpec:
    return SessionSpec(
        session_id="s-1",
        role=kw.pop("role", "coder"),
        bead="tst-001",
        prompt="DO THE WORK",
        route=route,
        cwd=worktree,
        cfg=cfg,
        work_dir=tmp_path / "work",
        **kw,
    )


# ---- streams ----------------------------------------------------------------


def test_claude_stream_totals() -> None:
    t = totals_of("claude", "claude-ok.jsonl")
    assert t.finished and not t.is_error and t.subtype == "success"
    assert (t.model, t.cwd) == ("claude-sonnet-5-5", "/work/demo-forge/coder-1")
    assert t.turns == 4  # the subagent's message is not a turn
    assert t.tools == 3
    assert t.cost_usd == pytest.approx(0.4321)
    assert t.output_tokens == 4200  # corrected by the result's modelUsage
    assert t.thinking_tokens == 120
    assert t.context_tokens == 12 + 43200 + 900
    assert t.cached_tokens == 43200
    assert t.result_text == "Handed off. The bead is in review."
    assert t.rate is not None and not t.rate.rejected
    assert (t.rate.five_hour, t.rate.seven_day) == (0.42, 0.67)


def test_claude_tool_events_carry_what_was_called() -> None:
    engine = engines.get("claude")
    events = [
        e
        for line in (FIXTURES / "claude-ok.jsonl").read_text().splitlines()
        for e in engine.parse(json.loads(line))
        if e.kind == "tool"
    ]
    assert [(e.tool, e.detail) for e in events] == [
        ("Write", "/work/demo-forge/coder-1/tests/test_hello.py"),
        ("Bash", "uv run pytest -q"),
        ("Bash", "forge handoff --summary 'Adds hello'"),
    ]


def test_claude_rate_limit_reply_from_the_evidence() -> None:
    t = totals_of("claude", "claude-rate-limit.jsonl")
    assert t.finished and t.is_error and t.api_status == 429
    assert t.rate is not None and t.rate.rejected
    assert t.rate.resets_at == 1795839600 and t.rate.window == "five_hour"
    assert t.rate.five_hour == 1 and t.rate.seven_day == 0.67
    assert t.turns == 1 and t.tools == 0 and t.cost_usd == 0
    assert "hit your 5-hour limit" in t.result_text


def test_claude_max_turns_is_an_error_result() -> None:
    t = totals_of("claude", "claude-max-turns.jsonl")
    assert t.is_error and t.subtype == "error_max_turns" and t.turns == 80


def test_codex_stream_totals() -> None:
    t = totals_of("codex", "codex-ok.jsonl")
    assert t.finished and not t.is_error
    assert t.external_id == "01a21f7a-3da4-79b3-a063-a0b57e8dd090"
    assert (t.turns, t.tools) == (1, 2)
    assert (t.output_tokens, t.thinking_tokens) == (6236, 1138)
    assert (t.context_tokens, t.cached_tokens) == (356822, 345996)
    assert t.cost_usd is None
    assert json.loads(t.last_text)["summary"] == "No problems found."


def test_codex_reports_a_failed_command() -> None:
    engine = engines.get("codex")
    failed = [
        e
        for line in (FIXTURES / "codex-ok.jsonl").read_text().splitlines()
        for e in engine.parse(json.loads(line))
        if e.kind == "tool_failed"
    ]
    assert len(failed) == 1 and failed[0].detail.startswith("exit 4")


def test_codex_usage_limit() -> None:
    t = totals_of("codex", "codex-limit.jsonl")
    assert t.finished and t.is_error
    assert t.rate is not None and t.rate.rejected and t.rate.resets_at is not None
    assert "usage limit" in t.errors[0]


def test_agy_stream_totals() -> None:
    t = totals_of("agy", "agy-ok.jsonl")
    assert t.finished and not t.is_error
    assert (t.model, t.cwd) == ("gemini-4-neon-medium", "/work/demo-forge/review")
    assert (t.turns, t.tools) == (2, 3)
    assert (t.output_tokens, t.thinking_tokens) == (841, 376)  # the result's final usage
    assert t.context_tokens == 23000 and t.cached_tokens == 21000
    assert engines.get("agy").structured(t, None) == {"findings": [], "summary": "ok"}  # type: ignore[arg-type]


def test_agy_joins_streamed_text_and_reports_a_failed_command() -> None:
    engine = engines.get("agy")
    events = [
        e
        for line in (FIXTURES / "agy-ok.jsonl").read_text().splitlines()
        for e in engine.parse(json.loads(line))
    ]
    assert [e.detail for e in events if e.kind == "text"] == ["I will read the diff first."]
    assert [e.detail for e in events if e.kind == "tool_failed"] == ["exit 1  uv run pytest -q"]
    assert [e.detail for e in events if e.kind == "tool"][-1] == "/work/demo-forge/review/hello.txt"


def test_agy_quota_error() -> None:
    t = totals_of("agy", "agy-limit.jsonl")
    assert t.is_error and t.rate is not None and t.rate.rejected
    assert t.rate.resets_at is not None


def test_sniff_tells_the_three_formats_apart() -> None:
    assert engines.sniff({"type": "system", "subtype": "init"}) == "claude"
    assert engines.sniff({"type": "turn.started"}) == "codex"
    assert engines.sniff({"event": "init"}) == "agy"
    with pytest.raises(ValueError):
        engines.get("gpt")


def test_extract_json_from_plain_fenced_and_embedded_text() -> None:
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('Here:\n```json\n{"a": 2}\n```\nbye') == {"a": 2}
    assert extract_json('The verdict is {"a": {"b": 3}} as said.') == {"a": {"b": 3}}
    assert extract_json("no json here") is None
    assert extract_json("") is None


# ---- command lines ----------------------------------------------------------------


def test_claude_command_line(cfg: Config, worktree: Path, tmp_path: Path) -> None:
    route = Route(engine="claude", model="claude-sonnet-5-5", effort="medium")
    launch = engines.get("claude").launch(
        spec(cfg, worktree, tmp_path, route, max_turns=80, max_usd=6.0, schema={"type": "object"})
    )
    argv = launch.argv
    assert argv[:5] == ["claude", "-p", "DO THE WORK", "--model", "claude-sonnet-5-5"]
    assert argv[argv.index("--effort") + 1] == "medium"
    assert argv[argv.index("--permission-mode") + 1] == "bypassPermissions"
    i = argv.index("--disallowedTools")
    assert argv[i + 1 : i + 3] == ["ScheduleWakeup", "CronCreate"]
    assert {"RemoteTrigger", "SendMessage", "PushNotification"} <= set(argv[i + 1 : i + 7])
    assert "--strict-mcp-config" in argv  # no connectors unless the project asks
    assert argv[argv.index("--output-format") + 1] == "stream-json" and "--verbose" in argv
    assert argv[argv.index("--max-turns") + 1] == "80"
    assert argv[argv.index("--max-budget-usd") + 1] == "6"
    assert json.loads(argv[argv.index("--json-schema") + 1]) == {"type": "object"}
    assert argv[argv.index("--setting-sources") + 1] == "user"
    assert "--dangerously-skip-permissions" not in argv
    assert launch.env == {}


def test_claude_settings_confine_the_session(cfg: Config, worktree: Path, tmp_path: Path) -> None:
    launch = engines.get("claude").launch(spec(cfg, worktree, tmp_path, Route()))
    settings = json.loads(Path(launch.argv[launch.argv.index("--settings") + 1]).read_text())
    box = settings["sandbox"]
    assert box["enabled"] is True and box["allowUnsandboxedCommands"] is False
    assert box["autoAllowBashIfSandboxed"] is True
    writable = box["filesystem"]["allowWrite"]
    assert str((cfg.primary / ".git").resolve()) in writable  # commits from a worktree
    assert str(cfg.primary / ".beads") in writable  # the bd database
    assert str(cfg.state_dir) in writable  # forge's own state
    assert str(cfg.primary) not in writable  # never the primary checkout itself
    assert "~/.ssh" in box["filesystem"]["denyRead"]
    deny = settings["permissions"]["deny"]
    assert "Edit(~/.ssh/**)" in deny and "Read(~/.ssh/**)" in deny
    assert "Edit(~/.zshrc)" in deny and "Edit(~/.local/bin/**)" in deny
    assert f"Edit(/{cfg.primary / 'forge.toml'})" in deny
    assert settings["disableAllHooks"] is True
    assert "pypi.org" in box["network"]["allowedDomains"]


def test_sandbox_can_be_turned_off_per_engine(repo: Path, worktree: Path, tmp_path: Path) -> None:
    from forge import config as config_mod

    text = (repo / "forge.toml").read_text() + '\n[engines.claude]\nsandbox = "off"\n'
    (repo / "forge.toml").write_text(text)
    cfg = config_mod.load(repo / "forge.toml")
    launch = engines.get("claude").launch(spec(cfg, worktree, tmp_path, Route()))
    settings = json.loads(Path(launch.argv[launch.argv.index("--settings") + 1]).read_text())
    assert "sandbox" not in settings
    assert settings["permissions"]["deny"]  # the deny rules stay


def test_mcp_servers_reach_a_session_only_when_asked(
    repo: Path, worktree: Path, tmp_path: Path
) -> None:
    from forge import config as config_mod

    text = (repo / "forge.toml").read_text()
    assert "[sandbox]\n" in text
    (repo / "forge.toml").write_text(text.replace("[sandbox]\n", "[sandbox]\nmcp = true\n"))
    cfg = config_mod.load(repo / "forge.toml")
    assert cfg.sandbox.mcp is True
    launch = engines.get("claude").launch(spec(cfg, worktree, tmp_path, Route()))
    assert "--strict-mcp-config" not in launch.argv


def test_local_engine_uses_the_ai_study_recipe(cfg: Config, worktree: Path, tmp_path: Path) -> None:
    launch = engines.get("claude-local").launch(
        spec(cfg, worktree, tmp_path, Route(engine="claude-local"), max_turns=40, max_usd=5.0)
    )
    env = launch.env
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:11436"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "ollama" and env["ANTHROPIC_API_KEY"] == ""
    for name in (
        "ANTHROPIC_MODEL",
        "ANTHROPIC_DEFAULT_OPUS_MODEL",
        "ANTHROPIC_DEFAULT_SONNET_MODEL",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL",
        "CLAUDE_CODE_SUBAGENT_MODEL",
    ):
        assert env[name] == "qwen3.8:27b"
    assert env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "65536"
    assert env["CLAUDE_CONFIG_DIR"].endswith("/.claude-local")
    argv = launch.argv
    assert argv[argv.index("--model") + 1] == "qwen3.8:27b"
    assert argv[argv.index("--permission-mode") + 1] == "bypassPermissions"
    assert "--max-budget-usd" not in argv  # a local session costs nothing
    assert "--max-turns" in argv


def test_codex_command_line(cfg: Config, worktree: Path, tmp_path: Path) -> None:
    route = Route(engine="codex", model="gpt-x", effort="high")
    launch = engines.get("codex").launch(
        spec(cfg, worktree, tmp_path, route, schema={"type": "object"})
    )
    argv = launch.argv
    assert argv[:3] == ["codex", "exec", "--json"]
    assert argv[argv.index("-m") + 1] == "gpt-x"
    assert "model_reasoning_effort=high" in argv
    assert argv[argv.index("--sandbox") + 1] == "workspace-write"
    roots = next(a for a in argv if a.startswith("sandbox_workspace_write.writable_roots="))
    assert str(cfg.primary / ".beads") in roots
    assert "--dangerously-bypass-approvals-and-sandbox" not in argv
    assert Path(argv[argv.index("--output-schema") + 1]).read_text() == '{"type": "object"}'
    assert argv[-1] == "DO THE WORK"
    assert launch.output_file == tmp_path / "work" / "last-message.txt"


def test_codex_full_review_uses_the_review_command(
    cfg: Config, worktree: Path, tmp_path: Path
) -> None:
    route = Route(engine="codex", effort="high", mode="full")
    launch = engines.get("codex").launch(
        spec(cfg, worktree, tmp_path, route, role="reviewer", review_base="main")
    )
    assert launch.argv[:5] == ["codex", "exec", "review", "--base", "main"]
    assert "--json" in launch.argv
    # a coder on the same route does not
    launch = engines.get("codex").launch(spec(cfg, worktree, tmp_path, route, review_base="main"))
    assert "review" not in launch.argv[:3]


def test_codex_reads_its_structured_output_from_the_last_message_file(tmp_path: Path) -> None:
    from forge.engines.base import Launch

    out = tmp_path / "last.txt"
    out.write_text('{"findings": []}')
    engine = engines.get("codex")
    assert engine.structured(Totals(), Launch(argv=[], output_file=out)) == {"findings": []}
    totals = Totals(last_text='```json\n{"x": 1}\n```')
    assert engine.structured(totals, Launch(argv=[])) == {"x": 1}


def test_agy_command_line(cfg: Config, worktree: Path, tmp_path: Path) -> None:
    route = Route(engine="agy", model="gemini-4-neon-high", effort="high")
    argv = engines.get("agy").launch(spec(cfg, worktree, tmp_path, route)).argv
    assert argv[:4] == ["agy", "-p", "DO THE WORK", "--dangerously-skip-permissions"]
    assert argv[argv.index("--model") + 1] == "gemini-4-neon-high"
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert "--sandbox" in argv


def test_costs_are_reported_estimated_or_unknown(cfg: Config) -> None:
    claude = engines.get("claude")
    assert claude.cost(Totals(cost_usd=1.5), Route(), cfg) == (1.5, "reported")
    usage = {"claude-sonnet-5-5": {"inputTokens": 1_000_000, "outputTokens": 100_000}}
    assert claude.cost(Totals(model_usage=usage), Route(), cfg) == (pytest.approx(3.0), "estimated")
    assert claude.cost(Totals(model_usage={"mystery": {"outputTokens": 5}}), Route(), cfg) == (
        None,
        "unknown",
    )
    assert engines.get("claude-local").cost(Totals(cost_usd=9.0), Route(), cfg) == (0.0, "local")
    assert engines.get("codex").cost(Totals(output_tokens=5), Route(engine="codex"), cfg) == (
        None,
        "unknown",
    )
