from __future__ import annotations

from pathlib import Path

from forge import config as config_mod
from forge.config import Config, Route
from forge.ratelimit import Limit, Limits
from forge.records import write_json_atomic
from forge.routing import Router, base_route, overrides_path, table_route

MIN = {"project": {"bead_prefix": "tst", "human": "sam"}, "ship": {"mode": "local"}}
NOW = 1_800_000_000.0


# These tests are about the routing table and its detours: balancing is off.
FIXED = {"schedule": {"balance": False, "cross_check": False}}


def make(tmp_path: Path, extra: dict | None = None) -> Config:
    return config_mod.from_dict({**FIXED, **MIN, **(extra or {})}, tmp_path / "demo")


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


# ---- balancing the providers --------------------------------------------------------


def balancing(
    tmp_path: Path, room: dict[str, float], *, hot: set[str] = frozenset(), **plan
) -> Router:
    """A router with balancing on, where every provider's CLI is installed."""
    cfg = config_mod.from_dict({**MIN, "schedule": {"balance": True, **plan}}, tmp_path / "demo")
    limits = Limits(cfg.state_dir / "limits.json")
    r = Router(
        cfg,
        limits,
        health=lambda c: (True, "ok"),
        hot=lambda p: "weekly window at 96%" if p in hot else "",
        headroom=lambda p: room.get(p),
        clock=lambda: NOW,
    )
    r._installed = lambda provider: True  # type: ignore[method-assign]
    return r


def test_a_job_goes_to_the_provider_with_the_most_room(tmp_path: Path) -> None:
    r = balancing(tmp_path, {"claude": 0.4, "codex": 1.6, "agy": 0.9})
    choice = r.choose("coder", "standard")
    assert choice.source == "balance" and choice.route is not None
    assert (choice.route.engine, choice.route.effort) == ("codex", "medium")  # same effort
    assert choice.wanted is not None and choice.wanted.engine == "claude"
    assert "codex has the most room left" in choice.note
    # the hard tier asks for a strong model at high effort wherever it runs
    hard = balancing(tmp_path, {"claude": 2.0, "codex": 0.3}).choose("reviewer", "hard")
    assert hard.route is not None and hard.route.model == "claude-sonnet-5-5"
    assert hard.route.effort == "high" and hard.route.mode == "full"
    coder = balancing(tmp_path, {"claude": 0.2, "codex": 0.3, "agy": 3.0}).choose("coder", "hard")
    assert coder.route is not None and (coder.route.engine, coder.route.effort) == ("agy", "high")


def test_a_small_difference_does_not_move_a_job(tmp_path: Path) -> None:
    r = balancing(tmp_path, {"claude": 1.0, "codex": 1.2, "agy": 1.1})
    assert r.choose("coder", "standard").source == "config"  # within the 25% margin
    assert balancing(tmp_path, {}).choose("coder", "standard").source == "config"  # nothing known


def test_a_nearly_full_or_limited_provider_is_left_out(tmp_path: Path) -> None:
    r = balancing(tmp_path, {"claude": 0.1, "codex": 3.0, "agy": 1.0}, hot={"codex"})
    choice = r.choose("coder", "standard")
    assert choice.route is not None and choice.route.engine == "agy"
    # the table's own provider is at its limit: the work moves instead of waiting
    r = balancing(tmp_path, {"codex": 1.0})
    r.limits.mark("claude", Limit(NOW + 3600, "five_hour", "limit"), NOW)
    moved = r.choose("coder", "standard")
    assert moved.source == "balance" and moved.route is not None and moved.route.engine != "claude"


