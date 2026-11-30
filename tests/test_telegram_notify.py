from __future__ import annotations

import dataclasses
import json
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest
from faketelegram import TOKEN, FakeTelegram

from forge.config import Config
from forge.telegram.notify import MAX_LENGTH, Notifier


@pytest.fixture
def fake() -> Iterator[FakeTelegram]:
    server = FakeTelegram().start()
    yield server
    server.stop()


@pytest.fixture
def tcfg(cfg: Config, fake: FakeTelegram) -> Config:
    return dataclasses.replace(cfg, telegram=dataclasses.replace(cfg.telegram, api_url=fake.url))


ENV = {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "42"}


def make(tcfg: Config, tmp_path: Path, env: dict[str, str] | None = None, **kw) -> Notifier:
    return Notifier(
        tcfg,
        env=ENV if env is None else env,
        state_dir=tmp_path / "state",
        sleep=kw.pop("sleep", lambda s: None),
        **kw,
    )


def event(target: str, **kw: object) -> dict[str, object]:
    return {"type": "state_changed", "bead": "tst-1", "target": target, **kw}


def test_disabled_when_variables_are_missing(tcfg: Config, tmp_path: Path, fake: FakeTelegram):
    for env in ({}, {"TELEGRAM_BOT_TOKEN": TOKEN}, {"TELEGRAM_CHAT_ID": "42"}):
        n = make(tcfg, tmp_path, env)
        assert not n.enabled
        assert n.send("hi") is False
    assert fake.requests == []


def test_disabled_in_config(tcfg: Config, tmp_path: Path):
    off = dataclasses.replace(tcfg, telegram=dataclasses.replace(tcfg.telegram, enabled=False))
    assert make(off, tmp_path).enabled is False


def test_check_reports_the_bot_and_never_the_token(tcfg: Config, tmp_path: Path):
    ok, message = make(tcfg, tmp_path).check()
    assert ok and "forge_test_bot" in message and TOKEN not in message


def test_check_failure_message_has_no_token(tcfg: Config, tmp_path: Path, fake: FakeTelegram):
    fake.fail_next(401)
    ok, message = make(tcfg, tmp_path).check()
    assert not ok and TOKEN not in message and "401" in message


def test_check_with_unreachable_server_has_no_token_or_url(tcfg: Config, tmp_path: Path):
    bad = dataclasses.replace(
        tcfg, telegram=dataclasses.replace(tcfg.telegram, api_url="http://127.0.0.1:9")
    )
    ok, message = make(bad, tmp_path).check()
    assert not ok and TOKEN not in message and "127.0.0.1" not in message


def test_check_names_the_missing_variable(tcfg: Config, tmp_path: Path):
    ok, message = make(tcfg, tmp_path, {}).check()
    assert not ok and "TELEGRAM_BOT_TOKEN" in message


def test_messages_are_silent_unless_sound(tcfg: Config, tmp_path: Path, fake: FakeTelegram):
    n = make(tcfg, tmp_path)
    assert n.send("quiet") and n.send("loud", sound=True)
    quiet, loud = fake.sent()
    assert quiet["disable_notification"] is True
    assert "disable_notification" not in loud
    assert quiet["chat_id"] == "42"


def test_long_text_is_cut_at_4000_characters(tcfg: Config, tmp_path: Path, fake: FakeTelegram):
    make(tcfg, tmp_path).send("x" * 5000)
    assert len(fake.sent()[0]["text"]) == MAX_LENGTH == 4000


def test_retry_after_is_honoured_and_capped(tcfg: Config, tmp_path: Path, fake: FakeTelegram):
    waits: list[float] = []
    fake.fail_next(429, retry_after=7)
    fake.fail_next(429, retry_after=500)
    n = make(tcfg, tmp_path, sleep=waits.append)
    assert n.send("hi") is True
    assert waits == [7, 60]
    assert len(fake.sent()) == 3


def test_gives_up_after_three_tries_without_raising(
    tcfg: Config, tmp_path: Path, fake: FakeTelegram
):
    for _ in range(3):
        fake.fail_next(500)
    assert make(tcfg, tmp_path).send("hi") is False
    assert len(fake.sent()) == 3


