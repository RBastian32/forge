from __future__ import annotations

import json
from pathlib import Path

from forge import config as config_mod
from forge.config import Config
from forge.events import RateInfo
from forge.usage import Quota, Usage, epoch, parse_agy_usage, read_codex, read_herdr_claude

MIN = {"project": {"bead_prefix": "tst", "human": "sam"}, "ship": {"mode": "local"}}
NOW = 1_800_000_000.0


def make(tmp_path: Path, extra: dict | None = None) -> Config:
    paths = {"herdr_usage": str(tmp_path / "herdr.json"), "codex_sessions": str(tmp_path / "codex")}
    return config_mod.from_dict({**MIN, "paths": paths, **(extra or {})}, tmp_path / "demo")


def test_thresholds_and_windows_that_are_over() -> None:
    q = Quota("claude", five_hour=86.0, five_hour_resets_at=NOW + 600, weekly=50.0)
    assert q.hot_reason(NOW, 0.85, 0.95) == "5-hour window at 86%"
    assert q.hot_reason(NOW, 0.90, 0.95) == ""
    assert q.hot_reason(NOW + 700, 0.85, 0.95) == ""  # that 5-hour window has reset
    week = Quota("claude", five_hour=10.0, weekly=96.0, weekly_resets_at=NOW + 86400)
    assert week.hot_reason(NOW, 0.85, 0.95) == "weekly window at 96%"
    assert Quota("claude").hot_reason(NOW, 0.85, 0.95) == ""


def test_epoch_accepts_numbers_and_iso_strings() -> None:
    assert epoch(1795650639) == 1795650639.0
    assert epoch("1795650639") == 1795650639.0
    assert epoch("2026-11-28T04:20:00Z") == epoch("2026-11-28T04:20:00+00:00")
    assert epoch("") is None and epoch("soon") is None and epoch(True) is None


def test_the_herdr_cache_for_claude(tmp_path: Path) -> None:
    path = tmp_path / "claude.json"
    assert not read_herdr_claude(path).known()
    path.write_text(
        json.dumps(
            {
                "rate_limits": {
                    "five_hour": {"used_percentage": 91, "resets_at": "2027-01-15T10:00:00Z"},
                    "seven_day": {"used_percentage": 67.5, "resets_at": "2027-01-18T00:00:00Z"},
                }
            }
        )
    )
    q = read_herdr_claude(path)
    assert (q.five_hour, q.weekly) == (91.0, 67.5) and q.source == str(path)
    path.write_text("not json")
    assert not read_herdr_claude(path).known()


def test_the_newest_codex_rate_limits_record(tmp_path: Path) -> None:
    day = tmp_path / "2026" / "11" / "25"
    day.mkdir(parents=True)
    record = {
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "rate_limits": {
                "limit_id": "codex",
                "primary": {"used_percent": 40.0, "window_minutes": 300, "resets_at": 1795650639},
                "secondary": {
                    "used_percent": 17.0,
                    "window_minutes": 10080,
                    "resets_at": 1795746147,
                },
            },
        },
    }
    (day / "rollout-a.jsonl").write_text(
        json.dumps({"type": "other"}) + "\n" + json.dumps(record) + "\nbroken rate_limits line\n"
    )
    q = read_codex(tmp_path)
    assert (q.five_hour, q.weekly) == (40.0, 17.0)
    assert q.five_hour_resets_at == 1795650639.0 and not q.limited
    assert not read_codex(tmp_path / "missing").known()


def test_agy_usage_output_is_remaining_not_used() -> None:
    text = (
        "Group\tLimit\tRemaining\tResets\n"
        "Gemini Models\tFive Hour Limit Remaining\t12%\t2027-01-15T10:00:00Z\n"
        "Gemini Models\tWeekly Limit Remaining\t80.5%\t2027-01-18T00:00:00Z\n"
        "Other Models\tFive Hour Limit Remaining\t1%\t\n"
    )
    q = parse_agy_usage(text)
    assert (q.five_hour, q.weekly) == (88.0, 19.5) and q.five_hour_resets_at is not None
    spaced = "Gemini Models    Five Hour Limit Remaining    40%    2027-01-15T10:00:00Z"
    assert parse_agy_usage(spaced).five_hour == 60.0
    assert not parse_agy_usage("garbage\nGemini Models  x  150%").known()


def test_forge_remembers_what_its_own_sessions_reported(tmp_path: Path) -> None:
    cfg = make(tmp_path)
    usage = Usage(cfg, clock=lambda: NOW)
    assert usage.hot("claude") == ""
    usage.observe("claude", RateInfo(five_hour=0.91, seven_day=0.4, five_hour_resets_at=NOW + 900))
    assert usage.hot("claude") == "5-hour window at 91%"
    again = Usage(cfg, clock=lambda: NOW + 1000)  # a new process, after the reset
    assert again.hot("claude") == ""
    usage.observe("claude", RateInfo(rejected=True))  # no utilization: nothing to remember
    assert json.loads((cfg.state_dir / "usage.json").read_text())["claude"]["five_hour"] == 91.0


