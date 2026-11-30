from __future__ import annotations

import dataclasses
import json
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from faketelegram import TOKEN, FakeTelegram, incoming

from forge import cli as forge_cli
from forge import cli_more
from forge.api import Project, Result
from forge.config import Config
from forge.telegram import cli as tg_cli
from forge.telegram.notify import Notifier
from forge.telegram.reply import Replies

ENV = {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "42"}


@pytest.fixture
def fake() -> Iterator[FakeTelegram]:
    server = FakeTelegram().start()
    yield server
    server.stop()


@pytest.fixture
def tcfg(cfg: Config, fake: FakeTelegram) -> Config:
    return dataclasses.replace(cfg, telegram=dataclasses.replace(cfg.telegram, api_url=fake.url))


@pytest.fixture
def tproject(project: Project, tcfg: Config) -> Project:
    return Project(cfg=tcfg, tracker=project.tracker, store=project.store)


def notifier(tcfg: Config, tmp_path: Path, env: dict[str, str] | None = None) -> Notifier:
    return Notifier(
        tcfg, env=ENV if env is None else env, state_dir=tmp_path / "state", sleep=lambda s: None
    )


def replies(tproject: Project, tmp_path: Path, env: dict[str, str] | None = None) -> Replies:
    n = notifier(tproject.cfg, tmp_path, env)
    return Replies(tproject, n, log=lambda _: None)


def escalated(project: Project) -> str:
    bead = project.tracker.create(
        "Fix it",
        labels=["loop:escalated"],
        assignee="sam",
        metadata={"forge.branch": "feat/x-1"},
    )
    return bead.id


def ask(r: Replies, bead: str) -> int:
    """Send a decision message for BEAD; its message id."""
    assert r.notifier.send("decide", bead=bead, decision=True)
    return json.loads(r.notifier.sent_path.read_text().splitlines()[-1])["message_id"]


def labels(project: Project, bead: str) -> tuple[str, ...]:
    return project.tracker.show(bead).labels


def test_reply_applies_the_decision_to_an_escalated_bead(
    tproject: Project, tmp_path: Path, fake: FakeTelegram
):
    bead = escalated(tproject)
    r = replies(tproject, tmp_path)
    mid = ask(r, bead)
    fake.queue_update(incoming("use a lock, then retry", reply_to=mid))
    assert r.poll_once(timeout=0) == 1
    assert "loop:escalated" not in labels(tproject, bead)
    assert any(e["type"] == "decision" and e["via"] == "Telegram" for e in tproject.store.events())
    confirm = fake.sent()[-1]
    assert confirm["disable_notification"] is True
    assert confirm["reply_parameters"] == {"message_id": 7}
    assert bead in confirm["text"]


def test_accept_text_accepts_the_work(tproject: Project, tmp_path: Path, fake: FakeTelegram):
    bead = escalated(tproject)
    r = replies(tproject, tmp_path)
    fake.queue_update(incoming("accept as is", reply_to=ask(r, bead)))
    assert r.poll_once(timeout=0) == 1
    decision = next(e for e in tproject.store.events() if e["type"] == "decision")
    assert decision["outcome"] == "accept"


def test_a_number_picks_one_of_the_listed_answers(
    tproject: Project, tmp_path: Path, fake: FakeTelegram
):
    bead = escalated(tproject)  # its answers: fix it as the reviewer says, or accept the work
    r = replies(tproject, tmp_path)
    fake.queue_update(incoming("2", reply_to=ask(r, bead)))
    assert r.poll_once(timeout=0) == 1
    decision = next(e for e in tproject.store.events() if e["type"] == "decision")
    assert (decision["outcome"], decision["via"]) == ("accept", "Telegram")
    assert decision["text"] == "Accept the work as it is."
    # a number that is not one of the answers changes nothing, and says so
    other = escalated(tproject)
    fake.queue_update(incoming("7", reply_to=ask(r, other)))
    assert r.poll_once(timeout=0) == 0
    assert "answer(s) to pick from" in fake.sent()[-1]["text"]
    assert "loop:escalated" in labels(tproject, other)


@pytest.mark.parametrize(
    ("text", "outcome", "kept"),
    [
        ("Alice: look again", "review", "look again"),
        ("alice, look again", "review", "look again"),
        ("Ralph: accept this in a different way", "fix", "accept this in a different way"),
        ("accept it", "accept", "accept it"),
    ],
)
def test_name_prefix_picks_the_outcome(
    tproject: Project, tmp_path: Path, fake: FakeTelegram, text: str, outcome: str, kept: str
):
    bead = escalated(tproject)
    r = replies(tproject, tmp_path)
    fake.queue_update(incoming(text, reply_to=ask(r, bead)))
    assert r.poll_once(timeout=0) == 1
    decision = next(e for e in tproject.store.events() if e["type"] == "decision")
    assert decision["outcome"] == outcome and decision["text"] == kept