def test_the_check_stays_off_the_provider_that_wrote_the_code(tmp_path: Path) -> None:
    room = {"claude": 3.0, "codex": 0.5, "agy": 0.4}
    r = balancing(tmp_path, room)
    # Claude has by far the most room, but Claude wrote the code
    review = r.choose("reviewer", "standard", avoid="claude")
    assert review.route is not None and review.route.engine == "codex"
    assert "claude wrote the code" in review.note
    assert r.choose("judge", "standard", avoid="claude").route.engine == "codex"  # type: ignore[union-attr]
    # the coder of a bead whose tests Claude wrote stays off Claude in the same way
    coder = r.choose("coder", "standard", avoid="claude")
    assert coder.route is not None and coder.route.engine == "codex"
    assert "claude wrote the tests" in coder.note
    assert r.choose("coder", "standard").source == "config"  # nothing to stay off
    # with no other provider usable the check still runs
    alone = balancing(tmp_path, room, hot={"codex", "agy"})
    assert alone.choose("reviewer", "standard", avoid="claude").route.engine == "claude"  # type: ignore[union-attr]
    # the rule alone, with balancing off
    only_rule = balancing(tmp_path, room, balance=False)
    assert only_rule.choose("coder", "standard").source == "config"
    assert only_rule.choose("reviewer", "standard", avoid="claude").route.engine == "codex"  # type: ignore[union-attr]
    off = balancing(tmp_path, room, balance=False, cross_check=False)
    assert off.choose("reviewer", "standard", avoid="claude").source == "config"


def test_a_provider_short_on_room_is_not_used_just_to_be_a_different_one(tmp_path: Path) -> None:
    # measured on the first real run: Claude 0.97, Codex 0.27, Gemini 0.28
    r = balancing(tmp_path, {"claude": 0.97, "codex": 0.27, "agy": 0.28})
    stays = r.choose("reviewer", "standard", avoid="claude")
    assert stays.route is not None and stays.route.engine == "claude"
    # one of them has room again: the check moves there
    r = balancing(tmp_path, {"claude": 0.97, "codex": 0.27, "agy": 0.6})
    assert r.choose("reviewer", "standard", avoid="claude").route.engine == "agy"  # type: ignore[union-attr]
    # the floor is a setting
    room = {"claude": 0.97, "codex": 0.27, "agy": 0.05}
    eager = balancing(tmp_path, room, cross_min_room=0.1)
    assert eager.choose("reviewer", "standard", avoid="claude").route.engine == "codex"  # type: ignore[union-attr]


def test_the_local_model_the_planner_and_a_manual_route_are_never_moved(tmp_path: Path) -> None:
    r = balancing(tmp_path, {"claude": 0.1, "codex": 3.0})
    assert r.choose("coder", "trivial").route.engine == "claude-local"  # type: ignore[union-attr]
    assert r.choose("planner").route.engine == "claude"  # type: ignore[union-attr]
    assert r.choose("classifier").route.engine == "claude"  # type: ignore[union-attr]
    (r.cfg.state_dir).mkdir(parents=True, exist_ok=True)
    (r.cfg.state_dir / "routes.json").write_text(
        '{"coder": {"engine": "claude", "model": "claude-sonnet-5-5", "effort": "medium"}}'
    )
    assert r.choose("coder", "standard").source == "override"


def test_headroom_is_room_left_for_the_time_left() -> None:
    from forge.usage import FIVE_HOURS, WEEK, Quota

    now = 1_000_000.0
    fresh = Quota("x", five_hour=10, five_hour_resets_at=now + FIVE_HOURS * 0.9)
    assert fresh.headroom(now) == 1.0  # 90% left with 90% of the window to go
    # the weekly window is the tight one: 16% left with half the week to go
    tight = Quota(
        "x", five_hour=10, five_hour_resets_at=now + FIVE_HOURS * 0.9,
        weekly=84, weekly_resets_at=now + WEEK * 0.5,
    )  # fmt: skip
    assert round(tight.headroom(now) or 0, 2) == 0.32
    # 40% left and the window resets in minutes: use it or lose it (capped)
    assert Quota("x", five_hour=60, five_hour_resets_at=now + 600).headroom(now) == 4.0
    assert Quota("x").headroom(now) is None
    assert Quota("x", five_hour=50, five_hour_resets_at=now - 1).headroom(now) is None  # over
