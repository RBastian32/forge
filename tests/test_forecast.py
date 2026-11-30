"""The cost forecast: assumptions without history, means with it, and sane ranges."""

from __future__ import annotations

from typing import Any

import pytest

from forge.api import Project
from forge.config import ROLES, TIERS
from forge.forecast import (
    DEFAULT_ROUNDS,
    DEFAULTS,
    averages,
    forecast,
    forecast_bead,
    rounds_per_bead,
)

KINDS = ("classify", "code", "review", "judge", "plan", "merge")


def sess(
    tier: str, role: str, cost: Any, outcome: str = "ok", turns: int = 10, wall: float = 60
) -> dict:
    return {
        "tier": tier, "role": role, "cost_usd": cost, "outcome": outcome,
        "turns": turns, "wall_seconds": wall,
    }  # fmt: skip


def test_the_defaults_cover_every_tier_and_role() -> None:
    assert {(t, r) for t in TIERS for r in ROLES} == set(DEFAULTS)
    assert DEFAULTS[("hard", "coder")][0] > DEFAULTS[("standard", "coder")][0]


def test_without_history_every_pair_is_an_assumption() -> None:
    table = averages([])
    assert all(row["assumed"] == 1.0 and row["n"] == 0 for row in table.values())
    assert table[("standard", "coder")]["cost_usd"] == DEFAULTS[("standard", "coder")][0]


def test_averages_are_means_over_good_sessions_with_a_known_cost() -> None:
    rows = [
        sess("standard", "coder", 1.0, turns=10, wall=100),
        sess("standard", "coder", 3.0, turns=30, wall=300),
        sess("standard", "coder", 2.0, turns=20, wall=200),
        sess("standard", "coder", 99.0, outcome="crash"),
        sess("standard", "coder", None),
    ]
    row = averages(rows)[("standard", "coder")]
    assert row == {"cost_usd": 2.0, "turns": 20.0, "wall_seconds": 200.0, "n": 3.0, "assumed": 0.0}


def test_a_pair_with_too_few_samples_falls_back_to_the_defaults() -> None:
    table = averages([sess("hard", "judge", 9.0), sess("hard", "judge", 9.0)])
    row = table[("hard", "judge")]
    assert row["assumed"] == 1.0 and row["cost_usd"] == DEFAULTS[("hard", "judge")][0]
    assert row["n"] == 2
    table = averages([sess("hard", "judge", 9.0), sess("hard", "judge", 9.0)], min_samples=2)
    assert table[("hard", "judge")]["cost_usd"] == 9.0


def test_rounds_default_without_history() -> None:
    assert rounds_per_bead([]) == DEFAULT_ROUNDS
    assert (
        rounds_per_bead([{"type": "state_changed", "bead": "a", "action": "handoff", "round": 1}])
        == DEFAULT_ROUNDS
    )


def test_rounds_are_the_mean_over_beads_that_passed() -> None:
    def sc(bead: str, action: str, rnd: int) -> dict:
        return {"type": "state_changed", "bead": bead, "action": action, "round": rnd}

    events = [
        sc("a", "handoff", 1), sc("a", "pass", 1),
        sc("b", "handoff", 1), sc("b", "return", 1), sc("b", "handoff", 2), sc("b", "handoff", 3),
        sc("b", "pass", 3),
        sc("c", "handoff", 1), sc("c", "return", 1),  # never passed: not counted
        {"type": "notice", "bead": "a"},
    ]  # fmt: skip
    assert rounds_per_bead(events) == 2.0


@pytest.mark.parametrize("tier", TIERS)
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("rounds", [1.0, 1.3, 2.5, 4.0])
def test_low_is_at_most_expected_is_at_most_high(tier: str, kind: str, rounds: float) -> None:
    f = forecast_bead(tier, kind, averages([]), rounds)
    assert 0 <= f["low"] <= f["expected"] <= f["high"]


def test_merge_costs_nothing_and_a_full_bead_costs_more_than_a_part() -> None:
    table = averages([])
    assert forecast_bead("standard", "merge", table, 1.3) == {"low": 0, "expected": 0, "high": 0}
    full = forecast_bead("standard", "code", table, 1.3)["expected"]
    assert full > forecast_bead("standard", "review", table, 1.3)["expected"]
    assert forecast_bead("standard", "classify", table, 1.3)["expected"] > full


def test_more_rounds_cost_more() -> None:
    table = averages([])
    one = forecast_bead("standard", "code", table, 1.0)["expected"]
    three = forecast_bead("standard", "code", table, 3.0)["expected"]
    assert three > one


def test_the_forecast_uses_history_when_there_is_some() -> None:
    cheap = averages([sess("standard", "coder", 0.01)] * 3)
    assumed = averages([])
    assert (
        forecast_bead("standard", "code", cheap, 1.3)["expected"]
        < forecast_bead("standard", "code", assumed, 1.3)["expected"]
    )


def job(bead: str, kind: str = "code", tier: str = "standard", wait: str | None = None) -> dict:
    return {
        "bead": bead, "title": f"Title {bead}", "kind": kind, "role": "coder", "tier": tier,
        "label": "cc/claude-sonnet-5-5", "slot": 1, "wait": wait,
    }  # fmt: skip


def test_the_forecast_without_history_says_its_figures_are_assumptions(project: Project) -> None:
    result = forecast(project, [job("tst-1"), job("tst-2", "review")])
    assert result.ok
    assert result.data["assumed_jobs"] == 2
    assert "2 of 2 job(s) use assumed costs" in result.message
    assert "est." in result.message and "Total:" in result.message
    total = result.data["total"]
    assert total["low"] <= total["expected"] <= total["high"]
    assert total["expected"] == pytest.approx(sum(j["expected"] for j in result.data["jobs"]))


def test_the_forecast_reads_the_project_history(project: Project) -> None:
    for _ in range(3):
        for role in ("coder", "reviewer"):
            project.store.session_record(sess("standard", role, 0.5))
    for action, rnd in (("handoff", 2), ("pass", 2)):
        project.store.event("state_changed", bead="old", action=action, round=rnd)
    result = forecast(project, [job("tst-1", wait="claude is at its limit")])
    assert result.data["rounds_per_bead"] == 2.0
    assert result.data["assumed_jobs"] == 1  # the judge and the promotion are still assumed
    assert "waits: claude is at its limit" in result.message


def test_an_empty_forecast_says_so(project: Project) -> None:
    result = forecast(project, [])
    assert result.ok and result.data["total"]["expected"] == 0
    assert "nothing" in result.message.lower()


def test_a_bead_that_starts_with_its_tests_costs_a_tester_session_more() -> None:
    from forge.forecast import DEFAULTS, averages, forecast_bead

    table = averages([])
    code = forecast_bead("standard", "code", table, 1.0)
    test = forecast_bead("standard", "test", table, 1.0)
    tester = DEFAULTS[("standard", "tester")][0]
    assert test["expected"] == pytest.approx(code["expected"] + tester)
    assert test["low"] > code["low"]