def test_a_decision_that_does_not_apply_tells_the_human(
    tproject: Project, tmp_path: Path, fake: FakeTelegram
):
    bead = tproject.tracker.create("Busy", labels=["loop:coding"], assignee="Ralph").id
    r = replies(tproject, tmp_path)
    fake.queue_update(incoming("do it", reply_to=ask(r, bead)))
    assert r.poll_once(timeout=0) == 0
    assert fake.sent()[-1]["reply_parameters"]["message_id"] == 7
    assert bead in fake.sent()[-1]["text"]


def test_chat_mismatch_is_ignored(tproject: Project, tmp_path: Path, fake: FakeTelegram):
    bead = escalated(tproject)
    r = replies(tproject, tmp_path)
    fake.queue_update(incoming("go", reply_to=ask(r, bead), chat=99))
    assert r.poll_once(timeout=0) == 0
    assert "loop:escalated" in labels(tproject, bead)


def test_sender_mismatch_is_ignored(tproject: Project, tmp_path: Path, fake: FakeTelegram):
    bead = escalated(tproject)
    r = replies(tproject, tmp_path)
    fake.queue_update(incoming("go", reply_to=ask(r, bead), sender=99))
    assert r.poll_once(timeout=0) == 0
    assert "loop:escalated" in labels(tproject, bead)


def test_group_chat_works_when_the_user_id_is_set(
    tproject: Project, tmp_path: Path, fake: FakeTelegram
):
    env = {**ENV, "TELEGRAM_CHAT_ID": "-1001", "TELEGRAM_USER_ID": "555"}
    bead = escalated(tproject)
    r = replies(tproject, tmp_path, env)
    mid = ask(r, bead)
    fake.queue_update(incoming("go", reply_to=mid, chat=-1001, sender=999))
    assert r.poll_once(timeout=0) == 0
    fake.queue_update(incoming("go", reply_to=mid, chat=-1001, sender=555))
    assert r.poll_once(timeout=0) == 1


def test_reply_to_an_unknown_message_is_ignored(
    tproject: Project, tmp_path: Path, fake: FakeTelegram
):
    bead = escalated(tproject)
    r = replies(tproject, tmp_path)
    ask(r, bead)
    fake.queue_update(incoming("go", reply_to=5))
    fake.queue_update(incoming("go", reply_to=None))
    assert r.poll_once(timeout=0) == 0
    assert "loop:escalated" in labels(tproject, bead)


def test_reply_to_another_projects_message_is_ignored(
    tproject: Project, tmp_path: Path, fake: FakeTelegram
):
    bead = escalated(tproject)
    r = replies(tproject, tmp_path)
    mid = ask(r, bead)
    path = r.notifier.sent_path
    row = json.loads(path.read_text())
    row["project"] = "/somewhere/else"
    path.write_text(json.dumps(row) + "\n")
    fake.queue_update(incoming("go", reply_to=mid))
    assert r.poll_once(timeout=0) == 0
    assert "loop:escalated" in labels(tproject, bead)


def test_plan_review_replies_approve_or_reject(
    tproject: Project, tmp_path: Path, fake: FakeTelegram, monkeypatch: pytest.MonkeyPatch
):
    from forge import planner

    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        planner, "approve", lambda p, b: calls.append(("approve", b)) or Result(True, "ok")
    )
    monkeypatch.setattr(
        planner,
        "reject",
        lambda p, b, why: calls.append(("reject", b, why)) or Result(True, "back"),
    )
    r = replies(tproject, tmp_path)
    assert r.notifier.report({"type": "state_changed", "bead": "tst-9", "target": "plan-review"})
    mid = json.loads(r.notifier.sent_path.read_text())["message_id"]
    fake.queue_update(incoming("Approve.", reply_to=mid, message_id=8))
    fake.queue_update(incoming("split step 2", reply_to=mid, message_id=9))
    # "approve, but ..." asks for a change: it must not approve the plan
    fake.queue_update(incoming("Approve, but split the parser", reply_to=mid, message_id=10))
    assert r.poll_once(timeout=0) == 3
    assert calls == [
        ("approve", "tst-9"),
        ("reject", "tst-9", "split step 2"),
        ("reject", "tst-9", "Approve, but split the parser"),
    ]


def test_a_reply_that_could_not_be_applied_is_answered_not_dropped_silently(
    tproject: Project, tmp_path: Path, fake: FakeTelegram, monkeypatch: pytest.MonkeyPatch
):
    from forge import actions

    bead = escalated(tproject)
    r = replies(tproject, tmp_path)
    assert r.notifier.report(
        {"type": "state_changed", "bead": bead, "target": "escalated", "reason": "?"}
    )
    mid = json.loads(r.notifier.sent_path.read_text())["message_id"]

    def boom(*args: object, **kw: object) -> Result:
        raise RuntimeError("bd is locked")

    monkeypatch.setattr(actions, "decide", boom)
    fake.queue_update(incoming("accept as is", reply_to=mid, message_id=21))
    assert r.poll_once(timeout=0) == 0
    texts = [
        payload.get("text", "") for method, payload in fake.requests if method == "sendMessage"
    ]
    assert any("could not apply this reply (RuntimeError)" in text for text in texts)


