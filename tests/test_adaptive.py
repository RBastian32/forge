"""History-based coder routing using offline records and fake engines."""

from dataclasses import replace

import pytest
from test_dispatcher import code, harness_with
from test_routing import make, router

from forge import config, routes
from forge.api import Project
from forge.config import Route
from forge.ratelimit import Limit
from forge.records import Store, write_json_atomic
from forge.routing import overrides_path
from forge.testing import MemoryTracker

HOME = Route("claude", "claude-sonnet-5-5", "medium")
ALT = Route("codex", "gpt-test", "low")
FH = Route("freehand", "gpt-test", "low")


def settings(*candidates, mode="auto", minimum=3):
    return {
        "routing": {"standard": {"coder_candidates": [vars(c) for c in candidates]}},
        "budget": {"coder": {"max_usd": 0}},
        "schedule": {"adaptive": mode, "adaptive_min_tasks": minimum, "balance": False},
    }


def record(store, route, bead, action="pass", seconds=60, cost=1, tier="standard", attempt=1):
    sid = f"{bead}-{attempt}"
    store.session_record(
        dict(
            role="coder",
            tier=tier,
            engine=route.engine,
            model=route.model,
            effort=route.effort,
            session=sid,
            bead=bead,
            wall_seconds=seconds,
            cost_usd=cost,
            outcome="crash" if action == "crash" else "ok",
        )
    )
    if action == "crash":
        return
    if action == "gate":
        store.event("gate", bead=bead, where="handoff", passed=False, session=sid)
        return
    store.event("state_changed", action="handoff", bead=bead, session=sid)
    if action:
        store.event("state_changed", action=action, bead=bead, session="review-" + sid)


def seed(cfg, alt=ALT, *, n=3, seconds=30, cost=1):
    store = Store(cfg.state_dir)
    for i in range(n):
        record(store, HOME, f"h{i}")
        record(store, alt, f"a{i}", seconds=seconds, cost=cost)
    return store


def setup(tmp_path, *alts, **kw):
    cfg = make(tmp_path, settings(*(alts or (ALT,)), **kw))
    r = router(cfg)
    r._installed = lambda name: True
    return r


def test_defaults_and_overrides_keep_existing_routing(tmp_path):
    cfg = make(tmp_path)
    seed(cfg)
    assert router(cfg).choose("coder").route == HOME
    r = setup(tmp_path)
    write_json_atomic(overrides_path(r.cfg), {"coder": {"engine": "claude", "model": "manual"}})
    assert r.choose("coder").source == "override"
    assert r.choose("coder").route.model == "manual"
    assert r.choose("reviewer").source == "config"


def test_observe_previews_then_auto_selects_after_enough_distinct_tasks(tmp_path):
    r = setup(tmp_path, mode="observe")
    store = seed(r.cfg, n=2)
    record(store, HOME, "h2")
    # Unreviewed handoffs and other models, tiers and efforts are not evidence.
    record(store, ALT, "pending", action="")
    record(store, ALT, "easy", tier="trivial")
    record(store, replace(ALT, model="gpt-other"), "other")
    record(store, replace(ALT, effort="high"), "high")
    assert r.choose("coder").route == HOME
    record(store, ALT, "a2", seconds=30)
    choice = r.choose("coder")
    assert choice.route == HOME and choice.source == "config"
    assert choice.advice["recommended"]["engine"] == "codex"
    project = Project.for_config(r.cfg, tracker=MemoryTracker())
    shown = routes.show(project, router=r)
    assert "codex/gpt-test" in shown.message and "observe" in shown.message
    rows = shown.data["routes"]
    assert (
        next(x for x in rows if x["role"] == "coder" and x["tier"] == "standard")["adaptive"]
        == choice.advice
    )
    r.cfg = replace(r.cfg, schedule=replace(r.cfg.schedule, adaptive="auto"))
    choice = r.choose("coder")
    assert (choice.route, choice.source, choice.provider) == (ALT, "adaptive", "codex")
    assert choice.wanted == HOME


