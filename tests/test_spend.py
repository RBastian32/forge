"""Budgets: the shared ledger, day boundaries, each cap, the warning and the summary."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import os
import stat
import time
from datetime import datetime
from pathlib import Path

import pytest

from forge import cli, cli_more, spend
from forge.config import Config, Spend
from forge.spend import Ledger, Verdict, check, day_start, next_midnight, summary


def local(y: int, mo: int, d: int, h: int = 0, mi: int = 0) -> float:
    return datetime(y, mo, d, h, mi).timestamp()


NOON = local(2026, 11, 10, 12)


def with_spend(cfg: Config, **kw: float | str | bool) -> Config:
    return dataclasses.replace(cfg, spend=Spend(**kw))  # type: ignore[arg-type]


@pytest.fixture
def ledger(tmp_path: Path) -> Ledger:
    return Ledger(tmp_path / "state" / "forge" / "spend.jsonl")


def add(
    ledger: Ledger, cost: float | None, *, bead: str = "tst-1", provider: str = "claude",
    project: str = "p", ts: float = NOON,
) -> None:  # fmt: skip
    ledger.append(project=project, bead=bead, provider=provider, cost_usd=cost, ts=ts)


# ---- the ledger ----------------------------------------------------------------------


def test_two_projects_share_one_ledger_file(tmp_path: Path) -> None:
    path = tmp_path / "shared.jsonl"
    a, b = Ledger(path), Ledger(path)
    add(a, 1.5, project="one")
    add(b, 2.0, project="two", provider="codex")
    assert len(path.read_text().splitlines()) == 2
    today = Ledger(path).spent_today(NOON)
    assert today == {"all": 3.5, "claude": 1.5, "codex": 2.0}


def test_the_ledger_directory_is_private_and_created(ledger: Ledger) -> None:
    add(ledger, 0.1)
    assert stat.S_IMODE(os.stat(ledger.path.parent).st_mode) == 0o700


def test_an_unknown_cost_is_recorded_as_zero_and_marked(ledger: Ledger) -> None:
    add(ledger, None)
    (row,) = ledger.rows()
    assert row["cost_usd"] == 0 and row["known"] is False
    add(ledger, 0.4)
    assert [r["known"] for r in ledger.rows()] == [False, True]
    assert ledger.spent_on_bead("p", "tst-1") == pytest.approx(0.4)


def test_a_missing_or_damaged_ledger_reads_as_empty(ledger: Ledger) -> None:
    assert list(ledger.rows()) == [] and ledger.spent_today(NOON) == {"all": 0.0}
    ledger.path.parent.mkdir(parents=True)
    ledger.path.write_text('not json\n{"ts": "x"}\n')
    assert list(ledger.rows()) == []


def test_rows_since_skips_older_rows(ledger: Ledger) -> None:
    add(ledger, 1, ts=100.0)
    add(ledger, 2, ts=200.0)
    assert [r["cost_usd"] for r in ledger.rows(150.0)] == [2]


def test_spent_on_bead_is_per_project_and_all_time(ledger: Ledger) -> None:
    add(ledger, 1, project="p", ts=NOON - 86400 * 30)
    add(ledger, 2, project="p")
    add(ledger, 4, project="other")
    add(ledger, 8, project="p", bead="tst-2")
    assert ledger.spent_on_bead("p", "tst-1") == 3
    assert ledger.spent_on_bead("other", "tst-1") == 4


# ---- days ----------------------------------------------------------------------------


def test_today_starts_at_local_midnight(ledger: Ledger) -> None:
    midnight = local(2026, 11, 10)
    add(ledger, 5, ts=midnight - 1)
    add(ledger, 1, ts=midnight)
    add(ledger, 2, ts=local(2026, 11, 10, 23, 59))
    add(ledger, 9, ts=local(2026, 11, 11))
    assert ledger.spent_today(NOON)["all"] == 3
    assert ledger.spent_today(midnight - 1)["all"] == 5


def test_day_start_and_next_midnight_around_a_clock_change() -> None:
    # Whatever this machine's time zone, a day runs from one local midnight to the next.
    for day in (local(2026, 3, 8, 12), local(2026, 3, 29, 12), local(2026, 11, 1, 12)):
        start, end = day_start(day), next_midnight(day)
        assert start <= day < end
        assert datetime.fromtimestamp(start).time().isoformat() == "00:00:00"
        assert datetime.fromtimestamp(end).time().isoformat() == "00:00:00"
        assert (datetime.fromtimestamp(end).date() - datetime.fromtimestamp(start).date()).days == 1
        assert day_start(end) == end


# ---- the caps ------------------------------------------------------------------------


def test_no_caps_means_always_allowed(cfg: Config, ledger: Ledger) -> None:
    add(ledger, 1000)
    assert check(cfg, ledger, bead="tst-1", provider="claude", now=NOON) == Verdict(True)


def test_the_bead_cap_needs_a_human(cfg: Config, ledger: Ledger) -> None:
    cfg = with_spend(cfg, per_bead_usd=5.0)
    add(ledger, 5.2, project=str(cfg.primary))
    v = check(cfg, ledger, bead="tst-1", provider="claude", now=NOON)
    assert not v.allowed and v.needs_human and v.wait_until is None
    assert v.reason == "tst-1 has used $5.20 est. of its $5.00 budget"
    assert check(cfg, ledger, bead="tst-2", provider="claude", now=NOON).allowed


def test_the_bead_cap_counts_all_days_and_only_this_project(cfg: Config, ledger: Ledger) -> None:
    cfg = with_spend(cfg, per_bead_usd=5.0)
    add(ledger, 6.0, project="another project")
    assert check(cfg, ledger, bead="tst-1", provider="claude", now=NOON).allowed
    add(ledger, 5.0, project=str(cfg.primary), ts=NOON - 86400 * 10)
    assert not check(cfg, ledger, bead="tst-1", provider="claude", now=NOON).allowed


def test_the_day_cap_waits_until_midnight_across_projects_and_providers(
    cfg: Config, ledger: Ledger
) -> None:
    cfg = with_spend(cfg, per_day_usd=10.0)
    add(ledger, 6, project="one")
    add(ledger, 4, project="two", provider="codex")
    v = check(cfg, ledger, bead="tst-9", provider="agy", now=NOON)
    assert not v.allowed and not v.needs_human
    assert v.wait_until == local(2026, 11, 11)
    assert "$10.00 est. of $10.00" in v.reason
    # tomorrow it is allowed again
    assert check(cfg, ledger, bead="tst-9", provider="agy", now=v.wait_until).allowed


def test_a_provider_cap_only_stops_that_provider(cfg: Config, ledger: Ledger) -> None:
    cfg = with_spend(cfg, claude_day_usd=3.0)
    add(ledger, 3.0, provider="claude")
    assert not check(cfg, ledger, bead="b", provider="claude", now=NOON).allowed
    assert check(cfg, ledger, bead="b", provider="codex", now=NOON).allowed
    assert check(cfg, ledger, bead="b", provider="local", now=NOON).allowed


@pytest.mark.parametrize("provider", ["claude", "codex", "agy", "fw"])
def test_every_provider_has_its_own_cap(cfg: Config, ledger: Ledger, provider: str) -> None:
    cfg = with_spend(cfg, **{f"{provider}_day_usd": 1.0})
    add(ledger, 1.0, provider=provider)
    v = check(cfg, ledger, bead="b", provider=provider, now=NOON)
    assert not v.allowed and v.wait_until == next_midnight(NOON)


def test_a_cap_of_zero_is_no_cap(cfg: Config, ledger: Ledger) -> None:
    cfg = with_spend(cfg, per_day_usd=0.0, claude_day_usd=0.0, per_bead_usd=0.0)
    add(ledger, 99999, project=str(cfg.primary))
    v = check(cfg, ledger, bead="tst-1", provider="claude", now=NOON)
    assert v.allowed and v.warnings == []


def test_yesterdays_spend_does_not_count_today(cfg: Config, ledger: Ledger) -> None:
    cfg = with_spend(cfg, per_day_usd=1.0)
    add(ledger, 50, ts=local(2026, 11, 9, 23, 59))
    assert check(cfg, ledger, bead="b", provider="claude", now=NOON).allowed


def test_a_warning_comes_before_the_cap_is_reached(cfg: Config, ledger: Ledger) -> None:
    cfg = with_spend(cfg, claude_day_usd=10.0, warn_at=0.8)
    add(ledger, 7.9)
    assert check(cfg, ledger, bead="b", provider="claude", now=NOON).warnings == []
    add(ledger, 0.2)
    v = check(cfg, ledger, bead="b", provider="claude", now=NOON)
    assert v.allowed
    assert v.warnings == ["claude: $8.10 est. of $10.00 today (81%)"]


def test_warnings_for_the_day_and_the_bead_too(cfg: Config, ledger: Ledger) -> None:
    cfg = with_spend(cfg, per_day_usd=10.0, per_bead_usd=5.0)
    add(ledger, 4.5, project=str(cfg.primary))
    add(ledger, 4.0, project="another", bead="x")
    v = check(cfg, ledger, bead="tst-1", provider="claude", now=NOON)
    assert v.allowed and len(v.warnings) == 2
    assert any(w.startswith("tst-1:") for w in v.warnings)
    assert any(w.startswith("all:") for w in v.warnings)


def test_local_sessions_cost_nothing_and_are_never_stopped(cfg: Config, ledger: Ledger) -> None:
    cfg = with_spend(cfg, per_day_usd=1.0, per_bead_usd=1.0)
    add(ledger, 5, project=str(cfg.primary))
    assert check(cfg, ledger, bead="tst-1", provider="local", now=NOON) == Verdict(True)


# ---- the summary ---------------------------------------------------------------------


def test_the_summary_lists_today_the_caps_and_what_is_left(cfg: Config, ledger: Ledger) -> None:
    cfg = with_spend(cfg, per_day_usd=10.0, claude_day_usd=4.0)
    add(ledger, 3.0, project="one")
    add(ledger, 1.0, project="two", provider="codex")
    add(ledger, 2.0, project="one", ts=NOON - 86400 * 2)
    add(ledger, 7.0, project="one", ts=NOON - 86400 * 20)  # outside the window
    add(ledger, None, project="one")
    result = summary(cfg, ledger, now=NOON, days=7)
    assert result.ok
    d = result.data
    assert d["today"] == {"all": 4.0, "claude": 3.0, "codex": 1.0}
    assert d["caps"]["all"] == 10.0 and d["caps"]["claude"] == 4.0
    assert d["left"] == {"all": 6.0, "claude": 1.0}
    assert d["by_project"] == {"one": 5.0, "two": 1.0}
    assert d["by_provider"] == {"claude": 5.0, "codex": 1.0}
    assert d["unknown_cost_sessions"] == 1
    assert "$3.00 est." in result.message and "$1.00 est. left" in result.message
    for line in result.message.splitlines():
        if "$" in line:
            assert "est." in line or "cap" in line


def test_an_empty_summary_still_reads_well(cfg: Config, ledger: Ledger) -> None:
    result = summary(cfg, ledger, now=NOON)
    assert result.ok and result.data["today"] == {"all": 0.0}
    assert "$0.00 est." in result.message


# ---- the command ---------------------------------------------------------------------


@pytest.fixture
def spend_command(monkeypatch: pytest.MonkeyPatch) -> None:
    original = cli_more.register

    def register(add_cmd):  # type: ignore[no-untyped-def]
        original(add_cmd)
        with contextlib.suppress(argparse.ArgumentError):  # already registered by the main session
            spend.register(add_cmd)

    monkeypatch.setattr(cli_more, "register", register)


def test_forge_spend_reads_the_configured_ledger(
    spend_command: None, repo: Path, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    ledger = Ledger(Path(cfg.spend.ledger).expanduser())
    assert str(ledger.path).startswith(str(Path.home()))  # the temporary HOME
    ledger.append(project="x", bead="b", provider="claude", cost_usd=1.25, ts=time.time())
    monkeypatch.chdir(repo)
    assert cli.main(["spend", "--days", "3", "--json"]) == 0
    out = capsys.readouterr().out
    assert '"claude": 1.25' in out and '"days": 3' in out
