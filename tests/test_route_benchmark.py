"""Routing experiments must stay matched and offline by default."""

import json
import tomllib
from pathlib import Path

import pytest

from forge import config
from forge import route_benchmark as rb
from forge.ratelimit import Limits
from forge.routing import Router


def test_claude_first_profile_resists_balancing_and_cross_check(tmp_path):
    fragment = Path(__file__).parents[1] / "docs" / "claude-first.toml"
    cfg = config.from_dict(
        dict(
            project=dict(bead_prefix="demo", human="sam"),
            ship=dict(mode="local"),
            **tomllib.loads(fragment.read_text()),
        ),
        tmp_path,
    )
    assert not cfg.routing.ladder
    assert cfg.schedule.providers == ["claude", "codex"]
    router = Router(
        cfg, Limits(tmp_path / "limits.json"), headroom=lambda p: 50 if p == "agy" else 1
    )
    for tier in ("trivial", "standard", "hard"):
        for role in ("coder", "tester", "planner", "reviewer", "judge", "integration"):
            choice = router.choose(role, tier, avoid="claude" if role == "coder" else "codex")
            assert choice.source == "config"
            if role in ("reviewer", "judge", "integration"):
                assert choice.route.engine == "codex"
            else:
                model = (
                    "opus"
                    if role == "planner" or (role == "coder" and tier == "hard")
                    else "sonnet"
                )
                assert choice.route.engine == "claude" and model in choice.route.model


def test_matched_drafts_repair_and_offline_replay(tmp_path, monkeypatch):
    calls = []

    def fake(engine, role, prompt, fields):
        calls.append((engine, role, prompt))
        if role == "reviewer":
            answer = {"problem": "fix" if engine == "codex" else ""}
        else:
            answer = {"code": "fixed" if "Previous code:" in prompt else engine}
        return answer, dict(seconds=1, tokens=20, output=5, cached=0)

    monkeypatch.setattr(rb, "live_call", fake)
    monkeypatch.setattr(rb.ab, "grade", lambda chrome, case, code: {"ok": code != "claude"})
    rows = rb.compare(tmp_path, "tasks", 1, None, live=True)
    assert len(rows) == 3 and len(calls) == 7
    assert [r["repair"] for r in rows] == [True, False, True]
    assert [r["initial"] for r in rows] == ["claude", "codex", "claude"]
    assert len(set(p for e, r, p in calls if r == "coder" and "Previous code:" not in p)) == 1
    assert len(set(p for e, r, p in calls if r == "reviewer" and p.endswith("claude"))) == 1
    assert all(r["final"] == {"ok": True} for r in rows)
    assert rb.summary(rows)["claude-codex"]["tokens"] == 60
    assert rb.summary(rows)["codex-claude"]["seconds"] == 2
    assert rb.summary(rows)["claude-claude"]["first_pass"] == 0
    calls.clear()
    rb.compare(tmp_path, "tasks", 1, None)
    assert not calls
    with pytest.raises(FileNotFoundError):
        rb.compare(tmp_path, "tasks", 2, None)
    assert not calls
    path = next(tmp_path.rglob("*.json"))
    data = json.loads(path.read_text())
    data["digest"] = "stale"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="mismatch"):
        rb.compare(tmp_path, "tasks", 1, None, live=True)
    assert not calls


def test_failed_provider_does_not_become_silent_approval(tmp_path, monkeypatch):
    monkeypatch.setattr(rb, "live_call", lambda *args: ({"code": None}, {}))
    with pytest.raises(ValueError, match="answer"):
        rb.compare(tmp_path, "tasks", 1, None, live=True)
    assert not list(tmp_path.rglob("*.json"))


def fake_answer(engine, role, prompt, fields):
    return (
        {fields[0]: engine if role == "coder" else ""},
        dict(seconds=1, tokens=20, output=5, cached=0),
    )


def test_freeze_one_observation_for_every_arm_and_replay(tmp_path, monkeypatch):
    samples = iter(["A", "B", "C"])
    monkeypatch.setattr(rb.ab, "observe", lambda *_: next(samples))
    monkeypatch.setattr(rb.ab, "grade", lambda *_: {"ok": True})
    monkeypatch.setattr(rb, "live_call", fake_answer)
    rb.compare(tmp_path, "portal", 1, None, live=True)
    assert next(samples) == "B"
    monkeypatch.setattr(rb.ab, "observe", lambda *_: pytest.fail("re-observed"))
    rb.compare(tmp_path, "portal", 1, None)


def test_grade_identical_code_once_in_a_pair(tmp_path, monkeypatch):
    graded = []

    def grade(chrome, case, code):
        graded.append(code)
        return {"ok": graded.count(code) == 1}

    monkeypatch.setattr(rb.ab, "grade", grade)
    monkeypatch.setattr(rb, "live_call", fake_answer)
    rows = rb.compare(tmp_path, "tasks", 1, None, live=True)
    assert graded == ["claude", "codex"]
    assert all(row["first"] == row["final"] == {"ok": True} for row in rows)


@pytest.mark.parametrize("engine", ["claude", "codex"])
@pytest.mark.parametrize("finished", [True, False])
def test_no_approval_from_interrupted_or_unmetered_session(engine, finished, monkeypatch, tmp_path):
    from forge.events import Totals
    from forge.runner import SessionResult

    totals = Totals(
        model=rb.MODELS[engine],
        last_text='{"problem":""}',
        finished=finished,
        context_tokens=0 if finished else 100,
        sent={} if finished else {"input": 100},
    )

    def broken(client, launch, **kw):
        if launch.output_file:
            launch.output_file.write_text(totals.last_text)
        return SessionResult("s", 0, False, False, 0, 1, totals, tmp_path / "events")

    monkeypatch.setattr(rb, "run_session", broken)
    monkeypatch.setattr(rb.ab, "run_session", broken)
    with pytest.raises(RuntimeError):
        rb.live_call(engine, "reviewer", "review", ["problem"])


def test_do_not_attribute_cached_output_to_different_model(tmp_path, monkeypatch):
    monkeypatch.setattr(rb.ab, "grade", lambda *_: {"ok": True})
    monkeypatch.setattr(rb, "live_call", fake_answer)
    rb.compare(tmp_path, "tasks", 1, None, live=True)
    path = tmp_path / "tasks-1" / "claude-draft.json"
    data = json.loads(path.read_text())
    data["model"] = "something else"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="mismatch"):
        rb.compare(tmp_path, "tasks", 1, None)


def test_replay_refuses_changed_outcomes_and_partial_overwrites(tmp_path, monkeypatch):
    import sys
    from contextlib import nullcontext

    monkeypatch.setattr(rb.ab, "lab", nullcontext)
    monkeypatch.setattr(rb.ab, "grade", lambda *_: {"ok": True})
    monkeypatch.setattr(rb, "live_call", fake_answer)
    args = ["bench", str(tmp_path), "--repeats", "1", "--cases", "tasks"]
    monkeypatch.setattr(sys, "argv", args + ["--live"])
    rb.main()
    path = tmp_path / "report.json"
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", args + ["--live", "--cases", "finance"])
    with pytest.raises(ValueError, match="different trials"):
        rb.main()
    assert path.read_bytes() == before
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(rb.ab, "grade", lambda *_: {"different": True})
    with pytest.raises(ValueError, match="disagree"):
        rb.main()