@pytest.mark.parametrize(
    "seconds,cost,winner",
    [(60, 0.4, ALT), (30, 2, HOME), (30, None, ALT), (59, 1, HOME), (60, 1, HOME)],
)
def test_time_and_known_cost_must_clear_margin(tmp_path, seconds, cost, winner):
    r = setup(tmp_path)
    seed(r.cfg, seconds=seconds, cost=cost)
    c = r.choose("coder")
    assert c.route == winner
    assert c.advice["cost_used"] == (cost is not None)


@pytest.mark.parametrize("failure", ["return", "gate", "crash"])
def test_speed_cannot_buy_lower_quality_and_retries_count(tmp_path, failure):
    r = setup(tmp_path)
    store = seed(r.cfg, n=2, seconds=5, cost=0.1)
    record(store, HOME, "h2")
    record(store, ALT, "a2", action=failure, seconds=6, cost=0.6)
    record(store, ALT, "a2", attempt=2, seconds=5, cost=0.1)
    c = r.choose("coder")
    assert c.route == HOME
    stats = c.advice["routes"][1]
    assert (stats["tasks"], stats["attempts"], stats["accepted"]) == (3, 4, 3)
    assert stats["seconds_per_accept"] == 7
    assert stats["usd_per_accept"] == pytest.approx(0.3)


def test_small_sample_and_invalid_data_do_not_move_work(tmp_path):
    r = setup(tmp_path)
    store = seed(r.cfg, n=2)
    record(store, HOME, "h2")
    record(store, ALT, "bad", seconds=float("nan"))
    assert r.choose("coder").route == HOME
    assert r.choose("coder").advice["routes"][1]["tasks"] == 2


def test_limit_availability_cross_check_and_caps_win(tmp_path):
    r = setup(tmp_path)
    seed(r.cfg)
    assert r.choose("coder", avoid="codex").route == HOME
    r._installed = lambda name: False
    assert r.choose("coder").route == HOME
    r._installed = lambda name: True
    r._hot = lambda p: "near quota" if p == "codex" else ""
    assert r.choose("coder").route == HOME
    r._hot = None
    r.limits.mark("codex", Limit(None, "", "limit"), now=r._clock())
    assert r.choose("coder").route == HOME
    r.limits.clear("codex")
    assert r.choose("coder").route == ALT
    r.cfg = replace(r.cfg, budget=config.Budgets())
    assert r.choose("coder").route == HOME


def test_freehand_needs_preflight_and_shares_codex_limits(tmp_path, monkeypatch):
    from forge.engines.freehand import FreeHandEngine

    r = setup(tmp_path, FH)
    seed(r.cfg, FH)
    monkeypatch.setattr(FreeHandEngine, "preflight", lambda *_: "unavailable")
    assert r.choose("coder").route == HOME
    monkeypatch.setattr(FreeHandEngine, "preflight", lambda *_: "")
    assert r.choose("coder").route == FH
    r.limits.mark("codex", Limit(None, "", "limit"), now=r._clock())
    assert r.choose("coder").route == HOME


def test_candidates_need_explicit_models_and_valid_settings(tmp_path):
    with pytest.raises(config.ConfigError, match="model"):
        make(tmp_path, settings(Route("codex")))
    with pytest.raises(config.ConfigError, match="adaptive_min_tasks"):
        make(tmp_path, settings(ALT, minimum=0))
    with pytest.raises(config.ConfigError, match="duplicate"):
        make(tmp_path, settings(ALT, ALT))


