from __future__ import annotations

from pathlib import Path

from forge import config as config_mod
from forge.config import Config, Route
from forge.ratelimit import Limit, Limits
from forge.records import write_json_atomic
from forge.routing import Router, base_route, overrides_path, table_route

MIN = {"project": {"bead_prefix": "tst", "human": "sam"}, "ship": {"mode": "local"}}
NOW = 1_800_000_000.0


def make(tmp_path: Path, extra: dict | None = None) -> Config:
    return config_mod.from_dict({**MIN, **(extra or {})}, tmp_path / "demo")


def router(cfg: Config, *, local: tuple[bool, str] = (True, "ok"), hot=None) -> Router:
    limits = Limits(cfg.state_dir / "limits.json")
    return Router(cfg, limits, health=lambda c: local, hot=hot, clock=lambda: NOW)


def test_the_table_gives_each_role_and_tier_its_route(tmp_path: Path) -> None:
    cfg = make(tmp_path)
    assert table_route(cfg, "coder", "trivial").engine == "claude-local"
    assert table_route(cfg, "coder", "hard").model == "claude-opus-5-5"
    assert table_route(cfg, "reviewer", "hard").engine == "codex"
    assert table_route(cfg, "judge", "trivial") == table_route(cfg, "judge", "hard")
    assert table_route(cfg, "coder", "nonsense") == table_route(cfg, "coder", "standard")
    choice = router(cfg).choose("coder", "standard")
    assert choice.route == cfg.routing.standard.coder and choice.source == "config"
    assert choice.note == "" and choice.provider == "claude"


def test_a_manual_override_replaces_the_table_entry_and_keeps_the_review_mode(
    tmp_path: Path,
) -> None:
    cfg = make(tmp_path)
    write_json_atomic(
        overrides_path(cfg),
        {
            "coder.standard": {"engine": "codex", "model": "", "effort": "high"},
            "reviewer": {"engine": "agy", "model": "gemini-4-neon-high", "effort": "high"},
        },
    )
    route, source = base_route(cfg, "coder", "standard")
    assert (route.engine, route.effort, source) == ("codex", "high", "override")
    assert base_route(cfg, "coder", "hard")[1] == "config"  # only the named tier
    route, source = base_route(cfg, "reviewer", "trivial")
    assert (route.engine, route.mode, source) == ("agy", "quick", "override")


def test_the_local_model_being_down_routes_to_the_cloud_and_says_so(tmp_path: Path) -> None:
    cfg = make(tmp_path)
    up = router(cfg).choose("coder", "trivial")
    assert up.route is not None and up.route.engine == "claude-local" and up.note == ""
    down = router(cfg, local=(False, "http://127.0.0.1:11436 is not reachable")).choose(
        "coder", "trivial"
    )
    assert down.source == "local-down" and down.route == Route(
        engine="claude", model="claude-sonnet-5-5", effort="medium"
    )
    assert (
        "the local model is unavailable" in down.note and "using cc/claude-sonnet-5-5" in down.note
    )
    assert down.wanted is not None and down.wanted.engine == "claude-local"


def test_local_fallback_wait_keeps_the_claude_limit_safe(tmp_path: Path) -> None:
    cfg = make(tmp_path, {"local": {"fallback": "wait"}})
    choice = router(cfg, local=(False, "down")).choose("coder", "trivial")
    assert choice.route is None and choice.source == "wait" and choice.wait_until == NOW + 60


def test_the_local_check_is_cached_and_the_connect_command_runs_once(tmp_path: Path) -> None:
    marker = tmp_path / "connected"
    cfg = make(tmp_path, {"local": {"connect_command": f"echo x >> {marker}"}})
    calls = {"n": 0}

    def health(c: Config) -> tuple[bool, str]:
        calls["n"] += 1
        return False, "down"

    r = Router(cfg, Limits(cfg.state_dir / "limits.json"), health=health, clock=lambda: NOW)
    for _ in range(5):
        r.choose("coder", "trivial")
    assert calls["n"] == 2  # once before and once after the connect command, then cached
    assert marker.read_text().count("x") == 1


def test_a_limited_provider_waits_by_default(tmp_path: Path) -> None:
    cfg = make(tmp_path)
    r = router(cfg)
    r.limits.mark("claude", Limit(NOW + 3600, "five_hour", "limit"), NOW)
    choice = r.choose("coder", "standard")
    assert choice.route is None and choice.wait_until == NOW + 3630
    assert "claude is at its usage limit for 1h 00m" in choice.note
    # another provider is not affected
    assert r.choose("reviewer", "hard").route is not None


def test_a_limited_provider_uses_the_first_usable_fallback(tmp_path: Path) -> None:
    cfg = make(
        tmp_path,
        {
            "rate_limits": {
                "on_limit": "fallback",
                "fallback": {
                    "coder": [
                        {"engine": "claude", "model": "claude-haiku-5-5"},
                        {"engine": "codex"},
                        {"engine": "agy", "model": "gemini-4-neon-medium"},
                    ]
                },
            }
        },
    )
    r = router(cfg)
    r.limits.mark("claude", Limit(NOW + 3600, "", "limit"), NOW)
    choice = r.choose("coder", "standard")
    assert choice.source == "fallback" and choice.route is not None
    assert choice.route.engine == "codex"  # the claude fallback is limited too
    assert "using codex/codex default for the coder" in choice.note
    r.limits.mark("codex", Limit(NOW + 600, "", "limit"), NOW)
    assert r.choose("coder", "standard").route.engine == "agy"  # type: ignore[union-attr]
    r.limits.mark("agy", Limit(NOW + 900, "", "limit"), NOW)
    stuck = r.choose("coder", "standard")
    assert stuck.route is None and stuck.wait_until == NOW + 3630
    assert r.choose("judge", "standard").route is None  # no fallback list for the judge


def test_a_nearly_full_provider_is_avoided_only_when_a_fallback_exists(tmp_path: Path) -> None:
    hot = lambda provider: "5h at 91%" if provider == "claude" else ""  # noqa: E731
    plain = make(tmp_path)
    assert router(plain, hot=hot).choose("coder", "standard").source == "config"
    cfg = make(
        tmp_path,
        {"rate_limits": {"on_limit": "fallback", "fallback": {"coder": [{"engine": "codex"}]}}},
    )
    choice = router(cfg, hot=hot).choose("coder", "standard")
    assert choice.source == "auto-swap" and choice.route.engine == "codex"  # type: ignore[union-attr]
    assert "claude is nearly full (5h at 91%)" in choice.note


def test_routing_around_an_override_is_said_out_loud(tmp_path: Path) -> None:
    cfg = make(
        tmp_path,
        {"rate_limits": {"on_limit": "fallback", "fallback": {"coder": [{"engine": "codex"}]}}},
    )
    write_json_atomic(
        overrides_path(cfg), {"coder": {"engine": "claude", "model": "claude-opus-5-5"}}
    )
    r = router(cfg)
    r.limits.mark("claude", Limit(NOW + 3600, "", "limit"), NOW)
    choice = r.choose("coder", "standard")
    assert choice.route.engine == "codex"  # type: ignore[union-attr]
    assert "this replaces your route override for now" in choice.note
