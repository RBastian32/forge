"""`forge route`: specs, overrides, presets, and the precedence with automatic swaps."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from forge import config as config_mod
from forge import routes
from forge.api import Project
from forge.config import Route
from forge.ratelimit import Limit, Limits
from forge.routes import RouteError, parse_spec, parse_target
from forge.routing import Router, load_overrides
from forge.testing import MemoryTracker

MIN = {"project": {"bead_prefix": "tst", "human": "sam"}, "ship": {"mode": "local"}}
FALLBACK = {"rate_limits": {"on_limit": "fallback", "fallback": {"coder": [{"engine": "codex"}]}}}
NOW = 1_800_000_000.0


# These tests are about the routing table and its detours: balancing is off.
FIXED = {"schedule": {"balance": False, "cross_check": False}}


def make(tmp_path: Path, extra: dict | None = None) -> Project:
    cfg = config_mod.from_dict({**FIXED, **MIN, **(extra or {})}, tmp_path / "demo")
    return Project.for_config(cfg, tracker=MemoryTracker())


def router(project: Project, hot=None) -> Router:
    cfg = project.cfg
    return Router(
        cfg,
        Limits(cfg.state_dir / "limits.json"),
        health=lambda c: (True, "ok"),
        hot=hot,
        clock=lambda: NOW,
    )


def test_shortcuts_follow_swap_py() -> None:
    assert parse_spec("opus", "coder") == Route("claude", "claude-opus-5-5", "high")
    assert parse_spec("opus", "reviewer") == Route("claude", "claude-opus-5-5", "medium")
    assert parse_spec("sonnet-low", "coder") == Route("claude", "claude-sonnet-5-5", "low")
    assert parse_spec("codex-med", "reviewer") == Route("codex", "", "medium")
    assert (
        parse_spec("gemini", "reviewer")
        == parse_spec("agy", "reviewer")
        == Route("agy", "", "medium")
    )
    assert parse_spec("agy-high", "reviewer").effort == "high"
    assert parse_spec("local", "coder") == Route("claude-local", "", "")
    assert parse_spec("fable", "planner") == Route("claude", "claude-fable-5-2", "high")


def test_full_specs() -> None:
    assert parse_spec("agy:gemini-4-neon-medium@high", "reviewer") == Route(
        "agy", "gemini-4-neon-medium", "high"
    )
    assert parse_spec("claude:claude-haiku-5-5", "coder") == Route(
        "claude", "claude-haiku-5-5", "high"
    )
    assert (
        parse_spec("fw:deepseek-flash-latest[1m]@low", "coder").model == "deepseek-flash-latest[1m]"
    )
    assert parse_spec("codex:@", "coder").effort == ""
    for bad, message in (
        ("gpt", "unknown model spec"),
        ("openai:gpt-9", "unknown engine"),
        ("fw:", "fw engine needs a model"),
        ("codex:x@extreme", "unknown effort"),
        ("turbo-high", "unknown model spec"),
    ):
        with pytest.raises(RouteError, match=message):
            parse_spec(bad, "coder")


def test_targets() -> None:
    assert parse_target("coder") == ("coder", "")
    assert parse_target("reviewer.hard") == ("reviewer", "hard")
    assert parse_target("judge") == ("judge", "")
    for bad in ("human", "coder.epic", "judge.hard"):
        with pytest.raises(RouteError):
            parse_target(bad)


def test_set_shows_and_clear(tmp_path: Path) -> None:
    project = make(tmp_path)
    done = routes.set_route(project, "coder.standard", "codex")
    assert done.ok and "from the next job" in done.message
    assert load_overrides(project.cfg) == {"coder.standard": Route("codex", "", "high")}
    shown = routes.show(project, router=router(project))
    row = next(r for r in shown.data["routes"] if (r["role"], r["tier"]) == ("coder", "standard"))
    assert row["route"]["label"] == "codex/codex default" and row["source"] == "override"
    assert row["configured"]["label"] == "cc/claude-sonnet-5-5"
    assert "coder.standard     codex/codex default @high" in shown.message
    assert "manual override" in shown.message and "forge.toml" in shown.message
    other = next(r for r in shown.data["routes"] if (r["role"], r["tier"]) == ("coder", "hard"))
    assert other["source"] == "config"
    # a role-wide override replaces the per-tier one
    routes.set_route(project, "coder", "opus")
    assert list(load_overrides(project.cfg)) == ["coder"]
    cleared = routes.clear(project, "coder")
    assert cleared.data["cleared"] == ["coder"] and load_overrides(project.cfg) == {}
    assert "no override to clear" in routes.clear(project).message
    assert not routes.set_route(project, "coder", "nonsense").ok
    assert not routes.set_route(project, "nobody", "opus").ok
    assert project.store.wake_token() > 0  # a running dispatcher notices at once


def test_the_menu_has_swap_pys_seven_pairings(tmp_path: Path) -> None:
    project = make(tmp_path)
    listed = routes.menu(project)
    assert len(listed.data["presets"]) == 7 and "1) codex (high) + agy (med)" in listed.message
    applied = routes.apply_menu(project, 6)
    assert applied.ok
    assert load_overrides(project.cfg) == {
        "coder": Route("claude", "claude-opus-5-5", "high"),
        "reviewer": Route("agy", "", "high"),
    }
    assert not routes.apply_menu(project, 8).ok
    r = router(project)
    assert r.choose("coder", "trivial").route.model == "claude-opus-5-5"  # type: ignore[union-attr]
    assert r.choose("reviewer", "hard").route.engine == "agy"  # type: ignore[union-attr]
    assert r.choose("reviewer", "trivial").route.mode == "quick"  # type: ignore[union-attr]


def test_a_manual_override_is_not_swapped_away_for_being_nearly_full(tmp_path: Path) -> None:
    project = make(tmp_path, FALLBACK)
    hot = lambda provider: "5-hour window at 91%" if provider == "claude" else ""  # noqa: E731
    assert router(project, hot).choose("coder", "standard").source == "auto-swap"
    routes.set_route(project, "coder", "sonnet")
    choice = router(project, hot).choose("coder", "standard")
    assert choice.source == "override" and choice.route.engine == "claude"  # type: ignore[union-attr]


def test_a_hard_limit_routes_around_an_override_and_says_so(tmp_path: Path) -> None:
    project = make(tmp_path, FALLBACK)
    routes.set_route(project, "coder", "opus")
    r = router(project)
    r.limits.mark("claude", Limit(NOW + 3600, "five_hour", "limit"), NOW)
    choice = r.choose("coder", "standard")
    assert choice.source == "fallback" and choice.route.engine == "codex"  # type: ignore[union-attr]
    assert "this replaces your route override for now" in choice.note
    shown = routes.show(project, router=r)
    assert "[your override is set aside for now]" in shown.message
    assert "automatic: provider at its limit" in shown.message


def test_without_a_fallback_a_limited_override_waits(tmp_path: Path) -> None:
    project = make(tmp_path)
    routes.set_route(project, "coder", "opus")
    r = router(project)
    r.limits.mark("claude", Limit(NOW + 600, "", "limit"), NOW)
    assert r.choose("coder", "standard").route is None
    row = routes.show(project, router=r).data["routes"][2]
    assert (row["role"], row["tier"], row["route"], row["source"]) == (
        "coder",
        "standard",
        None,
        "wait",
    )


def test_usage_and_limits_are_shown(tmp_path: Path, monkeypatch) -> None:
    project = make(tmp_path)
    home = tmp_path / "home"
    (home / ".cache" / "herdr-usage").mkdir(parents=True)
    (home / ".cache" / "herdr-usage" / "claude.json").write_text(
        json.dumps({"rate_limits": {"five_hour": {"used_percentage": 88}}})
    )
    monkeypatch.setenv("HOME", str(home))
    shown = routes.show(project, router=router(project))
    assert "claude   5-hour 88%  <- 5-hour window at 88%" in shown.message


def test_the_command_line(tmp_path: Path, repo: Path, fake_bd: Path) -> None:
    from forge import cli

    assert cli.main(["route", "set", "reviewer.hard", "sonnet-high", "--project", str(repo)]) == 0
    assert cli.main(["route", "--project", str(repo), "--json"]) == 0
    assert cli.main(["route", "menu", "3", "--project", str(repo)]) == 0
    assert cli.main(["route", "clear", "--project", str(repo)]) == 0
    assert cli.main(["route", "set", "coder", "--project", str(repo)]) == 2
    assert cli.main(["route", "menu", "x", "--project", str(repo)]) == 2


def test_a_dry_run_of_set_and_menu_changes_nothing(tmp_path: Path) -> None:
    project = make(tmp_path)
    before = routes.show(project).data
    one = routes.set_route(project, "reviewer", "codex-high", dry_run=True)
    assert one.ok and "Would set reviewer: codex" in one.message and one.data["dry_run"] is True
    preset = routes.apply_menu(project, 3, dry_run=True)
    assert preset.ok and preset.message.count("Would set") == 2
    assert routes.load_overrides(project.cfg) == {}
    assert routes.show(project).data == before


def test_each_role_is_set_on_its_own(tmp_path: Path) -> None:
    """swap.py's `set --coder X` and `set --reviewer Y`."""
    project = make(tmp_path)
    assert routes.set_route(project, "coder", "codex").ok
    assert sorted(routes.load_overrides(project.cfg)) == ["coder"]
    assert routes.set_route(project, "reviewer", "sonnet-high").ok
    got = routes.load_overrides(project.cfg)
    assert got["coder"].engine == "codex" and got["reviewer"].effort == "high"