def test_sent_jsonl_only_for_decision_messages_with_mode_0600(
    tcfg: Config, tmp_path: Path, fake: FakeTelegram
):
    n = make(tcfg, tmp_path)
    n.send("plain", bead="tst-1")
    assert not n.sent_path.exists()
    n.send("decide", bead="tst-1", decision=True)
    assert fake.sent()[1]["reply_markup"]["force_reply"] is True
    row = json.loads(n.sent_path.read_text())
    assert row["bead"] == "tst-1" and row["project"] == str(tcfg.primary)
    assert row["message_id"] == 102 and row["text"] == "decide" and row["ts"]
    assert stat.S_IMODE(n.sent_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(n.state_dir.stat().st_mode) == 0o700


@pytest.mark.parametrize("target", ["escalated", "parked", "plan-review"])
def test_decision_targets_ask_for_a_reply_with_sound(
    tcfg: Config, tmp_path: Path, fake: FakeTelegram, target: str
):
    n = make(tcfg, tmp_path, title=lambda b: "Fix the thing")
    assert n.report(event(target, reason="two blocking findings"))
    sent = fake.sent()[0]
    assert "disable_notification" not in sent
    assert sent["reply_markup"]["force_reply"] is True
    assert "tst-1" in sent["text"] and "Fix the thing" in sent["text"]
    assert "two blocking findings" in sent["text"] and "Reply to this message" in sent["text"]
    if target == "plan-review":
        assert "forge plan show tst-1" in sent["text"]
    else:
        assert "accept" in sent["text"]
    assert json.loads(n.sent_path.read_text())["bead"] == "tst-1"


def test_a_question_with_answers_lists_them_by_number(
    tcfg: Config, tmp_path: Path, fake: FakeTelegram, project
):
    from forge import actions
    from forge.api import Project

    bead = project.tracker.create("Report", assignee="Ralph")
    actions.transition(project, bead, "claim", "forge")
    actions.park(
        project, bead.id, "Which key?", role="coder", options=["course", "name"], pick=1,
        because="the bead says so",
    )  # fmt: skip
    n = make(tcfg, tmp_path)
    n.project = Project(cfg=tcfg, tracker=project.tracker, store=project.store)
    assert n.report(
        {"type": "state_changed", "bead": bead.id, "target": "parked", "by": "coder",
         "reason": "Which key?"}
    )  # fmt: skip
    text = fake.sent()[0]["text"]
    assert "1. course  (suggested: the bead says so)\n2. name" in text
    assert "the number of an answer, or with your own words" in text


def test_blocked_is_sent_with_sound(tcfg: Config, tmp_path: Path, fake: FakeTelegram):
    assert make(tcfg, tmp_path).report(event("blocked", reason="gate is broken"))
    sent = fake.sent()[0]
    assert "disable_notification" not in sent and "gate is broken" in sent["text"]
    assert "reply_markup" not in sent


def test_merge_includes_the_pr_url(tcfg: Config, tmp_path: Path, fake: FakeTelegram):
    make(tcfg, tmp_path).report(event("merge", reason="PR opened: https://github.com/o/r/pull/3"))
    assert "https://github.com/o/r/pull/3" in fake.sent()[0]["text"]


def test_accept_is_silent_and_says_merged_with_findings(
    tcfg: Config, tmp_path: Path, fake: FakeTelegram
):
    make(tcfg, tmp_path).report(event("accept", reason="2 non-blocking findings wait"))
    sent = fake.sent()[0]
    assert sent["disable_notification"] is True
    assert "merged" in sent["text"] and "2 non-blocking" in sent["text"]


def test_other_state_changes_are_short_and_silent(tcfg: Config, tmp_path: Path, fake: FakeTelegram):
    make(tcfg, tmp_path).report(event("review", round=2, assignee="Alice"))
    sent = fake.sent()[0]
    assert sent["disable_notification"] is True
    assert "review" in sent["text"] and "round 2" in sent["text"] and "Alice" in sent["text"]


def test_notices_only_with_sound_and_rate_limit_never(
    tcfg: Config, tmp_path: Path, fake: FakeTelegram
):
    n = make(tcfg, tmp_path)
    assert not n.report({"type": "notice", "text": "tier set"})
    assert n.report({"type": "notice", "text": "loop stopped", "sound": True})
    assert not n.report({"type": "rate_limit", "text": "paused"})
    assert len(fake.sent()) == 1 and "disable_notification" not in fake.sent()[0]


def test_report_never_raises_when_the_title_lookup_fails(
    tcfg: Config, tmp_path: Path, fake: FakeTelegram
):
    def boom(_: str) -> str:
        raise RuntimeError("no bd")

    assert make(tcfg, tmp_path, title=boom).report(event("coding"))


def test_token_is_not_in_anything_sent_to_the_log_path(tcfg: Config, tmp_path: Path):
    n = make(tcfg, tmp_path, {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "42"})
    assert TOKEN not in repr(n.call("getMe", {}))
    bad = dataclasses.replace(
        tcfg, telegram=dataclasses.replace(tcfg.telegram, api_url="http://127.0.0.1:9")
    )
    assert TOKEN not in repr(make(bad, tmp_path).call("getMe", {}))
