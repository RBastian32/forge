from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from forge.events import RateInfo, Totals
from forge.ratelimit import (
    Limit,
    Limits,
    detect,
    format_wait,
    is_limit_text,
    only_a_limit,
    parse_reset,
    provider_of,
)

CHI = ZoneInfo("America/Chicago")
NOW = datetime(2026, 11, 27, 22, 19, 37, tzinfo=CHI).timestamp()


def at(*args: int) -> float:
    return datetime(*args, tzinfo=CHI).timestamp()


def test_the_claude_message_from_the_evidence() -> None:
    text = "You've hit your 5-hour limit · resets 10:20pm (America/Chicago)"
    assert is_limit_text(text)
    assert parse_reset(text, NOW) == at(2026, 11, 27, 22, 20)


def test_a_reset_time_already_past_today_means_tomorrow() -> None:
    assert parse_reset("resets 3am (America/Chicago)", NOW) == at(2026, 11, 28, 3, 0)
    assert parse_reset("limit reached, resets 12am (America/Chicago)", NOW) == at(
        2026, 11, 28, 0, 0
    )


def test_dates_and_relative_times() -> None:
    assert parse_reset("weekly limit · resets Dec 3, 9am (America/Chicago)", NOW) == at(
        2026, 12, 3, 9, 0
    )
    assert parse_reset("usage limit. try again in 2 hours 14 minutes.", NOW) == NOW + 8040
    assert parse_reset("quota exceeded. Resets in 3h 20m.", NOW) == NOW + 12000
    assert parse_reset("try again in 3 days", NOW) == NOW + 259200
    assert parse_reset("Rate limit hit, no time given", NOW) is None
    assert parse_reset("try again at 25:99", NOW) is None


def test_what_counts_as_limit_text() -> None:
    for text in (
        "You've hit your weekly limit",
        "usage limit reached",
        "Rate limit exceeded",
        "RESOURCE_EXHAUSTED: quota exceeded",
        "HTTP 429 Too Many Requests",
    ):
        assert is_limit_text(text), text
    for text in ("", "tests failed: 3", "the rate of change is limited by physics"):
        assert not is_limit_text(text), text


def test_detect_uses_the_rate_event_first() -> None:
    totals = Totals(
        finished=True,
        is_error=True,
        result_text="You've hit your 5-hour limit · resets 10:20pm (America/Chicago)",
        rate=RateInfo(rejected=True, resets_at=1795839600, window="five_hour"),
        turns=1,
        cost_usd=0.0,
    )
    limit = detect(totals, NOW)
    assert limit == Limit(1795839600, "five_hour", totals.result_text)
    assert only_a_limit(totals)


def test_detect_falls_back_to_the_text_and_the_status() -> None:
    by_text = Totals(finished=True, is_error=True, result_text="usage limit; try again in 1 hour")
    assert detect(by_text, NOW) == Limit(NOW + 3600, "", by_text.result_text)
    by_status = Totals(finished=True, is_error=True, api_status=429)
    assert detect(by_status, NOW) == Limit(None, "", "usage limit reached (429)")
    crashed = Totals(finished=False, errors=["quota exceeded for model"])
    assert detect(crashed, NOW) is not None


def test_a_healthy_or_plainly_failed_session_is_not_a_limit() -> None:
    fine = Totals(finished=True, rate=RateInfo(rejected=False, five_hour=0.9))
    assert detect(fine, NOW) is None
    broken = Totals(finished=True, is_error=True, result_text="tool crashed", subtype="error")
    assert detect(broken, NOW) is None


def test_a_session_that_worked_before_the_limit_is_still_a_session() -> None:
    worked = Totals(
        finished=True,
        is_error=True,
        turns=14,
        tools=9,
        cost_usd=1.2,
        rate=RateInfo(rejected=True, resets_at=NOW + 600),
    )
    assert detect(worked, NOW) is not None
    assert not only_a_limit(worked)


def test_limits_remember_until_the_reset(tmp_path: Path) -> None:
    limits = Limits(tmp_path / "limits.json")
    assert limits.active("claude", NOW) is None
    entry = limits.mark("claude", Limit(NOW + 600, "five_hour", "hit your limit"), NOW)
    assert entry["new"] is True and entry["until"] == NOW + 630
    again = limits.mark("claude", Limit(NOW + 600, "five_hour", "hit your limit"), NOW + 30)
    assert again["new"] is False and again["hits"] == 2  # one message, not one per reply
    assert limits.active("claude", NOW + 100) is not None
    assert limits.active("codex", NOW + 100) is None
    assert limits.active("claude", NOW + 700) is None
    assert list(limits.all_active(NOW + 100)) == ["claude"]
    later = limits.mark("claude", Limit(NOW + 9000, "five_hour", "again"), NOW + 8000)
    assert later["new"] is True


def test_an_unknown_reset_backs_off_in_growing_steps(tmp_path: Path) -> None:
    limits = Limits(tmp_path / "limits.json")
    waits = []
    now = NOW
    for _ in range(5):
        entry = limits.mark("agy", Limit(None, "", "quota"), now)
        waits.append(entry["until"] - now)
        now = entry["until"] + 1
    assert waits == [300, 900, 1800, 3600, 3600]


def test_an_absurd_reset_time_is_not_trusted(tmp_path: Path) -> None:
    limits = Limits(tmp_path / "limits.json")
    entry = limits.mark("claude", Limit(NOW + 400 * 86400, "", "?"), NOW)
    assert entry["until"] == NOW + 300
    past = limits.mark("codex", Limit(NOW - 50, "", "?"), NOW)
    assert past["until"] == NOW + 300


def test_small_helpers() -> None:
    assert provider_of("claude-local") == "local" and provider_of("claude") == "claude"
    assert format_wait(7260) == "2h 01m" and format_wait(300) == "5m" and format_wait(20) == "20s"
    assert pytest.approx(1.0) == 1.0


def test_time_zones_without_a_slash_are_understood() -> None:
    utc = parse_reset("resets 1am (UTC)", NOW)
    assert utc == datetime(2026, 11, 29, 1, 0, tzinfo=ZoneInfo("UTC")).timestamp()
    assert parse_reset("resets 1am (Not_A_Zone)", NOW) is not None  # falls back to local time


def test_hitting_forges_own_caps_is_not_a_provider_limit() -> None:
    capped = Totals(
        finished=True,
        is_error=True,
        subtype="error_max_turns",
        result_text="stopped; the last tool output mentioned a rate limit of 429",
    )
    assert detect(capped, NOW) is None