def test_the_fresher_of_two_claude_sources_wins(tmp_path: Path) -> None:
    cfg = make(tmp_path)
    Path(cfg.paths.herdr_usage).write_text(
        json.dumps(
            {
                "rate_limits": {
                    "five_hour": {"used_percentage": 20, "resets_at": NOW + 5000},
                    "seven_day": {"used_percentage": 97, "resets_at": NOW + 90000},
                }
            }
        )
    )
    usage = Usage(cfg, clock=lambda: NOW)
    usage.observe("claude", RateInfo(five_hour=0.95, five_hour_resets_at=NOW + 100))
    q = usage.quota("claude")
    assert q.five_hour == 20.0  # herdr's window ends later, so it is the current one
    assert usage.hot("claude") == "weekly window at 97%"
    rows = usage.status(("claude", "codex"))
    assert rows[0]["hot"] == "weekly window at 97%" and rows[1]["five_hour"] is None


def test_agy_is_only_asked_when_the_project_allows_it(tmp_path: Path, fake_bin: Path) -> None:
    from conftest import write_script

    marker = tmp_path / "asked"
    write_script(
        fake_bin / "agy",
        f"open({str(marker)!r}, 'a').write('x')\n"
        "print('Gemini Models\\tFive Hour Limit Remaining\\t5%\\t')\n",
    )
    off = Usage(make(tmp_path, {"rate_limits": {"agy_usage_probe": False}}), clock=lambda: NOW)
    assert off.hot("agy") == "" and not marker.exists()
    on = Usage(make(tmp_path), clock=lambda: NOW)
    assert on.hot("agy") == "5-hour window at 95%"
    on.hot("agy")
    assert marker.read_text() == "x"  # cached, not asked again


def test_the_swap_thresholds_come_from_the_configuration(tmp_path: Path) -> None:
    """swap.py's --threshold and --weekly-threshold: 85 % and 95 % unless set."""
    limits = {"five_hour": {"used_percentage": 80}, "seven_day": {"used_percentage": 90}}
    (tmp_path / "herdr.json").write_text(json.dumps({"rate_limits": limits}))
    assert Usage(make(tmp_path)).hot("claude") == ""
    stricter = make(tmp_path, {"rate_limits": {"five_hour_threshold": 0.75}})
    assert Usage(stricter).hot("claude") == "5-hour window at 80%"
    weekly = make(tmp_path, {"rate_limits": {"weekly_threshold": 0.9}})
    assert Usage(weekly).hot("claude") == "weekly window at 90%"


def test_the_page_never_waits_for_the_gemini_probe(cfg, monkeypatch) -> None:
    # Found by the page check: `agy -p /usage` can take twenty seconds, and it
    # ran inside the page's data call.
    import threading

    from forge import usage as usage_mod

    release, calls = threading.Event(), []

    def slow(binary: str = "agy") -> usage_mod.Quota:
        calls.append(binary)
        release.wait(5)
        return usage_mod.Quota("agy", five_hour=40.0, weekly=10.0, source="agy -p /usage")

    monkeypatch.setattr(usage_mod, "read_agy", slow)
    meter = usage_mod.Usage(cfg)
    first = meter.quota_soon("agy")  # returns at once, with nothing known yet
    assert first.five_hour is None
    from forge import ui

    rows = ui.windows(cfg, meter, 0.0)  # everything the page shows about usage
    assert [r["provider"] for r in rows] == ["claude", "codex", "agy"]
    for _ in range(200):  # the probe starts in the background
        if calls:
            break
        threading.Event().wait(0.01)
    assert meter.quota_soon("agy").five_hour is None and len(calls) == 1  # one probe, not two
    release.set()
    for _ in range(200):
        if meter.quota_soon("agy").five_hour is not None:
            break
        threading.Event().wait(0.01)
    assert meter.quota_soon("agy").five_hour == 40.0 and len(calls) == 1


def test_gemini_is_asked_once_for_every_process_and_project(cfg, monkeypatch) -> None:
    # Found on a real day: forge started `agy` about once a minute, because each
    # process and each project asked on its own, and every start signs in.
    from forge import usage as usage_mod

    calls = []

    def probe(binary: str = "agy") -> usage_mod.Quota:
        calls.append(binary)
        return usage_mod.Quota("agy", five_hour=40.0, weekly=10.0, source="agy -p /usage")

    monkeypatch.setattr(usage_mod, "read_agy", probe)
    first = usage_mod.Usage(cfg).quota("agy")
    assert first.five_hour == 40.0 and len(calls) == 1
    # another process (a new Usage) and another moment within half an hour: no new start
    again = usage_mod.Usage(cfg, clock=lambda: __import__("time").time() + 1700).quota("agy")
    assert again.five_hour == 40.0 and again.weekly == 10.0 and len(calls) == 1
    assert usage_mod.agy_shared_path().is_file()
    # after half an hour it is asked again, once
    later = usage_mod.Usage(cfg, clock=lambda: __import__("time").time() + 1900)
    assert later.quota("agy").five_hour == 40.0 and len(calls) == 2
    # a probe that fails is remembered as long, so a signed-out agy is not started over and over
    monkeypatch.setattr(
        usage_mod, "read_agy", lambda binary="agy": calls.append(binary) or usage_mod.Quota("agy")
    )
    far = lambda: __import__("time").time() + 4000  # noqa: E731
    assert usage_mod.Usage(cfg, clock=far).quota("agy").five_hour is None and len(calls) == 3
    assert usage_mod.Usage(cfg, clock=lambda: far() + 600).quota("agy").five_hour is None
    assert len(calls) == 3