def test_dispatcher_records_selection_and_runs_existing_gate(repo, engines):
    h = harness_with(
        repo,
        engines,
        """
[routing.standard]
coder_candidates=[{engine="codex",model="gpt-test",effort="low"}]
[budget.coder]
max_usd=0
""",
        replace=("[schedule]", "[schedule]\nadaptive='auto'\nadaptive_min_tasks=3"),
    )
    seed(h.project.cfg)
    b = h.bead()
    engines.plan({"match": {"role": "coder"}, "steps": code()})
    h.run(max_sessions=1)
    row = h.sessions()[-1]
    assert row["route_source"] == "adaptive" and row["engine"] == "codex"
    assert row["adaptive"]["routes"][1]["accepted"] == 3
    assert h.show(b.id).loop == "review"


def test_fireworks_cannot_enforce_a_session_cap(tmp_path):
    fw = Route("fw", "test-model", "medium")
    r = setup(tmp_path, fw)
    seed(r.cfg, fw)
    r.cfg = replace(r.cfg, budget=config.Budgets())
    c = r.consider(r.standard("coder"), "standard", preflight=lambda _: "")
    assert c.route == HOME
    assert "dollar limit" in c.advice["routes"][1]["reason"]


def test_session_ending_without_progress_is_a_failed_attempt(repo, engines):
    h = harness_with(repo, engines, "")
    h.bead()
    engines.plan({"match": {"role": "coder"}, "steps": [{"say": "I looked around."}]})
    h.run(max_sessions=1)
    from forge.adaptive import samples

    sample = samples(h.project.store, "standard", [HOME])[HOME]
    assert (sample.tasks, sample.attempts, sample.accepted) == (1, 1, 0)


def test_gate_repaired_in_same_session_waits_for_review(tmp_path):
    r = setup(tmp_path)
    store = seed(r.cfg)
    record(store, ALT, "fixed", action="gate")
    store.event("state_changed", action="handoff", bead="fixed", session="fixed-1")
    assert r.choose("coder").advice["routes"][1]["attempts"] == 3
    store.event("state_changed", action="pass", bead="fixed", session="review")
    assert r.choose("coder").advice["routes"][1]["accepted"] == 4


def test_unknown_tier_still_uses_standard(tmp_path):
    assert router(make(tmp_path)).choose("coder", "unknown").route == HOME


def test_preview_respects_test_author(repo, engines):
    h = harness_with(
        repo,
        engines,
        """
[routing]
ladder=""
[routing.standard]
coder_candidates=[{engine="codex",model="gpt-test",effort="low"}]
[budget.coder]
max_usd=0
""",
        replace=("cross_check = false", "cross_check = true\nadaptive='auto'"),
    )
    seed(h.project.cfg, n=5)
    b = h.bead()
    h.project.store.set_bead_state(b.id, tests_by="codex")
    assert h.dispatcher().preview()[0]["label"] == HOME.label()


def test_adaptive_respects_ladder_promotion_and_preview_is_read_only(repo, engines):
    cheap = routes.parse_spec("haiku", "coder")
    h = harness_with(
        repo,
        engines,
        f"""
[routing]
ladder="haiku"
[routing.standard]
coder_candidates=[{{engine="claude",model="{cheap.model}",effort="{cheap.effort}"}}]
""",
        replace=("[schedule]", "[schedule]\nadaptive='auto'"),
    )
    seed(h.project.cfg, cheap, n=5)
    b = h.bead()
    h.project.store.set_bead_state(b.id, tests_by="codex")
    preview = h.dispatcher().preview()[0]
    assert not h.project.store.bead_state(b.id).get("rung")
    h.project.store.set_bead_state(b.id, rung="up")
    engines.plan({"match": {"role": "coder"}, "steps": code()})
    h.run(max_sessions=1)
    assert h.sessions()[-1]["model"] == HOME.model
    assert preview["source"] == "ladder"


def test_unknown_third_price_does_not_hide_known_cost_increase(tmp_path, monkeypatch):
    from forge.engines.freehand import FreeHandEngine

    monkeypatch.setattr(FreeHandEngine, "preflight", lambda *_: "")
    r = setup(tmp_path, ALT, FH)
    store = seed(r.cfg, cost=20)
    for i in range(3):
        record(store, FH, f"fh{i}", seconds=61, cost=None)
    c = r.choose("coder")
    assert c.route == HOME
    assert c.advice["routes"][1]["cost_used"]
    assert not c.advice["routes"][2]["cost_used"]