def test_offset_survives_a_restart_and_an_update_is_not_applied_twice(
    tproject: Project, tmp_path: Path, fake: FakeTelegram
):
    bead = escalated(tproject)
    r = replies(tproject, tmp_path)
    fake.queue_update(incoming("go", reply_to=ask(r, bead)))
    assert r.poll_once(timeout=0) == 1
    assert r.read_offset() == 2
    assert not list((tmp_path / "state").glob("*.tmp"))
    again = replies(tproject, tmp_path)
    assert again.poll_once(timeout=0) == 0
    assert fake.calls("getUpdates")[-1]["offset"] == 2


def test_the_offset_moves_past_an_update_that_fails(
    tproject: Project, tmp_path: Path, fake: FakeTelegram, monkeypatch: pytest.MonkeyPatch
):
    r = replies(tproject, tmp_path)
    monkeypatch.setattr(r, "handle", lambda m: 1 / 0)
    fake.queue_update(incoming("go", reply_to=1))
    assert r.poll_once(timeout=0) == 0
    assert r.read_offset() == 2


def test_the_lock_keeps_a_second_reader_out(tproject: Project, tmp_path: Path):
    first = replies(tproject, tmp_path)
    messages: list[str] = []
    second = Replies(tproject, first.notifier, log=messages.append)
    assert first.take_lock()
    stop = threading.Event()
    assert second.run(stop) is False
    assert any("already runs" in m for m in messages)
    first.release_lock()
    assert second.take_lock()
    second.release_lock()


def test_run_polls_until_stopped(tproject: Project, tmp_path: Path, fake: FakeTelegram):
    bead = escalated(tproject)
    r = replies(tproject, tmp_path)
    fake.queue_update(incoming("go", reply_to=ask(r, bead)))
    stop = threading.Event()
    real = r.poll_once

    def once(timeout: int = 30) -> int:
        n = real(timeout=0)
        stop.set()
        return n

    r.poll_once = once  # type: ignore[method-assign]
    assert r.run(stop) is True
    assert "loop:escalated" not in labels(tproject, bead)
    assert r.take_lock()


def test_409_backs_off_exponentially_up_to_60_seconds(
    tproject: Project, tmp_path: Path, fake: FakeTelegram
):
    r = replies(tproject, tmp_path)
    waits = []
    for _ in range(6):
        fake.fail_next(409)
        r.poll_once(timeout=0)
        waits.append(r.last_wait)
    assert waits == [5, 10, 20, 40, 60, 60]
    r.poll_once(timeout=0)
    assert r.last_wait == 0 and r.conflicts == 0


def test_retry_after_on_getupdates_is_used(tproject: Project, tmp_path: Path, fake: FakeTelegram):
    r = replies(tproject, tmp_path)
    fake.fail_next(429, retry_after=12)
    r.poll_once(timeout=0)
    assert r.last_wait == 12


# ---- forge telegram ----


@pytest.fixture
def telegram_cli() -> None:
    """The telegram command is part of the CLI; nothing to set up."""
    assert tg_cli.register and cli_more.register


def test_cli_check_exits_1_when_not_configured(
    telegram_cli: None, repo: Path, capsys: pytest.CaptureFixture[str]
):
    assert forge_cli.main(["telegram", "check", "--project", str(repo)]) == 1
    assert "TELEGRAM_BOT_TOKEN is not set" in capsys.readouterr().err


def test_cli_check_and_send_succeed_against_the_fake(
    telegram_cli: None,
    repo: Path,
    fake: FakeTelegram,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    (repo / "forge.toml").write_text(
        (repo / "forge.toml").read_text() + f'\n[telegram]\napi_url = "{fake.url}"\n'
    )
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    assert forge_cli.main(["telegram", "check", "--project", str(repo)]) == 0
    assert "forge_test_bot" in capsys.readouterr().out
    assert forge_cli.main(["telegram", "send", "hello", "--sound", "--project", str(repo)]) == 0
    assert fake.sent()[0]["text"] == "hello" and "disable_notification" not in fake.sent()[0]


def test_cli_check_exits_1_when_getme_fails(
    telegram_cli: None,
    repo: Path,
    fake: FakeTelegram,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    (repo / "forge.toml").write_text(
        (repo / "forge.toml").read_text() + f'\n[telegram]\napi_url = "{fake.url}"\n'
    )
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    fake.fail_next(401)
    assert forge_cli.main(["telegram", "check", "--project", str(repo)]) == 1
    err = capsys.readouterr().err
    assert "401" in err and TOKEN not in err


def test_cli_listen_is_refused_in_a_session(
    telegram_cli: None,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setenv("FORGE_SESSION", "s1")
    assert forge_cli.main(["telegram", "listen", "--project", str(repo)]) == 2