def test_known_zero_dollars_cannot_be_treated_as_an_unknown_price(tmp_path):
    r = setup(tmp_path)
    store = Store(r.cfg.state_dir)
    for i in range(3):
        record(store, HOME, f"h{i}", cost=0)
        record(store, ALT, f"a{i}", seconds=3, cost=20)
    assert r.choose("coder").route == HOME


def test_quality_improvement_beats_speed_and_history_ages_out(tmp_path):
    r = setup(tmp_path)
    store = Store(r.cfg.state_dir)
    for i in range(3):
        record(store, HOME, f"h{i}", action="return", seconds=10)
        record(store, ALT, f"a{i}", seconds=100)
    assert r.choose("coder").route == ALT
    for i in range(30):
        record(store, HOME, f"new{i}", seconds=10)
    c = r.choose("coder")
    assert c.route == HOME
    assert c.advice["routes"][0]["attempts"] == 30


def test_provider_allowance_sandbox_and_headroom(tmp_path):
    from forge.spend import Ledger

    alt = routes.parse_spec("haiku", "coder")
    r = setup(tmp_path, alt)
    seed(r.cfg, alt)
    ledger = tmp_path / "ledger"
    r.cfg = replace(r.cfg, spend=replace(r.cfg.spend, ledger=str(ledger), claude_day_usd=5))
    original = r.cfg
    r.cfg = replace(
        original,
        engines=replace(original.engines, claude=replace(original.engines.claude, sandbox="off")),
    )
    assert r.choose("coder").advice["routes"][1]["reason"] == "sandbox disabled"
    r.cfg = original
    r._headroom = lambda _: 0.1
    assert r.choose("coder").route == HOME
    r._headroom = None
    assert r.choose("coder").route == alt
    Ledger(ledger).append(project="other", bead="x", provider="claude", cost_usd=5, ts=r._clock())
    assert r.choose("coder").advice["routes"][1]["reason"] == "daily budget reached"


def test_real_handoff_and_reviewer_events_feed_history(repo, engines):
    from test_dispatcher import review_with

    from forge.adaptive import samples

    h = harness_with(repo, engines, "")
    h.bead()
    engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run(max_sessions=2)
    sample = samples(h.project.store, "standard", [HOME])[HOME]
    assert (sample.tasks, sample.attempts, sample.accepted) == (1, 1, 1)


def test_preview_distinguishes_same_model_with_different_effort(tmp_path):
    from forge.adaptive import explain

    alt = replace(HOME, effort="low")
    r = setup(tmp_path, alt, mode="observe")
    seed(r.cfg, alt)
    assert alt.label() + " @low" in explain(r.choose("coder").advice).splitlines()[0]


def test_confirmed_blockers_at_round_limit_count_as_failed_work(repo, engines):
    from test_dispatcher import finding, review_plan, review_with, rule

    from forge.adaptive import samples

    h = harness_with(repo, engines, "", replace=("[review]\n", "[review]\nmax_rounds = 1\n"))
    b = h.bead()
    review_plan(
        h,
        {"match": {"role": "reviewer"}, "steps": review_with(finding())},
        {"match": {"role": "judge"}, "steps": rule(("r1-1", "blocks"))},
    )
    h.run()
    assert h.show(b.id).loop == "parked"
    record(h.project.store, HOME, "missing-review", action="")
    h.project.store.event(
        "state_changed",
        action="park",
        source="judge",
        bead="missing-review",
        reason="Review not run",
    )
    sample = samples(h.project.store, "standard", [HOME])[HOME]
    assert (sample.tasks, sample.attempts, sample.accepted) == (1, 1, 0)
